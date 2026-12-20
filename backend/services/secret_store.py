# FILE: backend/services/secret_store.py
"""
Secure secret storage with multiple backends:
1. OS keyring (Windows Credential Manager, macOS Keychain, Linux Secret Service)
2. Fernet-encrypted local file (key derived from FERNET_KEY env var)
3. Base64-masked plaintext (last resort fallback)

Provides a unified interface for storing/retrieving sensitive values like API keys,
SMTP passwords, and GitHub tokens.
"""

from __future__ import annotations

import base64
import json
import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Optional


# cryptography isteğe bağlıdır: kurulu değilse Fernet arka ucu devre dışı kalır, uygulama yine açılır.
try:
    from cryptography.fernet import Fernet, InvalidToken
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    HAS_CRYPTOGRAPHY = True
except ImportError:  # pragma: no cover - ortam bağımlı
    Fernet = Any  # type: ignore[assignment,misc]
    HAS_CRYPTOGRAPHY = False

    class InvalidToken(Exception):  # type: ignore[no-redef]
        """cryptography yokken yer tutucu."""

# Backend directory and data directory resolution
BACKEND_DIR: Path = Path(__file__).resolve().parent.parent
DATA_DIR: Path = Path(os.getenv("AI_STUDIO_DATA_DIR", str(BACKEND_DIR / "data"))).resolve()
SECRETS_FILE: Path = DATA_DIR / "secrets.enc"            # Fernet (şifreli) deposu
MASKED_FILE: Path = DATA_DIR / "secrets.masked.json"     # keyring/cryptography yokken geçici yedek (base64)
SERVICE_NAME: str = "ai-studio"
SALT: bytes = b"ai-studio-salt-v1"  # Fixed salt for key derivation
logger = logging.getLogger("ai_studio.secrets")


class SecretStoreError(Exception):
    """Base exception for secret store operations."""
    pass


class SecretStore:
    """
    Multi-backend secret store with automatic fallback.

    Priority order:
    1. keyring (OS credential manager)
    2. Fernet-encrypted file (requires FERNET_KEY env var)
    3. Base64-masked plaintext file (no encryption, obfuscation only)
    """

    def __init__(self) -> None:
        self._backend: str = "unknown"
        self._fernet: Optional[Fernet] = None
        self._plaintext_store: Dict[str, str] = {}
        self._initialized: bool = False

    def _ensure_initialized(self) -> None:
        """Lazy initialization of the best available backend."""
        if self._initialized:
            return
        preferred = os.getenv("SECRET_STORAGE_BACKEND", "keyring").strip().lower()
        order = {"fernet": ("fernet", "keyring"), "masked": ()}.get(preferred, ("keyring", "fernet"))
        for name in order:
            if name == "keyring" and self._try_keyring():
                self._backend = "keyring"
                break
            if name == "fernet" and self._try_fernet():
                self._load_fernet_store()  # kayıtlı şifreli değerleri diskten yükle (aksi halde yeniden başlatmada kaybolur)
                self._backend = "fernet"
                break
        else:
            self._load_plaintext_store()
            self._backend = "masked"
        if self._backend != "masked":
            self._migrate_masked_file()
        if preferred not in (self._backend, "") and preferred in ("keyring", "fernet", "masked"):
            logger.warning("Secret storage: '%s' unavailable, using '%s'.", preferred, self._backend)
        logger.info("Secret storage backend: %s", self._backend)
        self._initialized = True

    def _try_keyring(self) -> bool:
        """Attempt to use system keyring. Returns True if available."""
        try:
            import keyring  # type: ignore
            # Test if keyring actually works by trying to set/get a dummy value
            test_key = f"{SERVICE_NAME}.__health_check__"
            keyring.set_password(SERVICE_NAME, test_key, "ok")
            retrieved = keyring.get_password(SERVICE_NAME, test_key)
            keyring.delete_password(SERVICE_NAME, test_key)
            return retrieved == "ok"
        except Exception:
            return False

    def _migrate_masked_file(self) -> None:
        """Paketler eksikken base64 yedeğe yazılmış değerleri güvenli arka uca taşır (kayıp olmasın)."""
        if not MASKED_FILE.exists():
            return
        try:
            data = json.loads(MASKED_FILE.read_text(encoding="utf-8"))
            values = {k: base64.b64decode(v).decode("utf-8") for k, v in data.items()}
        except Exception as exc:
            logger.warning("Could not read fallback secrets file (%s): %s", MASKED_FILE, exc)
            return
        try:
            for key, value in values.items():
                if self._backend == "keyring":
                    self._keyring_set(key, value)
                else:
                    self._fernet_set(key, value)
            MASKED_FILE.unlink()
            logger.info("Moved %d secret settings from the fallback file to '%s'.", len(values), self._backend)
        except Exception as exc:
            logger.warning("Could not migrate fallback secrets: %s", exc)

    def _try_fernet(self) -> bool:
        """Attempt to initialize Fernet from FERNET_KEY env var."""
        fernet_key_b64 = os.getenv("FERNET_KEY")
        if not fernet_key_b64 or not HAS_CRYPTOGRAPHY:
            return False

        try:
            # Derive a proper 32-byte key from the provided key material
            key_material = base64.urlsafe_b64decode(fernet_key_b64)
            if len(key_material) != 32:
                # If not 32 bytes, derive using PBKDF2
                kdf = PBKDF2HMAC(
                    algorithm=hashes.SHA256(),
                    length=32,
                    salt=SALT,
                    iterations=100_000,
                )
                key_material = kdf.derive(key_material)

            self._fernet = Fernet(base64.urlsafe_b64encode(key_material))
            # Test encryption/decryption
            test_token = self._fernet.encrypt(b"test")
            self._fernet.decrypt(test_token)
            return True
        except Exception:
            self._fernet = None
            return False

    def _load_plaintext_store(self) -> None:
        """Load base64-masked plaintext store from disk."""
        if MASKED_FILE.exists():
            try:
                content = MASKED_FILE.read_text(encoding="utf-8")
                data = json.loads(content)
                # Decode base64 values
                self._plaintext_store = {
                    k: base64.b64decode(v).decode("utf-8") for k, v in data.items()
                }
            except Exception:
                self._plaintext_store = {}

    def _save_plaintext_store(self) -> None:
        """Save base64-masked plaintext store to disk."""
        try:
            MASKED_FILE.parent.mkdir(parents=True, exist_ok=True)
            data = {
                k: base64.b64encode(v.encode("utf-8")).decode("ascii")
                for k, v in self._plaintext_store.items()
            }
            MASKED_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as e:
            raise SecretStoreError(f"Failed to save plaintext secret store: {e}") from e

    def _keyring_set(self, key: str, value: str) -> None:
        import keyring  # type: ignore
        keyring.set_password(SERVICE_NAME, key, value)

    def _keyring_get(self, key: str) -> Optional[str]:
        import keyring  # type: ignore
        return keyring.get_password(SERVICE_NAME, key)

    def _keyring_delete(self, key: str) -> None:
        import keyring  # type: ignore
        try:
            keyring.delete_password(SERVICE_NAME, key)
        except keyring.errors.PasswordDeleteError:
            pass  # Key didn't exist, that's fine

    def _fernet_set(self, key: str, value: str) -> None:
        if not self._fernet:
            raise SecretStoreError("Fernet not initialized")
        try:
            token = self._fernet.encrypt(value.encode("utf-8"))
            self._plaintext_store[key] = token.decode("ascii")
            self._save_fernet_store()
        except Exception as e:
            raise SecretStoreError(f"Failed to encrypt secret: {e}") from e

    def _fernet_get(self, key: str) -> Optional[str]:
        if not self._fernet:
            return None
        try:
            token = self._plaintext_store.get(key)
            if token is None:
                return None
            decrypted = self._fernet.decrypt(token.encode("ascii"))
            return decrypted.decode("utf-8")
        except InvalidToken:
            return None
        except Exception:
            return None

    def _fernet_delete(self, key: str) -> None:
        if key in self._plaintext_store:
            del self._plaintext_store[key]
            self._save_fernet_store()

    def _fernet_list(self) -> List[str]:
        return list(self._plaintext_store.keys())

    def _save_fernet_store(self) -> None:
        """Save Fernet-encrypted store to disk."""
        try:
            SECRETS_FILE.parent.mkdir(parents=True, exist_ok=True)
            SECRETS_FILE.write_text(
                json.dumps(self._plaintext_store, ensure_ascii=False, indent=2),
                encoding="utf-8"
            )
        except Exception as e:
            raise SecretStoreError(f"Failed to save Fernet secret store: {e}") from e

    def _load_fernet_store(self) -> None:
        """Load Fernet-encrypted store from disk."""
        if SECRETS_FILE.exists():
            try:
                content = SECRETS_FILE.read_text(encoding="utf-8")
                self._plaintext_store = json.loads(content)
            except Exception:
                self._plaintext_store = {}

    def set_secret(self, key: str, value: str) -> None:
        """
        Store a secret value.

        Args:
            key: Secret identifier (e.g., "api_key", "smtp_password", "github_token")
            value: Secret value to store

        Raises:
            SecretStoreError: If storage fails
        """
        if not key or not isinstance(key, str):
            raise SecretStoreError("Key must be a non-empty string")
        if value is None:
            raise SecretStoreError("Value cannot be None")

        self._ensure_initialized()

        try:
            if self._backend == "keyring":
                self._keyring_set(key, value)
            elif self._backend == "fernet":
                self._fernet_set(key, value)
            else:  # masked
                self._plaintext_store[key] = value
                self._save_plaintext_store()
        except SecretStoreError:
            raise
        except Exception as e:
            raise SecretStoreError(f"Failed to store secret '{key}': {e}") from e

    def get_secret(self, key: str) -> Optional[str]:
        """
        Retrieve a secret value.

        Args:
            key: Secret identifier

        Returns:
            Secret value if found, None otherwise
        """
        if not key or not isinstance(key, str):
            return None

        self._ensure_initialized()

        try:
            if self._backend == "keyring":
                return self._keyring_get(key)
            elif self._backend == "fernet":
                return self._fernet_get(key)
            else:  # masked
                return self._plaintext_store.get(key)
        except Exception:
            return None

    def delete_secret(self, key: str) -> bool:
        """
        Delete a secret.

        Args:
            key: Secret identifier

        Returns:
            True if secret was deleted, False if it didn't exist
        """
        if not key or not isinstance(key, str):
            return False

        self._ensure_initialized()

        try:
            existed = False
            if self._backend == "keyring":
                # Check existence first
                existed = self._keyring_get(key) is not None
                self._keyring_delete(key)
            elif self._backend == "fernet":
                existed = key in self._plaintext_store
                self._fernet_delete(key)
            else:  # masked
                existed = key in self._plaintext_store
                if existed:
                    del self._plaintext_store[key]
                    self._save_plaintext_store()
            return existed
        except Exception:
            return False

    def list_keys(self) -> List[str]:
        """
        List all stored secret keys.

        Returns:
            List of secret identifiers
        """
        self._ensure_initialized()

        try:
            if self._backend == "keyring":
                # keyring doesn't support listing well; return known keys we might have set
                known_keys = [
                    "api_key", "smtp_password", "github_token",
                    "openai_api_key", "anthropic_api_key", "google_api_key"
                ]
                return [k for k in known_keys if self._keyring_get(k) is not None]
            elif self._backend == "fernet":
                return self._fernet_list()
            else:  # masked
                return list(self._plaintext_store.keys())
        except Exception:
            return []

    def get_backend(self) -> str:
        """Return the active backend name: 'keyring', 'fernet', or 'masked'."""
        self._ensure_initialized()
        return self._backend

    def migrate_to_keyring(self) -> int:
        """
        Migrate secrets from current backend to keyring (if available).

        Returns:
            Number of secrets migrated
        """
        if not self._try_keyring():
            raise SecretStoreError("Keyring backend not available for migration")

        self._ensure_initialized()
        if self._backend == "keyring":
            return 0

        keys = self.list_keys()
        migrated = 0
        for key in keys:
            value = self.get_secret(key)
            if value is not None:
                try:
                    self._keyring_set(key, value)
                    self.delete_secret(key)  # Delete from old backend
                    migrated += 1
                except Exception:
                    continue

        self._backend = "keyring"
        return migrated


# Global singleton instance
_secret_store: Optional[SecretStore] = None


def get_secret_store() -> SecretStore:
    """Get the global SecretStore singleton."""
    global _secret_store
    if _secret_store is None:
        _secret_store = SecretStore()
    return _secret_store


def set_secret(key: str, value: str) -> None:
    """Convenience function to store a secret."""
    get_secret_store().set_secret(key, value)


def get_secret(key: str) -> Optional[str]:
    """Convenience function to retrieve a secret."""
    return get_secret_store().get_secret(key)


def delete_secret(key: str) -> bool:
    """Convenience function to delete a secret."""
    return get_secret_store().delete_secret(key)


def list_secrets() -> List[str]:
    """Convenience function to list all secret keys."""
    return get_secret_store().list_keys()
