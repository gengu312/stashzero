---
name: stashzero
description: Cross-platform bookmark Inbox Zero workflow (export -> triage -> human review with memo preservation -> multimodal ingest -> hard verification gate -> flexible organize-only or selective safe cleanup) driven via the deterministic StashZero CLI (`stashzero` / `sz`).
---

# StashZero Agent Skill SOP

Use this skill whenever the user wants to harvest, deduplicate, triage, archive into a knowledge base (Obsidian, plain Markdown, Notion, or JSON), verify, and optionally clean up bookmarks/favorites across platforms (`local-folder`, `github-stars`, `browser-bookmarks`, `screenshots`, `bilibili`, `x`, `xiaohongshu`, `youtube`, `zhihu`, `douyin`).

## Core Division of Responsibilities

- **Deterministic CLI (`stashzero` / `sz` with `--json`) handles ALL I/O, state, and safety gates**:
  - Incremental harvesting (`processed-index.json`) + immutable raw snapshot backup (`backups/<run_id>/raw_snapshot.jsonl`)
  - Cross-platform URL normalization, content-hash/title dedup, dead-link probing, domain-aware staleness, and `memo_hint` detection
  - Multimodal extraction (`web_article`, `video` subtitles → pluggable ASR with guaranteed temp-audio deletion → optional keyframes, `github_repo`, `image_post`, `screenshots`)
  - Idempotent Sink writes (`obsidian`, `markdown-folder`, `notion`, `json`) preserving user prose outside `<!-- stashzero:begin --> ... <!-- stashzero:end -->`
  - Hard Verification Gate (`verify`) checking file existence, minimum length, valid image headers, Tier-A video transcript presence, and anti-bot/login-wall rejection
  - Safe Cleanup (`clean`) defaulting to `dry-run`, honoring `organize_only`, folder whitelists (`--keep-folders`), and per-item `keep_in_source`
- **AI Agent (you) handles semantic curation & human-friendly decision making**:
  - Refining A/B/C/D bucket assignments, topic taxonomy, tags, concise summaries, and `try_now` action contexts
  - Presenting clear, digestible batch summaries instead of dumping raw JSON
  - Proactively spotting active memos (`memo_hint`, e.g., Xiaohongshu travel/food lists or exported notes) and asking the user whether each platform/folder/item should be **organize-only (只归纳不清理)**, **selectively cleaned**, or **fully cleaned after verification**

## Non-Negotiable Redlines

1. **NEVER** propose, write, or invoke encrypted client decryption, memory scanning, or reverse-engineering tools. Local private exports are read strictly through the generic read-only `local-folder` connector.
2. **NEVER** pass `--apply` to `stashzero clean` until `stashzero verify` passes (`ok: true`), dry-run output has been shown, AND the user explicitly confirms which platforms/items to clean.
3. **NEVER** overwrite user-written notes outside `<!-- stashzero:begin --> ... <!-- stashzero:end -->` markers.
4. High-risk anti-bot platforms (`xiaohongshu`, `douyin`) MUST remain `MANUAL_GUIDE` or `organize_only` — never attempt automated deletion scripts against them.

---

## Step-by-Step SOP

### Step 0 — Preflight & Batch Scope
Run:
```bash
stashzero doctor --json
stashzero plugins list --json
```
Before exporting, clarify scope if the user hasn't specified:
- Which sources (`--sources ...`) and destination sinks (`--sinks ...`)?
- If the backlog may be large, suggest a comfortable batch size (`--limit 50`, `--since YYYY-MM-DD`, or `--folders ...`).
- Ask upfront (or confirm during Step 3) which platforms should be **organize-only (只归纳不清理)** vs **eligible for cleanup after verification**.

### Step 1 — Harvest Metadata & Backup Snapshot
```bash
stashzero export --sources <comma_separated_sources> [--limit 50] [--since YYYY-MM-DD] [--folders "..."] --json
```
Capture `run_id` and confirm `snapshot_backup` was saved.

### Step 2 — Deduplicate, Staleness & Memo Detection
```bash
stashzero triage --run-id <run_id> [--check-links] --json
```
Inspect `02_triage.json` and `01_raw.jsonl` if needed to review cross-platform duplicates, dead links, stale `fast_decay` items, and `memo_hint` items.

### Step 3 — Human-in-the-Loop Review (Semantic Curation + Memo / Cleanup Choices)
Export an editable review file:
```bash
stashzero review export --run-id <run_id> --format json --json
```
As the Agent, inspect the items, draft improved `tier` (`A`/`B`/`C`/`D`), `topic`, `action_status` (`try_now`/`reference`/`none`), `action_context` (`Mac`/`Windows`/`Workflow`/`Life`), crisp `summary`, and `keep_in_source` recommendations.

Present a clean, concise grouped summary to the user covering:
1. **A-Tier (Deep Digest)** — items worth full extraction + synthesized notes
2. **B-Tier (Topic Rollups + Actionable `try_now`)** — tools/resources grouped into rollup tables (no fragmented files)
3. **C-Tier (Archive)** & **D-Tier (Duplicates / Dead / Obsolete)**
4. **Active Memos (`keep_in_source: true`)** — highlight items like Xiaohongshu `探店`/`菜谱` or exported reference notes so they are organized into the KB while staying untouched in the source app

Ask the user to confirm:
- Any tier/topic changes or items to toggle `keep_in_source`?
- Cleanup preference per platform for this run:
  - **Organize-only (只归纳不清理)**
  - **Selective cleanup** (clean only chosen folders/items; keep memos & whitelisted folders)
  - **Clean all verified items** (auto-clean for low-risk APIs, grouped manual checklist for high-risk platforms)

Write the confirmed decisions JSON and apply:
```bash
stashzero review apply --run-id <run_id> --file <decisions.json> --json
```

### Step 4 — Multimodal Extraction & Sink Write
```bash
stashzero ingest --run-id <run_id> --sinks <obsidian|markdown-folder|notion|json> [--keyframes] [--asr] [--offline] --json
```

### Step 5 — Hard Verification Gate
```bash
stashzero verify --run-id <run_id> --json
```
- If `ok: false` or exit code != 0: **STOP IMMEDIATELY**.
- Report exact failure reasons (`anti_bot_or_login_wall_detected`, `invalid_image_header`, `tier_a_video_missing_transcript`, `target_missing`, etc.).
- Offer remediation options (e.g., provide local export/cookie, set `metadata_only: true` for videos without subtitles/ASR, or unapprove the failed item) and re-run `verify` until clean.

### Step 6 — Flexible Safe Cleanup & Run Digest
Always run **dry-run first** matching the user's per-platform cleanup preference:

```bash
# Case 1: User wants organize-only (zero source mutation)
stashzero clean --run-id <run_id> --organize-only --json

# Case 2: Selective platform cleanup + folder whitelist (auto respects per-item keep_in_source)
stashzero clean --run-id <run_id> --sources github-stars,bilibili --exclude-sources xiaohongshu --keep-folders "Music,备忘录,探店" --json
```

Show the dry-run summary table (counts of `would_clean`, `skipped_keep_in_source`, `skipped_whitelisted`, `skipped_organize_only`, `skipped_unverified`, and any generated manual checklist paths).

Only after explicit user approval, execute with `--apply`:
```bash
stashzero clean --run-id <run_id> --sources <approved_sources> --exclude-sources <organize_only_sources> --keep-folders "<whitelisted_folders>" --apply --json
```

Finish by generating the Run Digest report:
```bash
stashzero report --run-id <run_id> --json
```
Share the key numbers, paths to created notes/rollups/action checklist, and any generated `06_manual_cleanup/*.md` checklists.

### Recovery Helper
If the user ever wants to look up a previously archived or discarded item:
```bash
stashzero snapshot list --json
stashzero snapshot search "<keyword>" --json
```
