"""Browser bookmarks connector supporting Netscape HTML and Chromium JSON with backup-before-prune."""

from __future__ import annotations

import hashlib
import json
import shutil
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from stashzero.connectors.base import BaseConnector, ConnectorCapabilities
from stashzero.core.models import (
    CanonicalItem,
    CleanupActionRecord,
    CleanupMode,
    CleanupReport,
    MediaType,
)
from stashzero.core.state import RunContext
from stashzero.core.url_norm import extract_github_repo, normalize_url

_CHROME_EPOCH = datetime(1601, 1, 1, tzinfo=UTC)


def _chrome_ts_to_dt(val: str | int | None) -> datetime | None:
    if not val:
        return None
    try:
        us = int(val)
        if us <= 0:
            return None
        return _CHROME_EPOCH + timedelta(microseconds=us)
    except (ValueError, OverflowError):
        return None


def _unix_ts_to_dt(val: str | int | None) -> datetime | None:
    if not val:
        return None
    try:
        sec = int(val)
        if sec <= 0:
            return None
        return datetime.fromtimestamp(sec, tz=UTC)
    except (ValueError, OverflowError, OSError):
        return None


class _NetscapeBookmarkParser(HTMLParser):
    """Minimal, resilient Netscape Bookmark HTML parser preserving nested folder paths."""

    def __init__(self) -> None:
        super().__init__()
        self.folder_stack: list[str] = []
        self._in_h3 = False
        self._in_a = False
        self._current_text: list[str] = []
        self._current_attrs: dict[str, str] = {}
        self._pending_folder: str | None = None
        self.entries: list[dict[str, Any]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if t == "h3":
            self._in_h3 = True
            self._current_text = []
        elif t == "dl":
            if self._pending_folder is not None:
                self.folder_stack.append(self._pending_folder)
                self._pending_folder = None
        elif t == "a":
            self._in_a = True
            self._current_attrs = attr_map
            self._current_text = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "h3" and self._in_h3:
            self._in_h3 = False
            name = "".join(self._current_text).strip()
            self._pending_folder = name
        elif t == "dl":
            if self.folder_stack:
                self.folder_stack.pop()
        elif t == "a" and self._in_a:
            self._in_a = False
            title = "".join(self._current_text).strip()
            href = self._current_attrs.get("href", "").strip()
            if href and href.startswith(("http://", "https://")):
                self.entries.append(
                    {
                        "title": title or href,
                        "url": href,
                        "folder": "/".join(self.folder_stack),
                        "add_date": self._current_attrs.get("add_date", ""),
                        "tags": [
                            x.strip()
                            for x in self._current_attrs.get("tags", "").split(",")
                            if x.strip()
                        ],
                    }
                )

    def handle_data(self, data: str) -> None:
        if self._in_h3 or self._in_a:
            self._current_text.append(data)


def _walk_chromium_node(
    node: dict[str, Any],
    folder_path: list[str],
    out: list[dict[str, Any]],
) -> None:
    node_type = node.get("type")
    if node_type == "url":
        url = str(node.get("url") or "").strip()
        if url.startswith(("http://", "https://")):
            out.append(
                {
                    "id": str(node.get("id") or ""),
                    "title": str(node.get("name") or url).strip(),
                    "url": url,
                    "folder": "/".join(folder_path),
                    "date_added": node.get("date_added"),
                }
            )
    elif node_type == "folder" or "children" in node:
        name = str(node.get("name") or "").strip()
        next_path = [*folder_path, name] if name else folder_path
        for child in node.get("children", []):
            if isinstance(child, dict):
                _walk_chromium_node(child, next_path, out)


def _prune_chromium_tree(node: dict[str, Any], target_canonical_urls: set[str]) -> int:
    """Recursively prune matching bookmark URLs from a Chromium Bookmarks JSON dict."""
    children = node.get("children")
    if not isinstance(children, list):
        return 0
    removed = 0
    kept: list[dict[str, Any]] = []
    for child in children:
        if not isinstance(child, dict):
            kept.append(child)
            continue
        if child.get("type") == "url":
            url = str(child.get("url") or "")
            if normalize_url(url) in target_canonical_urls:
                removed += 1
                continue
        else:
            removed += _prune_chromium_tree(child, target_canonical_urls)
        kept.append(child)
    node["children"] = kept
    return removed


class BrowserBookmarksConnector(BaseConnector):
    """Imports Netscape HTML and Chromium Bookmarks JSON and safely backs up before pruning."""

    capabilities = ConnectorCapabilities(
        connector_id="browser-bookmarks",
        display_name="Browser Bookmarks (HTML / Chromium JSON)",
        supports_export=True,
        supports_fetch=False,
        cleanup_mode=CleanupMode.AUTO,
        supports_whitelist_folders=True,
        requires_auth=False,
        risk_level="low",
    )

    def _source_files(self, ctx: RunContext) -> list[Path]:
        cfg = ctx.config.get_connector_config(self.capabilities.connector_id)
        cfg.update(self.connector_config)
        raw = cfg.get("files") or cfg.get("file") or []
        if isinstance(raw, (str, Path)):
            raw = [raw]
        return [Path(str(p)).expanduser().resolve() for p in raw if str(p).strip()]

    async def export_items(self, ctx: RunContext) -> list[CanonicalItem]:
        items: list[CanonicalItem] = []
        for path in self._source_files(ctx):
            if not path.exists() or not path.is_file():
                continue
            raw_text = path.read_text(encoding="utf-8", errors="ignore")
            stripped = raw_text.lstrip()

            if path.suffix.lower() == ".json" or stripped.startswith("{"):
                data = json.loads(raw_text)
                roots = data.get("roots", {}) if isinstance(data, dict) else {}
                entries: list[dict[str, Any]] = []
                for _root_key, root_node in roots.items():
                    if isinstance(root_node, dict):
                        _walk_chromium_node(root_node, [], entries)
                for entry in entries:
                    url = entry["url"]
                    canon = normalize_url(url)
                    native_id = hashlib.sha256(f"{path.name}:{canon}".encode()).hexdigest()[:16]
                    mtype = MediaType.REPO if extract_github_repo(url) else MediaType.ARTICLE
                    items.append(
                        CanonicalItem(
                            id=f"{self.capabilities.connector_id}:{native_id}",
                            connector=self.capabilities.connector_id,
                            platform_item_id=native_id,
                            url=url,
                            canonical_url=canon,
                            title=entry["title"],
                            excerpt=f"Browser bookmark in folder '{entry['folder']}'",
                            media_type=mtype,
                            source_folder=entry["folder"],
                            captured_at=_chrome_ts_to_dt(entry.get("date_added")),
                            raw_meta={
                                "bookmark_file": str(path),
                                "format": "chromium_json",
                            },
                        )
                    )
            else:
                parser = _NetscapeBookmarkParser()
                parser.feed(raw_text)
                for entry in parser.entries:
                    url = entry["url"]
                    canon = normalize_url(url)
                    native_id = hashlib.sha256(f"{path.name}:{canon}".encode()).hexdigest()[:16]
                    mtype = MediaType.REPO if extract_github_repo(url) else MediaType.ARTICLE
                    items.append(
                        CanonicalItem(
                            id=f"{self.capabilities.connector_id}:{native_id}",
                            connector=self.capabilities.connector_id,
                            platform_item_id=native_id,
                            url=url,
                            canonical_url=canon,
                            title=entry["title"],
                            excerpt=f"Browser bookmark in folder '{entry['folder']}'",
                            media_type=mtype,
                            source_folder=entry["folder"],
                            tags_raw=entry["tags"],
                            captured_at=_unix_ts_to_dt(entry.get("add_date")),
                            raw_meta={
                                "bookmark_file": str(path),
                                "format": "netscape_html",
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
                        reason="DRY-RUN: would backup bookmark file and prune verified URL",
                    )
                )
            return CleanupReport(
                connector=self.capabilities.connector_id,
                cleanup_mode=self.capabilities.cleanup_mode,
                dry_run=True,
                would_clean_count=len(verified_items),
                actions=actions,
            )

        by_file: dict[str, list[CanonicalItem]] = {}
        for item in verified_items:
            bf = str(item.raw_meta.get("bookmark_file") or "")
            by_file.setdefault(bf, []).append(item)

        cleaned = 0
        failed = 0
        warnings: list[str] = []

        for file_str, group in by_file.items():
            path = Path(file_str) if file_str else None
            if path is None or not path.exists():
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
                            reason=f"Bookmark file not found: {file_str}",
                        )
                    )
                continue

            # Always create a backup copy in backups/<run_id>/ BEFORE modifying
            backup_copy = ctx.state.backup_dir(ctx.run_id) / f"bookmarks_backup_{path.name}"
            shutil.copy2(path, backup_copy)

            target_urls = {normalize_url(it.canonical_url or it.url) for it in group}
            fmt = str(group[0].raw_meta.get("format") or "")
            if fmt == "chromium_json" or path.suffix.lower() == ".json":
                data = json.loads(path.read_text(encoding="utf-8"))
                roots = data.get("roots", {})
                total_removed = 0
                for root_node in roots.values():
                    if isinstance(root_node, dict):
                        total_removed += _prune_chromium_tree(root_node, target_urls)
                path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                for it in group:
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
                            reason=f"Pruned from {path.name} (backup saved to {backup_copy.name}; {total_removed} entries removed)",
                        )
                    )
            else:
                # Netscape HTML: remove lines whose HREF normalizes into target_urls
                orig_lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
                new_lines: list[str] = []
                for line in orig_lines:
                    low = line.lower()
                    if "<a " in low and "href=" in low:
                        parser = _NetscapeBookmarkParser()
                        parser.feed(line)
                        if parser.entries and normalize_url(parser.entries[0]["url"]) in target_urls:
                            continue
                    new_lines.append(line)
                path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
                for it in group:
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
                            reason=f"Pruned from Netscape HTML {path.name} (backup saved to {backup_copy.name})",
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
