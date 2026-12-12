"""X (Twitter) bookmarks connector with t.co expansion, outbound routing, and safe cleanup guidance."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from stashzero.connectors.base import BaseConnector, ConnectorCapabilities
from stashzero.core.models import (
    CanonicalItem,
    CleanupActionRecord,
    CleanupMode,
    CleanupReport,
    MediaType,
)
from stashzero.core.state import RunContext
from stashzero.core.url_norm import extract_urls_from_text, normalize_url


def _parse_x_dt(val: str | None) -> datetime | None:
    if not val:
        return None
    for fmt in ("%a %b %d %H:%M:%S %z %Y",):
        try:
            return datetime.strptime(val, fmt).astimezone(UTC)
        except ValueError:
            pass
    try:
        dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


def _is_tco_url(url: str) -> bool:
    return urlsplit(url).netloc.lower() in {"t.co", "www.t.co"}


class XConnector(BaseConnector):
    """Imports X/Twitter bookmarks JSON, expands t.co links for GitHub/article routing, and defaults to safe manual clear guide."""

    capabilities = ConnectorCapabilities(
        connector_id="x",
        display_name="X / Twitter Bookmarks",
        supports_export=True,
        supports_fetch=False,
        cleanup_mode=CleanupMode.MANUAL_GUIDE,
        supports_whitelist_folders=True,
        requires_auth=False,
        risk_level="medium",
    )

    def __init__(self, config: dict[str, object] | None = None) -> None:
        super().__init__(config)
        # Allow explicit opt-in to official API cleanup only if user configured cleanup_mode: auto
        mode_override = str(self.connector_config.get("cleanup_mode") or "").strip().lower()
        if mode_override == CleanupMode.AUTO.value:
            self.capabilities = self.capabilities.model_copy(
                update={"cleanup_mode": CleanupMode.AUTO}
            )
        elif mode_override == CleanupMode.WATERMARK_ONLY.value:
            self.capabilities = self.capabilities.model_copy(
                update={"cleanup_mode": CleanupMode.WATERMARK_ONLY}
            )

    def _cfg(self, ctx: RunContext) -> dict[str, Any]:
        merged = ctx.config.get_connector_config(self.capabilities.connector_id)
        merged.update(self.connector_config)
        return merged

    async def _expand_tco(self, url: str, client: httpx.AsyncClient) -> str:
        if not _is_tco_url(url):
            return url
        try:
            resp = await client.head(url, follow_redirects=False)
            loc = resp.headers.get("location")
            if loc and loc.startswith(("http://", "https://")):
                return loc
            resp = await client.get(url, follow_redirects=True)
            return str(resp.url)
        except httpx.HTTPError:
            return url

    async def export_items(self, ctx: RunContext) -> list[CanonicalItem]:
        cfg = self._cfg(ctx)
        export_file = str(cfg.get("export_file") or "").strip()
        if not export_file:
            return []
        p = Path(export_file).expanduser().resolve()
        if not p.exists():
            return []

        raw = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            records = raw
        elif isinstance(raw, dict):
            records = raw.get("bookmarks") or raw.get("tweets") or raw.get("data") or raw.get("items") or []
        else:
            records = []

        expand_tco = bool(cfg.get("expand_tco", True)) and not ctx.offline
        client_kwargs: dict[str, Any] = {
            "timeout": httpx.Timeout(8.0),
            "headers": {"User-Agent": "StashZero/0.1"},
        }
        if ctx.http_transport is not None:
            client_kwargs["transport"] = ctx.http_transport

        items: list[CanonicalItem] = []
        async with httpx.AsyncClient(**client_kwargs) as client:
            for rec in records:
                if not isinstance(rec, dict):
                    continue
                tweet_id = str(rec.get("id_str") or rec.get("id") or rec.get("rest_id") or "").strip()
                if not tweet_id:
                    continue
                text = str(rec.get("full_text") or rec.get("text") or "").strip()
                user_obj = rec.get("user") or rec.get("author") or {}
                if isinstance(user_obj, dict):
                    handle = str(user_obj.get("screen_name") or user_obj.get("username") or "i").lstrip("@")
                    author_name = str(user_obj.get("name") or handle)
                else:
                    handle = str(user_obj or "i").lstrip("@")
                    author_name = handle

                tweet_url = str(rec.get("url") or f"https://x.com/{handle}/status/{tweet_id}")

                # Collect expanded outbound URLs from entities + text
                outbound: list[str] = []
                entities = rec.get("entities") or {}
                for u_obj in entities.get("urls") or []:
                    if isinstance(u_obj, dict):
                        exp = str(u_obj.get("expanded_url") or u_obj.get("url") or "").strip()
                        if exp:
                            outbound.append(exp)
                for u in rec.get("outbound_urls") or []:
                    if str(u).strip():
                        outbound.append(str(u).strip())
                for u in extract_urls_from_text(text):
                    if u not in outbound:
                        outbound.append(u)

                # Expand t.co links when enabled (or mock transport provided)
                resolved_outbound: list[str] = []
                for u in outbound:
                    if _is_tco_url(u) and (expand_tco or ctx.http_transport is not None):
                        u = await self._expand_tco(u, client)
                    norm = normalize_url(u)
                    if norm and not norm.startswith("https://x.com/") and norm not in resolved_outbound:
                        resolved_outbound.append(norm)

                images = [str(m) for m in (rec.get("images") or rec.get("media_urls") or []) if str(m).strip()]
                tags = [str(t).lstrip("#") for t in (rec.get("hashtags") or rec.get("tags") or []) if str(t).strip()]
                first_line = text.splitlines()[0].strip() if text else f"Post by @{handle}"
                title = str(rec.get("title") or first_line[:96]).strip()
                folder = str(rec.get("folder") or rec.get("source_folder") or "X Bookmarks")

                body_lines = [f"# {title}", "", f"**Author**: {author_name} (`@{handle}`)", "", text]
                if resolved_outbound:
                    body_lines.extend(["", "## Outbound Links", ""])
                    for ou in resolved_outbound:
                        body_lines.append(f"- {ou}")

                items.append(
                    CanonicalItem(
                        id=f"{self.capabilities.connector_id}:{tweet_id}",
                        connector=self.capabilities.connector_id,
                        platform_item_id=tweet_id,
                        url=tweet_url,
                        canonical_url=normalize_url(tweet_url),
                        title=title,
                        author=f"@{handle}",
                        excerpt=text[:240],
                        media_type=MediaType.IMAGE_POST if images and not resolved_outbound else MediaType.THREAD,
                        source_folder=folder,
                        tags_raw=tags,
                        outbound_urls=resolved_outbound,
                        created_at=_parse_x_dt(rec.get("created_at")),
                        captured_at=_parse_x_dt(rec.get("bookmarked_at") or rec.get("captured_at")),
                        raw_meta={
                            "handle": handle,
                            "images": images,
                            "body_markdown": "\n".join(body_lines),
                        },
                    )
                )
        return items

    async def cleanup(
        self,
        verified_items: list[CanonicalItem],
        ctx: RunContext,
        dry_run: bool = True,
    ) -> CleanupReport:
        """Optional rate-limited official X API v2 bookmark removal (only used if user sets cleanup_mode: auto)."""
        cfg = self._cfg(ctx)
        actions: list[CleanupActionRecord] = []
        if dry_run:
            for it in verified_items:
                actions.append(
                    CleanupActionRecord(
                        item_id=it.id,
                        connector=self.capabilities.connector_id,
                        platform_item_id=it.platform_item_id,
                        title=it.title,
                        source_folder=it.source_folder,
                        url=it.canonical_url or it.url,
                        status="would_clean",
                        reason="DRY-RUN: would DELETE /2/users/{id}/bookmarks/{tweet_id}",
                    )
                )
            return CleanupReport(
                connector=self.capabilities.connector_id,
                cleanup_mode=self.capabilities.cleanup_mode,
                dry_run=True,
                would_clean_count=len(verified_items),
                actions=actions,
            )

        token = os.environ.get(str(cfg.get("token_env") or "X_OAUTH_TOKEN"), "").strip()
        user_id = str(cfg.get("user_id") or "").strip()
        if (not token or not user_id) and ctx.http_transport is None:
            return CleanupReport(
                connector=self.capabilities.connector_id,
                cleanup_mode=self.capabilities.cleanup_mode,
                dry_run=False,
                failed_count=len(verified_items),
                warnings=["Missing X_OAUTH_TOKEN or user_id; switch to manual_guide or provide credentials."],
            )

        client_kwargs: dict[str, Any] = {
            "base_url": str(cfg.get("api_base_url") or "https://api.x.com"),
            "headers": {"Authorization": f"Bearer {token}"} if token else {},
            "timeout": httpx.Timeout(15.0),
        }
        if ctx.http_transport is not None:
            client_kwargs["transport"] = ctx.http_transport

        cleaned = 0
        failed = 0
        warnings: list[str] = []
        async with httpx.AsyncClient(**client_kwargs) as client:
            for it in verified_items:
                resp = await client.delete(
                    f"/2/users/{user_id or 'me'}/bookmarks/{it.platform_item_id}"
                )
                if resp.status_code == 429:
                    warnings.append("X API 429 rate limit reached — circuit breaker halted cleanup.")
                    failed += 1
                    actions.append(
                        CleanupActionRecord(
                            item_id=it.id,
                            connector=self.capabilities.connector_id,
                            platform_item_id=it.platform_item_id,
                            title=it.title,
                            status="failed",
                            reason="HTTP 429 rate limit",
                        )
                    )
                    break
                if resp.status_code in (200, 204):
                    cleaned += 1
                    actions.append(
                        CleanupActionRecord(
                            item_id=it.id,
                            connector=self.capabilities.connector_id,
                            platform_item_id=it.platform_item_id,
                            title=it.title,
                            status="cleaned",
                            reason="Removed bookmark via X API v2",
                        )
                    )
                else:
                    failed += 1
                    actions.append(
                        CleanupActionRecord(
                            item_id=it.id,
                            connector=self.capabilities.connector_id,
                            platform_item_id=it.platform_item_id,
                            title=it.title,
                            status="failed",
                            reason=f"X API returned {resp.status_code}",
                        )
                    )

        return CleanupReport(
            connector=self.capabilities.connector_id,
            cleanup_mode=self.capabilities.cleanup_mode,
            dry_run=False,
            cleaned_count=cleaned,
            failed_count=failed,
            actions=actions,
            warnings=warnings,
        )
