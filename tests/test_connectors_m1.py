"""Tests for M1 zero-risk connectors: local-folder, github-stars, browser-bookmarks."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import httpx
import pytest

from stashzero.config import StashZeroConfig
from stashzero.connectors.browser_bookmarks import BrowserBookmarksConnector
from stashzero.connectors.github_stars import GitHubStarsConnector
from stashzero.connectors.local_folder import LocalFolderConnector
from stashzero.core.models import CleanupMode
from stashzero.core.state import RunContext, StateStore

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.mark.asyncio
async def test_local_folder_connector_read_only(tmp_path: Path) -> None:
    cfg = StashZeroConfig(state_dir=str(tmp_path / "state"))
    ctx = RunContext(run_id="r1", config=cfg, state=StateStore(cfg.resolved_state_dir()))

    conn = LocalFolderConnector({"paths": [str(FIXTURES / "local_notes")], "recursive": True})
    assert conn.capabilities.cleanup_mode == CleanupMode.WATERMARK_ONLY
    items = await conn.export_items(ctx)
    assert len(items) == 2
    folders = {it.source_folder for it in items}
    assert "Workflow" in folders
    assert "探店" in folders
    assert all(it.raw_meta.get("body_markdown") for it in items)


@pytest.mark.asyncio
async def test_github_stars_export_and_cleanup_with_mock_http(tmp_path: Path) -> None:
    deleted_paths: list[str] = []
    fixture_payload = json.loads((FIXTURES / "github_stars_sample.json").read_text(encoding="utf-8"))

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/user/starred":
            return httpx.Response(200, json=fixture_payload)
        if request.method == "DELETE" and request.url.path.startswith("/user/starred/"):
            deleted_paths.append(request.url.path)
            return httpx.Response(204)
        return httpx.Response(404)

    cfg = StashZeroConfig(state_dir=str(tmp_path / "state"))
    ctx = RunContext(
        run_id="r-gh",
        config=cfg,
        state=StateStore(cfg.resolved_state_dir()),
        http_transport=httpx.MockTransport(handler),
    )

    conn = GitHubStarsConnector()
    items = await conn.export_items(ctx)
    assert len(items) == 2
    assert any(it.raw_meta.get("archived") is True for it in items)

    # Dry-run never hits DELETE
    dry_report = await conn.cleanup(items, ctx, dry_run=True)
    assert dry_report.would_clean_count == 2
    assert dry_report.cleaned_count == 0
    assert deleted_paths == []

    # Apply unstars cleanly
    live_report = await conn.cleanup(items, ctx, dry_run=False)
    assert live_report.cleaned_count == 2
    assert len(deleted_paths) == 2


@pytest.mark.asyncio
async def test_browser_bookmarks_netscape_and_chromium_backup_before_prune(tmp_path: Path) -> None:
    html_copy = tmp_path / "bookmarks.html"
    json_copy = tmp_path / "Bookmarks.json"
    shutil.copy2(FIXTURES / "bookmarks_netscape.html", html_copy)
    shutil.copy2(FIXTURES / "bookmarks_chromium.json", json_copy)

    cfg = StashZeroConfig(state_dir=str(tmp_path / "state"))
    state = StateStore(cfg.resolved_state_dir())
    ctx = RunContext(run_id="r-bm", config=cfg, state=state)

    conn = BrowserBookmarksConnector({"files": [str(html_copy), str(json_copy)]})
    items = await conn.export_items(ctx)
    assert len(items) == 6
    folders = {it.source_folder for it in items}
    assert "Mac Tools" in folders
    assert "Bookmarks Bar/Dev" in folders
    assert "Music" in folders

    # Prune one chromium item + one netscape item
    to_prune = [
        it for it in items if "resilient-pipelines" in it.url or "macos-automation-guide" in it.url
    ]
    assert len(to_prune) == 2

    report = await conn.cleanup(to_prune, ctx, dry_run=False)
    assert report.cleaned_count == 2

    # Backups must exist in backups/r-bm/
    backup_dir = state.backup_dir("r-bm")
    assert (backup_dir / "bookmarks_backup_Bookmarks.json").exists()
    assert (backup_dir / "bookmarks_backup_bookmarks.html").exists()

    # Pruned URLs removed while remaining items stay intact
    updated_json = json_copy.read_text(encoding="utf-8")
    assert "resilient-pipelines" not in updated_json
    assert "algorithms-fundamentals" in updated_json

    updated_html = html_copy.read_text(encoding="utf-8")
    assert "macos-automation-guide" not in updated_html
    assert "focus-playlist" in updated_html
