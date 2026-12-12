"""Web article extractor: defuddle CLI + graceful Python HTML-to-Markdown fallback + smart image localization."""

from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from stashzero.core.models import (
    AttachmentAsset,
    CanonicalItem,
    ExtractedAsset,
    MediaType,
    ReviewDecision,
)
from stashzero.core.state import RunContext
from stashzero.core.url_norm import extract_github_repo
from stashzero.core.verifier import is_valid_image_file
from stashzero.extractors.base import BaseExtractor

_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")

_IGNORED_IMAGE_PATTERNS = (
    "avatar",
    "favicon",
    "icon",
    "logo",
    "emoji",
    "smiley",
    "badge",
    "shield.io",
    "shields.io",
    "pixel",
    "spacer",
    "tracker",
    "beacon",
    "doubleclick",
    "googlesyndication",
    "adservice",
    "gravatar",
    "1x1",
    ".ico",
)

_VIDEO_HOSTS = {
    "bilibili.com",
    "www.bilibili.com",
    "m.bilibili.com",
    "youtube.com",
    "www.youtube.com",
    "youtu.be",
    "douyin.com",
    "www.douyin.com",
}

_MIME_TO_EXT = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/svg+xml": ".svg",
    "image/bmp": ".bmp",
}


def is_ignored_image_url(url: str) -> bool:
    """Filter out avatars, icons, ads, badges, and tracking pixels."""
    low = (url or "").strip().lower()
    if not low or low.startswith("data:"):
        return True
    return any(pat in low for pat in _IGNORED_IMAGE_PATTERNS)


class _SimpleHtmlToMarkdown(HTMLParser):
    """Lightweight stdlib HTML-to-Markdown fallback when defuddle is unavailable."""

    _SKIP_TAGS = {"script", "style", "noscript", "nav", "footer", "header", "aside", "iframe"}

    def __init__(self, base_url: str) -> None:
        super().__init__()
        self.base_url = base_url
        self._skip_depth = 0
        self._in_title = False
        self._in_pre = False
        self._in_a_href: str | None = None
        self._a_text: list[str] = []
        self.title = ""
        self.chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        amap = {k.lower(): (v or "") for k, v in attrs}
        if t in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return

        if t == "title":
            self._in_title = True
        elif t in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            level = int(t[1])
            self.chunks.append(f"\n\n{'#' * level} ")
        elif t in {"p", "div", "section", "article"}:
            self.chunks.append("\n\n")
        elif t == "br":
            self.chunks.append("\n")
        elif t == "li":
            self.chunks.append("\n- ")
        elif t == "blockquote":
            self.chunks.append("\n> ")
        elif t == "pre":
            self._in_pre = True
            self.chunks.append("\n\n```\n")
        elif t == "code" and not self._in_pre:
            self.chunks.append("`")
        elif t == "a":
            href = amap.get("href", "").strip()
            self._in_a_href = urljoin(self.base_url, href) if href else None
            self._a_text = []
        elif t == "img":
            src = (amap.get("src") or amap.get("data-src") or "").strip()
            alt = amap.get("alt", "").strip()
            if src:
                abs_url = urljoin(self.base_url, src)
                self.chunks.append(f"\n\n![{alt}]({abs_url})\n\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth > 0:
            return

        if t == "title":
            self._in_title = False
        elif t == "pre":
            self._in_pre = False
            self.chunks.append("\n```\n\n")
        elif t == "code" and not self._in_pre:
            self.chunks.append("`")
        elif t == "a":
            text = "".join(self._a_text).strip()
            if self._in_a_href and text:
                self.chunks.append(f"[{text}]({self._in_a_href})")
            elif text:
                self.chunks.append(text)
            self._in_a_href = None
            self._a_text = []

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_title:
            self.title += data.strip()
            return
        if self._in_a_href is not None:
            self._a_text.append(data)
            return
        if self._in_pre:
            self.chunks.append(data)
        else:
            collapsed = re.sub(r"[ \t\r\n]+", " ", data)
            if collapsed:
                self.chunks.append(collapsed)

    def markdown(self) -> str:
        raw = "".join(self.chunks)
        cleaned = re.sub(r"\n{3,}", "\n\n", raw).strip()
        return cleaned


def html_to_markdown(html: str, base_url: str) -> tuple[str, str]:
    """Convert raw HTML to (title, clean_markdown)."""
    parser = _SimpleHtmlToMarkdown(base_url)
    parser.feed(html)
    return parser.title.strip(), parser.markdown()


def _infer_image_ext(url: str, content_type: str, data: bytes) -> str:
    ct = content_type.split(";")[0].strip().lower()
    if ct in _MIME_TO_EXT:
        return _MIME_TO_EXT[ct]
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return ".webp"
    path_ext = Path(urlsplit(url).path).suffix.lower()
    if path_ext in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp"}:
        return path_ext
    return ".png"


class WebArticleExtractor(BaseExtractor):
    """Extracts web articles via defuddle CLI (with Python HTML fallback) and localizes relevant images."""

    extractor_id = "web_article"
    display_name = "Web Article (defuddle + HTML fallback + image localizer)"
    priority = 40

    def can_handle(self, item: CanonicalItem) -> bool:
        url = (item.canonical_url or item.url or "").strip()
        if not url.startswith(("http://", "https://")):
            return False
        if item.raw_meta.get("body_markdown"):
            # Local exports or pre-populated bodies don't need web scraping unless explicitly article with no body
            return False
        if item.media_type in (MediaType.VIDEO, MediaType.REPO, MediaType.SCREENSHOT, MediaType.IMAGE_POST):
            return False
        host = urlsplit(url).netloc.lower()
        if host in _VIDEO_HOSTS:
            return False
        if extract_github_repo(url) is not None:
            return False
        return item.media_type in (MediaType.ARTICLE, MediaType.LINK, MediaType.THREAD)

    def _run_defuddle(self, url: str, command: str, timeout_sec: int) -> str | None:
        if not shutil.which(command):
            return None
        try:
            proc = subprocess.run(
                [command, "parse", url, "--md"],
                capture_output=True,
                text=True,
                timeout=timeout_sec,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return proc.stdout.strip()
        except (subprocess.SubprocessError, OSError):
            return None
        return None

    async def _fetch_markdown(
        self,
        url: str,
        ctx: RunContext,
    ) -> tuple[str, list[str]]:
        cfg = ctx.config.extractors.web_article
        warnings: list[str] = []

        if cfg.use_defuddle and ctx.http_transport is None:
            md = self._run_defuddle(url, cfg.defuddle_command, cfg.timeout_sec)
            if md:
                return md, warnings

        client_kwargs: dict[str, Any] = {
            "timeout": httpx.Timeout(float(cfg.timeout_sec)),
            "follow_redirects": True,
            "headers": {"User-Agent": "StashZero/0.1 (Article Extractor)"},
        }
        if ctx.http_transport is not None:
            client_kwargs["transport"] = ctx.http_transport

        async with httpx.AsyncClient(**client_kwargs) as client:
            resp = await client.get(url)
            if resp.status_code == 429:
                warnings.append("rate_limited_429")
                return "429 Too Many Requests — Access Denied", warnings
            if resp.status_code in (401, 403):
                warnings.append(f"http_{resp.status_code}")
                return f"{resp.status_code} Forbidden — Access Denied", warnings
            resp.raise_for_status()
            ctype = resp.headers.get("content-type", "").lower()
            if "text/markdown" in ctype or "text/plain" in ctype:
                return resp.text.strip(), warnings
            title, body = html_to_markdown(resp.text, str(resp.url))
            if title and not body.startswith("#"):
                body = f"# {title}\n\n{body}"
            return body, warnings

    async def _localize_images(
        self,
        markdown: str,
        base_url: str,
        ctx: RunContext,
    ) -> tuple[str, list[AttachmentAsset], list[str]]:
        cfg = ctx.config.extractors.web_article
        if not cfg.download_images:
            return markdown, [], []

        matches = list(_MD_IMAGE_RE.finditer(markdown))
        if not matches:
            return markdown, [], []

        month_bucket = datetime.now(UTC).strftime("%Y-%m")
        dest_dir = ctx.staging_attachments_dir / month_bucket
        dest_dir.mkdir(parents=True, exist_ok=True)

        client_kwargs: dict[str, Any] = {
            "timeout": httpx.Timeout(float(cfg.timeout_sec)),
            "follow_redirects": True,
            "headers": {"User-Agent": "StashZero/0.1 (Image Localizer)"},
        }
        if ctx.http_transport is not None:
            client_kwargs["transport"] = ctx.http_transport

        attachments: list[AttachmentAsset] = []
        warnings: list[str] = []
        seen_hashes: dict[str, Path] = {}
        rewritten = markdown

        async with httpx.AsyncClient(**client_kwargs) as client:
            for match in matches:
                alt = match.group(1)
                raw_img_url = match.group(2).strip()
                img_url = urljoin(base_url, raw_img_url)
                if is_ignored_image_url(img_url):
                    continue
                try:
                    resp = await client.get(img_url)
                    if resp.status_code >= 400:
                        warnings.append(f"image_http_{resp.status_code}:{img_url}")
                        continue
                    data = resp.content
                    if len(data) < cfg.min_image_bytes:
                        # Skip tiny icons / 1x1 tracking pixels
                        continue
                    sha = hashlib.sha256(data).hexdigest()
                    if sha in seen_hashes:
                        local_path = seen_hashes[sha]
                    else:
                        ext = _infer_image_ext(img_url, resp.headers.get("content-type", ""), data)
                        local_path = dest_dir / f"{sha[:16]}{ext}"
                        local_path.write_bytes(data)
                        ok_img, reason = is_valid_image_file(local_path)
                        if not ok_img:
                            local_path.unlink(missing_ok=True)
                            warnings.append(f"skipped_non_image:{img_url}:{reason}")
                            continue
                        seen_hashes[sha] = local_path
                        attachments.append(
                            AttachmentAsset(
                                local_path=str(local_path),
                                source_url=img_url,
                                sha256=sha,
                                mime_type=resp.headers.get("content-type", "").split(";")[0].strip(),
                                kind="image",
                                caption=alt,
                            )
                        )
                    rewritten = rewritten.replace(raw_img_url, str(local_path))
                except httpx.HTTPError as exc:
                    warnings.append(f"image_download_failed:{img_url}:{exc}")

        return rewritten, attachments, warnings

    async def extract(
        self,
        item: CanonicalItem,
        decision: ReviewDecision,
        ctx: RunContext,
    ) -> ExtractedAsset:
        url = item.canonical_url or item.url
        warnings: list[str] = []
        if ctx.offline and ctx.http_transport is None:
            body_md = (
                f"# {item.title}\n\n"
                f"- **URL**: {url}\n\n"
                f"{decision.summary or item.excerpt or 'Offline metadata archive.'}"
            ).strip()
            digest = hashlib.sha256(body_md.encode("utf-8")).hexdigest()
            return ExtractedAsset(
                item_id=item.id,
                extractor_id=self.extractor_id,
                body_markdown=body_md,
                summary_markdown=decision.summary or item.excerpt,
                content_sha256=digest,
                warnings=["offline_mode_skipped_fetch"],
            )
        try:
            body_md, fetch_warnings = await self._fetch_markdown(url, ctx)
            warnings.extend(fetch_warnings)
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"web_article_fetch_failed:{exc}")
            body_md = f"# {item.title}\n\n{item.excerpt}".strip()

        body_md, attachments, img_warnings = await self._localize_images(body_md, url, ctx)
        warnings.extend(img_warnings)

        digest = hashlib.sha256(body_md.encode("utf-8")).hexdigest()
        return ExtractedAsset(
            item_id=item.id,
            extractor_id=self.extractor_id,
            body_markdown=body_md,
            summary_markdown=decision.summary or item.excerpt,
            attachments=attachments,
            content_sha256=digest,
            warnings=warnings,
        )
