# -*- coding: utf-8 -*-
"""
LoL VO -> Verified Turkish Transcript -> DaVinci Resolve FCPXML Studio Pipeline
===============================================================================
End-to-end deterministic workflow designed to achieve near-100% subtitle accuracy
for DaVinci Resolve FCPXML exports:

  1. `prepare`:
     - Extracts pair interactions (`pair_interactions_extractor`) OR single-champion
       VO (`champion_voice_extractor`) with JIT `.wav` extraction.
     - Fetches live League Wiki `/Audio` English quotes (`wiki_quote_sync`) and maps
       each item's `raw_event` to narrow English candidates (1-8 lines).
     - Runs Faster-Whisper Large-v3-Turbo (CUDA) + acoustic confidence + phonetic
       normalization (`ai_voice_detector`).
     - Runs triage (`llm_vo_referee.evaluate_triage`) + optional automatic LLM referee
       (`--auto-llm` via Ollama/Gemini).
     - Writes a compact adjudication bundle to `cache/review_bundles/<job_id>_bundle.json`
       so Antigravity (or a reviewer) can verify flagged lines (and directly inspect `.wav`
       files if needed) before final export.

  2. `export`:
     - Applies adjudicated Turkish transcripts (and optional `skip: true` flags for SFX).
     - Persists verified transcripts into `cache/master_transcripts.json` under MD5 hash,
       `wem_id`, and `speaker_event_wem` keys.
     - Exports complete DaVinci Resolve FCPXML v1.8 + FCP7 XML + SRT + 4K Splash/Hextech
       assets via `DaVinciTimelineExporter.export_matrix_items`.
     - Validates the generated `.fcpxml` XML structure, clip counts, and asset paths.
"""

import os
import sys
import re
import json
import time
import hashlib
import argparse
import xml.etree.ElementTree as ET
from typing import List, Dict, Any, Optional

try:
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')
except Exception:
    pass

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS_DIR = os.path.join(ROOT_DIR, "scripts")
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

BUNDLES_DIR = os.path.join(ROOT_DIR, "cache", "review_bundles")
os.makedirs(BUNDLES_DIR, exist_ok=True)


def _md5_file(path: str) -> str:
    try:
        with open(path, "rb") as f:
            return hashlib.md5(f.read()).hexdigest()
    except Exception:
        return ""


def _safe_job_id(name: str) -> str:
    clean = re.sub(r'[^a-zA-Z0-9_\-]+', '_', name).strip('_')
    return clean or f"vo_job_{int(time.time())}"


def _collect_pair_items(
    champ_a: str,
    champ_b: str,
    base_only: bool = False,
    chains_only: bool = False,
    force_refresh: bool = False,
) -> List[Dict[str, Any]]:
    import pair_interactions_extractor as pie

    payload = pie.extract_pair_interactions(champ_a, champ_b, force_refresh=force_refresh)
    collected: List[Dict[str, Any]] = []
    seen_wems = set()

    # 1. Multi-turn Dialogue Chains
    for c_idx, ch in enumerate(payload.get("dialogue_chains", []), start=1):
        if base_only and (ch.get("skinA_num", 0) != 0 or ch.get("skinB_num", 0) != 0):
            continue
        chain_title = ch.get("title") or ch.get("group_title") or f"Diyalog #{c_idx}"
        turns = ch.get("turns", [])
        chain_id = ch.get("chain_id") or f"chain_{c_idx}"

        for t_idx, t in enumerate(turns):
            spk = t.get("speaker_champ") or t.get("speaker") or champ_a
            tgt = t.get("target_champ") or t.get("target") or (champ_b if spk.lower() == champ_a.lower() else champ_a)
            raw_ev = t.get("raw_event") or t.get("event") or ""
            wid = str(t.get("wem_id") or "").strip()
            dedup = (spk.lower(), wid or raw_ev.lower())
            if dedup in seen_wems:
                continue
            seen_wems.add(dedup)

            collected.append({
                "speaker_champ": spk,
                "speaker": spk,
                "target_champ": tgt,
                "target": tgt,
                "left_champ": champ_a,
                "right_champ": champ_b,
                "speaker_skin_num": t.get("speaker_skin_num", 0),
                "speaker_skin_name": t.get("speaker_skin_name", f"Varsayılan {spk}"),
                "target_skin_num": t.get("target_skin_num", 0),
                "target_skin_name": t.get("target_skin_name", f"Varsayılan {tgt}"),
                "raw_event": raw_ev,
                "event": raw_ev,
                "wem_id": wid,
                "action_name": chain_title,
                "action_type": ch.get("group_title") or "Diyalog",
                "chain_id": chain_id,
                "chain_turn_index": t_idx,
                "chain_total_turns": len(turns),
                "existing_transcript": (t.get("transcript") or "").strip(),
                "game": "lol",
            })

    # 2. One-way interaction sections (First Encounter, Kills, Taunts/Jokes, Gameplay)
    if not chains_only:
        for sec in payload.get("sections", []):
            sec_title = sec.get("title") or ""
            for grp in sec.get("groups", []):
                if base_only and (grp.get("speaker_skin_num", 0) != 0 or grp.get("target_skin_num", 0) != 0):
                    continue
                grp_title = grp.get("title") or grp.get("action_name") or sec_title
                for q in grp.get("quotes", []):
                    spk = q.get("speaker_champ") or q.get("speaker") or grp.get("speaker_champ") or champ_a
                    tgt = q.get("target_champ") or q.get("target") or grp.get("target_champ") or (
                        champ_b if spk.lower() == champ_a.lower() else champ_a
                    )
                    raw_ev = q.get("raw_event") or q.get("event") or ""
                    wid = str(q.get("wem_id") or "").strip()
                    dedup = (spk.lower(), wid or raw_ev.lower())
                    if dedup in seen_wems:
                        continue
                    seen_wems.add(dedup)

                    collected.append({
                        "speaker_champ": spk,
                        "speaker": spk,
                        "target_champ": tgt,
                        "target": tgt,
                        "left_champ": champ_a,
                        "right_champ": champ_b,
                        "speaker_skin_num": q.get("speaker_skin_num", grp.get("speaker_skin_num", 0)),
                        "speaker_skin_name": q.get("speaker_skin_name", grp.get("speaker_skin_name", f"Varsayılan {spk}")),
                        "target_skin_num": q.get("target_skin_num", grp.get("target_skin_num", 0)),
                        "target_skin_name": q.get("target_skin_name", grp.get("target_skin_name", f"Varsayılan {tgt}")),
                        "raw_event": raw_ev,
                        "event": raw_ev,
                        "wem_id": wid,
                        "action_name": q.get("action_name") or grp_title,
                        "action_type": sec_title or grp_title,
                        "chain_id": "",
                        "chain_turn_index": -1,
                        "chain_total_turns": 0,
                        "existing_transcript": (q.get("transcript") or "").strip(),
                        "game": "lol",
                    })

    return collected


def _collect_champion_items(
    champ: str,
    skin_num: int = 0,
    only_interactions: bool = False,
    target_filter: str = "",
    category_filter: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    import champion_voice_extractor as cve

    payload = cve.extract_champion_voices(champ, skin_num=skin_num, include_sfx=False)
    skin_name = payload.get("skin_name") or f"Varsayılan {champ}"
    collected: List[Dict[str, Any]] = []
    seen_wems = set()
    tgt_low = (target_filter or "").strip().lower()
    cat_set = {c.strip().lower() for c in (category_filter or []) if c.strip()}

    for cat in payload.get("categories", []):
        cat_id = cat.get("id", "")
        cat_title = cat.get("title", "")
        if cat_set and cat_id.lower() not in cat_set and not any(c in cat_id.lower() or c in cat_title.lower() for c in cat_set):
            continue

        for ev_item in cat.get("items", []):
            tgt = (ev_item.get("target_champ") or "").strip()
            raw_ev = ev_item.get("raw_event") or ""
            act_name = ev_item.get("action_name") or cat_title

            if only_interactions:
                is_inter = bool(tgt) or ("5_ozel" in cat_id.lower()) or any(
                    k in raw_ev.lower() for k in ("encounter", "kill", "taunt", "joke", "firstblood", "ally", "chat")
                )
                if not is_inter:
                    continue

            if tgt_low and tgt_low not in tgt.lower() and tgt_low not in raw_ev.lower():
                continue

            for w in ev_item.get("wems", []):
                wid = str(w.get("wem_id") or "").strip()
                dedup = (champ.lower(), wid or raw_ev.lower())
                if dedup in seen_wems:
                    continue
                seen_wems.add(dedup)

                collected.append({
                    "speaker_champ": champ,
                    "speaker": champ,
                    "target_champ": tgt,
                    "target": tgt,
                    "left_champ": champ,
                    "right_champ": tgt,
                    "speaker_skin_num": skin_num,
                    "speaker_skin_name": skin_name,
                    "target_skin_num": ev_item.get("target_skin_num", 0),
                    "target_skin_name": ev_item.get("target_skin_name", f"Varsayılan {tgt}" if tgt else ""),
                    "raw_event": raw_ev,
                    "event": raw_ev,
                    "wem_id": wid,
                    "action_name": act_name,
                    "action_type": cat_title,
                    "chain_id": "",
                    "chain_turn_index": -1,
                    "chain_total_turns": 0,
                    "existing_transcript": (w.get("transcript") or "").strip(),
                    "game": "lol",
                })

    return collected


def cmd_prepare(args) -> Dict[str, Any]:
    import jit_audio_streamer
    from ai_voice_detector import AIVoiceDetector
    from davinci_exporter import DaVinciTimelineExporter
    from wiki_quote_sync import ensure_champion_wiki_dataset, find_english_candidates
    from llm_vo_referee import evaluate_triage, adjudicate_item, detect_llm_backend

    # 1. Collect source items
    if args.mode == "pair":
        if not args.champA or not args.champB:
            raise ValueError("--mode pair için --champA ve --champB zorunludur.")
        raw_items = _collect_pair_items(
            args.champA,
            args.champB,
            base_only=args.base_only,
            chains_only=args.chains_only,
            force_refresh=args.refresh_interactions,
        )
        default_name = f"{args.champA}_vs_{args.champB}_Diyaloglar"
        default_layout = "versus_dialogue"
    else:
        if not args.champ:
            raise ValueError("--mode champion için --champ zorunludur.")
        cats = args.categories.split(",") if args.categories else None
        raw_items = _collect_champion_items(
            args.champ,
            skin_num=args.skin,
            only_interactions=args.only_interactions,
            target_filter=args.target or "",
            category_filter=cats,
        )
        suffix = f"_{args.target}" if args.target else ("_Ozel_Atiflar" if args.only_interactions else "_Replikler")
        default_name = f"{args.champ}{suffix}"
        default_layout = "champion_voices"

    if args.max_items and args.max_items > 0:
        raw_items = raw_items[:args.max_items]

    timeline_name = args.timeline_name or default_name
    layout_mode = args.layout or default_layout
    job_id = _safe_job_id(timeline_name)

    print(f"\n🚀 [VO->FCPXML Prepare] İş: {timeline_name} | Mod: {args.mode} | Layout: {layout_mode}")
    print(f"📦 Toplam ham replik adayı: {len(raw_items)}")

    if not raw_items:
        print("⚠️ Hiç etkileşim/replik bulunamadı.")
        return {"status": "empty", "bundle_path": ""}

    # 2. Pre-fetch live English Wiki datasets for every involved speaker
    unique_speakers = sorted({it["speaker_champ"] for it in raw_items if it.get("speaker_champ")})
    wiki_counts = {}
    for spk in unique_speakers:
        entries = ensure_champion_wiki_dataset(spk, force_refresh=args.refresh_wiki)
        wiki_counts[spk] = len(entries)
        print(f"🌐 [Wiki] {spk}: {len(entries)} İngilizce replik yüklendi.")

    # 3. Extract JIT WAVs + Whisper GPU transcription + Wiki candidate narrowing
    master_cache = DaVinciTimelineExporter.get_transcript_cache()
    prepared_items: List[Dict[str, Any]] = []
    skipped_missing_audio = 0

    for idx, it in enumerate(raw_items):
        spk = it["speaker_champ"]
        tgt = it.get("target_champ", "")
        raw_ev = it.get("raw_event", "")
        wid = it.get("wem_id", "")
        skin_hint = it.get("speaker_skin_name", "")

        wav_path = jit_audio_streamer.get_or_extract_audio(spk, raw_ev, target_champ=tgt, wem_id=wid or None)
        if not wav_path or not os.path.exists(wav_path):
            skipped_missing_audio += 1
            continue

        dur, _, _, _ = DaVinciTimelineExporter.get_audio_info_fast(wav_path)
        file_hash = _md5_file(wav_path)

        # Narrow English Wiki candidates by Wwise event
        en_cands = find_english_candidates(
            spk,
            raw_ev,
            target_champ=tgt,
            skin_hint=skin_hint,
            max_candidates=6,
        )

        # Check deterministic cache unless forced
        cached_tr = ""
        if not args.force_retranscribe:
            for ck in (file_hash, f"{spk}_{raw_ev}_{wid}" if wid else "", wid):
                if ck and ck in master_cache and isinstance(master_cache[ck], str) and master_cache[ck].strip():
                    cached_tr = master_cache[ck].strip()
                    break

        if cached_tr and not args.force_retranscribe:
            whisper_tr = DaVinciTimelineExporter.fix_champion_names_in_text(cached_tr)
            whisper_raw = cached_tr
            conf_score = 92
            no_speech_prob = 0.0
            stt_source = "master_cache"
        else:
            ai_res = AIVoiceDetector.transcribe_with_confidence(
                file_path=wav_path,
                speaker=spk,
                target=tgt,
                reference_text=it.get("existing_transcript", ""),
            )
            whisper_tr = DaVinciTimelineExporter.fix_champion_names_in_text(ai_res.get("text", ""))
            whisper_raw = ai_res.get("raw_text", "")
            conf_score = int(ai_res.get("confidence_score", 0))
            no_speech_prob = float(ai_res.get("no_speech_prob", 0.0))
            stt_source = "whisper_large_v3_turbo"

        triage = evaluate_triage(
            whisper_tr=whisper_tr,
            confidence_score=conf_score,
            no_speech_prob=no_speech_prob,
            duration=dur,
            english_candidates=en_cands,
        )

        entry = dict(it)
        entry.update({
            "index": len(prepared_items),
            "wav_path": os.path.abspath(wav_path),
            "file_hash": file_hash,
            "duration": round(dur, 2),
            "whisper_tr": whisper_tr,
            "whisper_raw": whisper_raw,
            "final_tr": whisper_tr,
            "confidence_score": conf_score,
            "no_speech_prob": round(no_speech_prob, 3),
            "stt_source": stt_source,
            "needs_review": triage["needs_review"],
            "review_reasons": triage["reasons"],
            "english_candidates": en_cands,
            "llm_decision": None,
            "skip": False,
        })
        prepared_items.append(entry)

        badge = "⚠️ REVIEW" if triage["needs_review"] else "✅ OK"
        print(f"  [{len(prepared_items):02d}/{len(raw_items):02d}] {badge} (%{conf_score}) {spk}: \"{whisper_tr}\" | Wiki: {len(en_cands)} aday")

    # 4. Populate chain context (prev_tr / next_tr) for multi-turn dialogues
    for i, item in enumerate(prepared_items):
        cid = item.get("chain_id")
        prev_tr = ""
        next_tr = ""
        if cid:
            if i > 0 and prepared_items[i - 1].get("chain_id") == cid:
                prev_tr = f"{prepared_items[i - 1]['speaker']}: {prepared_items[i - 1]['whisper_tr']}"
            if i + 1 < len(prepared_items) and prepared_items[i + 1].get("chain_id") == cid:
                next_tr = f"{prepared_items[i + 1]['speaker']}: {prepared_items[i + 1]['whisper_tr']}"
        item["chain_context"] = {"prev_line": prev_tr, "next_line": next_tr}

    # 5. Optional automatic LLM referee pass (if --auto-llm and backend active)
    llm_backend = detect_llm_backend()
    llm_fixed_count = 0
    if args.auto_llm and llm_backend.get("provider") != "none":
        print(f"\n🧠 [LLM Hakem] Otomatik doğrulama başlatılıyor ({llm_backend['provider']}:{llm_backend['model']})...")
        for item in prepared_items:
            if not item["needs_review"]:
                continue
            dec = adjudicate_item(
                speaker=item["speaker"],
                target=item.get("target", ""),
                raw_event=item.get("raw_event", ""),
                whisper_tr=item["whisper_tr"],
                confidence_score=item["confidence_score"],
                english_candidates=item["english_candidates"],
                prev_line=item["chain_context"]["prev_line"],
                next_line=item["chain_context"]["next_line"],
            )
            item["llm_decision"] = dec
            if dec.get("final_tr"):
                item["final_tr"] = dec["final_tr"]
            item["needs_review"] = bool(dec.get("needs_review", True))
            if dec.get("changed"):
                llm_fixed_count += 1
                print(f"  ✏️ [#{item['index']}] \"{item['whisper_tr']}\" -> \"{item['final_tr']}\" ({dec.get('reason', '')})")

    auto_ok = sum(1 for x in prepared_items if not x["needs_review"])
    need_rev = sum(1 for x in prepared_items if x["needs_review"])

    bundle = {
        "schema_version": 1,
        "job_id": job_id,
        "timeline_name": timeline_name,
        "layout_mode": layout_mode,
        "mode": args.mode,
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "wiki_counts": wiki_counts,
        "llm_backend_detected": llm_backend.get("provider", "none"),
        "summary": {
            "total_items": len(prepared_items),
            "skipped_missing_audio": skipped_missing_audio,
            "auto_approved": auto_ok,
            "needs_review": need_rev,
            "llm_auto_fixed": llm_fixed_count,
        },
        "items": prepared_items,
    }

    bundle_path = os.path.join(BUNDLES_DIR, f"{job_id}_bundle.json")
    with open(bundle_path, "w", encoding="utf-8") as f:
        json.dump(bundle, f, ensure_ascii=False, indent=2)

    print("\n" + "=" * 72)
    print(f"✅ İNCELEME PAKETİ HAZIR: {bundle_path}")
    print(f"   Toplam: {len(prepared_items)} | Otomatik Temiz: {auto_ok} | Hakem İncelemesi Gerekli: {need_rev}")
    print("=" * 72)
    return {"status": "ready", "bundle_path": bundle_path, "summary": bundle["summary"]}


def validate_fcpxml_file(fcpxml_path: str) -> Dict[str, Any]:
    """Parses and validates generated FCPXML v1.8 for DaVinci Resolve compatibility."""
    report = {
        "exists": False,
        "xml_valid": False,
        "fcpxml_version": "",
        "asset_count": 0,
        "audio_clip_count": 0,
        "title_count": 0,
        "missing_media_files": [],
        "error": "",
    }
    if not fcpxml_path or not os.path.exists(fcpxml_path):
        report["error"] = "FCPXML dosyası bulunamadı."
        return report
    report["exists"] = True

    try:
        tree = ET.parse(fcpxml_path)
        root = tree.getroot()
        report["xml_valid"] = True
        report["fcpxml_version"] = root.attrib.get("version", "")

        assets = root.findall(".//resources/asset")
        report["asset_count"] = len(assets)
        report["audio_clip_count"] = len(root.findall(".//asset-clip"))
        report["title_count"] = len(root.findall(".//title"))

        import urllib.parse
        for a in assets:
            src = a.attrib.get("src", "")
            if src.startswith("file://"):
                parsed = urllib.parse.urlparse(src)
                local_p = urllib.parse.unquote(parsed.path)
                # Windows file:///C:/... -> C:/...
                if os.name == "nt" and local_p.startswith("/") and len(local_p) > 2 and local_p[2] == ":":
                    local_p = local_p[1:]
                if not os.path.exists(local_p):
                    report["missing_media_files"].append(local_p)
    except Exception as e:
        report["error"] = str(e)

    return report


def cmd_export(args) -> Dict[str, Any]:
    from davinci_exporter import DaVinciTimelineExporter
    from text_normalizer import normalize_turkish_vo

    if not os.path.exists(args.bundle):
        raise FileNotFoundError(f"Bundle dosyası bulunamadı: {args.bundle}")

    with open(args.bundle, "r", encoding="utf-8") as f:
        bundle = json.load(f)

    items = bundle.get("items", [])
    if not items:
        raise ValueError("Bundle içinde dışa aktarılacak replik yok.")

    # Load optional adjudications file
    adj_by_index: Dict[int, Dict[str, Any]] = {}
    adj_by_wem: Dict[str, Dict[str, Any]] = {}
    if args.adjudications:
        if not os.path.exists(args.adjudications):
            raise FileNotFoundError(f"Adjudication dosyası bulunamadı: {args.adjudications}")
        with open(args.adjudications, "r", encoding="utf-8") as f:
            adj_data = json.load(f)

        if isinstance(adj_data, dict) and isinstance(adj_data.get("decisions"), list):
            for dec in adj_data["decisions"]:
                if "index" in dec and dec["index"] is not None:
                    adj_by_index[int(dec["index"])] = dec
                if dec.get("wem_id"):
                    adj_by_wem[str(dec["wem_id"]).strip()] = dec
        elif isinstance(adj_data, list):
            for dec in adj_data:
                if "index" in dec and dec["index"] is not None:
                    adj_by_index[int(dec["index"])] = dec
                if dec.get("wem_id"):
                    adj_by_wem[str(dec["wem_id"]).strip()] = dec
        elif isinstance(adj_data, dict):
            for k, v in adj_data.items():
                if k.isdigit():
                    adj_by_index[int(k)] = {"final_tr": v} if isinstance(v, str) else v
                else:
                    adj_by_wem[str(k)] = {"final_tr": v} if isinstance(v, str) else v

    # Apply adjudications & persist into master_transcripts.json
    master_cache = DaVinciTimelineExporter.get_transcript_cache()
    export_items: List[Dict[str, Any]] = []
    applied_changes = 0
    skipped_items = 0

    for item in items:
        idx = int(item.get("index", 0))
        wid = str(item.get("wem_id") or "").strip()
        dec = adj_by_index.get(idx) or (adj_by_wem.get(wid) if wid else None)

        should_skip = bool(item.get("skip", False))
        final_tr = (item.get("final_tr") or item.get("whisper_tr") or "").strip()

        if dec:
            if dec.get("skip") is True:
                should_skip = True
            if isinstance(dec.get("final_tr"), str) and dec["final_tr"].strip():
                new_tr = normalize_turkish_vo(dec["final_tr"].strip())
                if new_tr != final_tr:
                    applied_changes += 1
                final_tr = new_tr

        if should_skip:
            skipped_items += 1
            continue

        if final_tr:
            final_tr = normalize_turkish_vo(final_tr)

        # Persist deterministically in master_transcripts.json
        spk = item.get("speaker_champ") or item.get("speaker") or ""
        raw_ev = item.get("raw_event") or item.get("event") or ""
        file_hash = item.get("file_hash") or _md5_file(item.get("wav_path", ""))

        if final_tr:
            for k in (file_hash, wid, f"{spk}_{raw_ev}_{wid}" if (spk and raw_ev and wid) else ""):
                if k:
                    master_cache[k] = final_tr

        out_it = dict(item)
        out_it["transcript"] = final_tr
        out_it["text"] = final_tr
        out_it["final_tr"] = final_tr
        out_it["user_edited"] = True
        export_items.append(out_it)

    DaVinciTimelineExporter.save_transcript_cache(master_cache)

    # Save updated bundle snapshot for traceability
    bundle["exported_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    bundle["export_stats"] = {
        "exported_count": len(export_items),
        "adjudicated_changes": applied_changes,
        "skipped_count": skipped_items,
    }
    with open(args.bundle, "w", encoding="utf-8") as f:
        json.dump(bundle, f, ensure_ascii=False, indent=2)

    timeline_name = args.timeline_name or bundle.get("timeline_name") or "LoL_Verified_Timeline"
    layout_mode = args.layout or bundle.get("layout_mode") or "champion_voices"

    print(f"\n🎬 [DaVinci FCPXML Export] Timeline: {timeline_name} | Layout: {layout_mode}")
    print(f"   Onaylı Replik: {len(export_items)} | Hakem Düzeltmesi: {applied_changes} | Atlanan (SFX): {skipped_items}")

    result = DaVinciTimelineExporter.export_matrix_items(
        items=export_items,
        timeline_name=timeline_name,
        gap_seconds=args.gap,
        fps=args.fps,
        include_splash=not args.no_splash,
        include_action_label=True,
        bundle_folder=not args.no_bundle,
        layout_mode=layout_mode,
        font_family=args.font_family,
        font_face=args.font_face,
        font_size_spk=34,
        font_size_quote=40,
        stroke_width=args.stroke_width,
        spk_color_hex="#40e0f2",
        quote_color_hex="#ffe047",
        include_subtitles=True,
    )

    fcpxml_path = result.get("fcpxml_path", "")
    validation = validate_fcpxml_file(fcpxml_path)

    print("\n" + "=" * 72)
    print(f"✅ FCPXML OLUŞTURULDU: {fcpxml_path}")
    print(f"   Klasör  : {result.get('project_dir', '')}")
    print(f"   ZIP     : {result.get('zip_path', '')}")
    print(f"   XML     : Geçerli={validation['xml_valid']} (v{validation['fcpxml_version']}) | Asset={validation['asset_count']} | Audio={validation['audio_clip_count']} | Title={validation['title_count']}")
    if validation["missing_media_files"]:
        print(f"   ⚠️ Eksik medya ({len(validation['missing_media_files'])}): {validation['missing_media_files'][:3]}")
    print("=" * 72)

    result["validation"] = validation
    return result


def cmd_status(_args):
    from llm_vo_referee import detect_llm_backend
    backend = detect_llm_backend(force_recheck=True)
    wiki_dir = os.path.join(ROOT_DIR, "data", "wiki_quotes")
    wiki_files = [f for f in os.listdir(wiki_dir) if f.endswith(".json") and f != "all_champions_wiki_master.json"] if os.path.exists(wiki_dir) else []
    bundle_files = [f for f in os.listdir(BUNDLES_DIR) if f.endswith("_bundle.json")] if os.path.exists(BUNDLES_DIR) else []

    cuda_ok = False
    try:
        import ctranslate2
        cuda_ok = ctranslate2.get_cuda_device_count() > 0
    except Exception:
        pass

    print(json.dumps({
        "cuda_whisper_available": cuda_ok,
        "auto_llm_backend": backend,
        "cached_wiki_champions": len(wiki_files),
        "review_bundles": bundle_files,
    }, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description="LoL VO -> Verified Turkish Transcript -> DaVinci Resolve FCPXML Pipeline")
    sub = parser.add_subparsers(dest="command", required=True)

    # prepare
    p_prep = sub.add_parser("prepare", help="Sesleri çıkar, Wiki adaylarını eşle, Whisper çalıştır ve inceleme paketi üret")
    p_prep.add_argument("--mode", choices=["pair", "champion"], required=True)
    p_prep.add_argument("--champA", help="Pair modu: 1. Şampiyon")
    p_prep.add_argument("--champB", help="Pair modu: 2. Şampiyon")
    p_prep.add_argument("--champ", help="Champion modu: Şampiyon adı")
    p_prep.add_argument("--skin", type=int, default=0, help="Champion modu: Kostüm numarası (0=Varsayılan)")
    p_prep.add_argument("--only-interactions", action="store_true", help="Champion modu: Sadece özel atıf/karşılaşma/öldürme/kışkırtma replikleri")
    p_prep.add_argument("--target", help="Champion modu: Sadece belirli hedef şampiyona atıflar")
    p_prep.add_argument("--categories", help="Champion modu: Virgülle ayrılmış kategori filtreleri")
    p_prep.add_argument("--base-only", action="store_true", help="Pair modu: Sadece varsayılan kostüm etkileşimleri")
    p_prep.add_argument("--chains-only", action="store_true", help="Pair modu: Sadece çok turlu diyalog zincirleri")
    p_prep.add_argument("--max-items", type=int, default=0, help="Test/kısaltma için maksimum replik sayısı")
    p_prep.add_argument("--timeline-name", help="Özel timeline adı")
    p_prep.add_argument("--layout", choices=["versus_dialogue", "champion_voices", "matrix_default"], help="DaVinci yerleşim modu")
    p_prep.add_argument("--force-retranscribe", action="store_true", help="Önbelleği yoksay ve tümünü Whisper GPU ile yeniden dinle")
    p_prep.add_argument("--refresh-wiki", action="store_true", help="İngilizce Wiki sayfasını yeniden indir")
    p_prep.add_argument("--refresh-interactions", action="store_true", help="Pair etkileşim önbelleğini yenile")
    p_prep.add_argument("--auto-llm", action="store_true", help="Yerel Ollama veya Gemini API varsa şüpheli satırları otomatik hakemden geçir")

    # export
    p_exp = sub.add_parser("export", help="Onaylı replikleri cache'e yaz ve DaVinci Resolve FCPXML üret")
    p_exp.add_argument("--bundle", required=True, help="prepare komutunun ürettiği *_bundle.json dosyası")
    p_exp.add_argument("--adjudications", help="Hakem düzeltme JSON dosyası")
    p_exp.add_argument("--timeline-name", help="Timeline adını değiştir")
    p_exp.add_argument("--layout", choices=["versus_dialogue", "champion_voices", "matrix_default"], help="Yerleşim modunu değiştir")
    p_exp.add_argument("--gap", type=float, default=0.2, help="Klipler arası boşluk (saniye)")
    p_exp.add_argument("--fps", type=int, default=60, help="Timeline FPS")
    p_exp.add_argument("--font-family", default="Poppins", help="Altyazı font ailesi (varsayılan: Poppins)")
    p_exp.add_argument("--font-face", default="Bold", help="Font kalınlığı (varsayılan: Bold)")
    p_exp.add_argument("--stroke-width", type=int, default=0, help="Dış kontur kalınlığı (0 = keskin temiz yazı)")
    p_exp.add_argument("--no-bundle", action="store_true", help="Ses/görsel kopyalamadan dışa aktar")
    p_exp.add_argument("--no-splash", action="store_true", help="Splash görselleri ekleme")

    # status
    sub.add_parser("status", help="GPU, LLM hakem ve önbellek durumunu göster")

    args = parser.parse_args()
    if args.command == "prepare":
        cmd_prepare(args)
    elif args.command == "export":
        cmd_export(args)
    elif args.command == "status":
        cmd_status(args)


if __name__ == "__main__":
    main()
