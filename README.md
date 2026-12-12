# StashZero

> **Inbox Zero for your cross-platform bookmarks — free, local-first, MIT open-source CLI & Agent Skill.**

[中文文档 (README_ZH.md)](README_ZH.md) · [Architecture](docs/ARCHITECTURE.md) · [Connectors Guide](docs/CONNECTORS.md) · [Sinks Guide](docs/SINKS.md) · [Manual Cleanup Guides](docs/MANUAL_CLEANUP_GUIDES.md)

---

## Why StashZero?

Bookmarks scatter across Bilibili, X (Twitter), Xiaohongshu, GitHub Stars, browser bookmarks, YouTube, Zhihu, Douyin, local note exports, and screenshot albums. Most bookmark managers only help you **hoard** more links.

**StashZero** turns every platform's favorites list into a repeatable, safe, AI-assisted pipeline — and lets **you** decide, per platform, per folder, or per item, whether to **clean after archiving** or **organize only while keeping active memos in the source app**.

```text
Harvest (metadata only + immutable raw backup snapshot)
  -> Cross-platform URL Normalization & Deduplication
  -> Auto-Triage (dead links / domain-aware staleness / active memo detection / A-B-C-D buckets)
  -> Human-in-the-Loop Review (fast batch approve / tier override / keep_in_source memo toggle)
  -> Multimodal Extraction (web articles + images / video subtitles + pluggable ASR + keyframes / GitHub enrichment / OCR)
  -> Pluggable Sink Write (Obsidian / Plain Markdown / Notion / JSON / Custom plugins, with user-note protection)
  -> Hard Verification Gate (blocks cleanup unless every file, image, transcript & non-paywall body passes)
  -> Flexible Safe Cleanup (organize-only, selective per-platform/per-item clean, dry-run -> --apply, or grouped manual guide)
```

---

## Key Features

- **Four-Layer Fully Pluggable Architecture**:
  - **10 Built-in Connectors**: `local-folder`, `github-stars`, `browser-bookmarks`, `screenshots`, `bilibili`, `x`, `xiaohongshu`, `youtube`, `zhihu`, `douyin` — plus third-party plugin discovery via Python `entry_points`.
  - **Multimodal Extractors**: `web_article` (`defuddle` + Python fallback + avatar/ad image filtering), `video` (`yt-dlp` subtitles first → audio-only + pluggable local ASR hook → immediate temp-audio deletion → optional `ffmpeg` chapter/scene keyframes), `github_repo` (auto-enriches direct & outbound GitHub links), `image_post`, and `screenshots` (SHA-256 dedup + OCR/vision hooks).
  - **4 Built-in Sinks (Zero Vendor Lock-in)**: `obsidian` (configurable layout, YAML frontmatter, `[[wikilinks]]`, anti-fragmentation B-tier topic rollups, `Actionable-Checklist.md`), `markdown-folder` (100% portable standard Markdown, zero wikilinks), `notion` (optional extra `stashzero[notion]`, idempotent `stashzero_id` upsert), and `json`.
- **User-Friendly Flexible Cleanup ("Organize-Only" vs "Archive & Clean")**:
  - **Platform-level policy**: set any platform (e.g., Xiaohongshu or local exports) to `organize_only` so StashZero organizes everything into your knowledge base without touching the source app.
  - **Folder-level whitelist**: `--keep-folders "Music,备忘录,探店"` protects whole collections forever.
  - **Item-level memo preservation (`keep_in_source`)**: triage automatically spots active mobile memos (recipes, restaurants, travel guides, checklists) with `memo_hint` and lets you toggle `keep_in_source: yes/no` per item in the review sheet.
  - **Batch-friendly digestion**: `--limit`, `--since`, and `--folders` let you work through thousands of legacy bookmarks comfortably in small chunks.
  - **Immutable Snapshot Recovery**: every harvest saves `backups/<run_id>/raw_snapshot.jsonl` before triage; recover any item anytime via `stashzero snapshot search <keyword>`.
- **Hard Verification Gate & User-Note Protection**:
  - Re-running ingest never duplicates notes or overwrites user prose outside `<!-- stashzero:begin --> ... <!-- stashzero:end -->` markers.
  - Cleanup refuses to touch any item that failed `verify` (missing file, broken image header, empty Tier-A video transcript, or anti-bot/login-wall page).
- **Deterministic CLI (`stashzero` & `sz`) + Ready-to-Use `SKILL.md`**:
  - Every command supports `--json` for seamless orchestration by OpenCode, Claude Code, Codex, or custom scripts.

---

## Quickstart

### 1. Install (Python 3.12+ & `uv`)

```bash
# Run or install locally from repo
uv sync
uv run stashzero --version
uv run sz doctor

# Optional: install as a global uv tool
uv tool install .
# With optional Notion extra:
uv tool install ".[notion]"
```

### 2. Initialize Configuration

```bash
stashzero init
# Edit ~/.config/stashzero/config.yaml to point to your export folders / vault
stashzero doctor
stashzero plugins list
```

### 3. Run the 6-Step Pipeline

```bash
# Step 1: Harvest metadata only (incremental + immutable backup snapshot)
stashzero export --sources local-folder,github-stars,browser-bookmarks --limit 50 --json

# Step 2: Deduplicate, detect staleness & active memos, pre-bucket A/B/C/D
stashzero triage --run-id <run_id> --check-links --json

# Step 3: Export review sheet, review/edit (including keep_in_source), and apply
stashzero review export --run-id <run_id> --format md
stashzero review apply --run-id <run_id> --file ~/.local/share/stashzero/runs/<run_id>/03_review.md

# Step 4: Multimodal extract & write to your chosen sink(s)
stashzero ingest --run-id <run_id> --sinks obsidian,markdown-folder --keyframes --asr

# Step 5: Hard verification gate (exits non-zero if any approved item fails)
stashzero verify --run-id <run_id>

# Step 6: Flexible safe cleanup (dry-run by default!)
# Option A: Organize-only (zero source mutation)
stashzero clean --run-id <run_id> --organize-only

# Option B: Preview cleanup for selected platforms, keeping memo folders untouched
stashzero clean --run-id <run_id> --sources github-stars,bilibili --exclude-sources xiaohongshu --keep-folders "Music,探店,备忘录"

# Apply only after confirming the dry-run preview
stashzero clean --run-id <run_id> --sources github-stars,bilibili --keep-folders "Music,探店,备忘录" --apply

# View run summary digest & search backup snapshots anytime
stashzero report --run-id <run_id>
stashzero snapshot search "keyword"
```

---

## Using as an AI Agent Skill

StashZero ships with a complete [`SKILL.md`](SKILL.md) compatible with **OpenCode**, **Claude Code**, **Codex**, and **Magpie**:

```bash
# Example: symlink into your local agent skills directory
ln -s "$(pwd)/SKILL.md" ~/.config/opencode/skills/stashzero/SKILL.md
```

Once installed, simply tell your coding agent:
> *"Run StashZero on my local notes and GitHub Stars — keep Xiaohongshu organize-only, clean verified GitHub Stars after I confirm."*

---

## Security & Legal Redlines

1. **Zero proprietary/encrypted client decryption**: StashZero never includes reverse-engineering, memory key scanning, DLL/dylib hooks, or closed-app database decryption. Local exports are consumed strictly through the generic read-only `local-folder` connector.
2. **Zero secrets in repo or Vault**: Cookies, tokens, ledgers (`processed-index.json`), and raw snapshots live strictly under `~/.config/stashzero/` and `~/.local/share/stashzero/`. Run `uv run python scripts/audit_privacy.py` before any commit or release.
3. **Rate-limit & anti-bot respect**: High-risk platforms (`xiaohongshu`, `douyin`) strictly use `MANUAL_GUIDE` or `organize_only`; API connectors fail fast on HTTP 429 or platform risk codes (`-412`, `-352`, `40362`).

---

## Development & Verification

```bash
uv sync --dev
uv run pytest -v
uv run ruff check .
uv run python scripts/audit_privacy.py
```

## License

MIT — see [`LICENSE`](LICENSE). Completely free and open-source.
