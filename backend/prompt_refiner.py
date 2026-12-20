# FILE: backend/prompt_refiner.py
"""PromptRefiner: belirsiz istekler için netleştirme soruları ve teknik spesifikasyon üretimi."""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List

from backend.llm_client import LLMClient, LLMError, extract_json

logger = logging.getLogger("ai_studio.refiner")

QUESTION_SYSTEM: str = (
    "Sen kıdemli bir yazılım analistisin. Kullanıcının yazılım isteğini incele ve projeyi doğru üretmek için "
    "gerçekten gerekli olan 2-5 netleştirme sorusu çıkar (dil/çatı, arayüz türü, veri saklama, kapsam, "
    "kimlik doğrulama gibi). İstek zaten çok netse needs_clarification=false ve boş liste döndür.\n"
    "YALNIZCA şu JSON'u döndür:\n"
    '{"needs_clarification": true, "questions": [{"id": "q1", "question": "...", '
    '"options": ["seçenek 1", "seçenek 2"], "hint": "kısa açıklama"}]}'
)

SPEC_SYSTEM: str = (
    "Sen kıdemli bir yazılım mimarısın. Kullanıcının isteğini ve netleştirme cevaplarını kullanarak "
    "uygulanabilir, ayrıntılı bir teknik spesifikasyon yaz. Bölümler: Amaç, Teknoloji yığını, Özellikler "
    "(madde madde), Veri modeli, Dosya/modül yapısı önerisi, Giriş noktası ve çalıştırma, Kabul kriterleri. "
    "Markdown kullan; kod yazma. Cevaplanmamış noktalar için makul ve basit varsayımlar yap ve bunları "
    "'Varsayımlar' bölümünde belirt."
)


def heuristic_questions(prompt: str) -> List[Dict[str, Any]]:
    """LLM kullanılamadığında isteğe göre kural tabanlı sorular üretir.

    Args:
        prompt: Kullanıcı isteği.

    Returns:
        List[Dict[str, Any]]: 2-5 soru.
    """
    text = prompt.lower()
    questions: List[Dict[str, Any]] = []
    try:
        if not re.search(r"python|javascript|typescript|node|react|java\b|go\b|rust|c#|php", text):
            questions.append({"id": "q_lang", "question": "Hangi programlama dili/çatı kullanılsın?",
                              "options": ["Python", "Node.js / TypeScript", "React (web arayüzü)"], "hint": ""})
        if not re.search(r"web|arayüz|gui|cli|komut satırı|api|terminal|masaüstü", text):
            questions.append({"id": "q_ui", "question": "Uygulamanın arayüzü nasıl olmalı?",
                              "options": ["Komut satırı (CLI)", "Web arayüzü", "REST API", "Masaüstü (GUI)"], "hint": ""})
        if not re.search(r"veritaban|sqlite|postgres|mysql|json|dosya|kayıt", text):
            questions.append({"id": "q_store", "question": "Veriler nerede saklansın?",
                              "options": ["SQLite", "JSON dosyası", "Bellekte (kalıcı değil)"], "hint": ""})
        if not re.search(r"test|pytest|jest", text):
            questions.append({"id": "q_test", "question": "Otomatik testler eklensin mi?",
                              "options": ["Evet, birim testleri", "Hayır"], "hint": ""})
        if len(questions) < 2:
            questions.append({"id": "q_scope", "question": "Öncelikli/zorunlu özellikler nelerdir?",
                              "options": [], "hint": "Kısaca listeleyin"})
            questions.append({"id": "q_extra", "question": "Kaçınılması gereken kütüphane veya kısıt var mı?",
                              "options": ["Yok", "Yalnızca standart kütüphane"], "hint": ""})
    except Exception as exc:
        logger.error("Heuristic question generation error: %s", exc)
    return questions[:5]


def _normalize_questions(raw: Any) -> List[Dict[str, Any]]:
    """Model çıktısındaki soruları sözleşme biçimine getirir.

    Args:
        raw: Ayrıştırılmış JSON.

    Returns:
        List[Dict[str, Any]]: Normalize sorular.
    """
    out: List[Dict[str, Any]] = []
    try:
        items = raw.get("questions", []) if isinstance(raw, dict) else raw if isinstance(raw, list) else []
        for i, item in enumerate(items[:5]):
            if isinstance(item, str):
                item = {"question": item}
            if not isinstance(item, dict) or not str(item.get("question", "")).strip():
                continue
            options = item.get("options") or []
            out.append({"id": str(item.get("id") or f"q{i + 1}"), "question": str(item["question"]).strip(),
                        "options": [str(o) for o in options if str(o).strip()][:6] if isinstance(options, list) else [],
                        "hint": str(item.get("hint") or "")})
    except Exception as exc:
        logger.error("Question normalization error: %s", exc)
    return out


async def generate_questions(llm: LLMClient, prompt: str) -> Dict[str, Any]:
    """İsteği analiz edip netleştirme soruları üretir.

    Args:
        llm: LLM istemcisi.
        prompt: Kullanıcı isteği.

    Returns:
        Dict[str, Any]: `{needs_clarification, questions, source}`.
    """
    try:
        result = await llm.complete([{"role": "system", "content": QUESTION_SYSTEM},
                                     {"role": "user", "content": prompt}], temperature=0.2, max_tokens=1500)
        data = extract_json(result.content)
        questions = _normalize_questions(data)
        needs = bool(data.get("needs_clarification", bool(questions))) if isinstance(data, dict) else bool(questions)
        if needs and len(questions) < 2:
            questions = (questions + heuristic_questions(prompt))[:5]
        return {"needs_clarification": needs and bool(questions), "questions": questions if needs else [], "source": "llm"}
    except (LLMError, ValueError) as exc:
        logger.warning("LLM question generation failed, using heuristic questions: %s", exc)
        questions = heuristic_questions(prompt)
        return {"needs_clarification": bool(questions), "questions": questions, "source": "heuristic"}


def fallback_spec(prompt: str, answers: List[Dict[str, str]]) -> str:
    """LLM olmadan basit bir spesifikasyon metni oluşturur.

    Args:
        prompt: Kullanıcı isteği.
        answers: `{question, answer}` listesi.

    Returns:
        str: Markdown spesifikasyon.
    """
    try:
        lines = ["# Teknik Spesifikasyon", "", "## Amaç", prompt.strip(), ""]
        answered = [a for a in answers if str(a.get("answer", "")).strip()]
        if answered:
            lines.append("## Netleştirmeler")
            lines.extend(f"- **{a.get('question', '')}** → {a.get('answer', '')}" for a in answered)
            lines.append("")
        lines += ["## Varsayımlar", "- Belirtilmeyen konularda en basit, bağımlılığı az çözüm seçilecek.",
                  "- Proje çalıştırılabilir bir giriş noktası ve README içerecek."]
        return "\n".join(lines)
    except Exception as exc:
        logger.error("Fallback spec error: %s", exc)
        return prompt


async def build_spec(llm: LLMClient, prompt: str, answers: List[Dict[str, str]], skipped: bool) -> Dict[str, Any]:
    """Kullanıcının cevaplarından (veya 'Atla' seçiminden) teknik spesifikasyon üretir.

    Args:
        llm: LLM istemcisi.
        prompt: Orijinal istek.
        answers: `{question, answer}` listesi.
        skipped: Kullanıcı soruları atladı mı.

    Returns:
        Dict[str, Any]: `{spec, source}`.
    """
    qa = "" if skipped else "\n".join(f"- S: {a.get('question', '')}\n  C: {a.get('answer', '') or '(boş)'}"
                                      for a in answers)
    user = (f"Kullanıcı isteği:\n{prompt}\n\n"
            + (f"Netleştirme cevapları:\n{qa}\n" if qa else "Kullanıcı netleştirme sorularını atladı; makul varsayımlar yap.\n"))
    try:
        result = await llm.complete([{"role": "system", "content": SPEC_SYSTEM}, {"role": "user", "content": user}],
                                    temperature=0.3, max_tokens=3000)
        spec = result.content.strip()
        if len(spec) < 40:
            raise ValueError("Spesifikasyon çok kısa")
        return {"spec": spec, "source": "llm"}
    except (LLMError, ValueError) as exc:
        logger.warning("Could not generate spec with LLM: %s", exc)
        return {"spec": fallback_spec(prompt, [] if skipped else answers), "source": "fallback"}
