# StashZero

**Inbox Zero for your cross-platform bookmarks.**

StashZero is a local-first, fully pluggable CLI and Agent Skill that harvests favorites from multiple platforms, deduplicates and triages stale clutter, extracts clean Markdown / images / video transcripts & keyframes, sinks them into your knowledge base of choice (Obsidian, plain Markdown, Notion, or custom plugins), verifies every output, and helps you safely clear your source inboxes.

> Status: Architecture & initial design ready. See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for the full design and implementation roadmap.

## Architecture Overview

```text
[Connectors]       -> [Core Pipeline]              -> [Sinks]
Bilibili              Unified Schema & Ledger         Obsidian
X / Twitter           Cross-platform Dedup            Plain Markdown Folder
Xiaohongshu           Domain-aware Staleness          Notion (optional)
GitHub Stars          Human-in-the-loop Review        JSON / Custom Plugins
Browser Bookmarks     Multimodal Extractors
YouTube / Zhihu       Hard Verification Gate
Douyin / Screenshots  Safe Auto or Manual Cleanup
Local Folder (generic)
```

## License

MIT — see [`LICENSE`](LICENSE).
