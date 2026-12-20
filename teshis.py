# FILE: teshis.py
"""AI Studio bağlantı teşhis aracı.

Uygulamanın kayıtlı ayarlarını (API anahtarı, model, adres) okuyup LLM sağlayıcısına doğrudan
küçük istekler gönderir ve her adımın sonucunu yazar. API anahtarını ekrana yazmaz.
Kullanım (proje klasöründe): teshis.bat  veya  backend\\.venv\\Scripts\\python teshis.py
"""
from __future__ import annotations

import asyncio
import json
import os
import platform
import sys
import time
from pathlib import Path
from typing import Any, Dict

sys.path.insert(0, str(Path(__file__).resolve().parent))


def line(title: str) -> None:
    """Bölüm başlığı yazar.

    Args:
        title: Başlık.
    """
    print(f"\n=== {title} ===", flush=True)


async def main() -> None:
    """Teşhis adımlarını sırayla çalıştırır."""
    import httpx

    from backend.database import DB_PATH, get_all_settings

    line("Ortam")
    print(f"Python {platform.python_version()} · {platform.system()} {platform.release()}")
    print(f"Veritabanı: {DB_PATH} ({'var' if DB_PATH.exists() else 'YOK'})")
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
        val = os.environ.get(var) or os.environ.get(var.lower())
        if val:
            print(f"{var} = {val}")

    settings: Dict[str, Any] = await get_all_settings()
    key = str(settings.get("api_key") or "")
    base = str(settings.get("base_url") or "").rstrip("/")
    model = str(settings.get("model") or "")
    line("Kayıtlı ayarlar")
    print(f"Adres : {base}")
    print(f"Model : {model}")
    print(f"Anahtar: {'YOK' if not key else key[:6] + '****' + key[-4:] + f' ({len(key)} karakter)'}")
    if key != key.strip():
        print("UYARI: Anahtarın başında/sonunda boşluk var!")
    headers = {"Authorization": f"Bearer {key.strip()}", "Content-Type": "application/json"}

    line("1) Backend çalışıyor mu?")
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            h = (await c.get("http://127.0.0.1:8000/api/health")).json()
            servers = (await c.get("http://127.0.0.1:8000/api/mcp/servers")).json()
        tools = sum(len(s.get("tools", [])) for s in servers if s.get("status") == "running")
        print(f"Evet (sürüm {h.get('version')}). Çalışan MCP araç sayısı: {tools}")
    except Exception as exc:
        print(f"Hayır / ulaşılamadı: {type(exc).__name__}: {exc}")

    line("2) Sağlayıcıya erişim (model listesi)")
    t = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(30, connect=15)) as c:
            r = await c.get(f"{base}/models", headers=headers)
        print(f"HTTP {r.status_code} · {time.monotonic() - t:.1f} sn")
        if r.status_code == 200:
            ids = [m.get("id") for m in r.json().get("data", [])]
            print(f"{len(ids)} model listelendi. Seçili model listede: {'EVET' if model in ids else 'HAYIR'}")
            similar = [i for i in ids if i and ("nemotron" in i.lower())][:15]
            if similar:
                print("Nemotron modelleri: " + ", ".join(similar))
        else:
            print(r.text[:400])
    except Exception as exc:
        print(f"BAĞLANTI HATASI: {type(exc).__name__}: {exc}")

    for label, use_model in (("3) Seçili modelle kısa istek (akışsız)", model),
                             ("4) Küçük modelle kısa istek (karşılaştırma)", "nvidia/nvidia-nemotron-nano-9b-v2")):
        line(label)
        print(f"Model: {use_model}")
        t = time.monotonic()
        try:
            body = {"model": use_model, "messages": [{"role": "user", "content": "Sadece 'merhaba' yaz."}],
                    "max_tokens": 200, "temperature": 0.2, "stream": False}
            async with httpx.AsyncClient(timeout=httpx.Timeout(90, connect=15)) as c:
                r = await c.post(f"{base}/chat/completions", headers=headers, json=body)
            print(f"HTTP {r.status_code} · {time.monotonic() - t:.1f} sn")
            if r.status_code == 200:
                msg = (r.json().get("choices") or [{}])[0].get("message") or {}
                print(f"Cevap: {str(msg.get('content'))[:200]!r}")
                if msg.get("reasoning_content"):
                    print(f"Düşünme metni de geldi ({len(msg['reasoning_content'])} karakter)")
            else:
                print(r.text[:500])
        except Exception as exc:
            print(f"HATA ({time.monotonic() - t:.1f} sn): {type(exc).__name__}: {exc}")

    line("5) Seçili modelle akışlı istek (uygulamanın kullandığı yöntem)")
    t = time.monotonic()
    try:
        body = {"model": model, "messages": [{"role": "user", "content": "Sadece 'merhaba' yaz."}],
                "max_tokens": 200, "stream": True}
        first = None
        chunks = 0
        async with httpx.AsyncClient(timeout=httpx.Timeout(90, connect=15)) as c:
            async with c.stream("POST", f"{base}/chat/completions", headers=headers, json=body) as r:
                print(f"HTTP {r.status_code} · başlıklar {time.monotonic() - t:.1f} sn · {r.headers.get('content-type')}")
                if r.status_code != 200:
                    print((await r.aread()).decode("utf-8", "replace")[:500])
                else:
                    async for ln in r.aiter_lines():
                        if ln.startswith("data:"):
                            chunks += 1
                            if first is None:
                                first = time.monotonic() - t
                                print(f"İlk veri {first:.1f} sn: {ln[:160]}")
        print(f"Toplam {chunks} parça · {time.monotonic() - t:.1f} sn")
    except Exception as exc:
        print(f"HATA ({time.monotonic() - t:.1f} sn): {type(exc).__name__}: {exc}")

    print("\nBu pencerenin tüm çıktısını kopyalayıp destek için paylaşın. (API anahtarınız yazdırılmadı.)")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:  # noqa: BLE001
        print(f"\nTeşhis aracı çalışamadı: {type(exc).__name__}: {exc}")
        print(json.dumps({"python": sys.executable}, ensure_ascii=False))
