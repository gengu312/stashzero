"""Human-in-the-loop review sheet export (Markdown/CSV/JSON) and decision import."""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path
from typing import Literal

from stashzero.core.models import (
    ActionStatus,
    CanonicalItem,
    ReviewDecision,
    Tier,
    TriageResult,
)


def _format_flags(tr: TriageResult) -> str:
    flags: list[str] = []
    if tr.is_duplicate:
        flags.append(f"dup:{tr.duplicate_of}")
    if tr.link_status.value in ("dead", "login_wall", "rate_limited"):
        flags.append(f"link:{tr.link_status.value}")
    if tr.possibly_stale:
        flags.append("stale:" + ",".join(tr.stale_reasons))
    if tr.suggested_keep_in_source:
        flags.append("memo:keep_suggested")
    return " ".join(flags)


def _escape_md_cell(text: str) -> str:
    return (text or "").replace("|", "\\|").replace("\n", " ").strip()


def export_review_sheet(
    items: list[CanonicalItem],
    triage_results: list[TriageResult],
    fmt: Literal["md", "csv", "json"],
    output_path: Path,
) -> Path:
    """Export an editable review sheet for humans or AI Agents to confirm/override decisions."""
    item_map = {it.id: it for it in items}
    output_path.parent.mkdir(parents=True, exist_ok=True)

    if fmt == "json":
        rows = []
        for tr in triage_results:
            it = item_map.get(tr.item_id)
            rows.append(
                {
                    "item_id": tr.item_id,
                    "approved": False,
                    "tier": tr.suggested_tier.value,
                    "action_status": tr.suggested_action.value,
                    "topic": tr.suggested_topic,
                    "action_context": tr.action_context,
                    "keep_in_source": tr.suggested_keep_in_source,
                    "metadata_only": False,
                    "summary": "",
                    "tags": list(it.tags_raw) if it else [],
                    "reviewer_notes": tr.notes,
                    # Context fields for reviewer (ignored on import)
                    "_context": {
                        "title": it.title if it else "",
                        "url": it.canonical_url or it.url if it else "",
                        "connector": it.connector if it else "",
                        "source_folder": it.source_folder if it else "",
                        "memo_hint": tr.memo_hint,
                        "flags": _format_flags(tr),
                    },
                }
            )
        output_path.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
        return output_path

    if fmt == "csv":
        buf = io.StringIO()
        fieldnames = [
            "item_id",
            "approved",
            "tier",
            "action_status",
            "topic",
            "action_context",
            "keep_in_source",
            "metadata_only",
            "summary",
            "tags",
            "reviewer_notes",
            "title",
            "url",
            "flags",
        ]
        writer = csv.DictWriter(buf, fieldnames=fieldnames)
        writer.writeheader()
        for tr in triage_results:
            it = item_map.get(tr.item_id)
            writer.writerow(
                {
                    "item_id": tr.item_id,
                    "approved": "false",
                    "tier": tr.suggested_tier.value,
                    "action_status": tr.suggested_action.value,
                    "topic": tr.suggested_topic,
                    "action_context": tr.action_context,
                    "keep_in_source": "true" if tr.suggested_keep_in_source else "false",
                    "metadata_only": "false",
                    "summary": "",
                    "tags": ",".join(it.tags_raw) if it else "",
                    "reviewer_notes": tr.notes,
                    "title": it.title if it else "",
                    "url": (it.canonical_url or it.url) if it else "",
                    "flags": _format_flags(tr),
                }
            )
        output_path.write_text(buf.getvalue(), encoding="utf-8")
        return output_path

    # Markdown review table
    lines = [
        "# StashZero Review Sheet",
        "",
        "Edit the columns below (`approved`: `yes`/`no`, `tier`: `A`/`B`/`C`/`D`, `action`: `try_now`/`reference`/`none`, `keep_in_source`: `yes`/`no` to organize into KB without cleaning from source), then run:",
        "`stashzero review apply --run-id <run_id> --file <this_file>`",
        "",
        "| approved | item_id | tier | action | topic | context | keep_in_source | metadata_only | title | flags | notes |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for tr in triage_results:
        it = item_map.get(tr.item_id)
        title = _escape_md_cell(it.title if it else "")
        flags = _escape_md_cell(_format_flags(tr))
        notes = _escape_md_cell(tr.notes)
        keep_str = "yes" if tr.suggested_keep_in_source else "no"
        lines.append(
            f"| no | {_escape_md_cell(tr.item_id)} | {tr.suggested_tier.value} | "
            f"{tr.suggested_action.value} | {_escape_md_cell(tr.suggested_topic)} | "
            f"{_escape_md_cell(tr.action_context)} | {keep_str} | no | {title} | {flags} | {notes} |"
        )
    output_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return output_path


def _parse_bool(value: object) -> bool:
    if isinstance(value, bool):
        return value
    s = str(value or "").strip().lower()
    return s in {"1", "true", "yes", "y", "x", "[x]", "ok", "approved", "是", "通过", "确认", "保留"}


def parse_review_file(path: Path) -> list[ReviewDecision]:
    """Parse human/Agent decisions from a JSON, CSV, or Markdown review sheet."""
    if not path.exists():
        raise FileNotFoundError(f"Review file not found: {path}")

    suffix = path.suffix.lower()
    raw = path.read_text(encoding="utf-8")

    if suffix == ".json":
        data = json.loads(raw)
        rows = data.get("decisions", data) if isinstance(data, dict) else data
        if not isinstance(rows, list):
            raise ValueError("Review JSON must be a list or an object with a 'decisions' list")
        decisions: list[ReviewDecision] = []
        for row in rows:
            cleaned = {k: v for k, v in row.items() if not k.startswith("_")}
            decisions.append(ReviewDecision.model_validate(cleaned))
        return decisions

    if suffix == ".csv":
        reader = csv.DictReader(io.StringIO(raw))
        decisions = []
        for row in reader:
            item_id = (row.get("item_id") or "").strip()
            if not item_id:
                continue
            tags_str = (row.get("tags") or "").strip()
            tags = [t.strip() for t in tags_str.split(",") if t.strip()]
            decisions.append(
                ReviewDecision(
                    item_id=item_id,
                    tier=Tier((row.get("tier") or "C").strip().upper()),
                    action_status=ActionStatus(
                        (row.get("action_status") or row.get("action") or "none").strip().lower()
                    ),
                    topic=(row.get("topic") or "learning/general").strip(),
                    action_context=(row.get("action_context") or row.get("context") or "").strip(),
                    approved=_parse_bool(row.get("approved")),
                    keep_in_source=_parse_bool(row.get("keep_in_source")),
                    metadata_only=_parse_bool(row.get("metadata_only")),
                    summary=(row.get("summary") or "").strip(),
                    tags=tags,
                    reviewer_notes=(row.get("reviewer_notes") or row.get("notes") or "").strip(),
                )
            )
        return decisions

    # Markdown table parser
    decisions = []
    headers: list[str] = []
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [c.strip().replace("\\|", "|") for c in stripped.strip("|").split("|")]
        if not headers:
            headers = [h.lower() for h in cells]
            continue
        if all(set(c) <= {"-", ":"} for c in cells if c):
            continue
        row_map = dict(zip(headers, cells, strict=False))
        item_id = row_map.get("item_id", "").strip()
        if not item_id:
            continue
        decisions.append(
            ReviewDecision(
                item_id=item_id,
                tier=Tier((row_map.get("tier") or "C").strip().upper()),
                action_status=ActionStatus(
                    (row_map.get("action") or row_map.get("action_status") or "none")
                    .strip()
                    .lower()
                ),
                topic=(row_map.get("topic") or "learning/general").strip(),
                action_context=(
                    row_map.get("context") or row_map.get("action_context") or ""
                ).strip(),
                approved=_parse_bool(row_map.get("approved")),
                keep_in_source=_parse_bool(row_map.get("keep_in_source")),
                metadata_only=_parse_bool(row_map.get("metadata_only")),
                summary=(row_map.get("summary") or "").strip(),
                reviewer_notes=(row_map.get("notes") or row_map.get("reviewer_notes") or "").strip(),
            )
        )
    return decisions
