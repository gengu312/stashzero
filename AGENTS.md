# StashZero Development Guidelines (AGENTS.md)

This repository (`stashzero`) is an **open-source (MIT)** cross-platform bookmark harvesting, triage, multimodal extraction, pluggable knowledge-base sink, and safe inbox-cleanup toolkit (CLI + Agent Skill).

Read `docs/ARCHITECTURE.md` before implementing.

## Hard Open-Source Safety & Legal Redlines

1. **NEVER include encrypted client decryption or reverse-engineering code**:
   - Do NOT add WeChat database decryption, memory key scanning, DLL/dylib hooks, or any closed-app reverse engineering.
   - Private/local exports (such as already-exported local note/chat/favorite folders) must ONLY be consumed through the generic read-only `local-folder` connector.
2. **NEVER commit personal data, paths, secrets, or tokens**:
   - No hardcoded usernames, home paths, personal vault paths, cookies, API tokens, or real user bookmark snapshots anywhere in code, tests, docs, or fixtures.
   - All examples and tests must use synthetic, sanitized fixtures and placeholders (`~/my-vault`, `~/exports/notes`).
   - Run `python scripts/audit_privacy.py` before finalizing every milestone.
3. **Respect platform rate limits and user safety**:
   - High-risk platforms (e.g., Xiaohongshu, Douyin, local private folders) MUST default to `CleanupMode.MANUAL_GUIDE` or `WATERMARK_ONLY` — never automate aggressive deletion against strict anti-bot platforms.
   - Auto-cleanup (`CleanupMode.AUTO`) MUST default to `dry_run=True`, require explicit `--apply`, enforce whitelist folders, and strictly refuse to clean any item that has not passed `Verifier`.
   - Always save a raw metadata snapshot backup before any triage or cleanup step.

## Engineering Standards

- **Tech stack**: Python 3.12+, managed via `uv`, typed strictly (Pydantic v2 + standard type annotations), formatted/linted with `ruff`, tested with `pytest`.
- **Pluggability first**:
  - Connectors (`src/stashzero/connectors/`), Extractors (`src/stashzero/extractors/`), and Sinks (`src/stashzero/sinks/`) must be strictly decoupled through their base ABCs and registered via `registry.py` (supporting `importlib.metadata` entry points).
  - Never hardcode Obsidian assumptions inside `core/` or `connectors/`.
- **Idempotency & User-Note Protection**:
  - Re-running export or ingest must never duplicate items or overwrite user-written text outside `<!-- stashzero:begin --> ... <!-- stashzero:end -->` markers.
- **Verification**:
  - Every milestone (M1 -> M2 -> M3 -> M4) must pass `uv run pytest`, `uv run ruff check .`, and `uv run python scripts/audit_privacy.py` before moving to the next milestone.
  - Commit cleanly per milestone with clear Conventional Commit messages. Do NOT push to remote or create GitHub repos unless explicitly instructed by the user.
