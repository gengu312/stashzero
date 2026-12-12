"""Obsidian Vault sink with configurable layout, YAML frontmatter, wikilinks, rollups, and managed blocks."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from stashzero.config import ObsidianSinkConfig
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
    BEGIN_MARKER,
    END_MARKER,
    parse_checked_item_ids,
    slugify,
    write_managed_markdown,
)


def _short_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]


def _iso_date(dt: datetime | None) -> str:
    if dt is None:
        return ""
    return dt.strftime("%Y-%m-%d")


def _parse_existing_rollup_rows(path: Path) -> dict[str, str]:
    """Extract existing table rows keyed by item_id marker inside managed block for idempotent merge."""
    if not path.exists():
        return {}
    text = path.read_text(encoding="utf-8")
    b = text.find(BEGIN_MARKER)
    e = text.find(END_MARKER)
    segment = text[b:e] if b != -1 and e != -1 and e > b else text
    rows: dict[str, str] = {}
    id_re = re.compile(r"<!--\s*id:([^\s]+)\s*-->")
    for line in segment.splitlines():
        if line.strip().startswith("|"):
            m = id_re.search(line)
            if m:
                rows[m.group(1)] = line.strip()
    return rows


def _parse_existing_checklist_lines(path: Path) -> dict[str, tuple[str, str]]:
    """Return existing checklist entries keyed by item_id -> (context, raw_line)."""
    if not path.exists():
        return {}
    text = path.read_text(encoding="utf-8")
    b = text.find(BEGIN_MARKER)
    e = text.find(END_MARKER)
    segment = text[b:e] if b != -1 and e != -1 and e > b else text
    entries: dict[str, tuple[str, str]] = {}
    current_ctx = "Workflow"
    id_re = re.compile(r"<!--\s*id:([^\s]+)\s*-->")
    for line in segment.splitlines():
        s = line.strip()
        if s.startswith("## "):
            current_ctx = s[3:].strip()
        elif s.startswith("- ["):
            m = id_re.search(s)
            if m:
                entries[m.group(1)] = (current_ctx, s)
    return entries


class ObsidianSink(BaseSink):
    """Writes structured notes, topic rollups, and action checklists into an Obsidian Vault."""

    sink_id = "obsidian"
    display_name = "Obsidian Vault"
    capabilities = SinkCapabilities(
        sink_id="obsidian",
        display_name="Obsidian Vault",
        supports_attachments=True,
        supports_rollups=True,
        supports_action_checklist=True,
        supports_managed_blocks=True,
    )

    def _cfg(self, ctx: RunContext) -> ObsidianSinkConfig:
        base = ctx.config.sinks.obsidian.model_dump()
        base.update(self.sink_config)
        return ObsidianSinkConfig.model_validate(base)

    def _vault_root(self, ctx: RunContext) -> Path:
        root = Path(self._cfg(ctx).vault_path).expanduser().resolve()
        root.mkdir(parents=True, exist_ok=True)
        return root

    def _copy_attachments(
        self,
        attachments: list[AttachmentAsset],
        vault: Path,
        cfg: ObsidianSinkConfig,
    ) -> list[tuple[AttachmentAsset, Path, str]]:
        """Copy localized attachments into Vault Attachments/<YYYY-MM>/ and return (asset, abs_path, vault_rel)."""
        month_bucket = datetime.now(UTC).strftime("%Y-%m")
        dest_dir = vault / cfg.attachments_dir / month_bucket
        copied: list[tuple[AttachmentAsset, Path, str]] = []
        for att in attachments:
            src = Path(att.local_path)
            if not src.exists() or not src.is_file():
                continue
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest = dest_dir / src.name
            if src.resolve() != dest.resolve():
                shutil.copy2(src, dest)
            rel = dest.relative_to(vault).as_posix()
            copied.append((att, dest, rel))
        return copied

    def _base_frontmatter(
        self,
        item: CanonicalItem,
        decision: ReviewDecision,
        status: str,
    ) -> dict[str, Any]:
        tags = list(dict.fromkeys([*decision.tags, *item.tags_raw, decision.topic]))
        tags = [t for t in tags if t]
        return {
            "source": item.connector,
            "url": item.canonical_url or item.url,
            "author": item.author,
            "created": _iso_date(item.created_at),
            "captured": _iso_date(item.captured_at),
            "type": item.media_type.value,
            "status": status,
            "tier": decision.tier.value,
            "action": decision.action_status.value,
            "topic": decision.topic,
            "tags": tags,
            "stashzero_id": item.id,
        }

    def _note_stem(self, item: CanonicalItem) -> str:
        return f"{slugify(item.title)}-{_short_hash(item.id)}"

    def _source_note_rel(self, item: CanonicalItem, cfg: ObsidianSinkConfig) -> str:
        return f"{cfg.sources_dir}/{self._note_stem(item)}.md"

    def write_item(
        self,
        item: CanonicalItem,
        decision: ReviewDecision,
        asset: ExtractedAsset | None,
        ctx: RunContext,
    ) -> WriteResult:
        cfg = self._cfg(ctx)
        vault = self._vault_root(ctx)
        stem = self._note_stem(item)

        all_attachments = list(asset.attachments) if asset else []
        all_keyframes = list(asset.keyframes) if asset else []
        copied_atts = self._copy_attachments(all_attachments, vault, cfg)
        copied_kfs = self._copy_attachments(all_keyframes, vault, cfg)
        attachment_paths = [str(p) for _, p, _ in copied_atts] + [str(p) for _, p, _ in copied_kfs]

        # Build source body markdown (used in 30-Sources for Tier A, and optionally Tier B)
        source_sections: list[str] = [f"# {item.title}", ""]
        source_sections.append(f"> Source: [{item.connector}]({item.canonical_url or item.url})")
        if item.author:
            source_sections.append(f"> Author: {item.author}")
        if item.source_folder:
            source_sections.append(f"> Original Folder: `{item.source_folder}`")
        source_sections.append("")

        if asset and asset.body_markdown.strip():
            body = asset.body_markdown.strip()
            # Rewrite staging paths to Obsidian vault embeds if present
            for att, _abs_p, rel in copied_atts:
                body = body.replace(att.local_path, rel)
            source_sections.append(body)
            source_sections.append("")
        elif item.excerpt:
            source_sections.append(item.excerpt)
            source_sections.append("")

        if copied_atts:
            source_sections.append("## Localized Images")
            source_sections.append("")
            for att, _abs_p, rel in copied_atts:
                cap = f" — {att.caption}" if att.caption else ""
                source_sections.append(f"![[{rel}]]{cap}")
            source_sections.append("")

        if asset and asset.ocr_text.strip():
            source_sections.append("## OCR / Visual Text")
            source_sections.append("")
            source_sections.append(asset.ocr_text.strip())
            source_sections.append("")

        if copied_kfs:
            source_sections.append("## Keyframes")
            source_sections.append("")
            for kf, _abs_p, rel in copied_kfs:
                ts_label = f"`{int(kf.timestamp_sec)}s`" if kf.timestamp_sec is not None else ""
                cap = f" {kf.caption}" if kf.caption else ""
                source_sections.append(f"- {ts_label}{cap}\n  ![[{rel}]]")
            source_sections.append("")

        if asset and asset.transcript_markdown.strip():
            source_sections.append("## Transcript")
            source_sections.append("")
            if asset.transcript_source:
                source_sections.append(f"_Transcript source: `{asset.transcript_source}`_")
                source_sections.append("")
            source_sections.append(asset.transcript_markdown.strip())
            source_sections.append("")

        source_body = "\n".join(source_sections).strip()

        # Tier C -> 90-Archive
        if decision.tier == Tier.C:
            archive_path = vault / cfg.archive_dir / f"{stem}.md"
            fm = self._base_frontmatter(item, decision, status="archived")
            archive_body = (
                f"# {item.title}\n\n"
                f"- **URL**: {item.canonical_url or item.url}\n"
                f"- **Source**: `{item.connector}`\n"
                f"- **Archived Note**: {decision.summary or item.excerpt or 'Archived for reference.'}"
            )
            created, updated, nbytes = write_managed_markdown(archive_path, archive_body, fm)
            return WriteResult(
                item_id=item.id,
                sink_id=self.sink_id,
                target_path=str(archive_path),
                attachment_paths=attachment_paths,
                written_bytes=nbytes,
                created=created,
                updated=updated,
            )

        # Tier B -> Avoid fragmented notes in 20-Knowledge; write optional source note + rely on topic rollup
        if decision.tier == Tier.B:
            source_path_str = ""
            has_rich_source = bool(
                (asset and (len(asset.body_markdown.strip()) > 120 or asset.transcript_markdown.strip() or asset.ocr_text.strip()))
                or copied_atts
                or copied_kfs
            )
            if has_rich_source:
                source_path = vault / cfg.sources_dir / f"{stem}.md"
                fm_src = self._base_frontmatter(item, decision, status="source")
                write_managed_markdown(source_path, source_body, fm_src)
                source_path_str = str(source_path)

            rollup_entry = RollupEntry(
                item_id=item.id,
                title=item.title,
                url=item.canonical_url or item.url,
                connector=item.connector,
                author=item.author,
                summary=decision.summary or (asset.summary_markdown if asset else "") or item.excerpt,
                action_status=decision.action_status,
                source_note_relpath=(
                    f"{cfg.sources_dir}/{stem}" if source_path_str else None
                ),
                tags=decision.tags or item.tags_raw,
            )
            rollup_res = self.update_rollup(decision.topic, [rollup_entry], ctx)
            rollup_res.item_id = item.id
            rollup_res.source_path = source_path_str
            rollup_res.attachment_paths = attachment_paths
            rollup_res.is_rollup = True
            return rollup_res

        # Tier A -> Full Source Note in 30-Sources/ + Synthesized Knowledge Note in 20-Knowledge/<topic>/
        source_path = vault / cfg.sources_dir / f"{stem}.md"
        fm_source = self._base_frontmatter(item, decision, status="source")
        write_managed_markdown(source_path, source_body, fm_source)

        topic_subpath = Path(*[slugify(seg, fallback="general") for seg in decision.topic.split("/") if seg])
        knowledge_path = vault / cfg.knowledge_dir / topic_subpath / f"{stem}.md"
        fm_know = self._base_frontmatter(item, decision, status="digest")

        source_wikilink = f"[[{cfg.sources_dir}/{stem}|Full Source & Transcript]]"
        summary_text = (
            decision.summary
            or (asset.summary_markdown if asset else "")
            or item.excerpt
            or "Synthesized digest note generated by StashZero."
        )
        know_lines = [
            f"# {item.title}",
            "",
            f"- **Source**: {source_wikilink} ([Original URL]({item.canonical_url or item.url}))",
            f"- **Topic**: `{decision.topic}` | **Tier**: `{decision.tier.value}` | **Action**: `{decision.action_status.value}`",
        ]
        if item.author:
            know_lines.append(f"- **Author**: {item.author}")
        if asset and asset.repo_meta:
            stars = asset.repo_meta.get("stargazers_count", "")
            lang = asset.repo_meta.get("language", "")
            know_lines.append(f"- **GitHub Repo**: `{asset.repo_meta.get('full_name', '')}` (Stars: {stars}, Language: {lang})")
        know_lines.extend(["", "## Key Takeaways", "", summary_text])

        if copied_kfs:
            know_lines.extend(["", "## Key Visual Moments", ""])
            for kf, _abs_p, rel in copied_kfs[:4]:
                ts = f"`{int(kf.timestamp_sec)}s`" if kf.timestamp_sec is not None else ""
                know_lines.append(f"- {ts} ![[{rel}]]")

        created, updated, nbytes = write_managed_markdown(
            knowledge_path, "\n".join(know_lines), fm_know
        )
        transcript_path = str(source_path) if (asset and asset.transcript_markdown.strip()) else ""
        return WriteResult(
            item_id=item.id,
            sink_id=self.sink_id,
            target_path=str(knowledge_path),
            source_path=str(source_path),
            attachment_paths=attachment_paths,
            transcript_path=transcript_path,
            written_bytes=nbytes,
            created=created,
            updated=updated,
            metadata={"source_wikilink": source_wikilink},
        )

    def update_rollup(
        self,
        topic: str,
        entries: list[RollupEntry],
        ctx: RunContext,
    ) -> WriteResult:
        cfg = self._cfg(ctx)
        vault = self._vault_root(ctx)
        topic_slug = slugify(topic.replace("/", "-"), fallback="general")
        rollup_path = vault / cfg.topic_rollup_dir / f"{topic_slug}.md"

        existing_rows = _parse_existing_rollup_rows(rollup_path)
        for entry in entries:
            safe_title = entry.title.replace("|", "\\|")
            safe_summary = (entry.summary or "").replace("|", "\\|").replace("\n", " ")[:180]
            link_cell = f"[{safe_title}]({entry.url})"
            if entry.source_note_relpath:
                link_cell += f" ([[{entry.source_note_relpath}|source]])"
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
        vault = self._vault_root(ctx)
        checklist_path = vault / cfg.action_checklist_path

        checked_ids = parse_checked_item_ids(checklist_path)
        merged = _parse_existing_checklist_lines(checklist_path)

        for act in actions:
            is_done = act.completed or (act.item_id in checked_ids)
            box = "x" if is_done else " "
            note_ref = ""
            if act.note_relpath:
                rel_no_ext = os.path.splitext(act.note_relpath)[0]
                note_ref = f" — [[{rel_no_ext}|note]]"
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
            failures.append(f"obsidian_target_missing:{result.target_path}")
        else:
            text = target.read_text(encoding="utf-8", errors="ignore")
            checks.append("obsidian_file_exists")
            if result.item_id in text:
                checks.append("obsidian_item_id_present")
            else:
                failures.append(f"obsidian_item_id_missing:{result.item_id}")

        return VerificationRecord(
            item_id=result.item_id,
            sink_id=self.sink_id,
            tier=Tier.A,
            verified=len(failures) == 0,
            checks_passed=checks,
            failures=failures,
        )
