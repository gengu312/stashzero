# StashZero Connectors Guide

Connectors are StashZero's **input plugins**. Each connector harvests metadata-only `CanonicalItem` records from a source and optionally implements safe, verified cleanup.

---

## Built-in Connectors (10)

| Connector ID | Display Name | Default Cleanup Mode | Risk Level | Whitelist Folders | Input Methods |
|---|---|---|---|---|---|
| `local-folder` | Local Folder (Read-Only Exports) | `watermark` | Low | Yes | Plain `.md`, `.txt`, `.html`, `.json`, `.jsonl` directories |
| `github-stars` | GitHub Stars | `auto` | Low | Yes | `export_file`, `GITHUB_TOKEN` REST API, or `gh` CLI |
| `browser-bookmarks` | Browser Bookmarks | `auto` | Low | Yes | Netscape HTML or Chromium `Bookmarks` JSON (backs up before prune) |
| `screenshots` | Screenshots Album | `watermark` | Low | Yes | Local image folders with SHA-256 content-hash dedup |
| `bilibili` | Bilibili Favorites & Watch Later | `auto` | Medium | Yes | `export_file` JSON or cookie API with `-412`/`-352`/`429` circuit breaker |
| `x` | X / Twitter Bookmarks | `manual_guide` | Medium | Yes | Bookmarks JSON import + `t.co` link expansion (optional API auto mode) |
| `xiaohongshu` | Xiaohongshu Favorites (小红书) | `manual_guide` | High | Yes | User-exported JSON / HTML; strictly manual checklist or `organize_only` |
| `youtube` | YouTube Watch Later & Playlists | `manual_guide` | Medium | Yes | `export_file` JSON or `yt-dlp --flat-playlist --dump-single-json` |
| `zhihu` | Zhihu Collections (知乎收藏夹) | `manual_guide` | Medium | Yes | `export_file` JSON or read-only collection API with `429`/`40362` circuit breaker |
| `douyin` | Douyin Favorites (抖音收藏) | `manual_guide` | High | Yes | User-exported JSON; strictly manual checklist or `organize_only` |

> **Per-Platform Flexible Cleanup**: Any connector above can be overridden to `cleanup_policy: organize_only` in `~/.config/stashzero/config.yaml` (or via `--exclude-sources` / `--organize-only` at cleanup time) if you want StashZero to index items into your knowledge base without touching the source platform.

---

## Security & Legal Redlines for Connectors

1. **No encrypted client decryption or reverse-engineering**: Connectors must NEVER decrypt closed messaging app databases, scan process memory for keys, or inject hooks. Private/local exports belong strictly in read-only `local-folder`.
2. **Fail-fast circuit breakers**: API connectors must immediately halt on HTTP `429` or platform risk-control codes (e.g., Bilibili `-412`/`-352`, Zhihu `40362`).
3. **Zero secrets in `CanonicalItem.raw_meta`**: Never copy cookies, tokens, or auth headers into emitted items (which are written to raw snapshots).

---

## Writing a Custom Third-Party Connector Plugin

StashZero discovers external connectors automatically via Python `importlib.metadata` entry points (`stashzero.connectors`) — no need to fork StashZero.

### 1. Subclass `BaseConnector`

```python
from stashzero.connectors.base import BaseConnector, ConnectorCapabilities
from stashzero.core.models import CanonicalItem, CleanupMode, MediaType
from stashzero.core.state import RunContext
from stashzero.core.url_norm import normalize_url


class RaindropConnector(BaseConnector):
    capabilities = ConnectorCapabilities(
        connector_id="raindrop",
        display_name="Raindrop.io Bookmarks",
        supports_export=True,
        supports_fetch=False,
        cleanup_mode=CleanupMode.MANUAL_GUIDE,
        supports_whitelist_folders=True,
        requires_auth=True,
        risk_level="low",
    )

    async def export_items(self, ctx: RunContext) -> list[CanonicalItem]:
        cfg = ctx.config.get_connector_config(self.capabilities.connector_id)
        # Fetch metadata only and emit CanonicalItem records
        url = "https://example.com/article"
        return [
            CanonicalItem(
                id="raindrop:42",
                connector="raindrop",
                platform_item_id="42",
                url=url,
                canonical_url=normalize_url(url),
                title="Example Bookmark",
                media_type=MediaType.ARTICLE,
                source_folder=str(cfg.get("default_folder", "Unsorted")),
            )
        ]
```

### 2. Register the Entry Point in Your Package's `pyproject.toml`

```toml
[project.entry-points."stashzero.connectors"]
raindrop = "my_stashzero_raindrop.connector:RaindropConnector"
```

### 3. Install & Verify Discovery

```bash
uv pip install -e ./my-stashzero-raindrop
stashzero plugins list
```

Your connector will immediately appear in `stashzero plugins list` and work with `stashzero export --sources raindrop`.
