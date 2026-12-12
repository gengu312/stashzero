"""Screenshot extractor: validates/localizes image and invokes configurable OCR / vision hooks."""

from __future__ import annotations

import hashlib
import shutil
from datetime import UTC, datetime
from pathlib import Path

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
from stashzero.extractors.image_post import run_image_cli_hook


class ScreenshotsExtractor(BaseExtractor):
    """Copies local screenshots into staging attachments and runs optional OCR/vision command hooks."""

    extractor_id = "screenshots"
    display_name = "Screenshots (Hash Localizer + OCR/Vision Hook)"
    priority = 22

    def can_handle(self, item: CanonicalItem) -> bool:
        return item.media_type == MediaType.SCREENSHOT or item.connector == "screenshots"

    async def extract(
        self,
        item: CanonicalItem,
        decision: ReviewDecision,
        ctx: RunContext,
    ) -> ExtractedAsset:
        cfg = ctx.config.extractors.screenshots
        local_src = Path(str(item.raw_meta.get("local_path") or "")).expanduser()
        warnings: list[str] = []
        attachments: list[AttachmentAsset] = []
        ocr_text = ""
        vision_text = ""

        if local_src.exists() and local_src.is_file():
            ok_img, reason = is_valid_image_file(local_src)
            if not ok_img:
                warnings.append(f"invalid_screenshot:{reason}")
            else:
                data = local_src.read_bytes()
                sha = hashlib.sha256(data).hexdigest()
                month_bucket = datetime.now(UTC).strftime("%Y-%m")
                dest_dir = ctx.staging_attachments_dir / month_bucket
                dest_dir.mkdir(parents=True, exist_ok=True)
                dest = dest_dir / f"{sha[:16]}{local_src.suffix.lower() or '.png'}"
                shutil.copy2(local_src, dest)
                attachments.append(
                    AttachmentAsset(
                        local_path=str(dest),
                        source_url=item.url,
                        sha256=sha,
                        kind="image",
                        caption=item.title,
                    )
                )
                if cfg.ocr_command.strip():
                    ocr_text = run_image_cli_hook(cfg.ocr_command, dest)
                if cfg.vision_command.strip():
                    vision_text = run_image_cli_hook(cfg.vision_command, dest)
        else:
            warnings.append(f"screenshot_not_found:{local_src}")

        body_parts = [
            f"# {item.title}",
            "",
            f"- **Screenshot Source**: `{item.url}`",
            f"- **Folder**: `{item.source_folder}`",
        ]
        if vision_text:
            body_parts.extend(["", "## Vision Description", "", vision_text])
        elif item.excerpt:
            body_parts.extend(["", item.excerpt])
        body_md = "\n".join(body_parts).strip()

        digest = hashlib.sha256((body_md + "\n" + ocr_text).encode("utf-8")).hexdigest()
        return ExtractedAsset(
            item_id=item.id,
            extractor_id=self.extractor_id,
            body_markdown=body_md,
            summary_markdown=decision.summary or vision_text or item.excerpt,
            attachments=attachments,
            ocr_text=ocr_text,
            content_sha256=digest,
            warnings=warnings,
        )
