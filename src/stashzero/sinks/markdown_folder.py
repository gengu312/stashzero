"""Portable plain-Markdown sink with zero Obsidian-specific syntax (relative links only)."""

from __future__ import annotations

import hashlib
import os
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from stashzero.config import MarkdownFolderSinkConfig
from stashzero.core.models import (
    ActionItem,
    AttachmentAsset,
    CanonicalItem,
    ExtractedAsset,
    ReviewDecision,
    RollupEntry,
    Tier,
    VerificationRecord,
    WriteResult,
)
from stashzero.core.state import RunContext
from stashzero.sinks.base import BaseSink, SinkCapabilities
from stashzero.sinks.managed_block import (
    parse_checked_item_ids,
    slugify,
    write_managed_markdown,
)
from stashzero.sinks.obsidian import (
    _parse_existing_checklist_lines,
    _parse_existing_rollup_rows,
)


def _short_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]


def _rel_link(from_file: Path, to_file: Path) -> str:
    rel = os.path.relpath(to_file, start=from_file.parent)
    return Path(rel).as_posix()


class MarkdownFolderSink(BaseSink):
    """Writes standard, portable Markdown notes using relative links (works with Git/Logseq/Typora/VS Code)."""

    sink_id = "markdown-folder"
    display_name = "Portable Markdown Folder"
    capabilities = SinkCapabilities(
        sink_id="markdown-folder",
        display_name="Portable Markdown Folder",
        supports_attachments=True,
        supports_rollups=True,
        supports_action_checklist=True,
        supports_managed_blocks=True,
    )

    def _cfg(self, ctx: RunContext) -> MarkdownFolderSinkConfig:
        base = ctx.config.sinks.markdown_folder.model_dump()
        base.update(self.sink_config)
        return MarkdownFolderSinkConfig.model_validate(base)

    def _root(self, ctx: RunContext) -> Path:
        root = Path(self._cfg(ctx).output_dir).expanduser().resolve()
        root.mkdir(parents=True, exist_ok=True)
        return root

    def _copy_attachments(
        self,
        attachments: list[AttachmentAsset],
        root: Path,
        cfg: MarkdownFolderSinkConfig,
    ) -> list[tuple[AttachmentAsset, Path]]:
        month_bucket = datetime.now(UTC).strftime("%Y-%m")
        dest_dir = root / cfg.attachments_dir / month_bucket
        copied: list[tuple[AttachmentAsset, Path]] = []
        for att in attachments:
            src = Path(att.local_path)
            if not src.exists() or not src.is_file():
                continue
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest = dest_dir / src.name
            if src.resolve() != dest.resolve():
                shutil.copy2(src, dest)
            copied.append((att, dest))
        return copied

    def _note_stem(self, item: CanonicalItem) -> str:
        return f"{slugify(item.title)}-{_short_hash(item.id)}"

    def _frontmatter(
        self,
        item: CanonicalItem,
        decision: ReviewDecision,
        status: str,
    ) -> dict[str, Any]:
        tags = list(dict.fromkeys([*decision.tags, *item.tags_raw, decision.topic]))
        return {
            "source": item.connector,
            "url": item.canonical_url or item.url,
            "author": item.author,
            "created": item.created_at.strftime("%Y-%m-%d") if item.created_at else "",
            "captured": item.captured_at.strftime("%Y-%m-%d") if item.captured_at else "",
            "type": item.media_type.value,
            "status": status,
            "tier": decision.tier.value,
            "action": decision.action_status.value,
            "topic": decision.topic,
            "tags": [t for t in tags if t],
            "stashzero_id": item.id,
        }

    def write_item(
        self,
        item: CanonicalItem,
        decision: ReviewDecision,
        asset: ExtractedAsset | None,
        ctx: RunContext,
    ) -> WriteResult:
        cfg = self._cfg(ctx)
        root = self._root(ctx)
        stem = self._note_stem(item)

        copied_atts = self._copy_attachments(list(asset.attachments) if asset else [], root, cfg)
        copied_kfs = self._copy_attachments(list(asset.keyframes) if asset else [], root, cfg)
        attachment_paths = [str(p) for _, p in copied_atts] + [str(p) for _, p in copied_kfs]

        source_path = root / cfg.sources_dir / f"{stem}.md"

        def _build_source_md(target_file: Path) -> str:
            parts = [
                f"# {item.title}",
                "",
                f"- **Source**: [{item.connector}]({item.canonical_url or item.url})",
            ]
            if item.author:
                parts.append(f"- **Author**: {item.author}")
            parts.append("")
            if asset and asset.body_markdown.strip():
                body = asset.body_markdown.strip()
                for att, dest_p in copied_atts:
                    body = body.replace(att.local_path, _rel_link(target_file, dest_p))
                parts.append(body)
                parts.append("")
            elif item.excerpt:
                parts.append(item.excerpt)
                parts.append("")
            if copied_atts:
                parts.extend(["## Localized Images", ""])
                for att, dest_p in copied_atts:
                    alt = att.caption or dest_p.stem
                    parts.append(f"![{alt}]({_rel_link(target_file, dest_p)})")
                parts.append("")
            if asset and asset.ocr_text.strip():
                parts.extend(["## OCR / Visual Text", "", asset.ocr_text.strip(), ""])
            if copied_kfs:
                parts.extend(["## Keyframes", ""])
                for kf, dest_p in copied_kfs:
                    ts = f"{int(kf.timestamp_sec)}s" if kf.timestamp_sec is not None else "frame"
                    parts.append(f"- `{ts}` ![{ts}]({_rel_link(target_file, dest_p)})")
                parts.append("")
            if asset and asset.transcript_markdown.strip():
                parts.extend(["## Transcript", "", asset.transcript_markdown.strip(), ""])
            return "\n".join(parts).strip()

        # Tier C -> Archive
        if decision.tier == Tier.C:
            archive_path = root / cfg.archive_dir / f"{stem}.md"
            fm = self._frontmatter(item, decision, status="archived")
            body = (
                f"# {item.title}\n\n"
                f"- **URL**: {item.canonical_url or item.url}\n"
                f"- **Source**: `{item.connector}`\n"
                f"- **Notes**: {decision.summary or item.excerpt or 'Archived item.'}"
            )
            created, updated, nbytes = write_managed_markdown(archive_path, body, fm)
            return WriteResult(
                item_id=item.id,
                sink_id=self.sink_id,
                target_path=str(archive_path),
                attachment_paths=attachment_paths,
                written_bytes=nbytes,
                created=created,
                updated=updated,
            )

        # Tier B -> Topic Rollup (anti-fragmentation) with standard relative link to optional source
        if decision.tier == Tier.B:
            source_path_str = ""
            has_rich_source = bool(
                (asset and (len(asset.body_markdown.strip()) > 120 or asset.transcript_markdown.strip() or asset.ocr_text.strip()))
                or copied_atts
                or copied_kfs
            )
            if has_rich_source:
                fm_src = self._frontmatter(item, decision, status="source")
                write_managed_markdown(source_path, _build_source_md(source_path), fm_src)
                source_path_str = str(source_path)

            rollup_entry = RollupEntry(
                item_id=item.id,
                title=item.title,
                url=item.canonical_url or item.url,
                connector=item.connector,
                author=item.author,
                summary=decision.summary or (asset.summary_markdown if asset else "") or item.excerpt,
                action_status=decision.action_status,
                source_note_relpath=source_path_str or None,
                tags=decision.tags or item.tags_raw,
            )
            rollup_res = self.update_rollup(decision.topic, [rollup_entry], ctx)
            rollup_res.item_id = item.id
            rollup_res.source_path = source_path_str
            rollup_res.attachment_paths = attachment_paths
            rollup_res.is_rollup = True
            return rollup_res

        # Tier A -> Full Source + Digest Note using standard relative links
        fm_src = self._frontmatter(item, decision, status="source")
        write_managed_markdown(source_path, _build_source_md(source_path), fm_src)

        topic_subpath = Path(*[slugify(seg, fallback="general") for seg in decision.topic.split("/") if seg])
        item_path = root / cfg.items_dir / topic_subpath / f"{stem}.md"
        fm_item = self._frontmatter(item, decision, status="digest")

        rel_src = _rel_link(item_path, source_path)
        summary_text = (
            decision.summary
            or (asset.summary_markdown if asset else "")
            or item.excerpt
            or "Synthesized digest note generated by StashZero."
        )
        lines = [
            f"# {item.title}",
            "",
            f"- **Full Source**: [Open Source Note]({rel_src})",
            f"- **Original URL**: [{item.canonical_url or item.url}]({item.canonical_url or item.url})",
            f"- **Topic**: `{decision.topic}` | **Tier**: `{decision.tier.value}` | **Action**: `{decision.action_status.value}`",
            "",
            "## Summary",
            "",
            summary_text,
        ]
        if copied_kfs:
            lines.extend(["", "## Keyframes", ""])
            for kf, dest_p in copied_kfs[:4]:
                ts = f"{int(kf.timestamp_sec)}s" if kf.timestamp_sec is not None else "frame"
                lines.append(f"- `{ts}` ![{ts}]({_rel_link(item_path, dest_p)})")

        created, updated, nbytes = write_managed_markdown(item_path, "\n".join(lines), fm_item)
        transcript_path = str(source_path) if (asset and asset.transcript_markdown.strip()) else ""
        return WriteResult(
            item_id=item.id,
            sink_id=self.sink_id,
            target_path=str(item_path),
            source_path=str(source_path),
            attachment_paths=attachment_paths,
            transcript_path=transcript_path,
            written_bytes=nbytes,
            created=created,
            updated=updated,
        )

    def update_rollup(
        self,
        topic: str,
        entries: list[RollupEntry],
        ctx: RunContext,
    ) -> WriteResult:
        cfg = self._cfg(ctx)
        root = self._root(ctx)
        topic_slug = slugify(topic.replace("/", "-"), fallback="general")
        rollup_path = root / cfg.rollups_dir / f"{topic_slug}.md"

        existing_rows = _parse_existing_rollup_rows(rollup_path)
        for entry in entries:
            safe_title = entry.title.replace("|", "\\|")
            safe_summary = (entry.summary or "").replace("|", "\\|").replace("\n", " ")[:180]
            link_cell = f"[{safe_title}]({entry.url})"
            if entry.source_note_relpath:
                src_p = Path(entry.source_note_relpath)
                rel = _rel_link(rollup_path, src_p) if src_p.is_absolute() else entry.source_note_relpath
                link_cell += f" ([source]({rel}))"
            row = (
                f"| {link_cell} | `{entry.connector}` | `{entry.action_status.value}` | "
                f"{safe_summary} <!-- id:{entry.item_id} --> |"
            )
            existing_rows[entry.item_id] = row

        lines = [
            f"# Topic Collection: {topic}",
            "",
            "| Item | Source | Action | Summary |",
            "|---|---|---|---|",
            *[existing_rows[k] for k in sorted(existing_rows.keys())],
        ]
        fm = {
            "type": "topic-rollup",
            "topic": topic,
            "managed_by": "stashzero",
            "item_count": len(existing_rows),
        }
        created, updated, nbytes = write_managed_markdown(rollup_path, "\n".join(lines), fm)
        return WriteResult(
            item_id=entries[0].item_id if len(entries) == 1 else f"rollup:{topic}",
            sink_id=self.sink_id,
            target_path=str(rollup_path),
            written_bytes=nbytes,
            created=created,
            updated=updated,
            is_rollup=True,
        )

    def update_action_checklist(
        self,
        actions: list[ActionItem],
        ctx: RunContext,
    ) -> WriteResult:
        cfg = self._cfg(ctx)
        root = self._root(ctx)
        checklist_path = root / cfg.action_checklist_path

        checked_ids = parse_checked_item_ids(checklist_path)
        merged = _parse_existing_checklist_lines(checklist_path)

        for act in actions:
            is_done = act.completed or (act.item_id in checked_ids)
            box = "x" if is_done else " "
            note_ref = ""
            if act.note_relpath:
                note_p = Path(act.note_relpath)
                rel = _rel_link(checklist_path, note_p) if note_p.is_absolute() else act.note_relpath
                note_ref = f" — [note]({rel})"
            summary_part = f" — {act.summary[:120]}" if act.summary else ""
            ctx_name = act.context.strip() or "Workflow"
            line = (
                f"- [{box}] [{act.title}]({act.url}){note_ref}{summary_part} "
                f"<!-- id:{act.item_id} -->"
            )
            merged[act.item_id] = (ctx_name, line)

        by_ctx: dict[str, list[str]] = {}
        for _item_id, (ctx_name, line) in sorted(merged.items()):
            by_ctx.setdefault(ctx_name, []).append(line)

        lines = ["# Actionable Checklist", ""]
        for ctx_name in sorted(by_ctx.keys()):
            lines.append(f"## {ctx_name}")
            lines.append("")
            lines.extend(by_ctx[ctx_name])
            lines.append("")

        fm = {
            "type": "action-checklist",
            "managed_by": "stashzero",
            "total_actions": len(merged),
        }
        created, updated, nbytes = write_managed_markdown(checklist_path, "\n".join(lines), fm)
        return WriteResult(
            item_id="action-checklist",
            sink_id=self.sink_id,
            target_path=str(checklist_path),
            written_bytes=nbytes,
            created=created,
            updated=updated,
        )

    def verify_written(self, result: WriteResult, ctx: RunContext) -> VerificationRecord:
        checks: list[str] = []
        failures: list[str] = []
        target = Path(result.target_path) if result.target_path else None
        if target is None or not target.exists() or not target.is_file():
            failures.append(f"markdown_target_missing:{result.target_path}")
        else:
            text = target.read_text(encoding="utf-8", errors="ignore")
            checks.append("markdown_file_exists")
            if result.item_id in text:
                checks.append("markdown_item_id_present")
            else:
                failures.append(f"markdown_item_id_missing:{result.item_id}")
            if "[[" in text and "]]" in text:
                failures.append("obsidian_wikilink_leaked_into_plain_markdown")

        return VerificationRecord(
            item_id=result.item_id,
            sink_id=self.sink_id,
            tier=Tier.A,
            verified=len(failures) == 0,
            checks_passed=checks,
            failures=failures,
        )
