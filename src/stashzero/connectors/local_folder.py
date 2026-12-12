"""Generic read-only local-folder connector for user-exported Markdown, JSONL, HTML, and text archives.

SECURITY REDLINE: This connector strictly reads user-prepared plain files only.
It NEVER performs encrypted client decryption, database reverse-engineering, or memory scanning.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from stashzero.connectors.base import BaseConnector, ConnectorCapabilities
from stashzero.core.models import CanonicalItem, CleanupMode, MediaType
from stashzero.core.state import RunContext
from stashzero.core.url_norm import extract_urls_from_text, normalize_url

_FM_RE = re.compile(r"^---\n(.*?)\n---\n?", re.DOTALL)
_H1_RE = re.compile(r"^#\s+(.+)$", re.MULTILINE)
_HTML_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_HTML_TAG_RE = re.compile(r"<[^>]+>")

SUPPORTED_TEXT_EXTS = {".md", ".markdown", ".txt", ".html", ".htm", ".json", ".jsonl"}


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _parse_dt(val: Any) -> datetime | None:
    if not val:
        return None
    if isinstance(val, datetime):
        return val if val.tzinfo else val.replace(tzinfo=UTC)
    try:
        parsed = datetime.fromisoformat(str(val).replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    except ValueError:
        return None


class LocalFolderConnector(BaseConnector):
    """Generic read-only directory connector for exported notes, chat/favorite folders, and archives."""

    capabilities = ConnectorCapabilities(
        connector_id="local-folder",
        display_name="Local Folder (Read-Only Exports)",
        supports_export=True,
        supports_fetch=False,
        cleanup_mode=CleanupMode.WATERMARK_ONLY,
        supports_whitelist_folders=True,
        requires_auth=False,
        risk_level="low",
    )

    def _iter_paths(self, ctx: RunContext) -> list[tuple[Path, Path]]:
        cfg = ctx.config.get_connector_config(self.capabilities.connector_id)
        cfg.update(self.connector_config)
        raw_paths = cfg.get("paths") or cfg.get("path") or []
        if isinstance(raw_paths, (str, Path)):
            raw_paths = [raw_paths]
        recursive = bool(cfg.get("recursive", True))

        found: list[tuple[Path, Path]] = []
        for entry in raw_paths:
            root = Path(str(entry)).expanduser().resolve()
            if not root.exists():
                continue
            if root.is_file():
                found.append((root.parent, root))
                continue
            iterator = root.rglob("*") if recursive else root.glob("*")
            for p in sorted(iterator):
                if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in SUPPORTED_TEXT_EXTS:
                    found.append((root, p))
        return found

    def _item_from_json_record(
        self,
        rec: dict[str, Any],
        root: Path,
        file_path: Path,
        idx: int,
    ) -> CanonicalItem:
        rel_folder = file_path.parent.relative_to(root).as_posix()
        source_folder = str(rec.get("source_folder") or rec.get("folder") or ("" if rel_folder == "." else rel_folder))
        url = str(rec.get("url") or f"local://{file_path.relative_to(root).as_posix()}#{idx}")
        title = str(rec.get("title") or rec.get("name") or f"{file_path.stem}-{idx}").strip()
        body = str(rec.get("body") or rec.get("content") or rec.get("text") or "").strip()
        excerpt = str(rec.get("excerpt") or body[:240]).strip()
        native_id = str(
            rec.get("id")
            or hashlib.sha256(f"{file_path.relative_to(root)}:{idx}:{url}".encode()).hexdigest()[:16]
        )
        outbound = list(rec.get("outbound_urls") or extract_urls_from_text(body))
        tags = [str(t) for t in (rec.get("tags") or []) if str(t).strip()]
        return CanonicalItem(
            id=f"{self.capabilities.connector_id}:{native_id}",
            connector=self.capabilities.connector_id,
            platform_item_id=native_id,
            url=url,
            canonical_url=normalize_url(url),
            title=title,
            author=str(rec.get("author") or ""),
            excerpt=excerpt,
            media_type=MediaType.NOTE if url.startswith("local://") else MediaType.ARTICLE,
            source_folder=source_folder,
            tags_raw=tags,
            outbound_urls=outbound,
            created_at=_parse_dt(rec.get("created_at")),
            captured_at=_parse_dt(rec.get("captured_at")),
            raw_meta={
                "local_path": str(file_path),
                "body_markdown": body,
            },
        )

    def _item_from_text_file(self, root: Path, file_path: Path) -> CanonicalItem:
        rel = file_path.relative_to(root).as_posix()
        rel_folder = file_path.parent.relative_to(root).as_posix()
        source_folder = "" if rel_folder == "." else rel_folder
        raw_text = file_path.read_text(encoding="utf-8", errors="ignore")
        sha = _sha256_file(file_path)

        fm: dict[str, Any] = {}
        body = raw_text
        if file_path.suffix.lower() in {".md", ".markdown"}:
            m = _FM_RE.match(raw_text)
            if m:
                body = raw_text[m.end() :]
                try:
                    loaded = yaml.safe_load(m.group(1))
                    if isinstance(loaded, dict):
                        fm = loaded
                except yaml.YAMLError:
                    fm = {}

        if file_path.suffix.lower() in {".html", ".htm"}:
            tm = _HTML_TITLE_RE.search(raw_text)
            html_title = tm.group(1).strip() if tm else file_path.stem
            plain = re.sub(r"\s+", " ", _HTML_TAG_RE.sub(" ", raw_text)).strip()
            title = str(fm.get("title") or html_title)
            body_md = plain
        else:
            h1 = _H1_RE.search(body)
            title = str(fm.get("title") or (h1.group(1).strip() if h1 else file_path.stem))
            body_md = body.strip()

        urls = extract_urls_from_text(body_md)
        primary_url = str(fm.get("url") or (urls[0] if len(urls) == 1 and len(body_md) < 300 else f"local://{rel}"))
        tags = fm.get("tags") or []
        if isinstance(tags, str):
            tags = [t.strip() for t in tags.split(",") if t.strip()]

        stat = file_path.stat()
        mtime = datetime.fromtimestamp(stat.st_mtime, tz=UTC)
        native_id = hashlib.sha256(rel.encode("utf-8")).hexdigest()[:16]

        return CanonicalItem(
            id=f"{self.capabilities.connector_id}:{native_id}",
            connector=self.capabilities.connector_id,
            platform_item_id=native_id,
            url=primary_url,
            canonical_url=normalize_url(primary_url),
            title=title,
            author=str(fm.get("author") or ""),
            excerpt=body_md[:240].replace("\n", " ").strip(),
            media_type=MediaType.NOTE if primary_url.startswith("local://") else MediaType.ARTICLE,
            source_folder=str(fm.get("source_folder") or source_folder),
            tags_raw=[str(t) for t in tags if str(t).strip()],
            outbound_urls=urls,
            created_at=_parse_dt(fm.get("created")) or _parse_dt(fm.get("created_at")) or mtime,
            captured_at=_parse_dt(fm.get("captured")) or mtime,
            raw_meta={
                "local_path": str(file_path),
                "sha256": sha,
                "body_markdown": body_md,
            },
        )

    async def export_items(self, ctx: RunContext) -> list[CanonicalItem]:
        items: list[CanonicalItem] = []
        for root, file_path in self._iter_paths(ctx):
            ext = file_path.suffix.lower()
            if ext == ".jsonl":
                for idx, line in enumerate(
                    file_path.read_text(encoding="utf-8", errors="ignore").splitlines(), start=1
                ):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(rec, dict):
                        items.append(self._item_from_json_record(rec, root, file_path, idx))
            elif ext == ".json":
                try:
                    data = json.loads(file_path.read_text(encoding="utf-8", errors="ignore"))
                except json.JSONDecodeError:
                    continue
                records = data if isinstance(data, list) else data.get("items", [data]) if isinstance(data, dict) else []
                for idx, rec in enumerate(records, start=1):
                    if isinstance(rec, dict):
                        items.append(self._item_from_json_record(rec, root, file_path, idx))
            else:
                items.append(self._item_from_text_file(root, file_path))
        return items
