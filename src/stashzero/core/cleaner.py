"""Safe inbox cleanup orchestrator enforcing Verification Gate, whitelists, keep-in-source, and dry-run default."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from stashzero.core.models import (
    CanonicalItem,
    CleanupActionRecord,
    CleanupMode,
    CleanupPolicy,
    CleanupReport,
    ReviewDecision,
    VerificationRecord,
)
from stashzero.core.state import RunContext

if TYPE_CHECKING:
    from stashzero.connectors.base import BaseConnector


_PLATFORM_MANUAL_TIPS: dict[str, list[str]] = {
    "xiaohongshu": [
        "1. Open the Xiaohongshu mobile app -> **Me (我)** -> **Favorites (收藏)** -> **Collections/Boards (专辑)**.",
        "2. Enter each folder section below, tap **Manage (管理)** at the top-right to enable multi-select.",
        "3. Batch-select verified notes listed below and tap **Remove / Unfavorite (取消收藏)**.",
        "4. Items marked `keep_in_source` or inside whitelisted memo folders have ALREADY been excluded from this list.",
    ],
    "douyin": [
        "1. Open the Douyin mobile app -> **Me (我)** -> **Favorites (收藏)** -> **Videos / Collections**.",
        "2. Long-press or tap **Manage (管理)** inside each collection to batch-select verified videos.",
        "3. Tap **Remove from Favorites (取消收藏)** in batches.",
    ],
    "x": [
        "1. If ALL your X bookmarks are verified and none are marked `keep_in_source`, open X -> **Bookmarks** -> **...** -> **Clear all Bookmarks**.",
        "2. If you chose to keep selected memo bookmarks on X, remove only the items checked off below.",
    ],
    "zhihu": [
        "1. Open Zhihu Web -> **Profile -> Collections (收藏夹)**.",
        "2. Open each collection below and remove verified answers/articles (or delete an entire cleared collection).",
    ],
    "youtube": [
        "1. Open YouTube -> **Watch Later** or the target playlist.",
        "2. Remove verified videos via the three-dot menu -> **Remove from Watch Later**.",
    ],
}


def write_manual_cleanup_guide(
    connector_id: str,
    display_name: str,
    items: list[CanonicalItem],
    ctx: RunContext,
) -> Path:
    """Emit a grouped, step-by-step Markdown checklist for high-risk platforms."""
    if ctx.config.cleanup.manual_guide_dir:
        out_dir = Path(ctx.config.cleanup.manual_guide_dir).expanduser().resolve()
    else:
        out_dir = ctx.run_dir / "06_manual_cleanup"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{connector_id}_manual_cleanup.md"

    by_folder: dict[str, list[CanonicalItem]] = {}
    for item in items:
        folder = item.source_folder.strip() or "(Default / Uncategorized)"
        by_folder.setdefault(folder, []).append(item)

    tips = _PLATFORM_MANUAL_TIPS.get(
        connector_id,
        [
            f"1. Open {display_name} and navigate to your favorites/bookmarks folders listed below.",
            "2. Batch-remove verified items listed in each folder section.",
        ],
    )

    lines = [
        f"# Manual Batch Cleanup Guide — {display_name}",
        "",
        f"- **Run ID**: `{ctx.run_id}`",
        f"- **Generated**: `{datetime.now(UTC).isoformat()}`",
        f"- **Verified Items Ready to Remove**: `{len(items)}`",
        "",
        "## Fast Batch Deletion Steps",
        "",
        *tips,
        "",
        "## Verified Items Grouped by Folder",
        "",
    ]

    for folder, group in sorted(by_folder.items(), key=lambda kv: kv[0].lower()):
        lines.append(f"### Folder: {folder} ({len(group)} items)")
        lines.append("")
        for it in group:
            author_part = f" — {it.author}" if it.author else ""
            url = it.canonical_url or it.url
            lines.append(f"- [ ] [{it.title}]({url}){author_part} (`{it.platform_item_id}`)")
        lines.append("")

    out_path.write_text("\n".join(lines), encoding="utf-8")
    return out_path


def build_verified_item_set(records: list[VerificationRecord]) -> set[str]:
    """An item is verified ONLY if it has >=1 verification record and ALL of them passed."""
    by_item: dict[str, list[VerificationRecord]] = {}
    for rec in records:
        by_item.setdefault(rec.item_id, []).append(rec)
    verified_ids: set[str] = set()
    for item_id, recs in by_item.items():
        if recs and all(r.verified for r in recs):
            verified_ids.add(item_id)
    return verified_ids


def resolve_cleanup_policy(
    connector_id: str,
    ctx: RunContext,
    organize_only_override: bool = False,
) -> CleanupPolicy:
    """Resolve effective platform cleanup policy: CLI override > connector config > platform_policies > default."""
    if organize_only_override:
        return CleanupPolicy.ORGANIZE_ONLY

    conn_cfg = ctx.config.get_connector_config(connector_id)
    raw_policy = (
        conn_cfg.get("cleanup_policy")
        or ctx.config.cleanup.platform_policies.get(connector_id)
        or ctx.config.cleanup.default_policy
        or CleanupPolicy.ASK.value
    )
    try:
        return CleanupPolicy(str(raw_policy).strip().lower())
    except ValueError:
        return CleanupPolicy.ASK


async def run_cleanup(
    items: list[CanonicalItem],
    verification_records: list[VerificationRecord],
    connectors: dict[str, BaseConnector],
    ctx: RunContext,
    dry_run: bool = True,
    decisions: list[ReviewDecision] | None = None,
    include_sources: list[str] | None = None,
    exclude_sources: list[str] | None = None,
    organize_only: bool = False,
) -> list[CleanupReport]:
    """Orchestrate safe cleanup across connectors with Verification Gate, whitelists, keep_in_source, and organize_only support."""
    verified_ids = build_verified_item_set(verification_records)
    decision_map = {d.item_id: d for d in (decisions or [])}
    ledger = ctx.state.load_ledger()

    include_set = {s.strip() for s in (include_sources or []) if s.strip()}
    exclude_set = {s.strip() for s in (exclude_sources or []) if s.strip()}

    by_connector: dict[str, list[CanonicalItem]] = {}
    for item in items:
        by_connector.setdefault(item.connector, []).append(item)

    reports: list[CleanupReport] = []

    for connector_id, conn_items in sorted(by_connector.items()):
        connector = connectors.get(connector_id)
        if connector is None:
            reports.append(
                CleanupReport(
                    connector=connector_id,
                    cleanup_mode=CleanupMode.WATERMARK_ONLY,
                    cleanup_policy=CleanupPolicy.ORGANIZE_ONLY,
                    dry_run=dry_run,
                    warnings=[f"Connector '{connector_id}' not registered; skipped cleanup."],
                )
            )
            continue

        caps = connector.capabilities
        # Selective source filtering: excluded or non-included connectors become organize-only for this run
        source_excluded = (
            (include_set and connector_id not in include_set)
            or (connector_id in exclude_set)
        )
        policy = resolve_cleanup_policy(
            connector_id,
            ctx,
            organize_only_override=(organize_only or source_excluded),
        )

        # Organize-only policy: record watermark in ledger, NEVER mutate source or generate deletion list
        if policy == CleanupPolicy.ORGANIZE_ONLY:
            actions: list[CleanupActionRecord] = []
            skipped_unverified = 0
            skipped_org_only = 0
            reason_msg = (
                f"Connector '{connector_id}' excluded from cleanup for this run (organize-only)"
                if source_excluded
                else f"Connector '{connector_id}' is set to organize_only — organized into KB without touching source"
            )
            for item in conn_items:
                if item.id not in verified_ids:
                    skipped_unverified += 1
                    actions.append(
                        CleanupActionRecord(
                            item_id=item.id,
                            connector=connector_id,
                            platform_item_id=item.platform_item_id,
                            title=item.title,
                            source_folder=item.source_folder,
                            url=item.canonical_url or item.url,
                            status="skipped_unverified",
                            reason="Blocked by Hard Verification Gate: item not verified",
                        )
                    )
                    continue
                skipped_org_only += 1
                actions.append(
                    CleanupActionRecord(
                        item_id=item.id,
                        connector=connector_id,
                        platform_item_id=item.platform_item_id,
                        title=item.title,
                        source_folder=item.source_folder,
                        url=item.canonical_url or item.url,
                        status="skipped_organize_only",
                        reason=reason_msg,
                    )
                )
                if not dry_run and item.id in ledger:
                    ledger[item.id].verified = True

            reports.append(
                CleanupReport(
                    connector=connector_id,
                    cleanup_mode=caps.cleanup_mode,
                    cleanup_policy=policy,
                    dry_run=dry_run,
                    skipped_unverified_count=skipped_unverified,
                    skipped_organize_only_count=skipped_org_only,
                    actions=actions,
                )
            )
            continue

        whitelist = ctx.effective_whitelist_folders(connector_id)
        eligible: list[CanonicalItem] = []
        skipped_actions: list[CleanupActionRecord] = []
        skipped_unverified = 0
        skipped_whitelisted = 0
        skipped_keep = 0

        for item in conn_items:
            if item.id not in verified_ids:
                skipped_unverified += 1
                skipped_actions.append(
                    CleanupActionRecord(
                        item_id=item.id,
                        connector=connector_id,
                        platform_item_id=item.platform_item_id,
                        title=item.title,
                        source_folder=item.source_folder,
                        url=item.canonical_url or item.url,
                        status="skipped_unverified",
                        reason="Blocked by Hard Verification Gate: item not verified",
                    )
                )
                continue

            # Item-level memo preservation (keep_in_source)
            dec = decision_map.get(item.id)
            if dec is not None and dec.keep_in_source:
                skipped_keep += 1
                skipped_actions.append(
                    CleanupActionRecord(
                        item_id=item.id,
                        connector=connector_id,
                        platform_item_id=item.platform_item_id,
                        title=item.title,
                        source_folder=item.source_folder,
                        url=item.canonical_url or item.url,
                        status="skipped_keep_in_source",
                        reason="Preserved in source app as memo (keep_in_source=true)",
                    )
                )
                continue

            # Folder-level whitelist protection
            folder_norm = item.source_folder.strip().lower()
            if folder_norm and folder_norm in whitelist:
                skipped_whitelisted += 1
                skipped_actions.append(
                    CleanupActionRecord(
                        item_id=item.id,
                        connector=connector_id,
                        platform_item_id=item.platform_item_id,
                        title=item.title,
                        source_folder=item.source_folder,
                        url=item.canonical_url or item.url,
                        status="skipped_whitelisted",
                        reason=f"Protected by whitelist folder '{item.source_folder}'",
                    )
                )
                continue

            eligible.append(item)

        # Dispatch according to connector's cleanup mode
        mode = caps.cleanup_mode
        if mode == CleanupMode.WATERMARK_ONLY:
            actions = list(skipped_actions)
            for item in eligible:
                actions.append(
                    CleanupActionRecord(
                        item_id=item.id,
                        connector=connector_id,
                        platform_item_id=item.platform_item_id,
                        title=item.title,
                        source_folder=item.source_folder,
                        url=item.canonical_url or item.url,
                        status="watermark_only",
                        reason="Read-only source; marked in processed-index ledger without mutation",
                    )
                )
                if not dry_run and item.id in ledger:
                    ledger[item.id].verified = True
            reports.append(
                CleanupReport(
                    connector=connector_id,
                    cleanup_mode=mode,
                    cleanup_policy=policy,
                    dry_run=dry_run,
                    skipped_unverified_count=skipped_unverified,
                    skipped_whitelisted_count=skipped_whitelisted,
                    skipped_keep_in_source_count=skipped_keep,
                    actions=actions,
                )
            )
            continue

        if mode == CleanupMode.MANUAL_GUIDE:
            guide_path: str | None = None
            actions = list(skipped_actions)
            if eligible:
                guide_path = str(
                    write_manual_cleanup_guide(connector_id, caps.display_name, eligible, ctx)
                )
                for item in eligible:
                    actions.append(
                        CleanupActionRecord(
                            item_id=item.id,
                            connector=connector_id,
                            platform_item_id=item.platform_item_id,
                            title=item.title,
                            source_folder=item.source_folder,
                            url=item.canonical_url or item.url,
                            status="manual_guide",
                            reason=f"Added to manual cleanup checklist: {guide_path}",
                        )
                    )
            reports.append(
                CleanupReport(
                    connector=connector_id,
                    cleanup_mode=mode,
                    cleanup_policy=policy,
                    dry_run=dry_run,
                    skipped_unverified_count=skipped_unverified,
                    skipped_whitelisted_count=skipped_whitelisted,
                    skipped_keep_in_source_count=skipped_keep,
                    manual_guide_path=guide_path,
                    actions=actions,
                )
            )
            continue

        # CleanupMode.AUTO: call connector.cleanup ONLY with verified, non-whitelisted, non-kept items
        if eligible:
            conn_report = await connector.cleanup(eligible, ctx, dry_run=dry_run)
        else:
            conn_report = CleanupReport(
                connector=connector_id,
                cleanup_mode=mode,
                cleanup_policy=policy,
                dry_run=dry_run,
            )

        conn_report.cleanup_policy = policy
        conn_report.skipped_unverified_count += skipped_unverified
        conn_report.skipped_whitelisted_count += skipped_whitelisted
        conn_report.skipped_keep_in_source_count += skipped_keep
        conn_report.actions = skipped_actions + conn_report.actions

        if not dry_run:
            now = datetime.now(UTC)
            for act in conn_report.actions:
                if act.status == "cleaned" and act.item_id in ledger:
                    ledger[act.item_id].cleaned = True
                    ledger[act.item_id].cleaned_at = now

        reports.append(conn_report)

    if not dry_run:
        ctx.state.save_ledger(ledger)

    ctx.state.save_cleanup_reports(ctx.run_id, reports)
    return reports
