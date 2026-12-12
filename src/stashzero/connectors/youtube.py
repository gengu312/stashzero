"""YouTube Watch Later & playlist connector (JSON export or yt-dlp --flat-playlist)."""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from stashzero.connectors.base import BaseConnector, ConnectorCapabilities
from stashzero.core.models import CanonicalItem, CleanupMode, MediaType
from stashzero.core.state import RunContext
from stashzero.core.url_norm import normalize_url


def _parse_upload_date(val: str | None) -> datetime | None:
    if not val:
        return None
    s = str(val).strip()
    if len(s) == 8 and s.isdigit():
        try:
            return datetime.strptime(s, "%Y%m%d").replace(tzinfo=UTC)
        except ValueError:
            return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


class YouTubeConnector(BaseConnector):
    """Harvests YouTube Watch Later or playlists via local JSON export or yt-dlp --flat-playlist."""

    capabilities = ConnectorCapabilities(
        connector_id="youtube",
        display_name="YouTube Watch Later & Playlists",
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

    def _run_ytdlp(self, cmd: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=180, check=False)

    def _entry_to_item(self, rec: dict[str, Any], playlist_title: str) -> CanonicalItem | None:
        vid = str(rec.get("id") or rec.get("video_id") or "").strip()
        url = str(rec.get("webpage_url") or rec.get("url") or "").strip()
        if not vid and not url:
            return None
        if not url or (not url.startswith(("http://", "https://")) and vid):
            url = f"https://www.youtube.com/watch?v={vid}"
        if not vid:
            vid = url.split("v=")[-1].split("&")[0]

        title = str(rec.get("title") or vid).strip()
        is_deleted = title.lower() in {"[deleted video]", "[private video]", "deleted video", "private video"}
        author = str(rec.get("uploader") or rec.get("channel") or rec.get("author") or "").strip()
        desc = str(rec.get("description") or rec.get("excerpt") or "").strip()
        folder = str(rec.get("playlist_title") or rec.get("source_folder") or playlist_title or "Watch Later")

        return CanonicalItem(
            id=f"{self.capabilities.connector_id}:{vid}",
            connector=self.capabilities.connector_id,
            platform_item_id=vid,
            url=url,
            canonical_url=normalize_url(url),
            title=title,
            author=author,
            excerpt=desc[:240],
            media_type=MediaType.VIDEO,
            source_folder=folder,
            tags_raw=[str(t) for t in (rec.get("tags") or []) if str(t).strip()],
            created_at=_parse_upload_date(rec.get("upload_date") or rec.get("created_at")),
            is_deleted_upstream=is_deleted,
            raw_meta={
                "duration": rec.get("duration"),
                "channel_url": rec.get("channel_url") or "",
                "transcript_markdown": rec.get("transcript_markdown", ""),
            },
        )

    async def export_items(self, ctx: RunContext) -> list[CanonicalItem]:
        cfg = self._cfg(ctx)
        items: list[CanonicalItem] = []

        export_file = str(cfg.get("export_file") or "").strip()
        if export_file:
            p = Path(export_file).expanduser().resolve()
            if p.exists():
                data = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(data, dict) and "entries" in data:
                    pl_title = str(data.get("title") or "YouTube Playlist")
                    for entry in data.get("entries") or []:
                        if isinstance(entry, dict):
                            it = self._entry_to_item(entry, pl_title)
                            if it:
                                items.append(it)
                else:
                    recs = data if isinstance(data, list) else data.get("items", [])
                    for rec in recs:
                        if isinstance(rec, dict):
                            it = self._entry_to_item(rec, "Watch Later")
                            if it:
                                items.append(it)
                return items

        playlist_urls = [str(u).strip() for u in (cfg.get("playlist_urls") or []) if str(u).strip()]
        if not playlist_urls:
            return []

        ytdlp = str(cfg.get("ytdlp_command") or ctx.config.extractors.video.ytdlp_command or "yt-dlp")
        if not shutil.which(ytdlp) and not ctx.extra.get("mock_ytdlp"):
            return []

        cookie_file = str(cfg.get("cookie_file") or "").strip()
        for pl_url in playlist_urls:
            cmd = [ytdlp, "--flat-playlist", "--dump-single-json"]
            if cookie_file:
                cmd.extend(["--cookies", str(Path(cookie_file).expanduser().resolve())])
            cmd.append(pl_url)
            proc = self._run_ytdlp(cmd)
            if proc.returncode != 0 or not proc.stdout.strip():
                continue
            try:
                data = json.loads(proc.stdout)
            except json.JSONDecodeError:
                continue
            pl_title = str(data.get("title") or "YouTube Playlist")
            for entry in data.get("entries") or []:
                if isinstance(entry, dict):
                    it = self._entry_to_item(entry, pl_title)
                    if it:
                        items.append(it)

        return items
