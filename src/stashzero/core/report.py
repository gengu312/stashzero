"""Human-readable run digest reporting and immutable snapshot search/recovery helpers."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from stashzero.core.models import (
    CanonicalItem,
    CleanupReport,
    Tier,
)
from stashzero.core.state import StateStore


def build_run_digest(
    run_id: str,
    state: StateStore,
) -> dict[str, Any]:
    """Build a structured run digest summary from staged run artifacts."""
    items = state.load_raw_items(run_id)
    try:
        triage_results, clusters = state.load_triage(run_id)
    except FileNotFoundError:
        triage_results, clusters = [], []
    try:
        decisions = state.load_decisions(run_id)
    except FileNotFoundError:
        decisions = []
    verifications = state.load_verification(run_id)

    cleanup_path = state.run_dir(run_id) / "06_cleanup_report.json"
    cleanup_reports: list[CleanupReport] = []
    if cleanup_path.exists():
        raw_cl = json.loads(cleanup_path.read_text(encoding="utf-8"))
        cleanup_reports = [CleanupReport.model_validate(r) for r in raw_cl.get("reports", [])]

    by_source: dict[str, int] = {}
    for it in items:
        by_source[it.connector] = by_source.get(it.connector, 0) + 1

    tier_counts = {t.value: 0 for t in Tier}
    if decisions:
        for d in decisions:
            tier_counts[d.tier.value] += 1
    else:
        for tr in triage_results:
            tier_counts[tr.suggested_tier.value] += 1

    memo_hints = sum(1 for tr in triage_results if tr.suggested_keep_in_source)
    kept_in_source = sum(1 for d in decisions if d.keep_in_source)
    stale_count = sum(1 for tr in triage_results if tr.possibly_stale)
    dup_count = sum(1 for tr in triage_results if tr.is_duplicate)
    verified_ok = sum(1 for v in verifications if v.verified)
    verified_fail = sum(1 for v in verifications if not v.verified)

    cleaned_total = sum(r.cleaned_count for r in cleanup_reports)
    would_clean_total = sum(r.would_clean_count for r in cleanup_reports)
    manual_guides = [r.manual_guide_path for r in cleanup_reports if r.manual_guide_path]

    return {
        "run_id": run_id,
        "generated_at": datetime.now(UTC).isoformat(),
        "total_harvested": len(items),
        "by_source": by_source,
        "dedup_clusters": len(clusters),
        "duplicates": dup_count,
        "possibly_stale": stale_count,
        "memo_hints": memo_hints,
        "kept_in_source": kept_in_source,
        "tier_counts": tier_counts,
        "approved_count": sum(1 for d in decisions if d.approved),
        "verified_passed": verified_ok,
        "verified_failed": verified_fail,
        "cleaned_count": cleaned_total,
        "would_clean_count": would_clean_total,
        "manual_guides": manual_guides,
        "snapshot_backup": str(state.snapshot_path(run_id)),
    }


def render_digest_markdown(digest: dict[str, Any]) -> str:
    """Render a concise Markdown summary report (07_digest.md)."""
    lines = [
        f"# StashZero Run Digest — `{digest['run_id']}`",
        "",
        f"- **Generated**: `{digest['generated_at']}`",
        f"- **Total Harvested**: {digest['total_harvested']}",
        f"- **Cross-Platform Duplicates**: {digest['duplicates']} ({digest['dedup_clusters']} clusters)",
        f"- **Possibly Stale**: {digest['possibly_stale']}",
        f"- **Active Memos Kept in Source**: {digest['kept_in_source']} (detected hints: {digest['memo_hints']})",
        f"- **Verified**: {digest['verified_passed']} passed / {digest['verified_failed']} failed",
        f"- **Cleanup**: {digest['cleaned_count']} cleaned / {digest['would_clean_count']} dry-run candidates",
        f"- **Raw Snapshot Backup**: `{digest['snapshot_backup']}`",
        "",
        "## Breakdown by Source",
        "",
        "| Source | Count |",
        "|---|---|",
    ]
    for src, cnt in sorted(digest["by_source"].items()):
        lines.append(f"| `{src}` | {cnt} |")
    lines.extend(
        [
            "",
            "## Bucket Distribution (A / B / C / D)",
            "",
            f"- **A (Deep Digest)**: {digest['tier_counts'].get('A', 0)}",
            f"- **B (Topic Rollup)**: {digest['tier_counts'].get('B', 0)}",
            f"- **C (Archive)**: {digest['tier_counts'].get('C', 0)}",
            f"- **D (Discard)**: {digest['tier_counts'].get('D', 0)}",
        ]
    )
    if digest["manual_guides"]:
        lines.extend(["", "## Manual Cleanup Checklists", ""])
        for gp in digest["manual_guides"]:
            lines.append(f"- `{gp}`")
    lines.append("")
    return "\n".join(lines)


def list_snapshots(state: StateStore) -> list[dict[str, Any]]:
    """List all available immutable raw backup snapshots."""
    results: list[dict[str, Any]] = []
    if not state.backups_dir.exists():
        return results
    for bdir in sorted(state.backups_dir.iterdir(), reverse=True):
        if not bdir.is_dir():
            continue
        manifest_path = bdir / "manifest.json"
        snap_path = bdir / "raw_snapshot.jsonl"
        if not snap_path.exists():
            continue
        if manifest_path.exists():
            meta = json.loads(manifest_path.read_text(encoding="utf-8"))
        else:
            meta = {"run_id": bdir.name, "snapshot_file": str(snap_path)}
        results.append(meta)
    return results


def search_snapshots(
    state: StateStore,
    query: str,
    run_id: str | None = None,
    limit: int = 30,
) -> list[dict[str, Any]]:
    """Search immutable raw snapshots by keyword across title, URL, author, folder, and excerpt."""
    q = query.strip().lower()
    if not q:
        return []

    target_dirs: list[Path] = []
    if run_id:
        d = state.backups_dir / run_id
        if d.exists():
            target_dirs.append(d)
    elif state.backups_dir.exists():
        target_dirs = sorted(
            [d for d in state.backups_dir.iterdir() if d.is_dir()],
            reverse=True,
        )

    matches: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for bdir in target_dirs:
        snap = bdir / "raw_snapshot.jsonl"
        if not snap.exists():
            continue
        for line in snap.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            item = CanonicalItem.model_validate_json(line)
            if item.id in seen_ids:
                continue
            haystack = " ".join(
                [
                    item.id,
                    item.title,
                    item.url,
                    item.canonical_url,
                    item.author,
                    item.source_folder,
                    item.excerpt,
                    " ".join(item.tags_raw),
                ]
            ).lower()
            if q in haystack:
                seen_ids.add(item.id)
                matches.append(
                    {
                        "run_id": bdir.name,
                        "item_id": item.id,
                        "connector": item.connector,
                        "title": item.title,
                        "url": item.canonical_url or item.url,
                        "source_folder": item.source_folder,
                        "excerpt": item.excerpt[:180],
                    }
                )
                if len(matches) >= limit:
                    return matches
    return matches
