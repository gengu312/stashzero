"""Full offline end-to-end CLI pipeline tests (export -> triage -> review -> ingest -> verify -> clean -> report -> snapshot)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import yaml
from typer.testing import CliRunner

from stashzero.cli import app

FIXTURES = Path(__file__).parent / "fixtures"
runner = CliRunner()


def test_full_offline_e2e_pipeline_and_corrupted_file_blocks_cleanup(tmp_path: Path) -> None:
    # Prepare isolated bookmark copy so apply cleanup modifies only temp file
    bm_copy = tmp_path / "Bookmarks.json"
    shutil.copy2(FIXTURES / "bookmarks_chromium.json", bm_copy)

    vault_dir = tmp_path / "obsidian-vault"
    md_dir = tmp_path / "plain-md"
    json_out = tmp_path / "bundle.jsonl"
    state_dir = tmp_path / "state"
    cfg_path = tmp_path / "config.yaml"

    cfg = {
        "state_dir": str(state_dir),
        "default_sources": ["local-folder", "github-stars", "browser-bookmarks"],
        "default_sinks": ["obsidian", "markdown-folder", "json"],
        "cleanup": {
            "default_policy": "ask",
            "whitelist_folders": ["Bookmarks Bar/Keep Forever"],
        },
        "connectors": {
            "local-folder": {"paths": [str(FIXTURES / "local_notes")], "recursive": True},
            "github-stars": {"export_file": str(FIXTURES / "github_stars_sample.json")},
            "browser-bookmarks": {"files": [str(bm_copy)]},
        },
        "sinks": {
            "obsidian": {"vault_path": str(vault_dir)},
            "markdown-folder": {"output_dir": str(md_dir)},
            "json": {"output_path": str(json_out)},
        },
    }
    cfg_path.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")

    # 1. Export
    res = runner.invoke(
        app, ["export", "--config", str(cfg_path), "--run-id", "e2e-run-1", "--json"]
    )
    assert res.exit_code == 0, res.output
    exp_data = json.loads(res.output)
    assert exp_data["ok"] is True
    assert exp_data["exported_count"] == 7  # 2 local + 2 github + 3 chromium
    assert Path(exp_data["snapshot_backup"]).exists()

    # 2. Triage
    res = runner.invoke(
        app, ["triage", "--config", str(cfg_path), "--run-id", "e2e-run-1", "--json"]
    )
    assert res.exit_code == 0, res.output
    triage_data = json.loads(res.output)
    assert triage_data["total"] == 7
    assert triage_data["memo_hints"] >= 1  # Kyoto coffee memo in 探店 folder

    # 3. Review export + approve all decisions
    res = runner.invoke(
        app,
        [
            "review",
            "export",
            "--config",
            str(cfg_path),
            "--run-id",
            "e2e-run-1",
            "--format",
            "json",
            "--json",
        ],
    )
    assert res.exit_code == 0, res.output
    review_path = Path(json.loads(res.output)["review_path"])
    rows = json.loads(review_path.read_text(encoding="utf-8"))
    for row in rows:
        row["approved"] = True
        row["summary"] = f"Verified digest summary for {row['_context']['title']}."
    review_path.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")

    res = runner.invoke(
        app,
        [
            "review",
            "apply",
            "--config",
            str(cfg_path),
            "--run-id",
            "e2e-run-1",
            "--file",
            str(review_path),
            "--json",
        ],
    )
    assert res.exit_code == 0, res.output
    assert json.loads(res.output)["approved"] == 7

    # 4. Ingest to Obsidian + Plain Markdown + JSON simultaneously (offline)
    res = runner.invoke(
        app, ["ingest", "--config", str(cfg_path), "--run-id", "e2e-run-1", "--offline", "--json"]
    )
    assert res.exit_code == 0, res.output
    ingest_data = json.loads(res.output)
    assert ingest_data["writes_count"] > 0
    assert (vault_dir / "20-Knowledge" / "Actionable-Checklist.md").exists()
    assert (md_dir / "Actionable-Checklist.md").exists()
    assert json_out.exists()

    # 5. Verify -> MUST PASS
    res = runner.invoke(
        app, ["verify", "--config", str(cfg_path), "--run-id", "e2e-run-1", "--json"]
    )
    assert res.exit_code == 0, res.output
    ver_data = json.loads(res.output)
    assert ver_data["ok"] is True
    assert ver_data["failed"] == 0

    # 6. Simulate corruption/deletion of a written Obsidian file -> verify MUST FAIL & block cleanup
    writes_doc = json.loads(
        (state_dir / "runs" / "e2e-run-1" / "04_writes.json").read_text(encoding="utf-8")
    )
    bm_write = next(
        w
        for w in writes_doc["writes"]
        if w["sink_id"] == "obsidian" and w["item_id"].startswith("browser-bookmarks:")
    )
    target_to_break = Path(bm_write["target_path"])
    saved_backup_content = target_to_break.read_text(encoding="utf-8")
    target_to_break.unlink()

    res_fail = runner.invoke(
        app, ["verify", "--config", str(cfg_path), "--run-id", "e2e-run-1", "--json"]
    )
    assert res_fail.exit_code == 1
    fail_data = json.loads(res_fail.output)
    assert fail_data["ok"] is False
    assert fail_data["failed"] >= 1

    # Dry-run clean while broken -> the unverified browser bookmark MUST be blocked
    res_clean_blocked = runner.invoke(
        app,
        [
            "clean",
            "--config",
            str(cfg_path),
            "--run-id",
            "e2e-run-1",
            "--sources",
            "browser-bookmarks",
            "--json",
        ],
    )
    assert res_clean_blocked.exit_code == 0
    bm_rep = next(
        r
        for r in json.loads(res_clean_blocked.output)["reports"]
        if r["connector"] == "browser-bookmarks"
    )
    assert bm_rep["skipped_unverified_count"] >= 1

    # Restore file, re-verify -> passes again, then dry-run + apply clean on browser-bookmarks ONLY
    target_to_break.write_text(saved_backup_content, encoding="utf-8")
    res_ok = runner.invoke(
        app, ["verify", "--config", str(cfg_path), "--run-id", "e2e-run-1", "--json"]
    )
    assert res_ok.exit_code == 0

    res_apply = runner.invoke(
        app,
        [
            "clean",
            "--config",
            str(cfg_path),
            "--run-id",
            "e2e-run-1",
            "--sources",
            "browser-bookmarks",
            "--apply",
            "--json",
        ],
    )
    assert res_apply.exit_code == 0, res_apply.output
    clean_reports = {r["connector"]: r for r in json.loads(res_apply.output)["reports"]}
    # Keep Forever folder protected by whitelist, other 2 browser bookmarks cleaned!
    assert clean_reports["browser-bookmarks"]["cleaned_count"] == 2
    assert clean_reports["browser-bookmarks"]["skipped_whitelisted_count"] == 1
    # github-stars excluded by --sources -> organize_only
    assert clean_reports["github-stars"]["cleanup_policy"] == "organize_only"
    assert clean_reports["github-stars"]["cleaned_count"] == 0

    # 7. Run digest report & snapshot search recovery
    res_rep = runner.invoke(
        app, ["report", "--config", str(cfg_path), "--run-id", "e2e-run-1", "--json"]
    )
    assert res_rep.exit_code == 0
    assert Path(json.loads(res_rep.output)["digest_path"]).exists()

    res_snap = runner.invoke(
        app, ["snapshot", "search", "Resilient", "--config", str(cfg_path), "--json"]
    )
    assert res_snap.exit_code == 0
    snap_data = json.loads(res_snap.output)
    assert snap_data["count"] >= 1
