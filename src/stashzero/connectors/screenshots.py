"""Screenshot album folder connector with SHA-256 content-hash deduplication."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from pathlib import Path

from stashzero.connectors.base import BaseConnector, ConnectorCapabilities
from stashzero.core.models import CanonicalItem, CleanupMode, MediaType
from stashzero.core.state import RunContext

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".heic", ".avif"}


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class ScreenshotsConnector(BaseConnector):
    """Scans local screenshot folders read-only and emits deduplicatable CanonicalItems."""

    capabilities = ConnectorCapabilities(
        connector_id="screenshots",
        display_name="Screenshots Album (Local Images)",
        supports_export=True,
        supports_fetch=False,
        cleanup_mode=CleanupMode.WATERMARK_ONLY,
        supports_whitelist_folders=True,
        requires_auth=False,
        risk_level="low",
    )

    async def export_items(self, ctx: RunContext) -> list[CanonicalItem]:
        cfg = ctx.config.get_connector_config(self.capabilities.connector_id)
        cfg.update(self.connector_config)
        raw_paths = cfg.get("paths") or cfg.get("path") or []
        if isinstance(raw_paths, (str, Path)):
            raw_paths = [raw_paths]
        recursive = bool(cfg.get("recursive", False))

        items: list[CanonicalItem] = []
        for entry in raw_paths:
            root = Path(str(entry)).expanduser().resolve()
            if not root.exists():
                continue
            iterator = root.rglob("*") if recursive else root.glob("*")
            for p in sorted(iterator):
                if not p.is_file() or p.name.startswith("."):
                    continue
                if p.suffix.lower() not in IMAGE_EXTENSIONS:
                    continue
                sha = _sha256_file(p)
                rel = p.relative_to(root).as_posix()
                rel_folder = p.parent.relative_to(root).as_posix()
                folder = "" if rel_folder == "." else rel_folder
                mtime = datetime.fromtimestamp(p.stat().st_mtime, tz=UTC)
                native_id = hashlib.sha256(rel.encode("utf-8")).hexdigest()[:16]
                items.append(
                    CanonicalItem(
                        id=f"{self.capabilities.connector_id}:{native_id}",
                        connector=self.capabilities.connector_id,
                        platform_item_id=native_id,
                        url=f"screenshot://{rel}",
                        canonical_url=f"screenshot://{rel}",
                        title=p.stem.replace("_", " ").replace("-", " ").strip() or p.name,
                        excerpt=f"Local screenshot ({p.suffix.lstrip('.').upper()}, {p.stat().st_size} bytes)",
                        media_type=MediaType.SCREENSHOT,
                        source_folder=folder or "Screenshots",
                        tags_raw=["screenshot"],
                        created_at=mtime,
                        captured_at=mtime,
                        raw_meta={
                            "local_path": str(p),
                            "sha256": sha,
                            "size_bytes": p.stat().st_size,
                        },
                    )
                )
        return items
