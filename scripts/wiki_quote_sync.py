# -*- coding: utf-8 -*-
"""
LoL Wiki Audio Quote Sync & Event-to-English Candidate Matcher
==============================================================
Fetches live League of Legends Wiki /Audio pages via MediaWiki API,
extracts internal Wwise/Audio event keys + skins + English transcripts,
and maps in-game raw_event names to narrow English candidate sets (1-8 lines)
for high-accuracy Turkish dubbing adjudication & FCPXML generation.
"""

import os
import sys
import re
import json
import copy
import time
import urllib.parse
import urllib.request
import urllib.error
from typing import List, Dict, Any, Optional

import requests
from bs4 import BeautifulSoup

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE_DIR = os.path.join(ROOT_DIR, "cache", "wiki_quotes")
DATASET_DIR = os.path.join(ROOT_DIR, "data", "wiki_quotes")
os.makedirs(CACHE_DIR, exist_ok=True)
os.makedirs(DATASET_DIR, exist_ok=True)

try:
    sys.stdout.reconfigure(encoding='utf-8')
except Exception:
    pass

WIKI_API_URL = "https://wiki.leagueoflegends.com/api.php"
WIKI_USER_AGENT = "LoLVoiceStudio/1.0 (+https://github.com/lol-ses-veriler; Educational and Research Purpose)"
MASTER_QUOTES_URL = "https://raw.githubusercontent.com/zzzachzzz/LoLWikiQuotes/master/8.9.1_all_quotes.json"

_master_wiki_cache = None
_champion_dataset_mem_cache: Dict[str, List[Dict[str, Any]]] = {}
_last_wiki_req_ts = 0.0

# Canonical League Wiki page titles for champions with spaces, punctuation, or aliases
WIKI_CHAMPION_ALIASES = {
    "aurelionsol": "Aurelion Sol",
    "belveth": "Bel'Veth",
    "chogath": "Cho'Gath",
    "drmundo": "Dr. Mundo",
    "jarvaniv": "Jarvan IV",
    "jarvan": "Jarvan IV",
    "kaisa": "Kai'Sa",
    "khazix": "Kha'Zix",
    "kogmaw": "Kog'Maw",
    "ksante": "K'Sante",
    "leblanc": "LeBlanc",
    "leesin": "Lee Sin",
    "masteryi": "Master Yi",
    "missfortune": "Miss Fortune",
    "monkeyking": "Wukong",
    "wukong": "Wukong",
    "nunu": "Nunu & Willump",
    "nunuwillump": "Nunu & Willump",
    "reksai": "Rek'Sai",
    "renata": "Renata Glasc",
    "renataglasc": "Renata Glasc",
    "tahmkench": "Tahm Kench",
    "twistedfate": "Twisted Fate",
    "velkoz": "Vel'Koz",
    "xinzhao": "Xin Zhao",
}


def canonical_wiki_champion_name(champion_name: str) -> str:
    """Converts internal/camel/lower champion names to exact League Wiki page title."""
    if not champion_name:
        return ""
    raw = champion_name.strip()
    compact = re.sub(r'[^a-z0-9]', '', raw.lower())
    if compact in WIKI_CHAMPION_ALIASES:
        return WIKI_CHAMPION_ALIASES[compact]
    # Preserve multi-word capitalization if already spaced
    if " " in raw:
        return " ".join(w[0].upper() + w[1:] if w else "" for w in raw.split())
    return raw[0].upper() + raw[1:]


def _safe_filename(champion_name: str) -> str:
    canon = canonical_wiki_champion_name(champion_name)
    return re.sub(r'[\\/*?:"<>|]', '_', canon).strip()


def get_master_wiki_dataset() -> dict:
    """Legacy fallback: loads or downloads the open-source 8.9.1 Wiki quotes JSON."""
    global _master_wiki_cache
    if _master_wiki_cache is not None:
        return _master_wiki_cache

    master_local = os.path.join(DATASET_DIR, "all_champions_wiki_master.json")
    if os.path.exists(master_local) and os.path.getsize(master_local) > 10000:
        try:
            with open(master_local, 'r', encoding='utf-8') as f:
                _master_wiki_cache = json.load(f)
                return _master_wiki_cache
        except Exception:
            pass

    try:
        resp = requests.get(MASTER_QUOTES_URL, headers={"User-Agent": WIKI_USER_AGENT}, timeout=12)
        if resp.status_code == 200:
            data = resp.json()
            with open(master_local, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            _master_wiki_cache = data
            return _master_wiki_cache
    except Exception as e:
        print(f"⚠️ Master wiki dataset indirilemedi: {e}")
    return {}


def fetch_wiki_audio_html(champion_name: str, force_refresh: bool = False) -> str:
    """
    Fetches the live /Audio page HTML from wiki.leagueoflegends.com via MediaWiki API.
    Caches HTML locally in cache/wiki_quotes/.
    """
    global _last_wiki_req_ts
    canon = canonical_wiki_champion_name(champion_name)
    if not canon:
        return ""

    safe_name = _safe_filename(canon)
    cache_path = os.path.join(CACHE_DIR, f"{safe_name}_Audio.html")

    if not force_refresh and os.path.exists(cache_path) and os.path.getsize(cache_path) > 1000:
        try:
            with open(cache_path, 'r', encoding='utf-8') as f:
                return f.read()
        except Exception:
            pass

    # Polite rate limit (max ~1 req/sec)
    elapsed = time.time() - _last_wiki_req_ts
    if elapsed < 0.8:
        time.sleep(0.8 - elapsed)
    _last_wiki_req_ts = time.time()

    page_title = f"{canon}/Audio"
    params = {
        "action": "parse",
        "page": page_title,
        "prop": "text",
        "format": "json",
        "redirects": 1,
    }
    try:
        resp = requests.get(
            WIKI_API_URL,
            params=params,
            headers={"User-Agent": WIKI_USER_AGENT},
            timeout=20,
        )
        if resp.status_code == 200:
            payload = resp.json()
            html = payload.get("parse", {}).get("text", {}).get("*", "")
            if html and len(html) > 500:
                with open(cache_path, 'w', encoding='utf-8') as f:
                    f.write(html)
                return html
    except Exception as e:
        print(f"⚠️ Wiki MediaWiki API hatası ({page_title}): {e}")

    # Fallback: direct page fetch
    direct_url = f"https://wiki.leagueoflegends.com/en-us/{urllib.parse.quote(page_title)}"
    try:
        resp = requests.get(direct_url, headers={"User-Agent": WIKI_USER_AGENT}, timeout=20)
        if resp.status_code == 200 and len(resp.text) > 500:
            with open(cache_path, 'w', encoding='utf-8') as f:
                f.write(resp.text)
            return resp.text
    except Exception as e:
        print(f"❌ Wiki doğrudan indirme hatası ({direct_url}): {e}")

    return ""


def _parse_ogg_metadata(ogg_fn: str, default_champion: str) -> Dict[str, str]:
    """
    Parses League Wiki .ogg filename into speaker_prefix, skin_tag, event_key, event_base.
    Examples:
      Yasuo_Original_MoveFirstEnemyYone_0.ogg -> skin=Original, event_key=MoveFirstEnemyYone_0, event_base=MoveFirstEnemyYone
      Rakan_Original_ChatXayahNear_MoveFirst01_Chat1.ogg -> skin=Original, event_key=ChatXayahNear_MoveFirst01_Chat1, event_base=ChatXayahNear_MoveFirst01_Chat1
      Yasuo_Select.ogg -> skin=Original, event_key=Select, event_base=Select
    """
    base = re.sub(r'\.ogg$', '', ogg_fn.strip(), flags=re.IGNORECASE)
    parts = base.split('_')

    skin_tag = "Original"
    event_key = base

    if len(parts) >= 3:
        # Format: Champ_Skin_Event...
        skin_tag = parts[1]
        event_key = "_".join(parts[2:])
    elif len(parts) == 2:
        # Format: Champ_Select or Champ_Ban
        event_key = parts[1]

    # Strip trailing variation index (_0, _1, _2) only when not part of Chat1/Chat2
    event_base = re.sub(r'_(\d+)$', '', event_key)
    return {
        "skin_tag": skin_tag,
        "event_key": event_key,
        "event_base": event_base,
    }


def parse_wiki_audio(html: str, champion_name: str) -> List[Dict[str, Any]]:
    """
    Parses the HTML of a League Wiki /Audio page using BeautifulSoup.
    Correctly handles nested dialogue chains (e.g. Xayah & Rakan) without merging child turns,
    and preserves section headings, skin tags, event_key, speaker, and clean English quotes.
    """
    if not html:
        return []

    canon_champ = canonical_wiki_champion_name(champion_name)
    soup = BeautifulSoup(html, "html.parser")
    entries: List[Dict[str, Any]] = []
    seen_keys = set()

    # Walk document in order to track current heading (h2/h3/h4) and tabber skin context
    current_h2 = ""
    current_h3 = ""
    current_h4 = ""

    for node in soup.find_all(["h2", "h3", "h4", "li"]):
        tag_name = node.name
        if tag_name == "h2":
            current_h2 = node.get_text(" ", strip=True).replace("[edit]", "").strip()
            current_h3 = ""
            current_h4 = ""
            continue
        if tag_name == "h3":
            current_h3 = node.get_text(" ", strip=True).replace("[edit]", "").strip()
            current_h4 = ""
            continue
        if tag_name == "h4":
            current_h4 = node.get_text(" ", strip=True).replace("[edit]", "").strip()
            continue

        # Process <li>: isolate direct content from nested <ul>/<ol> dialogue children
        li_copy = copy.copy(node)
        # Deep-copy only direct children excluding nested ul/ol
        direct_soup = BeautifulSoup("<li></li>", "html.parser").li
        for child in node.contents:
            if getattr(child, "name", None) in ("ul", "ol"):
                continue
            direct_soup.append(copy.deepcopy(child))

        audio_spans = direct_soup.find_all(attrs={"data-mwtitle": re.compile(r'\.ogg$', re.IGNORECASE)})
        if not audio_spans:
            continue

        ogg_files = []
        for sp in audio_spans:
            fn = sp.get("data-mwtitle", "").strip()
            if fn and fn not in ogg_files:
                ogg_files.append(fn)
            # Remove audio widget text (play button / tooltip) before reading quote text
            sp.decompose()

        raw_text = direct_soup.get_text(" ", strip=True)
        raw_text = re.sub(r'\s+', ' ', raw_text).strip()
        if not raw_text:
            continue

        # Skip pure sound effects
        if raw_text.lower() in ("sound effect", "sfx") or raw_text.lower().startswith("sound effect"):
            continue

        # Detect explicit speaker prefix: "Rakan: ..." or "Xayah and Rakan: ..."
        speaker = canon_champ
        quote_text = raw_text
        m_spk = re.match(r'^([A-Z][A-Za-z0-9\'\.\-\s&]{1,35}):\s*(.+)$', raw_text)
        if m_spk:
            cand_spk = m_spk.group(1).strip()
            rest = m_spk.group(2).strip()
            # Ensure it's a real speaker label and not part of a quote
            if not cand_spk.startswith('"') and len(cand_spk.split()) <= 4:
                speaker = cand_spk
                quote_text = rest

        # Clean surrounding quotes
        quote_text = quote_text.strip()
        # Keep multiple quoted variants if present, otherwise strip outer quotes
        if quote_text.startswith('"') and quote_text.endswith('"') and quote_text.count('"') == 2:
            quote_text = quote_text[1:-1].strip()
        elif quote_text.startswith('“') and quote_text.endswith('”'):
            quote_text = quote_text[1:-1].strip()

        if not quote_text or len(quote_text) < 2:
            continue

        section_parts = [p for p in (current_h2, current_h3, current_h4) if p]
        section_label = " > ".join(section_parts)

        # Some <li> elements have 2 oggs (e.g. Base + Variant saying same quote)
        for ogg_fn in ogg_files:
            meta = _parse_ogg_metadata(ogg_fn, canon_champ)
            dedup_key = (ogg_fn.lower(), quote_text.lower())
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)

            entries.append({
                "ogg": ogg_fn,
                "audio_file": ogg_fn,
                "skin_tag": meta["skin_tag"],
                "event_key": meta["event_key"],
                "event_base": meta["event_base"],
                "speaker": speaker,
                "section": section_label,
                "english_quote": quote_text,
            })

    return entries


def _has_rich_event_schema(entries: list) -> bool:
    if not entries or not isinstance(entries, list):
        return False
    sample = entries[:10]
    return any(isinstance(e, dict) and e.get("event_key") and e.get("english_quote") for e in sample)


def ensure_champion_wiki_dataset(champion_name: str, force_refresh: bool = False) -> List[Dict[str, Any]]:
    """
    Ensures a rich, event-keyed League Wiki English dataset exists locally for `champion_name`.
    1. Checks memory & disk cache (`data/wiki_quotes/{Champ}.json`) for rich event_key schema.
    2. If missing or legacy schema (no event_key), fetches LIVE from wiki.leagueoflegends.com/api.php.
    3. Falls back to legacy 8.9.1 master JSON only if offline/unavailable.
    """
    if not champion_name:
        return []

    canon = canonical_wiki_champion_name(champion_name)
    mem_key = canon.lower()
    if not force_refresh and mem_key in _champion_dataset_mem_cache:
        return _champion_dataset_mem_cache[mem_key]

    safe_name = _safe_filename(canon)
    champ_json_path = os.path.join(DATASET_DIR, f"{safe_name}.json")
    # Also check legacy lowercase/capitalize filename
    legacy_path = os.path.join(DATASET_DIR, f"{champion_name.strip().capitalize()}.json")

    if not force_refresh:
        for p in (champ_json_path, legacy_path):
            if os.path.exists(p) and os.path.getsize(p) > 100:
                try:
                    with open(p, 'r', encoding='utf-8') as f:
                        loaded = json.load(f)
                    if _has_rich_event_schema(loaded):
                        _champion_dataset_mem_cache[mem_key] = loaded
                        return loaded
                except Exception:
                    pass

    # Live fetch from League Wiki MediaWiki API
    html = fetch_wiki_audio_html(canon, force_refresh=force_refresh)
    if html:
        entries = parse_wiki_audio(html, canon)
        if entries:
            try:
                with open(champ_json_path, 'w', encoding='utf-8') as f:
                    json.dump(entries, f, ensure_ascii=False, indent=2)
                print(f"🌐 [Live Wiki] {canon} için {len(entries)} event-bazlı İngilizce replik kaydedildi.")
            except Exception:
                pass
            _champion_dataset_mem_cache[mem_key] = entries
            return entries

    # Fallback: legacy 8.9.1 master dataset
    master_data = get_master_wiki_dataset()
    entries = []

    def _extract_quotes_recursive(d, cat=""):
        res = []
        if isinstance(d, dict):
            for k, v in d.items():
                res.extend(_extract_quotes_recursive(v, cat or k))
        elif isinstance(d, list):
            for item in d:
                res.extend(_extract_quotes_recursive(item, cat))
        elif isinstance(d, str):
            clean_text = d.strip().strip('"').strip("'").strip()
            if clean_text and clean_text != "Sound effect" and len(clean_text) > 1:
                res.append({
                    "category": cat,
                    "section": cat,
                    "event_key": "",
                    "event_base": "",
                    "skin_tag": "Original",
                    "speaker": canon,
                    "english_quote": clean_text,
                })
        return res

    champ_key = next((k for k in master_data.keys() if k.lower() == canon.lower()), None)
    if champ_key and champ_key in master_data:
        entries = _extract_quotes_recursive(master_data[champ_key])
        if entries:
            _champion_dataset_mem_cache[mem_key] = entries
            return entries

    return []


# ---------------------------------------------------------------------------
# Event -> English Wiki Candidate Narrowing Engine
# ---------------------------------------------------------------------------

_STOP_TOKENS = {
    "play", "vo", "sfx", "3d", "2d", "base", "original", "skin", "general",
    "normal", "basic", "champion", "champ", "enemy", "ally", "target", "self",
    "on", "to", "the", "a", "of", "in", "at", "with", "near", "far",
}


def _normalize_event_core(raw_event: str, speaker_champ: str = "") -> str:
    """Strips Play_vo_, champion prefix, skin prefix, and inline/trailing 2D/3D Wwise tags."""
    if not raw_event:
        return ""
    s = raw_event.strip()
    s = re.sub(r'^(?:Play_vo_|Play_|vo_)', '', s, flags=re.IGNORECASE)
    if speaker_champ:
        spk_pat = re.sub(r'[^a-zA-Z0-9]', '', speaker_champ)
        s = re.sub(rf'^{re.escape(spk_pat)}(?:Skin\d+|Base|Original)?_?', '', s, flags=re.IGNORECASE)
    # Strip inline or trailing 3D/2D spatial markers (e.g. FirstEncounter3DYone -> FirstEncounterYone)
    s = re.sub(r'(?:3D|2D)(?=[A-Z_]|$)', '', s)
    s = re.sub(r'(?:3D|2D)(?:[Kk])?$', '', s)
    s = re.sub(r'^(?:Original|Base|Skin\d+)_', '', s, flags=re.IGNORECASE)
    return s.strip('_')


def _tokenize_identifier(text: str) -> List[str]:
    """Splits CamelCase and snake_case identifiers into lowercase tokens."""
    if not text:
        return []
    # Split CamelCase boundaries and digit boundaries
    spaced = re.sub(r'([a-z])([A-Z])', r'\1 \2', text)
    spaced = re.sub(r'([A-Za-z])(\d)', r'\1 \2', spaced)
    spaced = re.sub(r'(\d)([A-Za-z])', r'\1 \2', spaced)
    tokens = re.findall(r'[a-z0-9]+', spaced.lower())
    return [t for t in tokens if len(t) > 1 or t.isdigit()]


def find_english_candidates(
    champion_name: str,
    raw_event: str,
    target_champ: str = "",
    skin_hint: str = "",
    max_candidates: int = 8,
) -> List[Dict[str, Any]]:
    """
    Maps a Wwise raw_event (e.g. 'Play_vo_Yasuo_MoveFirstEnemyYone3D' or
    'Play_vo_Rakan_ChatXayahNear_MoveFirst01_Chat1') to the narrowest matching
    set of official English League Wiki quotes (typically 1-8 lines).
    """
    entries = ensure_champion_wiki_dataset(champion_name)
    if not entries:
        return []

    canon_champ = canonical_wiki_champion_name(champion_name).lower()
    ev_core = _normalize_event_core(raw_event, champion_name)
    ev_core_low = ev_core.lower()
    ev_base_low = re.sub(r'_(\d+)$', '', ev_core_low)
    ev_tokens = set(_tokenize_identifier(ev_core))
    ev_sig_tokens = ev_tokens - _STOP_TOKENS

    tgt_compact = re.sub(r'[^a-z0-9]', '', (target_champ or "").lower())
    skin_compact = re.sub(r'[^a-z0-9]', '', (skin_hint or "").lower())
    if skin_compact in ("classic", "base", "varsayilan", "varsayılan", "default", ""):
        skin_compact = "original"

    scored: List[tuple] = []

    for entry in entries:
        ek = (entry.get("event_key") or "").strip()
        eb = (entry.get("event_base") or re.sub(r'_(\d+)$', '', ek)).strip()
        sk = (entry.get("skin_tag") or "Original").strip()
        sec = (entry.get("section") or "").strip()
        eq = (entry.get("english_quote") or "").strip()
        if not eq:
            continue

        ek_low = ek.lower()
        eb_low = eb.lower()
        sk_compact = re.sub(r'[^a-z0-9]', '', sk.lower())

        score = 0.0
        tier = "none"

        # Tier 1: Exact event_key match (guard against short 1-3 char keys like Q/W/E/R)
        if ev_core_low and ek_low:
            if ev_core_low == ek_low:
                score = 100.0
                tier = "exact_event"
            elif ev_base_low and ev_base_low == eb_low:
                score = 96.0
                tier = "exact_event_group"
            elif len(ev_core_low) >= 5 and len(ek_low) >= 5 and (ev_core_low in ek_low or ek_low in ev_core_low):
                score = 84.0
                tier = "substring_event"

        # Tier 2: Compact alphanumeric match (ignores underscores/3D/2D differences)
        if score < 85.0 and ev_core_low and ek_low:
            ev_alnum = re.sub(r'[^a-z0-9]', '', ev_base_low)
            ek_alnum = re.sub(r'[^a-z0-9]', '', eb_low)
            if ev_alnum and ek_alnum and (ev_alnum == ek_alnum):
                score = 94.0
                tier = "compact_event_group"
            elif ev_alnum and ek_alnum and len(ev_alnum) >= 6 and len(ek_alnum) >= 5 and (ev_alnum in ek_alnum or ek_alnum in ev_alnum):
                # Prefer longer matching event keys (avoid generic FirstEncounter beating FirstEncounterYasuo)
                length_ratio = min(len(ev_alnum), len(ek_alnum)) / max(len(ev_alnum), len(ek_alnum))
                score = 62.0 + 22.0 * length_ratio
                tier = "compact_event_sub"

        # Target champion alignment bonus/penalty when target_champ is explicitly known
        if tgt_compact and len(tgt_compact) >= 3:
            haystack_compact = re.sub(r'[^a-z0-9]', '', f"{ek} {sec}".lower())
            if tgt_compact in haystack_compact:
                if score > 0:
                    score += 12.0
            elif score > 0 and tier in ("substring_event", "compact_event_sub"):
                score -= 10.0

        # Tier 3: Token overlap + Target champion alignment
        if score < 75.0:
            cand_tokens = set(_tokenize_identifier(f"{ek} {sec}"))
            cand_sig = cand_tokens - _STOP_TOKENS
            overlap = ev_sig_tokens & cand_sig

            # Check target champion presence
            target_hit = False
            if tgt_compact and len(tgt_compact) >= 3:
                haystack_compact = re.sub(r'[^a-z0-9]', '', f"{ek} {sec}".lower())
                if tgt_compact in haystack_compact:
                    target_hit = True

            if target_hit:
                score = 60.0 + min(25.0, len(overlap) * 8.0)
                tier = "target_plus_action"
            elif overlap and len(ev_sig_tokens) > 0:
                jaccard = len(overlap) / max(1, len(ev_sig_tokens | cand_sig))
                recall = len(overlap) / max(1, len(ev_sig_tokens))
                token_score = (0.45 * jaccard + 0.55 * recall) * 70.0
                if token_score >= 28.0:
                    score = token_score
                    tier = "token_overlap"

        if score <= 0:
            continue

        # Bonus / penalty for skin alignment
        if skin_compact == "original":
            if sk_compact in ("original", "base", ""):
                score += 6.0
            else:
                score -= 8.0
        elif skin_compact and sk_compact:
            if skin_compact in sk_compact or sk_compact in skin_compact:
                score += 10.0
            elif sk_compact == "original":
                score -= 2.0
            else:
                score -= 8.0

        # Prefer lines spoken by the requested champion (important in multi-speaker chat pages)
        entry_spk = (entry.get("speaker") or "").lower()
        if canon_champ and canon_champ in entry_spk:
            score += 3.0

        scored.append((score, tier, entry))

    if not scored:
        return []

    scored.sort(key=lambda x: x[0], reverse=True)
    top_score = scored[0][0]

    # If we hit a high-confidence exact/group match, keep only items close to top_score
    results: List[Dict[str, Any]] = []
    seen_quotes = set()
    for sc, tier, entry in scored:
        if top_score >= 90.0 and sc < top_score - 12.0:
            break
        if top_score >= 65.0 and sc < top_score - 22.0:
            break
        q_norm = entry["english_quote"].strip().lower()
        if q_norm in seen_quotes:
            continue
        seen_quotes.add(q_norm)
        results.append({
            "event_key": entry.get("event_key", ""),
            "skin_tag": entry.get("skin_tag", "Original"),
            "speaker": entry.get("speaker", champion_name),
            "section": entry.get("section", ""),
            "english_quote": entry["english_quote"],
            "match_score": round(sc, 1),
            "match_tier": tier,
        })
        if len(results) >= max_candidates:
            break

    return results


def align_with_master_transcripts(champion_name: str, wiki_entries: list) -> dict:
    """Aligns Wiki English quotes with existing Turkish Whisper transcripts in master_transcripts.json."""
    master_path = os.path.join(ROOT_DIR, "cache", "master_transcripts.json")
    master_data = {}
    if os.path.exists(master_path):
        try:
            with open(master_path, 'r', encoding='utf-8') as f:
                master_data = json.load(f)
        except Exception:
            master_data = {}

    aligned = []
    for we in wiki_entries:
        ev = we.get("event_key", "")
        spk = we.get("speaker", champion_name)
        eng = we.get("english_quote", "")

        found_tr = ""
        found_key = ""
        if ev:
            for k, v in master_data.items():
                if not v or not isinstance(v, str):
                    continue
                if ev.lower() in k.lower():
                    found_tr = v
                    found_key = k
                    break

        aligned.append({
            "event": ev,
            "speaker": spk,
            "english": eng,
            "turkish_current": found_tr,
            "matched_key": found_key,
        })

    return {
        "champion": champion_name,
        "total_wiki_quotes": len(wiki_entries),
        "aligned_count": len([a for a in aligned if a["turkish_current"]]),
        "quotes": aligned,
    }


def align_pair_dialogues(champ_a: str, champ_b: str):
    """Fetches pair-interactions from local API (Port 8080) and generates a structured review JSON."""
    url = f"http://127.0.0.1:8080/api/pair-interactions?champA={champ_a}&champB={champ_b}"
    print(f"📡 API'den ikili diyaloglar alınıyor: {url}")
    try:
        req = urllib.request.urlopen(url, timeout=10)
        pair_data = json.loads(req.read().decode('utf-8'))
    except Exception as e:
        print(f"❌ API hatası: {e}")
        return

    chains = pair_data.get('dialogue_chains', [])
    print(f"🔍 Toplam {len(chains)} diyalog zinciri analiz ediliyor...")

    review_list = []
    for c_idx, chain in enumerate(chains):
        chain_title = chain.get('title') or chain.get('group_title') or f"Diyalog #{c_idx+1}"
        turns = chain.get('turns', [])

        turn_data = []
        for t_idx, turn in enumerate(turns):
            spk = turn.get('speaker') or turn.get('speaker_champ') or (champ_a if t_idx % 2 == 0 else champ_b)
            raw_event = turn.get('raw_event') or turn.get('event') or ''
            wem_id = turn.get('wem_id')
            transcript = turn.get('transcript', '').strip()
            other = champ_b if spk.lower() == champ_a.lower() else champ_a
            en_cands = find_english_candidates(spk, raw_event, target_champ=other, max_candidates=5)

            turn_data.append({
                "turn_index": t_idx + 1,
                "speaker": spk,
                "wem_id": wem_id,
                "raw_event": raw_event,
                "whisper_turkish": transcript,
                "english_candidates": [c["english_quote"] for c in en_cands],
                "corrected_turkish": transcript,
            })

        review_list.append({
            "chain_id": chain.get('chain_id') or f"chain_{c_idx+1}",
            "chain_title": chain_title,
            "turns": turn_data,
        })

    out_path = os.path.join(CACHE_DIR, f"{champ_a}_{champ_b}_review_queue.json")
    with open(out_path, 'w', encoding='utf-8') as f:
        json.dump(review_list, f, ensure_ascii=False, indent=2)

    print(f"✅ İnceleme kuyruğu başarıyla oluşturuldu: {out_path}")
    return out_path


def main():
    champ = sys.argv[1] if len(sys.argv) > 1 else "Yasuo"
    raw_ev = sys.argv[2] if len(sys.argv) > 2 else ""
    tgt = sys.argv[3] if len(sys.argv) > 3 else ""

    if raw_ev:
        cands = find_english_candidates(champ, raw_ev, target_champ=tgt)
        print(json.dumps(cands, ensure_ascii=False, indent=2))
    else:
        entries = ensure_champion_wiki_dataset(champ, force_refresh="--refresh" in sys.argv)
        print(f"✅ {champ}: {len(entries)} event-bazlı İngilizce Wiki repliği hazır.")


if __name__ == '__main__':
    main()
