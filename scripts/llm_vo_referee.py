# -*- coding: utf-8 -*-
"""
Hybrid LLM VO Referee (llm_vo_referee.py)
=========================================
Combines:
  1. Official English League Wiki candidates (narrowed by Wwise raw_event)
  2. Faster-Whisper Turkish phonetic output + acoustic confidence
  3. Dialogue chain context (prev / next turns)
  4. Strict anti-hallucination LLM adjudication (Local Ollama -> Gemini API -> Triage-only fallback)

Also exposes deterministic triage logic so high-confidence clean lines skip LLM calls,
while low-confidence / heavily filtered / phonetically drifted lines are accurately resolved
or flagged for human / Antigravity audio inspection.
"""

import os
import re
import json
from typing import Dict, List, Any, Optional

import requests

# Suspicious acoustic drift patterns often produced by Whisper on filtered LoL voices
SUSPICIOUS_PHONETIC_PATTERNS = [
    r"\bteşkürt",
    r"\bşurima\b",
    r"\bdemasya\b",
    r"\bvasaya\b",
    r"\bvasıtaya\b",
    r"\bundefined\b",
    r"\bnull\b",
    r"\bümün\b",
    r"\bvi-om\b",
    r"\bmu'ada\b",
    r"\bkane\b",
    r"\byasua\b",
    r"\bzaya\b",
    r"\brakam\b",
    r"\bionya\b",
    r"\bnoksus\b",
    r"\btargonya\b",
    r"\bshurimalı\b",
    r"altyazı|abone|beğen|izlediğiniz|teşekkür ederiz",
]

PREFERRED_OLLAMA_MODELS = [
    "qwen2.5:14b",
    "qwen2.5:7b",
    "qwen3:14b",
    "qwen3:8b",
    "gemma3:12b",
    "gemma3:4b",
    "gemma2:9b",
    "llama3.1:8b",
    "llama3.2:latest",
    "mistral:latest",
]

REFEREE_SYSTEM_PROMPT = """Sen League of Legends Türkiye (Riot Games TR) resmi seslendirme ve altyazı hakemisin.
Görevin: Whisper STT'nin efektli oyun sesinden çıkardığı ham Türkçe metni, ilgili Wwise event'ine ait resmi İngilizce Wiki adayları ve diyalog bağlamıyla çapraz kontrol ederek GERÇEK Riot TR dublaj metnine düzeltmek.

KESİN KURALLAR (ASLA İHLAL ETME):
1. UYDURMA ÇEVİRİ YAPMA: Riot TR dublajı serbest uyarlamadır, birebir Google Translate değildir. Whisper'ın duyduğu Türkçe fonetiğe ve kelime iskeletine sadık kal.
2. İngilizce adayları YALNIZCA bozuk/efektli heceleri, özel isimleri (Shurima, Demacia, Noxus, Ionia, Vastaya, Darkin, Yasuo, Yone, Xayah, Rakan, Azir vb.) ve cümlenin bağlamını/tonunu (soru mu, ünlem mi, tehdit mi) çözmek için pusula olarak kullan.
3. Eğer Whisper metni tamamen anlamsız gürültü/boş ise veya İngilizce adaylarla fonetik/anlamsal hiçbir köprü kurulamıyorsa, kafandan çeviri uydurma; metni koru ve "needs_review": true döndür.
4. Sadece tek bir geçerli JSON objesi döndür, başka hiçbir açıklama veya markdown ekleme:
{
  "final_tr": "Düzeltilmiş kesin Türkçe replik",
  "matched_english": "Eşleşen İngilizce aday (yoksa boş string)",
  "confidence": 0-100 arası tam sayı,
  "changed": true veya false,
  "needs_review": true veya false,
  "reason": "Kısa tek cümlelik gerekçe"
}"""

_detected_backend_cache: Optional[Dict[str, str]] = None


def evaluate_triage(
    whisper_tr: str,
    confidence_score: int,
    no_speech_prob: float = 0.0,
    duration: float = 0.0,
    english_candidates: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Determines whether a transcribed line can be auto-approved or needs LLM / Antigravity review.
    """
    reasons: List[str] = []
    txt = (whisper_tr or "").strip()
    en_cands = english_candidates or []

    if not txt:
        if duration >= 1.1:
            reasons.append("empty_transcript_on_voiced_clip")
        else:
            reasons.append("empty_or_short_sfx")
    else:
        if confidence_score < 86:
            reasons.append(f"low_acoustic_confidence:{confidence_score}")
        if no_speech_prob >= 0.30:
            reasons.append(f"high_no_speech_prob:{round(no_speech_prob, 2)}")
        if len(txt) <= 4 and duration >= 1.2:
            reasons.append("too_short_for_duration")
        # Check for non-Turkish / garbled Latin artifacts or repeated gibberish
        if re.search(r'\b(the|and|you|what|this|that|with|from|your)\b', txt, re.IGNORECASE):
            reasons.append("english_leak_in_tr_stt")
        if re.search(r'(.)\1{4,}', txt):
            reasons.append("repeated_char_artifact")
        for pat in SUSPICIOUS_PHONETIC_PATTERNS:
            if re.search(pat, txt, re.IGNORECASE):
                reasons.append(f"suspicious_pattern:{pat}")
                break
        # If clip is long (>= 3.5s) but Whisper only caught 1-2 words, likely partial drop
        word_count = len(txt.split())
        if duration >= 3.5 and word_count <= 2:
            reasons.append(f"sparse_words_for_long_clip:{word_count}w/{round(duration, 1)}s")

    needs_review = len(reasons) > 0
    return {
        "needs_review": needs_review,
        "reasons": reasons,
        "has_wiki_anchor": len(en_cands) > 0,
    }


def detect_llm_backend(force_recheck: bool = False) -> Dict[str, str]:
    """
    Auto-detects available LLM backend:
      1. Local Ollama (http://127.0.0.1:11434)
      2. Gemini REST API (GEMINI_API_KEY / GOOGLE_API_KEY env var)
      3. None (Antigravity skill / offline triage mode)
    """
    global _detected_backend_cache
    if _detected_backend_cache is not None and not force_recheck:
        return _detected_backend_cache

    # 1. Check Ollama
    ollama_url = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
    try:
        resp = requests.get(f"{ollama_url}/api/tags", timeout=1.5)
        if resp.status_code == 200:
            models = [m.get("name", "") for m in resp.json().get("models", []) if m.get("name")]
            if models:
                env_model = os.environ.get("OLLAMA_MODEL", "").strip()
                chosen = None
                if env_model and env_model in models:
                    chosen = env_model
                else:
                    for pref in PREFERRED_OLLAMA_MODELS:
                        if pref in models:
                            chosen = pref
                            break
                    if not chosen:
                        # Pick first non-embedding model
                        for m in models:
                            if "embed" not in m.lower():
                                chosen = m
                                break
                if chosen:
                    _detected_backend_cache = {
                        "provider": "ollama",
                        "model": chosen,
                        "endpoint": ollama_url,
                    }
                    return _detected_backend_cache
    except Exception:
        pass

    # 2. Check Gemini API Key
    gemini_key = (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()
    if gemini_key:
        model = os.environ.get("GEMINI_VO_MODEL", "gemini-2.5-flash").strip()
        _detected_backend_cache = {
            "provider": "gemini",
            "model": model,
            "api_key": gemini_key,
        }
        return _detected_backend_cache

    _detected_backend_cache = {"provider": "none", "model": ""}
    return _detected_backend_cache


def _extract_json_object(raw_text: str) -> Optional[Dict[str, Any]]:
    if not raw_text:
        return None
    s = raw_text.strip()
    # Strip markdown code fences if present
    s = re.sub(r'^```(?:json)?\s*', '', s, flags=re.IGNORECASE)
    s = re.sub(r'\s*```$', '', s)
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    m = re.search(r'\{[\s\S]*\}', s)
    if m:
        try:
            obj = json.loads(m.group(0))
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    return None


def _build_user_prompt(
    speaker: str,
    target: str,
    raw_event: str,
    whisper_tr: str,
    confidence_score: int,
    english_candidates: List[Dict[str, Any]],
    prev_line: str = "",
    next_line: str = "",
) -> str:
    cand_lines = []
    for idx, c in enumerate(english_candidates[:8], start=1):
        eq = c.get("english_quote", "") if isinstance(c, dict) else str(c)
        ek = c.get("event_key", "") if isinstance(c, dict) else ""
        sec = c.get("section", "") if isinstance(c, dict) else ""
        meta = f" [{ek} | {sec}]" if (ek or sec) else ""
        cand_lines.append(f"  {idx}. \"{eq}\"{meta}")

    cands_block = "\n".join(cand_lines) if cand_lines else "  (Bu event için İngilizce Wiki adayı bulunamadı)"
    context_lines = []
    if prev_line:
        context_lines.append(f"- Önceki replik: \"{prev_line}\"")
    if next_line:
        context_lines.append(f"- Sonraki replik: \"{next_line}\"")
    ctx_block = "\n".join(context_lines) if context_lines else "- (Tekil replik)"

    return (
        f"Şampiyon (Konuşan): {speaker}\n"
        f"Hedef Şampiyon: {target or 'Yok'}\n"
        f"Wwise Event: {raw_event or 'Bilinmiyor'}\n"
        f"Whisper Ham Türkçe Çıktısı: \"{whisper_tr}\" (Akustik Güven: %{confidence_score})\n"
        f"Diyalog Bağlamı:\n{ctx_block}\n"
        f"İlgili İngilizce Wiki Orijinal Adayları:\n{cands_block}\n\n"
        f"Kurallara göre değerlendir ve sadece JSON döndür."
    )


def _call_ollama(backend: Dict[str, str], user_prompt: str, timeout: int = 35) -> Optional[Dict[str, Any]]:
    url = f"{backend['endpoint']}/api/chat"
    payload = {
        "model": backend["model"],
        "messages": [
            {"role": "system", "content": REFEREE_SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        "format": "json",
        "stream": False,
        "options": {"temperature": 0.1},
    }
    resp = requests.post(url, json=payload, timeout=timeout)
    if resp.status_code != 200:
        return None
    content = resp.json().get("message", {}).get("content", "")
    return _extract_json_object(content)


def _call_gemini(backend: Dict[str, str], user_prompt: str, timeout: int = 25) -> Optional[Dict[str, Any]]:
    model = backend["model"]
    api_key = backend["api_key"]
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    payload = {
        "systemInstruction": {"parts": [{"text": REFEREE_SYSTEM_PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": {
            "temperature": 0.1,
            "responseMimeType": "application/json",
        },
    }
    resp = requests.post(url, json=payload, timeout=timeout)
    if resp.status_code != 200:
        return None
    data = resp.json()
    parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
    content = "".join(p.get("text", "") for p in parts)
    return _extract_json_object(content)


def adjudicate_item(
    speaker: str,
    raw_event: str,
    whisper_tr: str,
    confidence_score: int,
    english_candidates: List[Dict[str, Any]],
    target: str = "",
    prev_line: str = "",
    next_line: str = "",
    force_llm: bool = False,
) -> Dict[str, Any]:
    """
    Runs LLM adjudication on a single VO item if a local Ollama or Gemini backend is available.
    Returns structured decision dict; gracefully falls back to Whisper text if no backend is active.
    """
    backend = detect_llm_backend()
    if backend.get("provider") == "none":
        return {
            "final_tr": whisper_tr,
            "matched_english": english_candidates[0]["english_quote"] if english_candidates else "",
            "confidence": confidence_score,
            "changed": False,
            "needs_review": True,
            "provider": "none",
            "reason": "Otomatik LLM arka ucu yok (Antigravity hakem incelemesi için işaretlendi).",
        }

    # Guard: if Whisper heard nothing at all and not forced, don't let LLM fabricate a quote
    if not (whisper_tr or "").strip() and not force_llm:
        return {
            "final_tr": "",
            "matched_english": "",
            "confidence": 0,
            "changed": False,
            "needs_review": True,
            "provider": backend["provider"],
            "reason": "Whisper ses metni boş; uydurma çeviriyi önlemek için ses incelemesi gerekli.",
        }

    user_prompt = _build_user_prompt(
        speaker=speaker,
        target=target,
        raw_event=raw_event,
        whisper_tr=whisper_tr,
        confidence_score=confidence_score,
        english_candidates=english_candidates,
        prev_line=prev_line,
        next_line=next_line,
    )

    parsed = None
    try:
        if backend["provider"] == "ollama":
            parsed = _call_ollama(backend, user_prompt)
        elif backend["provider"] == "gemini":
            parsed = _call_gemini(backend, user_prompt)
    except Exception as e:
        return {
            "final_tr": whisper_tr,
            "matched_english": "",
            "confidence": confidence_score,
            "changed": False,
            "needs_review": True,
            "provider": backend["provider"],
            "reason": f"LLM çağrı hatası: {e}",
        }

    if not parsed or not isinstance(parsed.get("final_tr"), str):
        return {
            "final_tr": whisper_tr,
            "matched_english": "",
            "confidence": confidence_score,
            "changed": False,
            "needs_review": True,
            "provider": backend["provider"],
            "reason": "LLM geçerli JSON döndürmedi.",
        }

    final_tr = parsed["final_tr"].strip() or whisper_tr
    try:
        from text_normalizer import normalize_turkish_vo
        final_tr = normalize_turkish_vo(final_tr)
    except Exception:
        pass

    conf = parsed.get("confidence", confidence_score)
    try:
        conf = max(0, min(100, int(conf)))
    except Exception:
        conf = confidence_score

    return {
        "final_tr": final_tr,
        "matched_english": str(parsed.get("matched_english") or "").strip(),
        "confidence": conf,
        "changed": final_tr != whisper_tr,
        "needs_review": bool(parsed.get("needs_review", conf < 85)),
        "provider": f"{backend['provider']}:{backend['model']}",
        "reason": str(parsed.get("reason") or "").strip(),
    }
