# FILE: backend/llm_client.py
"""NVIDIA NIM / OpenAI uyumlu LLM istemcisi.

Özellikler: SSE akışı, `reasoning_content` ve `<think>` etiketlerinden düşünme
sürecini ayırma, 4 denemeli üstel geri çekilme (429 Retry-After desteği),
stil + proje talimatı birleştirme, son 20 mesaj bağlam yönetimi, token sayacı
ve MCP araç çağırma (tool calling) döngüsü.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import random
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, List, Optional

import httpx

logger = logging.getLogger("ai_studio.llm")

MAX_RETRIES: int = 4
try:
    # Modelden hiç veri gelmeden beklenecek azami süre (sn). Aşılırsa yeniden denemeden net hata verilir.
    READ_TIMEOUT: float = float(os.getenv("LLM_READ_TIMEOUT", "300"))
except ValueError:
    READ_TIMEOUT = 300.0
HISTORY_LIMIT: int = 20
MAX_TOOL_ROUNDS: int = 6

AVAILABLE_MODELS: List[Dict[str, str]] = [
    # Kimlikler build.nvidia.com hesabının /v1/models listesinden alınmıştır (Aralık 2026).
    {"id": "nvidia/nemotron-3-ultra-550b-a55b", "label": "Nemotron 3 Ultra (550B)"},
    {"id": "nvidia/nemotron-3.5-super-vl-120b-a12b", "label": "Nemotron 3.5 Super VL (120B)"},
    {"id": "nvidia/nemotron-3.5-lightning-30b-a3b", "label": "Nemotron 3.5 Lightning (30B, hızlı)"},
    {"id": "nvidia/nemotron-3.5-bolt-e4b", "label": "Nemotron 3.5 Bolt (E4B, en hızlı)"},
]

ARTIFACT_INSTRUCTIONS: str = (
    "Kullanıcı bir web sayfası, etkileşimli bileşen, React bileşeni veya SVG çizim istediğinde "
    "çıktıyı tek parça ve çalışır biçimde şu etiketle ver:\n"
    '<artifact key="kisa-kimlik" type="html|react|svg" title="Başlık">\n...kod...\n</artifact>\n'
    "React türünde `export default function App()` içeren tek dosya yaz; harici paket olarak yalnızca react kullan. "
    "Aynı artifact'ı güncellerken aynı key değerini kullan. Diğer kod örneklerini normal markdown kod bloklarıyla yaz."
)


def _is_model_unavailable(status: int, body: str) -> bool:
    """Model sağlayıcı tarafında devre dışı/bozuk/kaldırılmış mı (NVIDIA: DEGRADED, 410 end-of-life)?

    Args:
        status: HTTP durum kodu.
        body: Yanıt gövdesi.

    Returns:
        bool: Model şu an çağrılamıyorsa True (tekrar denemek veya araçsız denemek işe yaramaz).
    """
    lowered = body.lower()
    if status == 410:
        return True
    return status in (400, 404, 503) and any(k in lowered for k in (
        "degraded function", "cannot be invoked", "end of life", "end-of-life", "function not found",
        "model not found", "not found for account", "is not available"))


def _is_quota_error(body: str) -> bool:
    """429 yanıtının kısa süreli hız sınırı değil, kota/kredi tükenmesi olup olmadığını belirler.

    Kota hatalarında yeniden denemek yalnızca bekletir (ve kotadan yiyebilir).

    Args:
        body: Yanıt gövdesi.

    Returns:
        bool: Kota hatasıysa True.
    """
    text = (body or "").lower()
    return any(k in text for k in ("maximum messages", "quota", "credit", "10077", "insufficient", "billing"))


class LLMError(Exception):
    """LLM çağrısı kalıcı olarak başarısız olduğunda fırlatılır."""


@dataclass
class LLMConfig:
    """LLM bağlantı ayarları."""

    api_key: str
    base_url: str
    model: str
    temperature: float = 0.6
    max_tokens: int = 4096
    timeout: float = READ_TIMEOUT


@dataclass
class StreamEvent:
    """Akış sırasında üretilen olay.

    type: token | reasoning | tool_calls | finish | usage
    """

    type: str
    text: str = ""
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    finish_reason: Optional[str] = None
    usage: Dict[str, int] = field(default_factory=dict)


@dataclass
class CompletionResult:
    """Akışsız tamamlamanın sonucu."""

    content: str
    reasoning: str
    finish_reason: Optional[str]
    usage: Dict[str, int]


def count_tokens(text: str) -> int:
    """Metindeki token sayısını yaklaşık hesaplar (tokenizer indirmeden, çevrimdışı).

    Türkçe/kod karışımı için ~3.6 karakter/token sezgiseli kullanılır.

    Args:
        text: Ölçülecek metin.

    Returns:
        int: Tahmini token sayısı.
    """
    try:
        if not text:
            return 0
        return max(1, int(len(text) / 3.6) + 1)
    except TypeError:
        return 0


def count_message_tokens(messages: List[Dict[str, Any]]) -> int:
    """Bir mesaj listesinin toplam tahmini token sayısını hesaplar.

    Args:
        messages: OpenAI formatında mesajlar.

    Returns:
        int: Toplam token tahmini.
    """
    total = 0
    try:
        for msg in messages:
            content = msg.get("content") or ""
            if isinstance(content, list):
                content = " ".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
            total += count_tokens(str(content)) + 4
            if msg.get("tool_calls"):
                total += count_tokens(json.dumps(msg["tool_calls"], ensure_ascii=False))
        return total
    except Exception as exc:
        logger.debug("Token counting error: %s", exc)
        return total


def build_system_prompt(style_prompt: str = "", project_instructions: str = "", rag_context: str = "",
                        attachments_text: str = "", enable_artifacts: bool = True) -> str:
    """Stil, proje özel talimatı, RAG bağlamı ve ekleri tek sistem isteminde birleştirir.

    Args:
        style_prompt: Aktif yazım stilinin talimatı.
        project_instructions: Proje klasörüne ait özel talimat.
        rag_context: Bilgi tabanından getirilen ilgili parçalar.
        attachments_text: Sohbete eklenmiş dosyaların metni.
        enable_artifacts: Artifact üretim talimatı eklensin mi.

    Returns:
        str: Birleştirilmiş sistem istemi.
    """
    try:
        parts: List[str] = ["Sen yetenekli, dürüst ve yardımsever bir yapay zekâ asistanısın. "
                            "Kullanıcının dilinde yanıt ver. Matematik için LaTeX ($...$ / $$...$$) kullanabilirsin."]
        if enable_artifacts:
            parts.append(ARTIFACT_INSTRUCTIONS)
        if style_prompt.strip():
            parts.append(f"## Yazım stili\n{style_prompt.strip()}")
        if project_instructions.strip():
            parts.append(f"## Proje talimatları\n{project_instructions.strip()}")
        if rag_context.strip():
            parts.append("## Proje bilgi tabanından ilgili içerik\n"
                         "Aşağıdaki alıntıları gerektiğinde kaynak olarak kullan:\n" + rag_context.strip())
        if attachments_text.strip():
            parts.append(f"## Kullanıcının eklediği dosyalar\n{attachments_text.strip()}")
        return "\n\n".join(parts)
    except Exception as exc:
        logger.error("Could not build system prompt: %s", exc)
        return "Sen yardımsever bir asistansın."


def trim_history(history: List[Dict[str, Any]], limit: int = HISTORY_LIMIT) -> List[Dict[str, Any]]:
    """Bağlamı son `limit` mesajla sınırlar; ilk mesajın kullanıcı mesajı olmasını sağlar.

    Args:
        history: Kronolojik mesaj listesi (sistem mesajı hariç).
        limit: Tutulacak en fazla mesaj sayısı.

    Returns:
        List[Dict[str, Any]]: Kırpılmış geçmiş.
    """
    try:
        trimmed = history[-limit:] if len(history) > limit else list(history)
        while trimmed and trimmed[0].get("role") != "user":
            trimmed.pop(0)
        return trimmed
    except Exception as exc:
        logger.error("History trimming error: %s", exc)
        return history[-limit:]


class _ThinkSplitter:
    """İçerik akışındaki `<think>...</think>` bölümlerini düşünme metnine ayırır."""

    OPEN = "<think>"
    CLOSE = "</think>"

    def __init__(self) -> None:
        """Ayırıcı durumunu başlatır."""
        self.inside = False
        self.buffer = ""

    def feed(self, text: str) -> List[StreamEvent]:
        """Yeni bir metin parçasını işler.

        Args:
            text: Akıştan gelen içerik parçası.

        Returns:
            List[StreamEvent]: token/reasoning olayları.
        """
        events: List[StreamEvent] = []
        try:
            self.buffer += text
            while self.buffer:
                tag = self.CLOSE if self.inside else self.OPEN
                idx = self.buffer.find(tag)
                if idx >= 0:
                    chunk = self.buffer[:idx]
                    if chunk:
                        events.append(StreamEvent(type="reasoning" if self.inside else "token", text=chunk))
                    self.buffer = self.buffer[idx + len(tag):]
                    self.inside = not self.inside
                    continue
                # Etiketin bir kısmı tamponun sonunda olabilir; onu beklet.
                keep = 0
                for k in range(min(len(tag) - 1, len(self.buffer)), 0, -1):
                    if tag.startswith(self.buffer[-k:]):
                        keep = k
                        break
                emit = self.buffer[:-keep] if keep else self.buffer
                if emit:
                    events.append(StreamEvent(type="reasoning" if self.inside else "token", text=emit))
                self.buffer = self.buffer[-keep:] if keep else ""
                break
        except Exception as exc:
            logger.debug("think splitter error: %s", exc)
            events.append(StreamEvent(type="token", text=text))
        return events

    def flush(self) -> List[StreamEvent]:
        """Tamponda kalan metni boşaltır.

        Returns:
            List[StreamEvent]: Kalan olaylar.
        """
        try:
            if not self.buffer:
                return []
            event = StreamEvent(type="reasoning" if self.inside else "token", text=self.buffer)
            self.buffer = ""
            return [event]
        except Exception:
            return []


ToolExecutor = Callable[[str, Dict[str, Any]], Awaitable[Dict[str, Any]]]


class LLMClient:
    """OpenAI uyumlu sohbet tamamlama istemcisi."""

    def __init__(self, config: LLMConfig) -> None:
        """İstemciyi yapılandırır.

        Args:
            config: Bağlantı ve model ayarları.
        """
        self.config = config
        self.base_url = config.base_url.rstrip("/")

    def _headers(self) -> Dict[str, str]:
        """HTTP başlıklarını oluşturur.

        Returns:
            Dict[str, str]: Yetkilendirme dahil başlıklar.
        """
        headers = {"Content-Type": "application/json", "Accept": "text/event-stream, application/json"}
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"
        return headers

    def _payload(self, messages: List[Dict[str, Any]], stream: bool, temperature: Optional[float],
                 max_tokens: Optional[int], tools: Optional[List[Dict[str, Any]]]) -> Dict[str, Any]:
        """İstek gövdesini oluşturur.

        Args:
            messages: Mesaj listesi.
            stream: Akış modu.
            temperature: Sıcaklık (None ise ayar kullanılır).
            max_tokens: Azami çıktı token sayısı.
            tools: OpenAI function-calling araç şemaları.

        Returns:
            Dict[str, Any]: JSON gövdesi.
        """
        payload: Dict[str, Any] = {
            "model": self.config.model,
            "messages": messages,
            "temperature": self.config.temperature if temperature is None else temperature,
            "max_tokens": max_tokens or self.config.max_tokens,
            "stream": stream,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        return payload

    @staticmethod
    def _retry_delay(attempt: int, response: Optional[httpx.Response]) -> float:
        """Yeniden deneme bekleme süresini hesaplar (429 için Retry-After'a uyar).

        Args:
            attempt: 0 tabanlı deneme numarası.
            response: Varsa başarısız HTTP yanıtı.

        Returns:
            float: Saniye cinsinden bekleme.
        """
        try:
            if response is not None and response.status_code == 429:
                retry_after = response.headers.get("retry-after")
                if retry_after:
                    return min(60.0, float(retry_after))
                return min(60.0, 5.0 * (2 ** attempt))
        except (TypeError, ValueError):
            pass
        return min(30.0, (2 ** attempt) + random.uniform(0, 0.5))

    async def stream_chat(self, messages: List[Dict[str, Any]], tools: Optional[List[Dict[str, Any]]] = None,
                          temperature: Optional[float] = None,
                          max_tokens: Optional[int] = None) -> AsyncIterator[StreamEvent]:
        """Sohbet tamamlamasını akış olarak üretir.

        İlk bayt gelmeden önceki ağ/429/5xx hataları için 4 kez yeniden dener.

        Args:
            messages: OpenAI formatında mesajlar.
            tools: Araç şemaları (opsiyonel).
            temperature: Sıcaklık.
            max_tokens: Azami çıktı token sayısı.

        Yields:
            StreamEvent: token, reasoning, tool_calls, usage ve finish olayları.

        Raises:
            LLMError: Tüm denemeler başarısız olursa.
        """
        if not self.config.api_key and "integrate.api.nvidia.com" in self.base_url:
            raise LLMError("API anahtarı tanımlı değil. Ayarlar > Model bölümünden NVIDIA API anahtarını girin.")
        url = f"{self.base_url}/chat/completions"
        payload = self._payload(messages, True, temperature, max_tokens, tools)
        last_error = "bilinmeyen hata"
        logger.info("LLM request: model=%s, %d messages, %d tools, ~%d context tokens", self.config.model, len(messages),
                    len(tools or []), count_message_tokens(messages) + (count_tokens(json.dumps(tools, ensure_ascii=False)) if tools else 0))
        for attempt in range(MAX_RETRIES):
            started = False
            try:
                timeout = httpx.Timeout(self.config.timeout, connect=20.0)
                async with httpx.AsyncClient(timeout=timeout) as client:
                    async with client.stream("POST", url, headers=self._headers(), json=payload) as response:
                        if response.status_code >= 400:
                            body = (await response.aread()).decode("utf-8", "replace")[:600]
                            last_error = f"HTTP {response.status_code}: {body}"
                            if _is_model_unavailable(response.status_code, body):
                                raise LLMError(
                                    f"Model şu an sağlayıcı tarafında kullanılamıyor ({self.config.model}; HTTP "
                                    f"{response.status_code}). Bu sizin anahtarınız veya uygulamayla ilgili değil — "
                                    "Ayarlar → Model & Ajan bölümünden başka bir model seçin ya da bir süre sonra tekrar "
                                    f"deneyin. Sağlayıcının yanıtı: {body[:200]}")
                            if response.status_code in (400, 422) and payload.get("tools"):
                                # Model araç çağırmayı desteklemiyor olabilir: araçsız tekrar dene.
                                logger.warning("Model rejected tools (%s); retrying without tools.",
                                               response.status_code)
                                payload.pop("tools", None)
                                payload.pop("tool_choice", None)
                                continue
                            if response.status_code == 429 and _is_quota_error(body):
                                raise LLMError(
                                    f"NVIDIA kullanım kotası doldu ({self.config.model}). Sağlayıcının yanıtı: {body[:200]} — "
                                    "Ayarlar'dan daha küçük bir model seçin (ör. Nemotron 3.5 Lightning) veya kotanın "
                                    "yenilenmesini bekleyin. Bu hata tekrar denenmedi.")
                            if response.status_code == 429 or response.status_code >= 500:
                                delay = self._retry_delay(attempt, response)
                                logger.warning("LLM %s, retrying in %.1fs (%d/%d)",
                                               response.status_code, delay, attempt + 1, MAX_RETRIES)
                                await asyncio.sleep(delay)
                                continue
                            raise LLMError(last_error)
                        content_type = response.headers.get("content-type", "")
                        if "text/event-stream" not in content_type:
                            # Bazı sunucular stream=true olsa da tek JSON döndürür.
                            data = json.loads((await response.aread()).decode("utf-8", "replace"))
                            started = True
                            for event in self._events_from_full_response(data):
                                yield event
                            return
                        async for event in self._parse_sse(response):
                            started = True
                            yield event
                        return
            except LLMError:
                raise
            except httpx.ReadTimeout as exc:
                # Model bağlantıyı açık tutup hiç veri göndermiyor: tekrar denemek kullanıcıyı dakikalarca bekletir.
                hint = (f" Her mesajla {len(payload.get('tools') or [])} araç gönderiliyor; üst çubuktaki 'MCP araçları' "
                        "anahtarını kapatmayı veya bazı MCP sunucularını pasif yapmayı deneyin.") if payload.get("tools") else ""
                where = "akış sırasında" if started else "ilk yanıt gelmeden"
                raise LLMError(f"Model {self.config.timeout:.0f} sn boyunca veri göndermedi ({where}). Model meşgul, "
                               f"kimliği yanlış ({self.config.model}) veya istek çok büyük olabilir.{hint}") from exc
            except (httpx.TransportError, httpx.TimeoutException, json.JSONDecodeError) as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                if started:
                    raise LLMError(f"Akış yarıda kesildi: {last_error}") from exc
                delay = self._retry_delay(attempt, None)
                logger.warning("LLM connection error (%s), retrying in %.1fs (%d/%d)",
                               last_error, delay, attempt + 1, MAX_RETRIES)
                await asyncio.sleep(delay)
        raise LLMError(f"LLM isteği {MAX_RETRIES} denemede başarısız oldu: {last_error}")

    def _events_from_full_response(self, data: Dict[str, Any]) -> List[StreamEvent]:
        """Akışsız JSON yanıtını olay listesine çevirir.

        Args:
            data: Sohbet tamamlama yanıtı.

        Returns:
            List[StreamEvent]: Olaylar.
        """
        events: List[StreamEvent] = []
        try:
            choice = (data.get("choices") or [{}])[0]
            message = choice.get("message") or {}
            if message.get("reasoning_content"):
                events.append(StreamEvent(type="reasoning", text=message["reasoning_content"]))
            splitter = _ThinkSplitter()
            events.extend(splitter.feed(message.get("content") or ""))
            events.extend(splitter.flush())
            if message.get("tool_calls"):
                events.append(StreamEvent(type="tool_calls", tool_calls=message["tool_calls"]))
            if data.get("usage"):
                events.append(StreamEvent(type="usage", usage=data["usage"]))
            events.append(StreamEvent(type="finish", finish_reason=choice.get("finish_reason")))
        except Exception as exc:
            logger.error("Could not parse response: %s", exc)
            events.append(StreamEvent(type="finish", finish_reason="error"))
        return events

    async def _parse_sse(self, response: httpx.Response) -> AsyncIterator[StreamEvent]:
        """OpenAI SSE akışını ayrıştırır.

        Args:
            response: Açık HTTP akış yanıtı.

        Yields:
            StreamEvent: Ayrıştırılmış olaylar.
        """
        splitter = _ThinkSplitter()
        tool_acc: Dict[int, Dict[str, Any]] = {}
        finish_reason: Optional[str] = None
        async for line in response.aiter_lines():
            line = line.strip()
            if not line.startswith("data:"):
                continue
            raw = line[5:].strip()
            if raw == "[DONE]":
                break
            try:
                chunk = json.loads(raw)
            except json.JSONDecodeError:
                logger.debug("Unparseable SSE line: %s", raw[:200])
                continue
            if chunk.get("usage"):
                yield StreamEvent(type="usage", usage=chunk["usage"])
            for choice in chunk.get("choices") or []:
                delta = choice.get("delta") or {}
                reasoning = delta.get("reasoning_content") or delta.get("reasoning")
                if reasoning:
                    yield StreamEvent(type="reasoning", text=reasoning)
                if delta.get("content"):
                    for event in splitter.feed(delta["content"]):
                        yield event
                for tc in delta.get("tool_calls") or []:
                    idx = int(tc.get("index", 0))
                    acc = tool_acc.setdefault(idx, {"id": "", "type": "function",
                                                    "function": {"name": "", "arguments": ""}})
                    if tc.get("id"):
                        acc["id"] = tc["id"]
                    fn = tc.get("function") or {}
                    if fn.get("name"):
                        acc["function"]["name"] += fn["name"]
                    if fn.get("arguments"):
                        acc["function"]["arguments"] += fn["arguments"]
                if choice.get("finish_reason"):
                    finish_reason = choice["finish_reason"]
        for event in splitter.flush():
            yield event
        if tool_acc:
            calls = [tool_acc[i] for i in sorted(tool_acc)]
            for i, call in enumerate(calls):
                if not call["id"]:
                    call["id"] = f"call_{i}_{random.randint(1000, 9999)}"
            yield StreamEvent(type="tool_calls", tool_calls=calls)
        yield StreamEvent(type="finish", finish_reason=finish_reason)

    async def complete(self, messages: List[Dict[str, Any]], temperature: Optional[float] = None,
                       max_tokens: Optional[int] = None) -> CompletionResult:
        """Akışı toplayarak tek seferlik tamamlama döndürür.

        Args:
            messages: Mesaj listesi.
            temperature: Sıcaklık.
            max_tokens: Azami çıktı token sayısı.

        Returns:
            CompletionResult: İçerik, düşünme, bitiş nedeni ve kullanım.

        Raises:
            LLMError: Çağrı başarısız olursa.
        """
        content: List[str] = []
        reasoning: List[str] = []
        finish: Optional[str] = None
        usage: Dict[str, int] = {}
        try:
            async for event in self.stream_chat(messages, None, temperature, max_tokens):
                if event.type == "token":
                    content.append(event.text)
                elif event.type == "reasoning":
                    reasoning.append(event.text)
                elif event.type == "finish":
                    finish = event.finish_reason
                elif event.type == "usage":
                    usage = event.usage
        except LLMError:
            raise
        except Exception as exc:
            raise LLMError(f"Tamamlama hatası: {exc}") from exc
        return CompletionResult("".join(content), "".join(reasoning), finish, usage)

    async def chat_with_tools(self, messages: List[Dict[str, Any]], tools: List[Dict[str, Any]],
                              executor: Optional[ToolExecutor], temperature: Optional[float] = None,
                              max_tokens: Optional[int] = None) -> AsyncIterator[Dict[str, Any]]:
        """MCP araç çağırma döngüsüyle sohbet akışı yürütür.

        Model araç çağırdığında `executor` ile çalıştırılır, sonuç `tool` mesajı olarak
        modele geri beslenir ve model nihai yanıtı verene kadar (en fazla 6 tur) devam edilir.

        Args:
            messages: Başlangıç mesajları (sistem + geçmiş).
            tools: OpenAI function şemaları (boş olabilir).
            executor: `(araç_adı, argümanlar) -> {"result": str, "is_error": bool}` çağrısı.
            temperature: Sıcaklık.
            max_tokens: Azami çıktı token sayısı.

        Yields:
            Dict[str, Any]: `{"type": token|reasoning|tool_call|tool_result|usage|finish, ...}`.
        """
        convo = list(messages)
        for round_no in range(MAX_TOOL_ROUNDS + 1):
            round_text: List[str] = []
            pending_calls: List[Dict[str, Any]] = []
            finish_reason: Optional[str] = None
            use_tools = tools if (tools and round_no < MAX_TOOL_ROUNDS) else None
            async for event in self.stream_chat(convo, use_tools, temperature, max_tokens):
                if event.type == "token":
                    round_text.append(event.text)
                    yield {"type": "token", "text": event.text}
                elif event.type == "reasoning":
                    yield {"type": "reasoning", "text": event.text}
                elif event.type == "tool_calls":
                    pending_calls = event.tool_calls
                elif event.type == "usage":
                    yield {"type": "usage", "usage": event.usage}
                elif event.type == "finish":
                    finish_reason = event.finish_reason
            if not pending_calls or executor is None:
                yield {"type": "finish", "finish_reason": finish_reason}
                return
            convo.append({"role": "assistant", "content": "".join(round_text) or None, "tool_calls": pending_calls})
            for call in pending_calls:
                name = call.get("function", {}).get("name", "")
                raw_args = call.get("function", {}).get("arguments") or "{}"
                try:
                    args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                except json.JSONDecodeError:
                    args = {"_raw": raw_args}
                yield {"type": "tool_call", "id": call["id"], "name": name, "arguments": args}
                try:
                    outcome = await executor(name, args)
                except Exception as exc:
                    outcome = {"result": f"Araç çalıştırılamadı: {exc}", "is_error": True}
                result_text = str(outcome.get("result", ""))
                yield {"type": "tool_result", "id": call["id"], "result": result_text,
                       "is_error": bool(outcome.get("is_error"))}
                convo.append({"role": "tool", "tool_call_id": call["id"], "content": result_text[:20000]})
        yield {"type": "finish", "finish_reason": "tool_limit"}


def make_client(settings: Dict[str, Any]) -> LLMClient:
    """Ayar sözlüğünden LLM istemcisi oluşturur.

    Args:
        settings: `get_all_settings()` çıktısı.

    Returns:
        LLMClient: Yapılandırılmış istemci.
    """
    try:
        return LLMClient(LLMConfig(
            api_key=str(settings.get("api_key") or ""),
            base_url=str(settings.get("base_url") or "https://integrate.api.nvidia.com/v1"),
            model=str(settings.get("model") or AVAILABLE_MODELS[0]["id"]),
            temperature=float(settings.get("temperature", 0.6)),
            max_tokens=int(settings.get("max_tokens", 4096)),
        ))
    except (TypeError, ValueError) as exc:
        logger.error("Invalid LLM setting, using defaults: %s", exc)
        return LLMClient(LLMConfig(api_key="", base_url="https://integrate.api.nvidia.com/v1",
                                   model=AVAILABLE_MODELS[0]["id"]))


def extract_json(text: str) -> Any:
    """Model çıktısından ilk geçerli JSON nesnesini/dizisini çıkarır.

    Kod çitleri (```json) ve önündeki/arkasındaki açıklamalar tolere edilir.

    Args:
        text: Model çıktısı.

    Returns:
        Any: Ayrıştırılmış JSON.

    Raises:
        ValueError: Geçerli JSON bulunamazsa.
    """
    try:
        cleaned = text.strip()
        if "```" in cleaned:
            segments = cleaned.split("```")
            for seg in segments[1::2]:
                body = seg.split("\n", 1)[1] if "\n" in seg else seg
                try:
                    return json.loads(body.strip())
                except json.JSONDecodeError:
                    continue
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError:
            pass
        decoder = json.JSONDecoder()
        for i, ch in enumerate(cleaned):
            if ch in "{[":
                try:
                    value, _ = decoder.raw_decode(cleaned[i:])
                    return value
                except json.JSONDecodeError:
                    continue
        raise ValueError("Çıktıda geçerli JSON bulunamadı.")
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"JSON çıkarılamadı: {exc}") from exc
