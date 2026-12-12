"""Typer + Rich CLI entrypoint for StashZero (`stashzero` and `sz`)."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import typer
from rich.console import Console
from rich.table import Table

from stashzero import __version__
from stashzero.config import DEFAULT_CONFIG_PATH, load_config, write_default_config
from stashzero.core.cleaner import run_cleanup
from stashzero.core.models import (
    ActionItem,
    ActionStatus,
    CanonicalItem,
    ExtractedAsset,
    LedgerEntry,
    Tier,
    WriteResult,
)
from stashzero.core.report import (
    build_run_digest,
    list_snapshots,
    render_digest_markdown,
    search_snapshots,
)
from stashzero.core.review import export_review_sheet, parse_review_file
from stashzero.core.state import RunContext, StateStore, generate_run_id
from stashzero.core.triage import run_triage
from stashzero.core.verifier import verify_run
from stashzero.doctor import run_doctor
from stashzero.registry import build_default_registry

app = typer.Typer(
    name="stashzero",
    help="Inbox Zero for your cross-platform bookmarks — harvest, triage, extract, sink, verify, and safely clean.",
    no_args_is_help=True,
)
plugins_app = typer.Typer(help="Inspect discovered built-in and entry-point plugins.")
review_app = typer.Typer(help="Export human/Agent review sheets and apply decisions.")
snapshot_app = typer.Typer(help="List and search immutable raw backup snapshots for recovery.")

app.add_typer(plugins_app, name="plugins")
app.add_typer(review_app, name="review")
app.add_typer(snapshot_app, name="snapshot")

console = Console()


def _emit_json(payload: Any) -> None:
    typer.echo(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


def _split_csv(value: str | None) -> list[str]:
    if not value:
        return []
    return [part.strip() for part in value.split(",") if part.strip()]


def _print_version(value: bool) -> None:
    if value:
        typer.echo(f"stashzero {__version__}")
        raise typer.Exit()


@app.callback()
def _main_callback(
    version: bool = typer.Option(
        False,
        "--version",
        "-V",
        callback=_print_version,
        is_eager=True,
        help="Show StashZero version and exit.",
    ),
) -> None:
    """StashZero CLI."""


@app.command()
def doctor(
    config: Path | None = typer.Option(None, "--config", "-c", help="Path to config YAML."),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON output."),
) -> None:
    """Check Python version, optional CLI tools (defuddle, yt-dlp, ffmpeg, gh, ASR), and paths."""
    cfg = load_config(config)
    report = run_doctor(cfg)
    if json_output:
        _emit_json(report)
        return

    console.print(f"[bold]StashZero Doctor[/bold] — Python {report['python']['version']}")
    tbl = Table(title="Optional External Tools")
    tbl.add_column("Tool")
    tbl.add_column("Command")
    tbl.add_column("Status")
    tbl.add_column("Path")
    for t in report["tools"]:
        status = "[green]OK[/green]" if t["available"] else "[yellow]optional / missing[/yellow]"
        tbl.add_row(t["name"], t["command"], status, t["path"])
    console.print(tbl)

    ptbl = Table(title="Paths & Environment")
    ptbl.add_column("Item")
    ptbl.add_column("Value")
    for k, info in report["paths"].items():
        mark = "[green]exists[/green]" if info["exists"] else "[yellow]not created yet[/yellow]"
        ptbl.add_row(k, f"{info['path']} ({mark})")
    for k, present in report["env_tokens"].items():
        ptbl.add_row(f"env:{k}", "[green]set[/green]" if present else "[dim]unset[/dim]")
    console.print(ptbl)


@app.command()
def init(
    config: Path | None = typer.Option(
        None,
        "--config",
        "-c",
        help=f"Destination config YAML path (default: {DEFAULT_CONFIG_PATH}).",
    ),
    force: bool = typer.Option(False, "--force", help="Overwrite existing config file."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output."),
) -> None:
    """Create a starter StashZero configuration file."""
    try:
        dest = write_default_config(config, force=force)
    except FileExistsError as exc:
        if json_output:
            _emit_json({"ok": False, "error": str(exc)})
        else:
            console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    if json_output:
        _emit_json({"ok": True, "config_path": str(dest)})
    else:
        console.print(f"[green]Initialized config:[/green] {dest}")


@plugins_app.command("list")
def plugins_list(
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output."),
) -> None:
    """List all discovered built-in and third-party entry-point plugins."""
    reg = build_default_registry()
    info = reg.describe()
    if json_output:
        _emit_json(info)
        return

    ctbl = Table(title="Connectors (Input Plugins)")
    ctbl.add_column("ID")
    ctbl.add_column("Name")
    ctbl.add_column("Cleanup Mode")
    ctbl.add_column("Risk")
    for c in info["connectors"]:
        ctbl.add_row(c["id"], c["display_name"], c["cleanup_mode"], c["risk_level"])
    console.print(ctbl)

    etbl = Table(title="Extractors (Content Plugins)")
    etbl.add_column("ID")
    etbl.add_column("Name")
    etbl.add_column("Priority")
    for e in info["extractors"]:
        etbl.add_row(e["id"], e["display_name"], str(e["priority"]))
    console.print(etbl)

    stbl = Table(title="Sinks (Output Plugins)")
    stbl.add_column("ID")
    stbl.add_column("Name")
    stbl.add_column("Managed Blocks")
    for s in info["sinks"]:
        stbl.add_row(s["id"], s["display_name"], str(s["supports_managed_blocks"]))
    console.print(stbl)


@app.command("export")
def export_cmd(
    sources: str | None = typer.Option(
        None, "--sources", "-s", help="Comma-separated connector IDs (defaults to config)."
    ),
    run_id: str | None = typer.Option(None, "--run-id", help="Explicit run ID."),
    force: bool = typer.Option(
        False, "--force", help="Include items already verified/cleaned in processed-index.json."
    ),
    limit: int | None = typer.Option(
        None, "--limit", help="Cap number of items exported in this batch (great for large backlogs)."
    ),
    since: str | None = typer.Option(
        None, "--since", help="Only export items captured/created on or after YYYY-MM-DD."
    ),
    folders: str | None = typer.Option(
        None, "--folders", help="Only export items from these comma-separated source folders."
    ),
    config: Path | None = typer.Option(None, "--config", "-c", help="Path to config YAML."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output."),
) -> None:
    """Step 1: Harvest metadata only, skip already-processed items, and save immutable snapshot backup."""
    cfg = load_config(config)
    reg = build_default_registry()
    state = StateStore(cfg.resolved_state_dir())
    rid = run_id or generate_run_id()
    ctx = RunContext(run_id=rid, config=cfg, state=state)

    source_list = _split_csv(sources) or list(cfg.default_sources)
    folder_filter = {f.lower() for f in _split_csv(folders)}
    since_dt: datetime | None = None
    if since:
        parsed = datetime.fromisoformat(since)
        since_dt = parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)

    ledger = state.load_ledger()

    async def _run() -> tuple[list[CanonicalItem], int, list[str]]:
        harvested: list[CanonicalItem] = []
        skipped_processed = 0
        warnings: list[str] = []
        for sid in source_list:
            if sid not in reg.connectors:
                warnings.append(f"Unknown connector '{sid}'; skipped.")
                continue
            connector = reg.create_connector(sid, cfg.get_connector_config(sid))
            conn_items = await connector.export_items(ctx)
            for item in conn_items:
                if not force and state.is_processed(item.id, ledger):
                    skipped_processed += 1
                    continue
                if folder_filter and item.source_folder.strip().lower() not in folder_filter:
                    continue
                if since_dt is not None:
                    ref_dt = item.captured_at or item.created_at
                    if ref_dt is not None:
                        ref_utc = ref_dt if ref_dt.tzinfo else ref_dt.replace(tzinfo=UTC)
                        if ref_utc < since_dt:
                            continue
                harvested.append(item)
        return harvested, skipped_processed, warnings

    items, skipped_processed, warnings = asyncio.run(_run())
    if limit is not None and limit >= 0:
        items = items[:limit]

    raw_path, snap_path = state.save_raw_items(rid, items, source_list)

    # Record first-seen entries in ledger (unverified, uncleaned)
    for item in items:
        if item.id not in ledger:
            ledger[item.id] = LedgerEntry(
                item_id=item.id,
                connector=item.connector,
                platform_item_id=item.platform_item_id,
                canonical_url=item.canonical_url,
                title=item.title,
                last_run_id=rid,
            )
        else:
            ledger[item.id].last_run_id = rid
    state.save_ledger(ledger)

    payload = {
        "ok": True,
        "run_id": rid,
        "sources": source_list,
        "exported_count": len(items),
        "skipped_processed": skipped_processed,
        "raw_path": str(raw_path),
        "snapshot_backup": str(snap_path),
        "warnings": warnings,
    }
    if json_output:
        _emit_json(payload)
    else:
        console.print(
            f"[green]Export complete[/green] run_id=[bold]{rid}[/bold] "
            f"items={len(items)} skipped_processed={skipped_processed}"
        )
        console.print(f"Snapshot backup saved: {snap_path}")
        for w in warnings:
            console.print(f"[yellow]Warning:[/yellow] {w}")


@app.command()
def triage(
    run_id: str = typer.Option(..., "--run-id", help="Run ID from export step."),
    check_links: bool = typer.Option(
        False, "--check-links", help="Probe URLs for dead links (HTTP 404/410)."
    ),
    config: Path | None = typer.Option(None, "--config", "-c", help="Path to config YAML."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output."),
) -> None:
    """Step 2: Deduplicate across platforms, check staleness, detect memo hints, and pre-bucket A/B/C/D."""
    cfg = load_config(config)
    state = StateStore(cfg.resolved_state_dir())
    items = state.load_raw_items(run_id)
    results, clusters = asyncio.run(run_triage(items, cfg, check_links=check_links))
    out_path = state.save_triage(run_id, results, clusters)

    tier_counts = {t.value: 0 for t in Tier}
    for r in results:
        tier_counts[r.suggested_tier.value] += 1

    payload = {
        "ok": True,
        "run_id": run_id,
        "total": len(results),
        "dedup_clusters": len(clusters),
        "duplicates": sum(1 for r in results if r.is_duplicate),
        "possibly_stale": sum(1 for r in results if r.possibly_stale),
        "memo_hints": sum(1 for r in results if r.suggested_keep_in_source),
        "tier_counts": tier_counts,
        "triage_path": str(out_path),
    }
    if json_output:
        _emit_json(payload)
    else:
        console.print(
            f"[green]Triage complete[/green] run_id=[bold]{run_id}[/bold] "
            f"tiers={tier_counts} dups={payload['duplicates']} "
            f"stale={payload['possibly_stale']} memo_hints={payload['memo_hints']}"
        )


@review_app.command("export")
def review_export(
    run_id: str = typer.Option(..., "--run-id", help="Run ID from triage step."),
    fmt: Literal["md", "csv", "json"] = typer.Option("md", "--format", "-f", help="md, csv, or json."),
    output: Path | None = typer.Option(None, "--output", "-o", help="Optional custom output path."),
    config: Path | None = typer.Option(None, "--config", "-c", help="Path to config YAML."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output."),
) -> None:
    """Step 3a: Export human/Agent review sheet (with keep_in_source memo toggle)."""
    cfg = load_config(config)
    state = StateStore(cfg.resolved_state_dir())
    items = state.load_raw_items(run_id)
    triage_results, _ = state.load_triage(run_id)
    out_path = output or (state.run_dir(run_id) / f"03_review.{fmt}")
    written = export_review_sheet(items, triage_results, fmt, out_path)

    payload = {"ok": True, "run_id": run_id, "format": fmt, "review_path": str(written)}
    if json_output:
        _emit_json(payload)
    else:
        console.print(f"[green]Review sheet exported:[/green] {written}")


@review_app.command("apply")
def review_apply(
    run_id: str = typer.Option(..., "--run-id", help="Run ID."),
    file: Path = typer.Option(..., "--file", "-f", help="Reviewed .md, .csv, or .json decisions file."),
    config: Path | None = typer.Option(None, "--config", "-c", help="Path to config YAML."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output."),
) -> None:
    """Step 3b: Apply reviewed decisions to the run."""
    cfg = load_config(config)
    state = StateStore(cfg.resolved_state_dir())
    decisions = parse_review_file(file)
    out_path = state.save_decisions(run_id, decisions)

    payload = {
        "ok": True,
        "run_id": run_id,
        "total_decisions": len(decisions),
        "approved": sum(1 for d in decisions if d.approved),
        "keep_in_source": sum(1 for d in decisions if d.keep_in_source),
        "decisions_path": str(out_path),
    }
    if json_output:
        _emit_json(payload)
    else:
        console.print(
            f"[green]Applied {len(decisions)} decisions[/green] "
            f"(approved={payload['approved']}, keep_in_source={payload['keep_in_source']})"
        )


@app.command()
def ingest(
    run_id: str = typer.Option(..., "--run-id", help="Run ID."),
    sinks: str | None = typer.Option(None, "--sinks", help="Comma-separated sink IDs."),
    keyframes: bool = typer.Option(False, "--keyframes", help="Extract video keyframes for Tier A videos."),
    asr: bool = typer.Option(False, "--asr", help="Enable local ASR fallback when video subtitles are missing."),
    offline: bool = typer.Option(False, "--offline", help="Skip live HTTP/CLI extraction; use local exports & metadata only."),
    config: Path | None = typer.Option(None, "--config", "-c", help="Path to config YAML."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output."),
) -> None:
    """Step 4: Extract approved A/B/C items and write into configured Sink(s) with managed-block protection."""
    cfg = load_config(config)
    reg = build_default_registry()
    state = StateStore(cfg.resolved_state_dir())
    ctx = RunContext(
        run_id=run_id,
        config=cfg,
        state=state,
        enable_keyframes=keyframes or cfg.extractors.video.enable_keyframes,
        enable_asr=asr or bool(cfg.extractors.video.asr_command.strip()),
        offline=offline,
    )

    items = state.load_raw_items(run_id)
    item_map = {it.id: it for it in items}
    decisions = state.load_decisions(run_id)
    sink_ids = _split_csv(sinks) or list(cfg.default_sinks)

    router = reg.create_extractor_router()
    sink_instances = [reg.create_sink(sid, cfg.sinks.extra.get(sid)) for sid in sink_ids]

    async def _extract_all() -> tuple[list[ExtractedAsset], list[WriteResult]]:
        extracted_assets: list[ExtractedAsset] = []
        write_results: list[WriteResult] = []
        action_items_by_sink: dict[str, list[ActionItem]] = {s.sink_id: [] for s in sink_instances}

        for dec in decisions:
            if not dec.approved or dec.tier == Tier.D:
                continue
            item = item_map.get(dec.item_id)
            if item is None:
                continue

            # Extract content for Tier A & B (Tier C stays lightweight metadata archive)
            asset: ExtractedAsset | None = None
            if dec.tier in (Tier.A, Tier.B):
                connector = (
                    reg.create_connector(item.connector, cfg.get_connector_config(item.connector))
                    if item.connector in reg.connectors
                    else None
                )
                if connector is not None and connector.capabilities.supports_fetch:
                    asset = await connector.fetch_detail(item, ctx)
                if asset is None:
                    asset = await router.extract(item, dec, ctx)
                extracted_assets.append(asset)

            for sink in sink_instances:
                wr = sink.write_item(item, dec, asset, ctx)
                write_results.append(wr)
                if dec.action_status == ActionStatus.TRY_NOW:
                    action_items_by_sink[sink.sink_id].append(
                        ActionItem(
                            item_id=item.id,
                            title=item.title,
                            context=dec.action_context or "Workflow",
                            url=item.canonical_url or item.url,
                            topic=dec.topic,
                            note_relpath=wr.target_path or None,
                            summary=dec.summary or item.excerpt[:120],
                        )
                    )

        for sink in sink_instances:
            acts = action_items_by_sink.get(sink.sink_id, [])
            if acts:
                sink.update_action_checklist(acts, ctx)

        return extracted_assets, write_results

    assets, writes = asyncio.run(_extract_all())
    assets_path, writes_path = state.save_ingest_artifacts(run_id, assets, writes, sink_ids)

    # Update ledger sink targets
    ledger = state.load_ledger()
    dec_map = {d.item_id: d for d in decisions}
    for wr in writes:
        if wr.item_id in ledger:
            ledger[wr.item_id].sink_targets[wr.sink_id] = wr.target_path
            if wr.item_id in dec_map:
                ledger[wr.item_id].tier = dec_map[wr.item_id].tier
    state.save_ledger(ledger)

    payload = {
        "ok": True,
        "run_id": run_id,
        "sinks": sink_ids,
        "extracted_count": len(assets),
        "writes_count": len(writes),
        "assets_path": str(assets_path),
        "writes_path": str(writes_path),
    }
    if json_output:
        _emit_json(payload)
    else:
        console.print(
            f"[green]Ingest complete[/green] run_id=[bold]{run_id}[/bold] "
            f"extracted={len(assets)} writes={len(writes)} sinks={sink_ids}"
        )


@app.command()
def verify(
    run_id: str = typer.Option(..., "--run-id", help="Run ID."),
    config: Path | None = typer.Option(None, "--config", "-c", help="Path to config YAML."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output."),
) -> None:
    """Step 5: Hard verification gate. Blocks cleanup if any approved item fails integrity or anti-bot checks."""
    cfg = load_config(config)
    reg = build_default_registry()
    state = StateStore(cfg.resolved_state_dir())
    ctx = RunContext(run_id=run_id, config=cfg, state=state)

    items = state.load_raw_items(run_id)
    decisions = state.load_decisions(run_id)
    writes, sink_ids = state.load_write_results(run_id)
    assets = state.load_extracted_assets(run_id)

    sink_map = {
        sid: reg.create_sink(sid, cfg.sinks.extra.get(sid))
        for sid in (sink_ids or cfg.default_sinks)
        if sid in reg.sinks
    }
    records = verify_run(items, decisions, writes, assets, sink_map, ctx)
    out_path = state.save_verification(run_id, records)

    # Update ledger verified flags
    ledger = state.load_ledger()
    by_item: dict[str, list[bool]] = {}
    for rec in records:
        by_item.setdefault(rec.item_id, []).append(rec.verified)
    for iid, flags in by_item.items():
        if iid in ledger:
            ledger[iid].verified = bool(flags) and all(flags)
    state.save_ledger(ledger)

    passed = sum(1 for r in records if r.verified)
    failed = sum(1 for r in records if not r.verified)
    all_ok = failed == 0 and len(records) > 0

    payload = {
        "ok": all_ok,
        "run_id": run_id,
        "passed": passed,
        "failed": failed,
        "verification_path": str(out_path),
        "failures": [
            {"item_id": r.item_id, "sink_id": r.sink_id, "failures": r.failures}
            for r in records
            if not r.verified
        ],
    }
    if json_output:
        _emit_json(payload)
    else:
        if all_ok:
            console.print(f"[green]Verification PASSED[/green] ({passed}/{len(records)} checks ok)")
        else:
            console.print(f"[red]Verification FAILED[/red] (passed={passed}, failed={failed})")
            for f in payload["failures"]:
                console.print(f"  - {f['item_id']} [{f['sink_id']}]: {', '.join(f['failures'])}")

    if not all_ok:
        raise typer.Exit(code=1)


@app.command()
def clean(
    run_id: str = typer.Option(..., "--run-id", help="Run ID."),
    apply: bool = typer.Option(
        False, "--apply", help="Actually execute cleanup on AUTO platforms (default is dry-run)."
    ),
    whitelist_folder: str | None = typer.Option(
        None, "--whitelist-folder", "--keep-folders", help="Comma-separated folder names to NEVER clean."
    ),
    sources: str | None = typer.Option(
        None, "--sources", help="Only clean these comma-separated connectors; others stay organize-only."
    ),
    exclude_sources: str | None = typer.Option(
        None, "--exclude-sources", help="Exclude these comma-separated connectors from cleanup (organize-only)."
    ),
    organize_only: bool = typer.Option(
        False, "--organize-only", help="Record verified watermark only; do not clean any source platform."
    ),
    config: Path | None = typer.Option(None, "--config", "-c", help="Path to config YAML."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output."),
) -> None:
    """Step 6: Safe inbox cleanup (dry-run by default; respects Verification Gate, whitelists, keep_in_source, and organize-only)."""
    cfg = load_config(config)
    reg = build_default_registry()
    state = StateStore(cfg.resolved_state_dir())
    ctx = RunContext(
        run_id=run_id,
        config=cfg,
        state=state,
        whitelist_folders=_split_csv(whitelist_folder),
    )

    items = state.load_raw_items(run_id)
    verifications = state.load_verification(run_id)
    try:
        decisions = state.load_decisions(run_id)
    except FileNotFoundError:
        decisions = []

    connectors = {
        cid: reg.create_connector(cid, cfg.get_connector_config(cid))
        for cid in {it.connector for it in items}
        if cid in reg.connectors
    }

    reports = asyncio.run(
        run_cleanup(
            items=items,
            verification_records=verifications,
            connectors=connectors,
            ctx=ctx,
            dry_run=not apply,
            decisions=decisions,
            include_sources=_split_csv(sources),
            exclude_sources=_split_csv(exclude_sources),
            organize_only=organize_only,
        )
    )

    payload = {
        "ok": True,
        "run_id": run_id,
        "dry_run": not apply,
        "reports": [r.model_dump(mode="json") for r in reports],
    }
    if json_output:
        _emit_json(payload)
    else:
        mode_tag = "[yellow]DRY-RUN[/yellow]" if not apply else "[green]APPLIED[/green]"
        console.print(f"[bold]Cleanup Complete[/bold] ({mode_tag}) run_id={run_id}")
        tbl = Table()
        tbl.add_column("Connector")
        tbl.add_column("Policy")
        tbl.add_column("Mode")
        tbl.add_column("Cleaned / Would")
        tbl.add_column("Kept/Whitelist/OrgOnly")
        tbl.add_column("Unverified Blocked")
        tbl.add_column("Manual Guide")
        for r in reports:
            kept_total = (
                r.skipped_keep_in_source_count
                + r.skipped_whitelisted_count
                + r.skipped_organize_only_count
            )
            tbl.add_row(
                r.connector,
                r.cleanup_policy.value,
                r.cleanup_mode.value,
                f"{r.cleaned_count} / {r.would_clean_count}",
                str(kept_total),
                str(r.skipped_unverified_count),
                r.manual_guide_path or "-",
            )
        console.print(tbl)


@app.command()
def report(
    run_id: str = typer.Option(..., "--run-id", help="Run ID to summarize."),
    save: bool = typer.Option(True, "--save/--no-save", help="Save 07_digest.md into run directory."),
    config: Path | None = typer.Option(None, "--config", "-c", help="Path to config YAML."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output."),
) -> None:
    """Generate a human-readable Inbox Zero Run Digest report."""
    cfg = load_config(config)
    state = StateStore(cfg.resolved_state_dir())
    digest = build_run_digest(run_id, state)
    md = render_digest_markdown(digest)
    digest_path = state.run_dir(run_id) / "07_digest.md"
    if save:
        digest_path.write_text(md, encoding="utf-8")
        digest["digest_path"] = str(digest_path)

    if json_output:
        _emit_json(digest)
    else:
        console.print(md)


@snapshot_app.command("list")
def snapshot_list(
    config: Path | None = typer.Option(None, "--config", "-c", help="Path to config YAML."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output."),
) -> None:
    """List immutable raw backup snapshots saved before triage/cleanup."""
    cfg = load_config(config)
    state = StateStore(cfg.resolved_state_dir())
    snaps = list_snapshots(state)
    if json_output:
        _emit_json({"ok": True, "snapshots": snaps})
        return
    tbl = Table(title="Immutable Raw Snapshots")
    tbl.add_column("Run ID")
    tbl.add_column("Created")
    tbl.add_column("Items")
    tbl.add_column("Sources")
    for s in snaps:
        tbl.add_row(
            str(s.get("run_id", "")),
            str(s.get("created_at", "")),
            str(s.get("item_count", "")),
            ", ".join(s.get("sources", [])),
        )
    console.print(tbl)


@snapshot_app.command("search")
def snapshot_search(
    query: str = typer.Argument(..., help="Keyword to search across titles, URLs, folders, excerpts."),
    run_id: str | None = typer.Option(None, "--run-id", help="Optional run ID to narrow search."),
    limit: int = typer.Option(30, "--limit", help="Maximum matches to return."),
    config: Path | None = typer.Option(None, "--config", "-c", help="Path to config YAML."),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON output."),
) -> None:
    """Search immutable raw snapshots to recover any archived or discarded bookmark."""
    cfg = load_config(config)
    state = StateStore(cfg.resolved_state_dir())
    matches = search_snapshots(state, query, run_id=run_id, limit=limit)
    if json_output:
        _emit_json({"ok": True, "query": query, "count": len(matches), "matches": matches})
        return
    tbl = Table(title=f"Snapshot Matches for '{query}'")
    tbl.add_column("Run ID")
    tbl.add_column("Item ID")
    tbl.add_column("Folder")
    tbl.add_column("Title")
    tbl.add_column("URL")
    for m in matches:
        tbl.add_row(m["run_id"], m["item_id"], m["source_folder"], m["title"], m["url"])
    console.print(tbl)


def main() -> None:
    app()


if __name__ == "__main__":
    main()
