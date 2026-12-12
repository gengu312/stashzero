"""Multi-image post extractor with SHA-256 deduplication and configurable OCR command hook."""

from __future__ import annotations

import hashlib
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from stashzero.core.models import (
    AttachmentAsset,
    CanonicalItem,
    ExtractedAsset,
    MediaType,
    ReviewDecision,
)
from stashzero.core.state import RunContext
from stashzero.core.verifier import is_valid_image_file
from stashzero.extractors.base import BaseExtractor
from stashzero.extractors.video import _format_cmd_template
from stashzero.extractors.web_article import _infer_image_ext


def run_image_cli_hook(template: str, image_path: Path) -> str:
    """Invoke a configured OCR/vision CLI hook safely (placeholders: {image}, {out})."""
    if not template.strip():
        return ""
    with tempfile.TemporaryDirectory(prefix="stashzero_ocr_") as tmp:
        out_file = Path(tmp) / "ocr_out.txt"
        cmd = _format_cmd_template(
            template,
            {"image": str(image_path), "out": str(out_file), "dir": tmp},
        )
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120, check=False)
        if out_file.exists():
            txt = out_file.read_text(encoding="utf-8", errors="ignore").strip()
            if txt:
                return txt
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    return ""


class ImagePostExtractor(BaseExtractor):
    """Localizes multi-image social posts, deduplicates images by SHA-256, and optionally runs OCR."""

    extractor_id = "image_post"
    display_name = "Image Post (Localizer + Hash Dedup + OCR Hook)"
    priority = 25

    def can_handle(self, item: CanonicalItem) -> bool:
        if item.media_type == MediaType.IMAGE_POST:
            return True
        images = item.raw_meta.get("images")
        return isinstance(images, list) and len(images) > 0

    async def extract(
        self,
        item: CanonicalItem,
        decision: ReviewDecision,
        ctx: RunContext,
    ) -> ExtractedAsset:
        cfg = ctx.config.extractors.image_post
        raw_images = item.raw_meta.get("images") or []
        month_bucket = datetime.now(UTC).strftime("%Y-%m")
        dest_dir = ctx.staging_attachments_dir / month_bucket
        dest_dir.mkdir(parents=True, exist_ok=True)

        attachments: list[AttachmentAsset] = []
        ocr_chunks: list[str] = []
        warnings: list[str] = []
        seen_hashes: set[str] = set()

        client_kwargs: dict[str, Any] = {
            "timeout": httpx.Timeout(20.0),
            "follow_redirects": True,
            "headers": {"User-Agent": "StashZero/0.1 (Image Post Extractor)"},
        }
        if ctx.http_transport is not None:
            client_kwargs["transport"] = ctx.http_transport

        async with httpx.AsyncClient(**client_kwargs) as client:
            for idx, entry in enumerate(raw_images, start=1):
                src = str(entry).strip()
                if not src:
                    continue
                data: bytes | None = None
                ctype = ""
                if src.startswith(("http://", "https://")):
                    try:
                        resp = await client.get(src)
                        if resp.status_code >= 400:
                            warnings.append(f"image_http_{resp.status_code}:{src}")
                            continue
                        data = resp.content
                        ctype = resp.headers.get("content-type", "")
                    except httpx.HTTPError as exc:
                        warnings.append(f"image_download_failed:{src}:{exc}")
                        continue
                else:
                    local_src = Path(src).expanduser()
                    if local_src.exists() and local_src.is_file():
                        data = local_src.read_bytes()
                    else:
                        warnings.append(f"local_image_missing:{src}")
                        continue

                if not data:
                    continue
                sha = hashlib.sha256(data).hexdigest()
                if sha in seen_hashes:
                    continue  # Content-hash deduplication
                seen_hashes.add(sha)

                ext = _infer_image_ext(src, ctype, data)
                dest = dest_dir / f"{sha[:16]}{ext}"
                dest.write_bytes(data)
                ok_img, reason = is_valid_image_file(dest)
                if not ok_img:
                    dest.unlink(missing_ok=True)
                    warnings.append(f"invalid_image:{src}:{reason}")
                    continue

                att = AttachmentAsset(
                    local_path=str(dest),
                    source_url=src,
                    sha256=sha,
                    mime_type=ctype.split(";")[0].strip(),
                    kind="image",
                    caption=f"Image {idx}",
                )
                attachments.append(att)

                if cfg.ocr_command.strip():
                    ocr = run_image_cli_hook(cfg.ocr_command, dest)
                    if ocr:
                        ocr_chunks.append(f"### Image {idx}\n\n{ocr}")

        body_parts = [f"# {item.title}", ""]
        if item.author:
            body_parts.append(f"- **Author**: {item.author}")
        body_parts.append(f"- **URL**: {item.canonical_url or item.url}")
        if item.raw_meta.get("body_markdown"):
            body_parts.extend(["", str(item.raw_meta["body_markdown"]).strip()])
        elif item.excerpt:
            body_parts.extend(["", item.excerpt])
        body_md = "\n".join(body_parts).strip()

        ocr_text = "\n\n".join(ocr_chunks).strip()
        digest = hashlib.sha256((body_md + "\n" + ocr_text).encode("utf-8")).hexdigest()
        return ExtractedAsset(
            item_id=item.id,
            extractor_id=self.extractor_id,
            body_markdown=body_md,
            summary_markdown=decision.summary or item.excerpt,
            attachments=attachments,
            ocr_text=ocr_text,
            content_sha256=digest,
            warnings=warnings,
        )
