"""Zhihu collections connector (JSON export or read-only cookie API with risk-control circuit breaker)."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from stashzero.connectors.base import BaseConnector, ConnectorCapabilities
from stashzero.core.models import CanonicalItem, CleanupMode, MediaType
from stashzero.core.state import RunContext
from stashzero.core.url_norm import extract_urls_from_text, normalize_url

_HTML_TAG_RE = re.compile(r"<[^>]+>")


class ZhihuRiskControlError(RuntimeError):
    """Raised immediately when Zhihu returns 403/429 or anti-bot verification code."""


def _parse_ts(val: Any) -> datetime | None:
    if not val:
        return None
    if isinstance(val, (int, float)):
        return datetime.fromtimestamp(float(val), tz=UTC)
    try:
        dt = datetime.fromisoformat(str(val).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


def _load_cookie_header(cfg: dict[str, Any]) -> str:
    cookie_file = str(cfg.get("cookie_file") or "").strip()
    if not cookie_file:
        return ""
    p = Path(cookie_file).expanduser().resolve()
    if not p.exists():
        return ""
    raw = p.read_text(encoding="utf-8", errors="ignore").strip()
    if raw.startswith("{"):
        data = json.loads(raw)
        if isinstance(data, dict):
            return "; ".join(f"{k}={v}" for k, v in data.items())
    return raw


class ZhihuConnector(BaseConnector):
    """Imports Zhihu collections from local JSON export or read-only collection API; defaults to MANUAL_GUIDE."""

    capabilities = ConnectorCapabilities(
        connector_id="zhihu",
        display_name="Zhihu Collections (知乎收藏夹)",
        supports_export=True,
        supports_fetch=False,
        cleanup_mode=CleanupMode.MANUAL_GUIDE,
        supports_whitelist_folders=True,
        requires_auth=False,
        risk_level="medium",
    )

    def _cfg(self, ctx: RunContext) -> dict[str, Any]:
        merged = ctx.config.get_connector_config(self.capabilities.connector_id)
        merged.update(self.connector_config)
        return merged

    def _record_to_item(self, rec: dict[str, Any], collection_name: str = "") -> CanonicalItem | None:
        content = rec.get("content") if isinstance(rec.get("content"), dict) else rec
        ctype = str(content.get("type") or rec.get("type") or "answer").lower()
        cid = str(content.get("id") or rec.get("id") or "").strip()
        if not cid:
            return None

        question = content.get("question") if isinstance(content.get("question"), dict) else {}
        qid = str(question.get("id") or content.get("question_id") or "").strip()

        url = str(content.get("url") or rec.get("url") or "").strip()
        if not url or "api.zhihu.com" in url:
            if ctype == "article" or ctype == "zhuanlan":
                url = f"https://zhuanlan.zhihu.com/p/{cid}"
            elif qid:
                url = f"https://www.zhihu.com/question/{qid}/answer/{cid}"
            else:
                url = f"https://www.zhihu.com/answer/{cid}"

        title = str(
            question.get("title")
            or content.get("title")
            or rec.get("title")
            or f"Zhihu {ctype} {cid}"
        ).strip()

        author_obj = content.get("author") or rec.get("author") or {}
        author = str(author_obj.get("name") or "") if isinstance(author_obj, dict) else str(author_obj)

        raw_body = str(content.get("content") or content.get("excerpt") or rec.get("excerpt") or "")
        plain = re.sub(r"\s+", " ", _HTML_TAG_RE.sub(" ", raw_body)).strip()
        folder = str(
            rec.get("collection")
            or rec.get("source_folder")
            or collection_name
            or "Zhihu Collections"
        ).strip()

        return CanonicalItem(
            id=f"{self.capabilities.connector_id}:{ctype}_{cid}",
            connector=self.capabilities.connector_id,
            platform_item_id=f"{ctype}_{cid}",
            url=url,
            canonical_url=normalize_url(url),
            title=title,
            author=author,
            excerpt=plain[:240],
            media_type=MediaType.ARTICLE,
            source_folder=folder,
            tags_raw=[str(t) for t in (rec.get("tags") or []) if str(t).strip()],
            outbound_urls=extract_urls_from_text(raw_body),
            created_at=_parse_ts(content.get("created_time") or content.get("created") or rec.get("created_at")),
            captured_at=_parse_ts(rec.get("created") or rec.get("captured_at")),
            is_deleted_upstream=bool(content.get("is_deleted", False)),
            raw_meta={
                "content_type": ctype,
                "body_markdown": f"# {title}\n\n{plain}" if plain else "",
            },
        )

    async def export_items(self, ctx: RunContext) -> list[CanonicalItem]:
        cfg = self._cfg(ctx)
        export_file = str(cfg.get("export_file") or "").strip()
        if export_file:
            p = Path(export_file).expanduser().resolve()
            if not p.exists():
                return []
            data = json.loads(p.read_text(encoding="utf-8"))
            items: list[CanonicalItem] = []
            if isinstance(data, dict) and "collections" in data:
                for col in data.get("collections") or []:
                    cname = str(col.get("title") or col.get("name") or "Zhihu Collection")
                    for entry in col.get("items") or col.get("data") or []:
                        if isinstance(entry, dict):
                            it = self._record_to_item(entry, collection_name=cname)
                            if it:
                                items.append(it)
                return items
            recs = data if isinstance(data, list) else data.get("data") or data.get("items") or []
            for rec in recs:
                if isinstance(rec, dict):
                    it = self._record_to_item(rec)
                    if it:
                        items.append(it)
            return items

        collection_ids = [str(c).strip() for c in (cfg.get("collection_ids") or []) if str(c).strip()]
        if not collection_ids:
            return []

        cookie_header = _load_cookie_header(cfg)
        headers = {"User-Agent": "Mozilla/5.0 (compatible; StashZero/0.1)"}
        if cookie_header:
            headers["Cookie"] = cookie_header

        client_kwargs: dict[str, Any] = {
            "base_url": str(cfg.get("api_base_url") or "https://www.zhihu.com"),
            "headers": headers,
            "timeout": httpx.Timeout(15.0),
        }
        if ctx.http_transport is not None:
            client_kwargs["transport"] = ctx.http_transport

        items = []
        async with httpx.AsyncClient(**client_kwargs) as client:
            for cid in collection_ids:
                offset = 0
                while True:
                    resp = await client.get(
                        f"/api/v4/collections/{cid}/items",
                        params={"offset": offset, "limit": 20},
                    )
                    if resp.status_code in (403, 429):
                        raise ZhihuRiskControlError(
                            f"Zhihu HTTP {resp.status_code} rate-limit / anti-bot signal — halting immediately."
                        )
                    resp.raise_for_status()
                    payload = resp.json()
                    err = payload.get("error")
                    if isinstance(err, dict) and err.get("code") in {40362, 40352, 10003}:
                        raise ZhihuRiskControlError(
                            f"Zhihu risk-control code {err.get('code')}: {err.get('message')} — halting."
                        )
                    rows = payload.get("data") or []
                    for rec in rows:
                        if isinstance(rec, dict):
                            it = self._record_to_item(rec, collection_name=f"Collection {cid}")
                            if it:
                                items.append(it)
                    paging = payload.get("paging") or {}
                    if paging.get("is_end", True) or not rows:
                        break
                    offset += len(rows)
        return items
