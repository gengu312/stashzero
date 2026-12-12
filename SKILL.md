---
name: stashzero
description: Cross-platform bookmark Inbox Zero workflow (export -> triage -> human review -> multimodal ingest -> verify -> flexible organize-only or safe cleanup) using the deterministic StashZero CLI (`stashzero` / `sz`).
---

# StashZero Agent Skill SOP

Use this skill whenever the user wants to harvest, deduplicate, triage, archive into a knowledge base (Obsidian, plain Markdown, Notion, or JSON), verify, and optionally clean up bookmarks/favorites across platforms (local exports, GitHub Stars, Browser Bookmarks, Bilibili, X/Twitter, Xiaohongshu, YouTube, Zhihu, Douyin, Screenshots).

## Division of Responsibilities

- **Deterministic CLI (`stashzero` / `sz --json`) handles ALL I/O and safety invariants**:
  - Incremental harvesting + `processed-index.json` ledger + immutable raw snapshot backup
  - Cross-platform URL normalization, deduplication, and staleness detection
  - Multimodal extraction (web articles, local images, video subtitles / ASR / keyframes, GitHub enrichment, OCR)
  - Idempotent Sink writes with `<!-- stashzero:begin --> ... <!-- stashzero:end -->` user-note protection
  - Hard Verification Gate (`verify`) blocking cleanup if any file/image/transcript/anti-bot check fails
  - Safe Cleanup (`clean`) defaulting to `dry-run`, honoring `organize_only`, folder whitelists, and per-item `keep_in_source`
- **AI Agent (you) handles semantic judgment & human collaboration**:
  - Refining bucket assignments (`A` deep digest, `B` topic rollup, `C` archive, `D` discard)
  - Writing crisp summaries, topic tags, and actionable `try_now` context assignments
  - Highlighting active mobile memos (`memo_hint`, e.g., Xiaohongshu food/travel checklists or exported WeChat notes) and asking the user what to **keep in source (`keep_in_source: true`)** vs **clean**
  - Asking the user before cleanup whether each platform should be **organize-only (只归纳不清理)**, **selective folder/item cleanup**, or **clean all verified items**

## Safety Redlines (NEVER Violate)

1. Never use or suggest encrypted client decryption or reverse-engineering tools. Local private exports are read strictly via `local-folder`.
2. Never pass `--apply` to `stashzero clean` without first running `verify`, previewing the dry-run output, and receiving explicit user confirmation.
3. Never delete or overwrite user-written notes outside `<!-- stashzero:begin --> ... <!-- stashzero:end -->`.
4. High-risk anti-bot platforms (`xiaohongshu`, `douyin`) strictly use `MANUAL_GUIDE` or `organize_only`.

## Standard 6-Step Workflow

### Step 0: Environment & Scope Check
```bash
stashzero doctor --json
stashzero plugins list --json
```
Confirm with the user which sources to process and whether to limit batch size (`--limit 50`, `--since YYYY-MM-DD`, `--folders ...`) if their backlog is large.

### Step 1: Harvest Metadata + Immutable Backup
```bash
stashzero export --sources local-folder,github-stars,browser-bookmarks --json
```
Record the returned `run_id` and `snapshot_backup` path.

### Step 2: Deduplicate, Staleness & Memo Detection
```bash
stashzero triage --run-id <run_id> --json
# Add --check-links when network link-health probing is desired
```

### Step 3: Human-in-the-Loop Review (with Memo / Organize-Only Control)
Export the review sheet:
```bash
stashzero review export --run-id <run_id> --format json --json
```
Present a concise grouped summary to the user:
- **Duplicates & Dead Links** (suggested `D`)
- **Possibly Stale** (fast-decay / archived repos)
- **Active Memos Detected (`memo_hint`)** — default `keep_in_source: true` so they are archived into the KB WITHOUT removing them from the source app
- **Bucket A (Deep Digest)** & **Bucket B (Topic Rollups + Actionable `try_now` Checklist)**

Ask the user:
1. Any tier/topic overrides or items to flip `keep_in_source` on/off?
2. For each platform in this run: **Organize-only (只归纳不清理)**, **Clean only selected folders/items**, or **Clean all verified non-kept items**?

Apply the confirmed decisions file:
```bash
stashzero review apply --run-id <run_id> --file <decisions.json> --json
```

### Step 4: Multimodal Extraction & Sink Write
```bash
stashzero ingest --run-id <run_id> --sinks obsidian --json
# Optional flags: --keyframes --asr --sinks obsidian,markdown-folder
```

### Step 5: Hard Verification Gate
```bash
stashzero verify --run-id <run_id> --json
```
If exit code is non-zero or `ok: false`, STOP immediately, inspect the failure reasons (missing file, broken image, empty video transcript, login-wall/anti-bot signature), fix or mark `metadata_only` / exclude the item, and re-verify before proceeding.

### Step 6: Flexible Safe Cleanup & Run Digest
Always preview dry-run first:
```bash
# Example A: Organize-only for all platforms (zero source mutation)
stashzero clean --run-id <run_id> --organize-only --json

# Example B: Clean only low-risk sources while keeping Xiaohongshu organize-only & protecting memo folders
stashzero clean --run-id <run_id> --sources github-stars,bilibili --exclude-sources xiaohongshu --keep-folders "Music,备忘录,探店" --json
```
Only after the user explicitly confirms the dry-run plan, run with `--apply`:
```bash
stashzero clean --run-id <run_id> --sources github-stars,bilibili --keep-folders "Music,备忘录,探店" --apply --json
```
Finally, generate the Run Digest:
```bash
stashzero report --run-id <run_id> --json
```

### Recovery Anytime
```bash
stashzero snapshot list --json
stashzero snapshot search "<keyword>" --json
```
