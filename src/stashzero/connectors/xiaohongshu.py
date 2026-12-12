"""Xiaohongshu favorites connector (read-only export import, strictly MANUAL_GUIDE cleanup)."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from stashzero.connectors.base import BaseConnector, ConnectorCapabilities
from stashzero.core.models import CanonicalItem, CleanupMode, MediaType
from stashzero.core.state import RunContext
from stashzero.core.url_norm import extract_urls_from_text, normalize_url

_XHS_HTML_LINK_RE = re.compile(
    r'href=["\'](https?://(?:www\.)?xiaohongshu\.com/(?:explore|discovery/item)/([0-9a-fA-F]{16,32})[^"\']*)["\'][^>]*>(.*?)</a>',
    re.IGNORECASE | re.DOTALL,
)
_TAG_STRIP_RE = re.compile(r"<[^>]+>")


def _parse_dt(val: Any) -> datetime | None:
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


class XiaohongshuConnector(BaseConnector):
    """Imports user-exported Xiaohongshu favorites JSON/HTML; strictly MANUAL_GUIDE for anti-bot safety."""

    capabilities = ConnectorCapabilities(
        connector_id="xiaohongshu",
        display_name="Xiaohongshu Favorites (小红书)",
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
        note_id = str(
            rec.get("note_id") or rec.get("id") or rec.get("noteId") or ""
        ).strip()
        if not note_id:
            return None

        url = str(rec.get("url") or f"https://www.xiaohongshu.com/explore/{note_id}")
        title = str(rec.get("title") or rec.get("display_title") or f"Note {note_id}").strip()
        desc = str(rec.get("desc") or rec.get("content") or rec.get("body") or "").strip()

        user = rec.get("user") or rec.get("author") or {}
        if isinstance(user, dict):
            author = str(user.get("nickname") or user.get("nick_name") or user.get("name") or "")
        else:
            author = str(user or "")

        folder = str(
            rec.get("board_name")
            or rec.get("collection")
            or rec.get("folder")
            or rec.get("source_folder")
            or "Xiaohongshu Favorites"
        ).strip()

        # Images may be list of strings or list of dicts with url_default / url
        images: list[str] = []
        for img in rec.get("images") or rec.get("image_list") or []:
            if isinstance(img, str) and img.strip():
                images.append(img.strip())
            elif isinstance(img, dict):
                u = str(img.get("url_default") or img.get("url") or img.get("info_list", [{}])[0].get("url", "")).strip()
                if u:
                    images.append(u)
        cover = rec.get("cover")
        if not images and isinstance(cover, dict) and cover.get("url_default"):
            images.append(str(cover["url_default"]))
        elif not images and isinstance(cover, str) and cover.strip():
            images.append(cover.strip())

        tags_raw: list[str] = []
        for t in rec.get("tags") or rec.get("tag_list") or []:
            if isinstance(t, dict) and t.get("name"):
                tags_raw.append(str(t["name"]))
            elif isinstance(t, str) and t.strip():
                tags_raw.append(t.strip().lstrip("#"))

        note_type = str(rec.get("type") or "normal").lower()
        media_type = MediaType.VIDEO if note_type == "video" else MediaType.IMAGE_POST

        return CanonicalItem(
            id=f"{self.capabilities.connector_id}:{note_id}",
            connector=self.capabilities.connector_id,
            platform_item_id=note_id,
            url=url,
            canonical_url=normalize_url(url),
            title=title,
            author=author,
            excerpt=desc[:240],
            media_type=media_type,
            source_folder=folder,
            tags_raw=tags_raw,
            outbound_urls=extract_urls_from_text(desc),
            created_at=_parse_dt(rec.get("time") or rec.get("created_at")),
            captured_at=_parse_dt(rec.get("collected_at") or rec.get("captured_at")),
            raw_meta={
                "images": images,
                "body_markdown": desc,
                "board_name": folder,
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

        raw_text = p.read_text(encoding="utf-8", errors="ignore")
        if p.suffix.lower() in {".html", ".htm"} or raw_text.lstrip().startswith("<"):
            items: list[CanonicalItem] = []
            seen: set[str] = set()
            for match in _XHS_HTML_LINK_RE.finditer(raw_text):
                href, note_id, inner = match.group(1), match.group(2), match.group(3)
                if note_id in seen:
                    continue
                seen.add(note_id)
                clean_title = re.sub(r"\s+", " ", _TAG_STRIP_RE.sub(" ", inner)).strip() or f"Note {note_id}"
                items.append(
                    CanonicalItem(
                        id=f"{self.capabilities.connector_id}:{note_id}",
                        connector=self.capabilities.connector_id,
                        platform_item_id=note_id,
                        url=href,
                        canonical_url=normalize_url(href),
                        title=clean_title,
                        media_type=MediaType.IMAGE_POST,
                        source_folder="Xiaohongshu HTML Export",
                    )
                )
            return items

        data = json.loads(raw_text)
        if isinstance(data, list):
            records = data
        elif isinstance(data, dict):
            records = data.get("notes") or data.get("items") or (data.get("data") or {}).get("notes") or []
        else:
            records = []

        items = []
        for rec in records:
            if isinstance(rec, dict):
                item = self._record_to_item(rec)
                if item is not None:
                    items.append(item)
        return items
