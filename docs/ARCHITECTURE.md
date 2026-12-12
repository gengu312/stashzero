# StashZero Architecture & Engineering Plan

> **Inbox Zero for your cross-platform bookmarks.**
>
> Harvest favorites from any platform, deduplicate and triage stale clutter, extract clean Markdown / transcripts / keyframes, sink into any knowledge base (Obsidian, plain Markdown, Notion, or custom plugins), verify every saved item, and safely clear your source inboxes.

---

## 1. Product Positioning & Core Principles

### 1.1 Problem Statement
Bookmarks and favorites scatter across Bilibili, X (Twitter), Xiaohongshu, GitHub Stars, browser bookmarks, YouTube, Zhihu, Douyin, local note exports, and screenshot albums. Most bookmark managers only help you **hoard** more links—turning one messy inbox into another.

**StashZero** treats every platform's favorites list as a **temporary inbox** and executes a repeatable, safe, AI-assisted pipeline:

```text
Harvest (metadata only)
  -> Normalize & Cross-platform Deduplicate
  -> Auto-Triage (dead links / domain-aware staleness / A-B-C-D buckets)
  -> Human-in-the-loop Review (fast batch approve / reject / action-tag)
  -> Multimodal Extraction (Markdown / local images / video subtitles + ASR + keyframes / GitHub metadata)
  -> Pluggable Sink Write (Obsidian / Plain Markdown / Notion / Custom, with user-note protection)
  -> Hard Verification Gate (every file, image, transcript & non-paywall body verified)
  -> Safe Inbox Cleanup (auto-clean for low-risk APIs, step-by-step batch guide for high-risk platforms)
```

### 1.2 Non-Negotiable Design Principles
1. **Four-Layer Pluggable Decoupling**:
   - `Connectors` (Input sources) — add any platform as a standalone plugin without touching the core pipeline.
   - `Extractors` (Content processors) — swap or disable web scrapers, ASR engines, keyframe extractors, or OCR backends via config.
   - `Core Pipeline` (Platform-agnostic engine) — unified data contract, deduplication, triage, review, verification, state ledger.
   - `Sinks` (Knowledge base targets) — never lock into one note app; Obsidian, plain Markdown, Notion, or custom sinks implement the same interface.
2. **Deterministic CLI + Thin Agent Skill**:
   - All I/O, state tracking, deduplication, file writing, image localization, subtitle/ASR orchestration, verification, and cleanup are deterministic, unit-tested CLI commands (`stashzero` / `sz`).
   - Only semantic judgment (fine-grained categorization, staleness nuance, synthesis/summarization, actionable checklist curation) belongs to the AI Agent orchestrated via `SKILL.md`.
3. **Open-Source Legal & Security Hygiene (Hard Redline)**:
   - **Zero proprietary/encrypted client decryption**: StashZero MUST NEVER include any reverse-engineering, memory key extraction, hook injection, or local database decryption code (for WeChat or any other messaging app).
   - Local/private exports (such as user-exported local chat/favorite archives, local notes, or screenshot folders) are supported strictly through generic, read-only `local-folder` and `screenshots` connectors pointing to user-prepared directories.
   - **Zero secrets in repo or Vault**: cookies, API tokens, local state ledgers (`processed-index.json`), staging files, and raw snapshots live strictly under the user's private config/state directory (e.g., `~/.config/stashzero/` and `~/.local/share/stashzero/`), never inside the repository.
   - **Rate-limit & anti-abuse respect**: connectors fail fast on rate-limit/risk signals (e.g., HTTP 429 or platform risk codes such as `-412`/`-352`), never attempt to bypass CAPTCHAs/signatures by cracking proprietary anti-bot schemes, and prefer user-provided exports or read-only inspection of already-loaded browser sessions.
4. **Verify Before Clean (Zero-Data-Loss Gate)**:
   - Every harvest snapshot is backed up locally before triage.
   - Cleanup is strictly forbidden unless an item passes `Verifier` (`verified == true`), is not in any user whitelist, and the user explicitly confirms the cleanup manifest (`--apply` after dry-run preview).
5. **User Content Protection**:
   - Generated notes strictly separate managed blocks (`<!-- stashzero:begin --> ... <!-- stashzero:end -->`) from user-authored blocks. Re-running or updating an item must never overwrite manual annotations.

---

## 2. Tech Stack & Distribution

- **Language**: Python 3.12+
- **Package / Environment Manager**: `uv` (`pyproject.toml`, Hatchling or uv build backend; zero-friction run via `uv tool install stashzero` or `uvx stashzero`)
- **CLI Framework**: `typer` + `rich` (clean UX, rich tables/progress, JSON output mode `--json` for Agent consumption), providing both `stashzero` and short alias `sz`.
- **Data Models & Config**: `pydantic` v2 + `pyyaml` (strict schema validation for Items, Decisions, Config, State, and Verification reports).
- **Async HTTP**: `httpx` + `asyncio` with per-connector token-bucket rate limiter and circuit breaker.
- **External Optional Tool Adapters** (invoked via subprocess, never mandatory for core install, checked via `stashzero doctor`):
  - `defuddle` (or fallback readability/trafilatura): web article -> clean Markdown
  - `yt-dlp`: video metadata, subtitles, audio-only download
  - `ffmpeg` / `ffprobe`: scene-change or chapter-based keyframe extraction
  - Configurable local ASR command template (e.g., Qwen3-ASR, `mlx-whisper`, `faster-whisper`, or `whisper.cpp`)
  - `gh` CLI or `GITHUB_TOKEN`: GitHub Stars & repo enrichment
  - Optional browser session import (JSON/HAR/HTML export, or browser-driver bridge such as `ego-browser`/Playwright when explicitly enabled by user)

---

## 3. Repository Layout

```text
stashzero/
├── LICENSE                           # MIT
├── README.md                         # English documentation
├── README_ZH.md                      # Chinese documentation
├── AGENTS.md                         # Engineering guardrails & redlines
├── SKILL.md                          # Agent Skill SOP (Claude Code / OpenCode / Codex compatible)
├── pyproject.toml                    # Python 3.12+ / uv project & entrypoints (`stashzero`, `sz`, plugin entry points)
├── config.example.yaml               # Fully commented, sanitized example config
├── docs/
│   ├── ARCHITECTURE.md               # This document
│   ├── CONNECTORS.md                 # Guide to writing custom input connectors
│   ├── SINKS.md                      # Guide to writing custom output sinks
│   └── MANUAL_CLEANUP_GUIDES.md      # Platform-by-platform fast manual batch deletion instructions
├── scripts/
│   └── audit_privacy.py              # CI/pre-release scanner rejecting personal paths, secrets, forbidden keywords
├── src/stashzero/
│   ├── __init__.py
│   ├── cli.py                        # Typer CLI entrypoint
│   ├── config.py                     # Layered config loader (defaults -> ~/.config/stashzero/config.yaml -> --config)
│   ├── doctor.py                     # Environment & optional dependency health check
│   ├── registry.py                   # Built-in + importlib.metadata entry_points plugin discovery
│   ├── core/
│   │   ├── models.py                 # Pydantic schemas: RawItem, CanonicalItem, TriageResult, ReviewDecision, ExtractedAsset, VerificationRecord
│   │   ├── state.py                  # Ledger (processed-index.json), snapshots (backups/), staging runs
│   │   ├── url_norm.py               # URL normalization (strip tracking params, canonicalize b23/t.co/github/x/bilibili/youtube)
│   │   ├── dedup.py                  # Cross-platform URL dedup + title/entity clustering
│   │   ├── triage.py                 # Dead-link probing, domain-aware staleness heuristics, A/B/C/D pre-bucketing
│   │   ├── review.py                 # Export review sheet (Markdown/CSV/JSON) & apply human decisions
│   │   ├── verifier.py               # Hard verification gate before cleanup
│   │   └── cleaner.py                # Safe cleanup orchestrator (whitelist filter, dry-run, auto vs manual guide)
│   ├── extractors/
│   │   ├── base.py                   # BaseExtractor + ExtractorRouter
│   │   ├── web_article.py            # defuddle -> clean Markdown + relevant image downloader (filters icons/avatars/ads)
│   │   ├── video.py                  # yt-dlp subtitles -> fallback audio + pluggable ASR command -> delete temp audio -> optional ffmpeg keyframes
│   │   ├── image_post.py             # Multi-image post localizer + caption/OCR hook
│   │   ├── github_repo.py            # GitHub repo enricher (stars, archived, last push, language, README summary)
│   │   └── screenshots.py            # Local image/screenshot extractor with configurable OCR/vision hook
│   ├── connectors/
│   │   ├── base.py                   # BaseConnector ABC + ConnectorCapabilities
│   │   ├── local_folder.py           # Generic read-only Markdown/JSONL/media directory connector (for local exports, private archives)
│   │   ├── github_stars.py           # GitHub Stars export + staleness metadata + optional auto unstar
│   │   ├── browser_bookmarks.py      # Netscape HTML & Chromium Bookmarks JSON import + safe backup/prune
│   │   ├── bilibili.py               # Bilibili favorites & watch-later (JSON API/export + whitelist + batch unfav)
│   │   ├── x.py                      # X/Twitter bookmarks (import JSON / browser session capture + link expansion + cleanup/guide)
│   │   ├── xiaohongshu.py            # Xiaohongshu favorites (import JSON / browser session capture + manual mobile batch-delete guide)
│   │   ├── youtube.py                # YouTube Watch Later / playlists via yt-dlp
│   │   ├── zhihu.py                  # Zhihu collections (import JSON / cookie API + manual/api guide)
│   │   ├── douyin.py                 # Douyin favorites (import JSON / browser capture + manual mobile batch-delete guide)
│   │   └── screenshots.py            # Screenshot album folder connector
│   └── sinks/
│       ├── base.py                   # BaseSink ABC + SinkCapabilities + WriteResult
│       ├── obsidian.py               # Obsidian Vault sink (configurable folders, YAML frontmatter, wikilinks, topic rollups, action checklist, managed-block preservation)
│       ├── markdown_folder.py        # Portable plain-Markdown sink (standard relative links, Logseq/Typora/Git friendly)
│       ├── notion.py                 # Notion API sink (database/page writer, optional dependency)
│       └── json_sink.py              # Structured JSON/JSONL export sink for downstream tools/webhooks
└── tests/
    ├── fixtures/                     # Sanitized synthetic sample exports for all platforms
    ├── test_models_and_config.py
    ├── test_dedup_and_triage.py
    ├── test_extractors.py
    ├── test_connectors_m1.py
    ├── test_connectors_social.py
    ├── test_sinks.py
    ├── test_verifier_and_cleaner.py
    ├── test_e2e_pipeline.py          # Full offline end-to-end run with fake connectors & temp vault
    └── test_privacy_audit.py
```

---

## 4. Core Data Contracts (Unified Schema)

All connectors emit normalized records into a run staging file (`~/.local/share/stashzero/runs/<run_id>/01_raw.jsonl`).

### 4.1 `CanonicalItem`
```yaml
id: "bilibili:BV1xx411c7mD"        # Globally unique: "<connector>:<platform_item_id>"
connector: "bilibili"              # Source connector ID
platform_item_id: "BV1xx411c7mD"   # Native ID used for dedup & cleanup
url: "https://www.bilibili.com/video/BV1xx411c7mD"
canonical_url: "https://www.bilibili.com/video/BV1xx411c7mD"
title: "..."
author: "..."
excerpt: "..."                     # Short description/first 200 chars (metadata only)
media_type: "video"                # article | video | image_post | thread | repo | screenshot | note | link
source_folder: "Mac Tools"         # Original favorites folder / collection / tag name
tags_raw: ["mac", "cli"]
outbound_urls: ["https://github.com/owner/repo"]
created_at: "2026-03-10T00:00:00Z" # Original publish date (nullable)
captured_at: "2026-06-01T12:00:00Z"# When user bookmarked it (nullable)
is_deleted_upstream: false         # Known deleted/unavailable upstream
raw_meta: {}                       # Connector-specific opaque fields (never secrets)
```

### 4.2 `TriageResult` & `ReviewDecision`
- **Buckets (`tier`)**:
  - `A` — **Deep Digest / High Value**: fetch full text/subtitles/ASR/keyframes, write full source + synthesized knowledge note.
  - `B` — **Light Reference / Catalog**: tools, apps, shopping/food/life items — aggregate into a topic rollup table/list instead of creating isolated fragmented files.
  - `C` — **Archive Only**: low urgency or kept purely for record (`90-Archive/` or archive status), no heavy extraction.
  - `D` — **Discard / Drop**: dead links, duplicates, obsolete tutorials, ephemeral noise.
- **Actionability (`action_status`)**:
  - `try_now` — actionable tools/configs/workflows to install or apply (aggregated into `Actionable-Checklist.md` grouped by configurable contexts such as `Mac`, `Windows`, `Workflow`, `Life`).
  - `reference` — keep for future lookup.
  - `none` — pure archive or drop.
- **Domain-Aware Staleness Policy**:
  - Configurable decay profiles so timeless content is not falsely flagged:
    - `fast_decay` (e.g., AI tools/models, cracked software, ephemeral OS workarounds): flag `possibly_stale` after configurable threshold (default 18 months) or if GitHub repo archived / >24 months inactive.
    - `slow_decay` (e.g., algorithms, engineering fundamentals, books, recipes, travel, life tips): never auto-flagged stale by age alone.
- **Topic Taxonomy (100% Configurable, Example Default)**:
  - `tools/mac`, `tools/windows`, `tools/cross-platform`
  - `workflow/ai`, `workflow/productivity`, `workflow/dev`
  - `learning/general`
  - `life/food-travel`, `life/gear-shopping`, `life/health`, `life/entertainment`

### 4.3 `VerificationRecord` (Hard Gate Before Cleanup)
An item can only be marked `verified: true` when:
- For `D` (discard) or `C` (metadata-only archive): snapshot backup exists AND decision is explicitly approved by user.
- For `A` / `B`:
  - Target sink record/file exists (and is readable);
  - Markdown/body size exceeds minimum sanity threshold and does not match known anti-bot/login-wall signatures;
  - All downloaded local attachment images exist and are non-empty valid image headers;
  - For `A`-tier videos: subtitle or ASR transcript file exists and is non-empty (unless user explicitly marked `metadata_only`).

---

## 5. Pluggable Interfaces

### 5.1 `BaseConnector` (Input Plugin)
```python
class CleanupMode(str, Enum):
    AUTO = "auto"                  # Safe official/stable API batch cleanup
    MANUAL_GUIDE = "manual_guide"  # High-risk platform: emit grouped step-by-step manual deletion guide
    WATERMARK_ONLY = "watermark"   # Never mutate source; rely on processed-index ledger & watermark

class ConnectorCapabilities(BaseModel):
    connector_id: str
    display_name: str
    supports_export: bool = True
    supports_fetch: bool = False
    cleanup_mode: CleanupMode = CleanupMode.MANUAL_GUIDE
    supports_whitelist_folders: bool = False
    requires_auth: bool = False
    risk_level: Literal["low", "medium", "high"] = "low"

class BaseConnector(ABC):
    capabilities: ConnectorCapabilities

    @abstractmethod
    async def export_items(self, ctx: RunContext) -> list[CanonicalItem]: ...

    async def fetch_detail(self, item: CanonicalItem, ctx: RunContext) -> ExtractedAsset | None:
        return None  # Default: delegate to generic ExtractorRouter

    async def cleanup(
        self,
        verified_items: list[CanonicalItem],
        ctx: RunContext,
        dry_run: bool = True,
    ) -> CleanupReport: ...
```

### 5.2 `BaseExtractor` (Multimodal Content Plugin)
- **`web_article`**: calls `defuddle parse <url> --md` (with graceful Python fallback when `defuddle` unavailable), rewrites image links to localized `attachments/<YYYY-MM>/<hash>.<ext>`, skips tracking pixels / avatars / tiny icons.
- **`video`**:
  1. Never stores raw video files permanently.
  2. Uses `yt-dlp` to fetch platform subtitles first (`--write-auto-sub` / `--write-sub`, preferring zh/en).
  3. If no usable subtitles exist, downloads audio-only to temp dir, invokes user-configured `asr_command` template (e.g., `qwen3-asr --input {audio} --output {out}`), verifies non-empty transcript, then **immediately deletes temp audio**.
  4. **Keyframe screenshots (optional, for `A`-tier visual tutorials)**: uses `yt-dlp` chapter timestamps or `ffmpeg` scene-change detection (`select='gt(scene,0.35)'`, capped at `max_keyframes`, default 8) to capture clean PNG/WebP frames and embed them in the transcript/notes with timestamps; deletes temporary video stream immediately after frame extraction.
- **`github_repo`**: detects GitHub repo URLs (either direct item or outbound link from X/Bilibili/article), enriches with stars, description, license, topics, `archived`, `pushed_at`, and README excerpt.
- **`image_post` & `screenshots`**: localizes images, deduplicates by perceptual/SHA256 hash, optionally invokes configurable OCR/vision CLI hook to extract searchable text.

### 5.3 `BaseSink` (Output Target Plugin)
```python
class BaseSink(ABC):
    sink_id: str
    display_name: str

    @abstractmethod
    def write_item(
        self,
        item: CanonicalItem,
        decision: ReviewDecision,
        asset: ExtractedAsset | None,
        ctx: RunContext,
    ) -> WriteResult: ...

    @abstractmethod
    def update_rollup(
        self,
        topic: str,
        entries: list[RollupEntry],
        ctx: RunContext,
    ) -> WriteResult: ...

    @abstractmethod
    def update_action_checklist(
        self,
        actions: list[ActionItem],
        ctx: RunContext,
    ) -> WriteResult: ...

    @abstractmethod
    def verify_written(self, result: WriteResult, ctx: RunContext) -> VerificationRecord: ...
```

**Built-in Sinks**:
1. **`obsidian` (V1)**:
   - Fully configurable folder layout (defaults: `00-Inbox`, `20-Knowledge`, `30-Sources`, `90-Archive`, `Attachments`).
   - Standard YAML frontmatter (`source`, `url`, `author`, `created`, `captured`, `type`, `status`, `tier`, `action`, `tags`, `stashzero_id`).
   - Preserves user notes outside `<!-- stashzero:begin --> ... <!-- stashzero:end -->`.
   - Generates topic rollup notes (anti-fragmentation for `B`-tier tools/life lists) with `[[wikilinks]]` to `30-Sources/` when full transcripts/articles exist.
   - Generates/updates `Actionable-Checklist.md` grouped by device/context (Mac / Windows / Workflow / Life).
2. **`markdown-folder` (V1)**:
   - Portable standard Markdown (`[text](./relative/path.md)`), zero Obsidian-specific syntax. Works with Logseq, Typora, GitHub, VS Code, or any static site generator.
3. **`notion` (V2 / optional extra `stashzero[notion]`)**:
   - Uses official Notion REST API via `NOTION_TOKEN` + configurable `database_id`; maps properties cleanly and appends blocks with idempotency via `stashzero_id`.
4. **`json` (V1)**:
   - Emits normalized JSONL bundle for arbitrary downstream tools or webhooks.

### 5.4 Third-Party Plugin Discovery
`registry.py` discovers built-in modules AND external pip/uv packages via standard Python `entry_points`:
- `stashzero.connectors`
- `stashzero.extractors`
- `stashzero.sinks`

Users can install private or community connectors/sinks without forking StashZero.

---

## 6. CLI Surface & Agent Skill Workflow

Both `stashzero` and `sz` expose the same commands (all supporting `--json` for machine/Agent parsing and `--config <path>`):

```bash
stashzero doctor                                  # Check Python, ffmpeg, yt-dlp, defuddle, gh, ASR hook, sink paths
stashzero init [--config ~/.config/stashzero/config.yaml]
stashzero plugins list                            # List all discovered connectors, extractors, sinks

# Step 1: Harvest metadata only (incremental via processed-index.json + raw backup snapshot)
stashzero export [--sources bilibili,x,github-stars,local-folder] [--run-id <id>]

# Step 2: Deduplicate + dead-link check + staleness + pre-triage
stashzero triage --run-id <id> [--check-links]

# Step 3: Export human review sheet & apply reviewed decisions (or Agent updates decisions JSON)
stashzero review export --run-id <id> [--format md|csv|json]
stashzero review apply  --run-id <id> --file <decisions.md|json>

# Step 4: Extract full content for approved A/B items & write to configured sink(s)
stashzero ingest --run-id <id> [--sinks obsidian] [--keyframes] [--asr]

# Step 5: Hard verification gate (blocks cleanup if any approved item failed checks)
stashzero verify --run-id <id>

# Step 6: Safe cleanup (dry-run by default; requires --apply for auto-clean platforms; emits manual guide for high-risk ones)
stashzero clean --run-id <id> [--apply] [--whitelist-folder "Music,Fitness"]
```

`SKILL.md` wraps this exact CLI into a clean Agent SOP so any coding agent (OpenCode, Claude Code, Codex, Magpie) can drive the full periodic Inbox-Zero loop, doing the semantic categorization/summarization itself while delegating all deterministic I/O, verification, and cleanup to `stashzero`.

---

## 7. Delivery Milestones & Acceptance Criteria

### Milestone 1 (M1): Core Engine, Dual Sinks, Zero-Risk Connectors & Skill Foundation
- Project scaffold (`pyproject.toml`, `uv`, `stashzero`/`sz` CLI, `doctor`, `init`, `plugins list`).
- Core models, layered config, ledger (`processed-index.json`), snapshot backups, URL normalizer, cross-platform deduplicator, triage engine, review export/import, verifier gate, cleaner orchestrator.
- Built-in Sinks: `obsidian` (with managed-block protection, topic rollups, action checklist) + `markdown-folder` + `json`.
- First 3 zero-risk Connectors: `local-folder` (generic read-only local Markdown/JSONL/attachments), `github-stars` (via `gh`/API + staleness + auto unstar), `browser-bookmarks` (Netscape HTML + Chromium JSON + safe backup/prune).
- Initial `SKILL.md`, `config.example.yaml`, `scripts/audit_privacy.py`, and full offline unit/e2e tests (`pytest`).
- **Gate**: `uv run pytest` 100% pass; end-to-end synthetic multi-source run writes verified Obsidian + Markdown outputs and blocks cleanup when a file is missing/corrupted.

### Milestone 2 (M2): Multimodal Extractors Pipeline
- `web_article` (`defuddle` + fallback + smart image localization).
- `video` (`yt-dlp` subtitles -> audio-only + pluggable ASR hook + immediate audio cleanup + optional `ffmpeg` chapter/scene keyframes).
- `github_repo` outbound-link enricher.
- `image_post` & `screenshots` connector + extractor (with configurable OCR/vision hook and content-hash dedup).
- **Gate**: unit + integration tests with mocked/fixture subprocesses verify subtitle-first fallback, temp-audio deletion invariant, keyframe cap, and anti-bot page rejection in `Verifier`.

### Milestone 3 (M3): Core Social Platform Connectors
- `bilibili`: supports both JSON export import and authenticated API session (via user-supplied cookie/browser export), preserves folder names, supports whitelist folders, rate-limit circuit breaker (`-412`/`-352`), and verified batch unfav (`CleanupMode.AUTO` with dry-run + `--apply`).
- `x`: supports bookmark JSON import + optional browser-session capture guide/script, expands `t.co` outbound links (routing GitHub links to `github_repo` extractor and articles to `web_article`), supports full-clear guidance ("Clear all Bookmarks") and optional rate-limited per-item delete.
- `xiaohongshu`: supports browser-session export JSON / HTML import + note detail/image localization, strictly `CleanupMode.MANUAL_GUIDE` emitting grouped mobile batch-delete checklists.
- **Gate**: fixture-based end-to-end tests for Bilibili, X, Xiaohongshu covering export -> dedup across platforms -> triage -> extract -> verify -> dry-run cleanup / manual guide generation.

### Milestone 4 (M4): Extended Connectors, Notion Sink & Open-Source Polish
- Additional Connectors: `youtube` (`yt-dlp` Watch Later/playlists), `zhihu` (collections import/API + manual guide), `douyin` (export import + manual guide).
- Optional Sink: `notion` (`stashzero[notion]` extra, official Notion API with idempotent upsert by `stashzero_id`, fully tested with mocked HTTP responses).
- Complete bilingual documentation: `README.md`, `README_ZH.md`, `docs/CONNECTORS.md`, `docs/SINKS.md`, `docs/MANUAL_CLEANUP_GUIDES.md`, polished `SKILL.md`.
- Final verification: `uv run pytest`, `uv run ruff check`, `uv run python scripts/audit_privacy.py`, clean `git log`.
