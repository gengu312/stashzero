"""Douyin favorites connector (read-only JSON export import, strictly MANUAL_GUIDE cleanup)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from stashzero.connectors.base import BaseConnector, ConnectorCapabilities
from stashzero.core.models import CanonicalItem, CleanupMode, MediaType
from stashzero.core.state import RunContext
from stashzero.core.url_norm import extract_urls_from_text, normalize_url


def _parse_ts(val: Any) -> datetime | None:
    if not val:
        return None
    if isinstance(val, (int, float)):
        ts = float(val)
        if ts > 1e12:
            ts /= 1000.0
        return datetime.fromtimestamp(ts, tz=UTC)
    try:
        dt = datetime.fromisoformat(str(val).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


class DouyinConnector(BaseConnector):
    """Imports user-exported Douyin favorites JSON; strictly MANUAL_GUIDE for anti-bot safety."""

    capabilities = ConnectorCapabilities(
        connector_id="douyin",
        display_name="Douyin Favorites (抖音收藏)",
        supports_export=True,
        supports_fetch=False,
        cleanup_mode=CleanupMode.MANUAL_GUIDE,
        supports_whitelist_folders=True,
        requires_auth=False,
        risk_level="high",
    )

    def _cfg(self, ctx: RunContext) -> dict[str, Any]:
        merged = ctx.config.get_connector_config(self.capabilities.connector_id)
        merged.update(self.connector_config)
        return merged

    def _record_to_item(self, rec: dict[str, Any]) -> CanonicalItem | None:
        aweme_id = str(rec.get("aweme_id") or rec.get("id") or "").strip()
        if not aweme_id:
            return None
        url = str(rec.get("share_url") or rec.get("url") or f"https://www.douyin.com/video/{aweme_id}")
        desc = str(rec.get("desc") or rec.get("title") or f"Douyin {aweme_id}").strip()
        title = desc.splitlines()[0][:96].strip() or f"Douyin {aweme_id}"

        author_obj = rec.get("author") or {}
        author = (
            str(author_obj.get("nickname") or author_obj.get("name") or "")
            if isinstance(author_obj, dict)
            else str(author_obj or "")
        )
        folder = str(
            rec.get("collect_name")
            or rec.get("collection")
            or rec.get("folder")
            or rec.get("source_folder")
            or "Douyin Favorites"
        ).strip()

        tags: list[str] = []
        for t in rec.get("text_extra") or rec.get("tags") or []:
            if isinstance(t, dict) and t.get("hashtag_name"):
                tags.append(str(t["hashtag_name"]))
            elif isinstance(t, str) and t.strip():
                tags.append(t.strip().lstrip("#"))

        is_image_post = bool(rec.get("images")) and rec.get("aweme_type") == 68
        return CanonicalItem(
            id=f"{self.capabilities.connector_id}:{aweme_id}",
            connector=self.capabilities.connector_id,
            platform_item_id=aweme_id,
            url=url,
            canonical_url=normalize_url(url),
            title=title,
            author=author,
            excerpt=desc[:240],
            media_type=MediaType.IMAGE_POST if is_image_post else MediaType.VIDEO,
            source_folder=folder,
            tags_raw=tags,
            outbound_urls=extract_urls_from_text(desc),
            created_at=_parse_ts(rec.get("create_time") or rec.get("created_at")),
            captured_at=_parse_ts(rec.get("collect_time") or rec.get("captured_at")),
            raw_meta={
                "aweme_id": aweme_id,
                "images": list(rec.get("images") or []),
                "transcript_markdown": rec.get("transcript_markdown", ""),
            },
        )

    async def export_items(self, ctx: RunContext) -> list[CanonicalItem]:
        cfg = self._cfg(ctx)
        export_file = str(cfg.get("export_file") or "").strip()
        if not export_file:
            return []
        p = Path(export_file).expanduser().resolve()
        if not p.exists():
            return []

        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, list):
            records = data
        elif isinstance(data, dict):
            records = data.get("aweme_list") or data.get("items") or data.get("videos") or []
        else:
            records = []

        items: list[CanonicalItem] = []
        for rec in records:
            if isinstance(rec, dict):
                it = self._record_to_item(rec)
                if it:
                    items.append(it)
        return items
