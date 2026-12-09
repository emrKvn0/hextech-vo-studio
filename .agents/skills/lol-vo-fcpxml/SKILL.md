---
name: lol-vo-fcpxml
description: >-
  End-to-end League of Legends Turkish voice-over extraction, English Wiki event
  matching, Whisper GPU transcription, Antigravity LLM + direct audio adjudication,
  and DaVinci Resolve FCPXML v1.8 export. Use this skill whenever the user asks
  to prepare, verify, transcribe, fix subtitles, or export an FCPXML / DaVinci
  Resolve timeline for LoL champion voice lines, special interactions, or
  champion-vs-champion dialogues (e.g. "Yasuo vs Yone FCPXML hazırla",
  "Zed özel atıflarını doğrula ve DaVinci'ye çıkar", "Rakan Xayah diyalogları").
---

# LoL VO → Verified Turkish Transcript → DaVinci Resolve FCPXML

Use this runbook to take any League of Legends champion pair or single champion
all the way from Riot `.wad.client` Turkish audio to a validated, near-100%
accurate DaVinci Resolve `.fcpxml` package—with **Antigravity acting directly as
the LLM Referee and multimodal audio verifier** (zero external API keys required).

---

## Step 1 — Prepare Audio, Live Wiki Candidates, and Whisper Drafts

Run [vo_fcpxml_pipeline.py](../../../scripts/vo_fcpxml_pipeline.py) `prepare` from the workspace root:

- **Champion vs Champion (Pair / Versus Dialogue):**
  ```powershell
  python scripts/vo_fcpxml_pipeline.py prepare --mode pair --champA Yasuo --champB Yone --layout versus_dialogue
  ```
  Useful flags: `--base-only` (default skins only), `--chains-only` (multi-turn chats only), `--force-retranscribe` (ignore cache, fresh Whisper GPU pass).

- **Single Champion (Special Interactions / Target / Full VO):**
  ```powershell
  python scripts/vo_fcpxml_pipeline.py prepare --mode champion --champ Zed --only-interactions --layout champion_voices
  ```
  Useful flags: `--skin <num>`, `--target <TargetChamp>`, `--categories <comma-list>`, `--max-items <N>`.

This command:
1. Extracts `.wav` files JIT from `tr_TR.wad.client` via `jit_audio_streamer`.
2. Fetches LIVE English `/Audio` quotes from `wiki.leagueoflegends.com/api.php` and narrows each `raw_event` to 1–6 exact English Wiki candidates.
3. Runs Faster-Whisper `large-v3-turbo` (CUDA) + acoustic confidence + phonetic triage.
4. Writes the compact adjudication bundle to `cache/review_bundles/<job_id>_bundle.json`.

---

## Step 2 — Antigravity Adjudication (Context-Safe: Text-First + Isolated Audio Fallback)

1. Read `cache/review_bundles/<job_id>_bundle.json` with `read_file` (compact JSON text only—**do NOT read `.wav` files in bulk**).
2. Review every item in `items` using **text-only adjudication first** (`whisper_tr` + `english_candidates` + `raw_event` + `speaker`/`target` + `chain_context`). Even high-confidence Whisper outputs can have subtle phonetic slips (e.g., *"Nursuz kılıç"* vs Wiki `"An unworthy blade"` → *"Onursuz kılıç"*, or *"afiyet olsun aşkıma"* vs `"Good job, babe!"` → *"Aferin aşkıma!"*).
3. Apply the **Riot Games Türkiye Dubbing Referee Rules**:
   - **NEVER fabricate a literal translation** from English Wiki. Riot TR dubbing uses free idiomatic localization. Always anchor to what Whisper phonetically heard in Turkish.
   - **Check Opening & Closing Words Explicitly (Critical Lesson Learned):** Deep/bass/reverb-heavy or soft-onset voice lines (Swain, Aatrox, Mordekaiser, Jhin, etc.) can lose their very first word (*"Geri dönen..." → "Dönen..."*, *"Ölülerin hikâyelerini..." → "Hikâyelerini..."*, *"Evet, ahmaklara..." → "Ahmaklara..."*) if audio onset is clipped.
     - Always keep `vad_filter=False` in `ai_voice_detector.py` for isolated Riot VO clips (never turn Silero VAD back on with default threshold `0.5`).
     - During text review, compare the **opening phrase** of `whisper_tr` against `english_candidates` AND `duration` (e.g., if `duration` feels ~0.5–1.0s longer than the word count or `whisper_tr` starts abruptly mid-clause like `"Dönen kız..."` vs `"the girl who came back"`, flag it for subagent audio check!).
   - Use `english_candidates`, `raw_event`, `speaker`/`target`, and `chain_context` (`prev_line`/`next_line`) as a compass to fix muffled syllables, proper nouns (`Shurima`, `Demacia`, `Noxus`, `Ionia`, `Vastaya`, `Darkin`, champion names), and punctuation (`?` / `!` / `...`).
4. **Strict Context-Safe Audio Rule (Prevents Context Overflow):**
   - **90–95%+ of lines MUST be resolved purely from Whisper text + English Wiki candidates** (zero audio reads).
   - **NEVER call `read_file` on more than 2–3 `.wav` files directly in the main conversation**, as binary audio rapidly consumes context window.
   - Only for the rare truly unresolvable clips (e.g., empty Whisper output on a clip `>= 1.0s`, unreadable gibberish like `"vi-om kaash"`, or `confidence_score < 65` with no clear text resolution):
     - **Delegate audio listening to a `research` subagent** via `invoke_subagent` (in small batches of **at most 5 `.wav` paths per subagent**), instructing the subagent to call `read_file` on those `.wav` paths and return ONLY a compact text JSON mapping `{index, wem_id, heard_tr, is_sfx}`! This keeps the main conversation context completely clean while still achieving ~100% accuracy.
   - If a clip is purely a grunt, scream, breath, or combat effort with no real spoken line, set `"skip": true`. If it is a meaningful non-verbal beat in a dialogue chain (e.g., laugh/sigh), format cleanly (e.g., `[Kahkaha]`).

---

## Step 3 — Save Adjudications JSON

Write `cache/review_bundles/<job_id>_adjudications.json` with `write_file`:

```json
{
  "decisions": [
    {
      "index": 3,
      "wem_id": "123456789",
      "final_tr": "Aferin aşkıma!",
      "skip": false,
      "reason": "Audio verified: Whisper misheard 'Aferin' as 'Afiyet olsun'; matches Wiki 'Good job, babe!'"
    },
    {
      "index": 7,
      "wem_id": "987654321",
      "final_tr": "",
      "skip": true,
      "reason": "Pure combat effort grunt, no spoken dialogue"
    }
  ]
}
```

Include every changed or skipped item (and optionally every verified item for auditability).

---

## Step 4 — Export & Validate DaVinci Resolve FCPXML

Run `export`:

```powershell
python scripts/vo_fcpxml_pipeline.py export --bundle cache/review_bundles/<job_id>_bundle.json --adjudications cache/review_bundles/<job_id>_adjudications.json --gap 0.2 --fps 60
```

This command automatically:
1. Normalizes Turkish punctuation/terminology and persists every verified line into `cache/master_transcripts.json` under MD5 hash, `wem_id`, and `speaker_event_wem` keys (so the Web UI & future exports stay permanently synced).
2. Calls `DaVinciTimelineExporter.export_matrix_items` to bundle `Sesler/*.wav`, 4K Splash & Hextech `Gorseller/*.png`, `.fcpxml` (v1.8), `.xml` (FCP7 v5), `.srt`, and `_Paket.zip` under `DaVinci_Exports/<timeline_name>/`.
3. Validates the `.fcpxml` with `xml.etree.ElementTree` (checks XML validity, clip/title counts, and verifies every referenced media file exists on disk).

---

## Step 5 — Report Results to the User

Confirm all validation checks passed (`xml_valid: True`, `missing_media_files: []`), then report concisely:
1. Clickable links to the generated `.fcpxml` file, project folder, and `.zip` package.
2. Total clips exported vs skipped SFX.
3. A compact table of the lines you corrected (`Whisper → Verified TR`, noting which ones you directly listened to via audio).
