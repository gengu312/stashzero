"""Bilibili favorites & watch-later connector with rate-limit circuit breaker and verified batch unfav."""

from __future__ import annotations

import asyncio
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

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

RISK_CONTROL_CODES = {-412, -352, -101, -403}


class BilibiliRiskControlError(RuntimeError):
    """Raised immediately when Bilibili signals rate limiting or risk control (HTTP 429, -412, -352)."""


def _load_cookies(cfg: dict[str, Any]) -> dict[str, str]:
    """Load user-supplied Bilibili cookies from cookie_file or environment variables."""
    cookies: dict[str, str] = {}
    cookie_file = str(cfg.get("cookie_file") or "").strip()
    if cookie_file:
        p = Path(cookie_file).expanduser().resolve()
        if p.exists():
            raw = p.read_text(encoding="utf-8", errors="ignore").strip()
            if raw.startswith("{"):
                loaded = json.loads(raw)
                if isinstance(loaded, dict):
                    cookies.update({str(k): str(v) for k, v in loaded.items()})
            elif raw.startswith("["):
                loaded = json.loads(raw)
                for entry in loaded:
                    if isinstance(entry, dict) and entry.get("name"):
                        cookies[str(entry["name"])] = str(entry.get("value", ""))
            else:
                for part in raw.split(";"):
                    if "=" in part:
                        k, v = part.split("=", 1)
                        cookies[k.strip()] = v.strip()

    for cookie_name, env_name in (
        ("SESSDATA", "BILIBILI_SESSDATA"),
        ("bili_jct", "BILIBILI_BILI_JCT"),
        ("DedeUserID", "BILIBILI_DEDEUSERID"),
    ):
        val = os.environ.get(env_name, "").strip()
        if val and cookie_name not in cookies:
            cookies[cookie_name] = val
    return cookies


def _ts_to_dt(ts: int | float | str | None) -> datetime | None:
    if not ts:
        return None
    try:
        v = float(ts)
        if v <= 0:
            return None
        return datetime.fromtimestamp(v, tz=UTC)
    except (ValueError, OSError):
        return None


def _check_bilibili_response(resp: httpx.Response) -> dict[str, Any]:
    """Fail fast on HTTP 429 or Bilibili risk-control API error codes (-412/-352/-101)."""
    if resp.status_code == 429:
        raise BilibiliRiskControlError("Bilibili HTTP 429 Too Many Requests — halting immediately.")
    if resp.status_code == 412:
        raise BilibiliRiskControlError("Bilibili HTTP 412 Precondition Failed (risk control) — halting immediately.")
    resp.raise_for_status()
    data = resp.json()
    code = int(data.get("code", 0))
    if code in RISK_CONTROL_CODES:
        msg = data.get("message") or data.get("msg") or "risk control / auth error"
        raise BilibiliRiskControlError(
            f"Bilibili risk-control or auth code {code}: {msg} — halting immediately."
        )
    if code != 0:
        msg = data.get("message") or data.get("msg") or "API error"
        raise RuntimeError(f"Bilibili API error code {code}: {msg}")
    return data


class BilibiliConnector(BaseConnector):
    """Harvests Bilibili favorite folders & watch-later with circuit breaker and safe batch unfav."""

    capabilities = ConnectorCapabilities(
        connector_id="bilibili",
        display_name="Bilibili Favorites & Watch Later",
        supports_export=True,
        supports_fetch=False,
        cleanup_mode=CleanupMode.AUTO,
        supports_whitelist_folders=True,
        requires_auth=True,
        risk_level="medium",
    )

    def _cfg(self, ctx: RunContext) -> dict[str, Any]:
        merged = ctx.config.get_connector_config(self.capabilities.connector_id)
        merged.update(self.connector_config)
        return merged

    def _record_to_item(
        self,
        rec: dict[str, Any],
        folder_name: str,
        media_id: str = "",
        is_watch_later: bool = False,
    ) -> CanonicalItem:
        bvid = str(rec.get("bvid") or rec.get("bv_id") or "").strip()
        aid = str(rec.get("id") or rec.get("aid") or "").strip()
        native_id = bvid or f"av{aid}"
        url = (
            f"https://www.bilibili.com/video/{bvid}"
            if bvid
            else f"https://www.bilibili.com/video/av{aid}"
        )
        title = str(rec.get("title") or native_id).strip()
        intro = str(rec.get("intro") or rec.get("desc") or "").strip()
        upper = rec.get("upper") or rec.get("owner") or {}
        author = str(upper.get("name") or rec.get("author") or "").strip() if isinstance(upper, dict) else str(upper)

        attr = int(rec.get("attr") or 0)
        is_deleted = bool(rec.get("is_deleted_upstream")) or attr == 9 or title == "已失效视频"
        res_type = int(rec.get("type") or 2)
        outbound = extract_urls_from_text(intro)

        return CanonicalItem(
            id=f"{self.capabilities.connector_id}:{native_id}",
            connector=self.capabilities.connector_id,
            platform_item_id=native_id,
            url=url,
            canonical_url=normalize_url(url),
            title=title,
            author=author,
            excerpt=intro[:240],
            media_type=MediaType.VIDEO,
            source_folder=folder_name or ("Watch Later" if is_watch_later else "Default"),
            tags_raw=[str(t) for t in (rec.get("tags") or []) if str(t).strip()],
            outbound_urls=outbound,
            created_at=_ts_to_dt(rec.get("pubtime") or rec.get("pubdate")),
            captured_at=_ts_to_dt(rec.get("fav_time") or rec.get("add_at")),
            is_deleted_upstream=is_deleted,
            raw_meta={
                "aid": aid,
                "bvid": bvid,
                "resource_type": res_type,
                "media_id": str(media_id or rec.get("media_id") or ""),
                "is_watch_later": is_watch_later,
                "duration": rec.get("duration", 0),
                "transcript_markdown": rec.get("transcript_markdown", ""),
            },
        )

    async def export_items(self, ctx: RunContext) -> list[CanonicalItem]:
        cfg = self._cfg(ctx)
        export_file = str(cfg.get("export_file") or "").strip()
        if export_file:
            p = Path(export_file).expanduser().resolve()
            data = json.loads(p.read_text(encoding="utf-8"))
            items: list[CanonicalItem] = []
            if isinstance(data, dict) and "folders" in data:
                for folder in data.get("folders", []):
                    fname = str(folder.get("title") or folder.get("name") or "Default")
                    mid = str(folder.get("id") or folder.get("media_id") or "")
                    for media in folder.get("medias", folder.get("items", [])):
                        if isinstance(media, dict):
                            items.append(self._record_to_item(media, fname, media_id=mid))
                for wl in data.get("watch_later", []):
                    if isinstance(wl, dict):
                        items.append(self._record_to_item(wl, "Watch Later", is_watch_later=True))
                return items
            records = data if isinstance(data, list) else data.get("items", [])
            return [
                self._record_to_item(
                    r,
                    str(r.get("folder") or r.get("source_folder") or "Default"),
                    media_id=str(r.get("media_id") or ""),
                )
                for r in records
                if isinstance(r, dict)
            ]

        cookies = _load_cookies(cfg)
        up_mid = str(cfg.get("uid") or cookies.get("DedeUserID") or "").strip()
        if not up_mid and ctx.http_transport is None:
            return []

        interval = float(cfg.get("request_interval_sec", 0.8))
        client_kwargs: dict[str, Any] = {
            "base_url": str(cfg.get("api_base_url") or "https://api.bilibili.com"),
            "headers": {
                "User-Agent": "Mozilla/5.0 (compatible; StashZero/0.1)",
                "Referer": "https://www.bilibili.com/",
            },
            "cookies": cookies,
            "timeout": httpx.Timeout(15.0),
        }
        if ctx.http_transport is not None:
            client_kwargs["transport"] = ctx.http_transport

        items = []
        async with httpx.AsyncClient(**client_kwargs) as client:
            resp = await client.get(
                "/x/v3/fav/folder/created/list-all", params={"up_mid": up_mid or "1"}
            )
            folder_data = _check_bilibili_response(resp)
            folders = (folder_data.get("data") or {}).get("list") or []

            for folder in folders:
                media_id = str(folder.get("id") or "")
                folder_title = str(folder.get("title") or "Default")
                pn = 1
                while True:
                    r_page = await client.get(
                        "/x/v3/fav/resource/list",
                        params={"media_id": media_id, "pn": pn, "ps": 20, "platform": "web"},
                    )
                    page_json = _check_bilibili_response(r_page)
                    pdata = page_json.get("data") or {}
                    medias = pdata.get("medias") or []
                    for media in medias:
                        if isinstance(media, dict):
                            items.append(
                                self._record_to_item(media, folder_title, media_id=media_id)
                            )
                    if not pdata.get("has_more") or not medias:
                        break
                    pn += 1
                    if interval > 0 and ctx.http_transport is None:
                        await asyncio.sleep(interval)

            if cfg.get("include_watch_later", False):
                r_wl = await client.get("/x/v2/history/toview")
                wl_json = _check_bilibili_response(r_wl)
                for rec in (wl_json.get("data") or {}).get("list") or []:
                    if isinstance(rec, dict):
                        items.append(self._record_to_item(rec, "Watch Later", is_watch_later=True))

        return items

    async def cleanup(
        self,
        verified_items: list[CanonicalItem],
        ctx: RunContext,
        dry_run: bool = True,
    ) -> CleanupReport:
        cfg = self._cfg(ctx)
        actions: list[CleanupActionRecord] = []

        if dry_run:
            for item in verified_items:
                actions.append(
                    CleanupActionRecord(
                        item_id=item.id,
                        connector=self.capabilities.connector_id,
                        platform_item_id=item.platform_item_id,
                        title=item.title,
                        source_folder=item.source_folder,
                        url=item.canonical_url or item.url,
                        status="would_clean",
                        reason=f"DRY-RUN: would batch-unfav from folder '{item.source_folder}'",
                    )
                )
            return CleanupReport(
                connector=self.capabilities.connector_id,
                cleanup_mode=self.capabilities.cleanup_mode,
                dry_run=True,
                would_clean_count=len(verified_items),
                actions=actions,
            )

        cookies = _load_cookies(cfg)
        csrf = cookies.get("bili_jct", "")
        if not csrf and ctx.http_transport is None:
            return CleanupReport(
                connector=self.capabilities.connector_id,
                cleanup_mode=self.capabilities.cleanup_mode,
                dry_run=False,
                failed_count=len(verified_items),
                warnings=["Missing Bilibili cookie `bili_jct` (CSRF token); cannot execute live unfav."],
                actions=[
                    CleanupActionRecord(
                        item_id=it.id,
                        connector=self.capabilities.connector_id,
                        platform_item_id=it.platform_item_id,
                        title=it.title,
                        source_folder=it.source_folder,
                        url=it.canonical_url or it.url,
                        status="failed",
                        reason="Missing bili_jct cookie",
                    )
                    for it in verified_items
                ],
            )

        interval = float(cfg.get("request_interval_sec", 0.8))
        client_kwargs: dict[str, Any] = {
            "base_url": str(cfg.get("api_base_url") or "https://api.bilibili.com"),
            "headers": {
                "User-Agent": "Mozilla/5.0 (compatible; StashZero/0.1)",
                "Referer": "https://www.bilibili.com/",
            },
            "cookies": cookies,
            "timeout": httpx.Timeout(15.0),
        }
        if ctx.http_transport is not None:
            client_kwargs["transport"] = ctx.http_transport

        by_folder: dict[str, list[CanonicalItem]] = {}
        watch_later_items: list[CanonicalItem] = []
        for it in verified_items:
            if it.raw_meta.get("is_watch_later"):
                watch_later_items.append(it)
            else:
                mid = str(it.raw_meta.get("media_id") or "")
                by_folder.setdefault(mid, []).append(it)

        cleaned = 0
        failed = 0
        warnings: list[str] = []

        async with httpx.AsyncClient(**client_kwargs) as client:
            for media_id, group in by_folder.items():
                if not media_id:
                    for it in group:
                        failed += 1
                        actions.append(
                            CleanupActionRecord(
                                item_id=it.id,
                                connector=self.capabilities.connector_id,
                                platform_item_id=it.platform_item_id,
                                title=it.title,
                                source_folder=it.source_folder,
                                url=it.canonical_url or it.url,
                                status="failed",
                                reason="Missing Bilibili folder media_id in metadata",
                            )
                        )
                    continue

                # Batch in groups of 20 to respect platform limits
                for i in range(0, len(group), 20):
                    batch = group[i : i + 20]
                    resources = ",".join(
                        f"{it.raw_meta.get('aid') or it.platform_item_id}:{it.raw_meta.get('resource_type', 2)}"
                        for it in batch
                    )
                    try:
                        resp = await client.post(
                            "/x/v3/fav/resource/batch-del",
                            data={
                                "resources": resources,
                                "media_id": media_id,
                                "platform": "web",
                                "csrf": csrf or "test-csrf",
                            },
                        )
                        _check_bilibili_response(resp)
                        for it in batch:
                            cleaned += 1
                            actions.append(
                                CleanupActionRecord(
                                    item_id=it.id,
                                    connector=self.capabilities.connector_id,
                                    platform_item_id=it.platform_item_id,
                                    title=it.title,
                                    source_folder=it.source_folder,
                                    url=it.canonical_url or it.url,
                                    status="cleaned",
                                    reason=f"Batch unfavorited from media_id={media_id}",
                                )
                            )
                    except BilibiliRiskControlError as exc:
                        warnings.append(str(exc))
                        for it in batch:
                            failed += 1
                            actions.append(
                                CleanupActionRecord(
                                    item_id=it.id,
                                    connector=self.capabilities.connector_id,
                                    platform_item_id=it.platform_item_id,
                                    title=it.title,
                                    source_folder=it.source_folder,
                                    url=it.canonical_url or it.url,
                                    status="failed",
                                    reason=str(exc),
                                )
                            )
                        # Circuit breaker: stop ALL further requests immediately!
                        return CleanupReport(
                            connector=self.capabilities.connector_id,
                            cleanup_mode=self.capabilities.cleanup_mode,
                            dry_run=False,
                            cleaned_count=cleaned,
                            failed_count=failed,
                            actions=actions,
                            warnings=warnings,
                        )
                    except Exception as exc:  # noqa: BLE001
                        for it in batch:
                            failed += 1
                            actions.append(
                                CleanupActionRecord(
                                    item_id=it.id,
                                    connector=self.capabilities.connector_id,
                                    platform_item_id=it.platform_item_id,
                                    title=it.title,
                                    source_folder=it.source_folder,
                                    url=it.canonical_url or it.url,
                                    status="failed",
                                    reason=str(exc),
                                )
                            )
                    if interval > 0 and ctx.http_transport is None:
                        await asyncio.sleep(interval)

            for it in watch_later_items:
                try:
                    resp = await client.post(
                        "/x/v2/history/toview/del",
                        data={"aid": it.raw_meta.get("aid", ""), "csrf": csrf or "test-csrf"},
                    )
                    _check_bilibili_response(resp)
                    cleaned += 1
                    actions.append(
                        CleanupActionRecord(
                            item_id=it.id,
                            connector=self.capabilities.connector_id,
                            platform_item_id=it.platform_item_id,
                            title=it.title,
                            source_folder=it.source_folder,
                            url=it.canonical_url or it.url,
                            status="cleaned",
                            reason="Removed from Bilibili Watch Later",
                        )
                    )
                except Exception as exc:  # noqa: BLE001
                    failed += 1
                    actions.append(
                        CleanupActionRecord(
                            item_id=it.id,
                            connector=self.capabilities.connector_id,
                            platform_item_id=it.platform_item_id,
                            title=it.title,
                            source_folder=it.source_folder,
                            url=it.canonical_url or it.url,
                            status="failed",
                            reason=str(exc),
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
