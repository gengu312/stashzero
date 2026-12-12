"""Hard verification gate that must pass before any inbox cleanup is permitted."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from stashzero.core.models import (
    CanonicalItem,
    ExtractedAsset,
    MediaType,
    ReviewDecision,
    Tier,
    VerificationRecord,
    WriteResult,
)
from stashzero.core.state import RunContext

if TYPE_CHECKING:
    from stashzero.sinks.base import BaseSink


def is_valid_image_file(path: Path) -> tuple[bool, str]:
    """Verify an image file exists, is non-empty, and starts with valid image magic bytes."""
    if not path.exists() or not path.is_file():
        return False, f"attachment_missing:{path}"
    size = path.stat().st_size
    if size == 0:
        return False, f"attachment_empty:{path}"
    header = path.read_bytes()[:64]
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return True, "png"
    if header.startswith(b"\xff\xd8\xff"):
        return True, "jpeg"
    if header.startswith((b"GIF87a", b"GIF89a")):
        return True, "gif"
    if header.startswith(b"RIFF") and header[8:12] == b"WEBP":
        return True, "webp"
    if header.startswith(b"BM"):
        return True, "bmp"
    if len(header) >= 12 and header[4:8] == b"ftyp":
        return True, "heif_or_avif"
    stripped = header.lstrip()
    if stripped.startswith((b"<svg", b"<?xml")) and b"<svg" in path.read_bytes()[:512].lower():
        return True, "svg"
    return False, f"invalid_image_header:{path}"


def detect_anti_bot_signature(text: str, signatures: list[str]) -> str | None:
    """Return the matched anti-bot/login-wall signature if detected in content, else None."""
    if not text:
        return None
    lowered = text.lower()
    for sig in signatures:
        if sig.lower() in lowered:
            return sig
    return None


def verify_run(
    items: list[CanonicalItem],
    decisions: list[ReviewDecision],
    writes: list[WriteResult],
    assets: list[ExtractedAsset],
    sinks: dict[str, BaseSink],
    ctx: RunContext,
) -> list[VerificationRecord]:
    """Verify every item in decisions against hard safety, integrity, and anti-bot checks."""
    item_map = {it.id: it for it in items}
    asset_map = {a.item_id: a for a in assets}
    writes_by_item: dict[str, list[WriteResult]] = {}
    for w in writes:
        writes_by_item.setdefault(w.item_id, []).append(w)

    snapshot_ok = ctx.state.has_valid_snapshot(ctx.run_id)
    signatures = ctx.config.verifier.anti_bot_signatures
    records: list[VerificationRecord] = []

    for decision in decisions:
        item = item_map.get(decision.item_id)
        item_writes = writes_by_item.get(decision.item_id, [])
        asset = asset_map.get(decision.item_id)

        if not decision.approved:
            records.append(
                VerificationRecord(
                    item_id=decision.item_id,
                    sink_id="gate",
                    tier=decision.tier,
                    verified=False,
                    checks_passed=[],
                    failures=["decision_not_approved"],
                )
            )
            continue

        if not snapshot_ok:
            records.append(
                VerificationRecord(
                    item_id=decision.item_id,
                    sink_id="gate",
                    tier=decision.tier,
                    verified=False,
                    checks_passed=[],
                    failures=["raw_snapshot_backup_missing"],
                )
            )
            continue

        # Tier D (Discard): verified solely by snapshot backup + explicit user approval
        if decision.tier == Tier.D:
            records.append(
                VerificationRecord(
                    item_id=decision.item_id,
                    sink_id="discard",
                    tier=Tier.D,
                    verified=True,
                    checks_passed=["raw_snapshot_backup_exists", "decision_approved"],
                    failures=[],
                )
            )
            continue

        # Tier C (Archive): may be metadata-only (if no sinks written) or written to archive sink
        if decision.tier == Tier.C and not item_writes:
            records.append(
                VerificationRecord(
                    item_id=decision.item_id,
                    sink_id="archive_snapshot",
                    tier=Tier.C,
                    verified=True,
                    checks_passed=["raw_snapshot_backup_exists", "decision_approved"],
                    failures=[],
                )
            )
            continue

        # Tiers A, B, and written C require verified sink outputs
        if not item_writes:
            records.append(
                VerificationRecord(
                    item_id=decision.item_id,
                    sink_id="missing",
                    tier=decision.tier,
                    verified=False,
                    checks_passed=["raw_snapshot_backup_exists"],
                    failures=["no_sink_write_result"],
                )
            )
            continue

        for wr in item_writes:
            checks_passed = ["raw_snapshot_backup_exists", "decision_approved"]
            failures: list[str] = []

            sink = sinks.get(wr.sink_id)
            if sink is None:
                failures.append(f"unknown_sink:{wr.sink_id}")
            else:
                sink_rec = sink.verify_written(wr, ctx)
                checks_passed.extend(sink_rec.checks_passed)
                failures.extend(sink_rec.failures)

            # Local filesystem body & anti-bot checks (when target_path is a file on disk)
            written_text = ""
            if wr.target_path and Path(wr.target_path).exists() and Path(wr.target_path).is_file():
                written_text = Path(wr.target_path).read_text(encoding="utf-8", errors="ignore")
                min_bytes = (
                    ctx.config.verifier.min_rollup_markdown_bytes
                    if wr.is_rollup
                    else ctx.config.verifier.min_markdown_bytes
                )
                if len(written_text.encode("utf-8")) < min_bytes:
                    failures.append(
                        f"content_too_small:{len(written_text.encode('utf-8'))}<{min_bytes}"
                    )
                else:
                    checks_passed.append("min_size_ok")

                matched_sig = detect_anti_bot_signature(written_text, signatures)
                if matched_sig:
                    failures.append(f"anti_bot_or_login_wall_detected:{matched_sig}")
                else:
                    checks_passed.append("no_anti_bot_signature")

            # Also check extracted body directly (catches non-file sinks like Notion/JSON)
            if asset and asset.body_markdown:
                matched_asset_sig = detect_anti_bot_signature(asset.body_markdown, signatures)
                if matched_asset_sig:
                    failures.append(f"extracted_anti_bot_detected:{matched_asset_sig}")

            # Verify source note if separate
            source_text = ""
            if wr.source_path:
                sp = Path(wr.source_path)
                if not sp.exists() or sp.stat().st_size == 0:
                    failures.append(f"source_note_missing_or_empty:{wr.source_path}")
                else:
                    source_text = sp.read_text(encoding="utf-8", errors="ignore")
                    checks_passed.append("source_note_exists")
                    matched_src = detect_anti_bot_signature(source_text, signatures)
                    if matched_src:
                        failures.append(f"source_anti_bot_detected:{matched_src}")

            # Verify every localized attachment image exists & has valid image header
            for att_path_str in wr.attachment_paths:
                ok_img, detail = is_valid_image_file(Path(att_path_str))
                if ok_img:
                    checks_passed.append(f"attachment_valid:{Path(att_path_str).name}")
                else:
                    failures.append(detail)

            # Tier A video requires non-empty transcript unless user marked metadata_only
            if (
                decision.tier == Tier.A
                and item is not None
                and item.media_type == MediaType.VIDEO
                and not decision.metadata_only
            ):
                has_transcript = False
                if wr.transcript_path:
                    tp = Path(wr.transcript_path)
                    if tp.exists() and tp.read_text(encoding="utf-8", errors="ignore").strip():
                        has_transcript = True
                if not has_transcript and asset and asset.transcript_markdown.strip():
                    has_transcript = True
                if not has_transcript and "## Transcript" in (written_text + "\n" + source_text):
                    # Verify section actually has non-empty content after heading
                    combined = written_text + "\n" + source_text
                    idx = combined.find("## Transcript")
                    tail = combined[idx + len("## Transcript") :].strip()
                    if len(tail) > 10:
                        has_transcript = True

                if has_transcript:
                    checks_passed.append("video_transcript_non_empty")
                else:
                    failures.append("tier_a_video_missing_transcript")

            records.append(
                VerificationRecord(
                    item_id=decision.item_id,
                    sink_id=wr.sink_id,
                    tier=decision.tier,
                    verified=len(failures) == 0,
                    checks_passed=list(dict.fromkeys(checks_passed)),
                    failures=list(dict.fromkeys(failures)),
                )
            )

    return records
