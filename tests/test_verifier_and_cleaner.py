"""Tests for Hard Verification Gate and Safe Cleanup Orchestrator."""

from __future__ import annotations

from pathlib import Path

import pytest

from stashzero.config import StashZeroConfig
from stashzero.connectors.base import BaseConnector, ConnectorCapabilities
from stashzero.core.cleaner import run_cleanup
from stashzero.core.models import (
    CanonicalItem,
    CleanupActionRecord,
    CleanupMode,
    CleanupReport,
    ExtractedAsset,
    MediaType,
    ReviewDecision,
    Tier,
)
from stashzero.core.state import RunContext, StateStore
from stashzero.core.verifier import verify_run
from stashzero.sinks.obsidian import ObsidianSink

VALID_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc`\x00\x00\x00\x02\x00\x01"
    b"\xe2!\xbc3\x00\x00\x00\x00IEND\xaeB`\x82"
)


class _SpyAutoConnector(BaseConnector):
    capabilities = ConnectorCapabilities(
        connector_id="spy-auto",
        display_name="Spy Auto Platform",
        cleanup_mode=CleanupMode.AUTO,
        supports_whitelist_folders=True,
    )

    def __init__(self) -> None:
        super().__init__()
        self.cleaned_ids: list[str] = []

    async def export_items(self, ctx: RunContext) -> list[CanonicalItem]:
        return []

    async def cleanup(
        self,
        verified_items: list[CanonicalItem],
        ctx: RunContext,
        dry_run: bool = True,
    ) -> CleanupReport:
        if not dry_run:
            self.cleaned_ids.extend(it.id for it in verified_items)
        return CleanupReport(
            connector=self.capabilities.connector_id,
            cleanup_mode=CleanupMode.AUTO,
            dry_run=dry_run,
            cleaned_count=0 if dry_run else len(verified_items),
            would_clean_count=len(verified_items) if dry_run else 0,
            actions=[
                CleanupActionRecord(
                    item_id=it.id,
                    connector=self.capabilities.connector_id,
                    platform_item_id=it.platform_item_id,
                    title=it.title,
                    status="would_clean" if dry_run else "cleaned",
                )
                for it in verified_items
            ],
        )


class _SpyManualConnector(BaseConnector):
    capabilities = ConnectorCapabilities(
        connector_id="xiaohongshu",
        display_name="Xiaohongshu",
        cleanup_mode=CleanupMode.MANUAL_GUIDE,
        supports_whitelist_folders=True,
        risk_level="high",
    )

    async def export_items(self, ctx: RunContext) -> list[CanonicalItem]:
        return []


def test_verifier_blocks_anti_bot_broken_image_and_missing_video_transcript(tmp_path: Path) -> None:
    cfg = StashZeroConfig(state_dir=str(tmp_path / "state"))
    cfg.sinks.obsidian.vault_path = str(tmp_path / "vault")
    state = StateStore(cfg.resolved_state_dir())
    ctx = RunContext(run_id="r-ver", config=cfg, state=state)
    sink = ObsidianSink()

    # Item 1: Anti-bot login wall body -> MUST FAIL
    it_bot = CanonicalItem(
        id="spy-auto:bot",
        connector="spy-auto",
        platform_item_id="bot",
        url="https://example.com/protected",
        title="Protected Page",
        media_type=MediaType.ARTICLE,
    )
    # Item 2: Corrupted image attachment -> MUST FAIL
    it_img = CanonicalItem(
        id="spy-auto:badimg",
        connector="spy-auto",
        platform_item_id="badimg",
        url="https://example.com/post",
        title="Post With Broken Image",
        media_type=MediaType.ARTICLE,
    )
    # Item 3: Tier A video with empty transcript -> MUST FAIL unless metadata_only=True
    it_vid = CanonicalItem(
        id="spy-auto:vid",
        connector="spy-auto",
        platform_item_id="vid",
        url="https://example.com/video/1",
        title="Tutorial Video",
        media_type=MediaType.VIDEO,
    )
    state.save_raw_items("r-ver", [it_bot, it_img, it_vid], ["spy-auto"])

    decs = [
        ReviewDecision(item_id=it_bot.id, tier=Tier.A, approved=True, summary="Summary text"),
        ReviewDecision(item_id=it_img.id, tier=Tier.A, approved=True, summary="Summary text"),
        ReviewDecision(item_id=it_vid.id, tier=Tier.A, approved=True, summary="Summary text"),
    ]

    bad_img = tmp_path / "broken.png"
    bad_img.write_bytes(b"<html>404 not an image</html>")

    asset_bot = ExtractedAsset(
        item_id=it_bot.id,
        extractor_id="web_article",
        body_markdown="Checking your browser before accessing... Verify you are human to continue.",
    )
    asset_img = ExtractedAsset(
        item_id=it_img.id,
        extractor_id="web_article",
        body_markdown="# Post\n\nValid body text with enough bytes for sanity threshold check.",
    )
    asset_vid = ExtractedAsset(
        item_id=it_vid.id,
        extractor_id="video",
        body_markdown="# Tutorial Video\n\nMetadata description without any transcript content.",
        transcript_markdown="",
    )

    wr_bot = sink.write_item(it_bot, decs[0], asset_bot, ctx)
    wr_img = sink.write_item(it_img, decs[1], asset_img, ctx)
    wr_img.attachment_paths = [str(bad_img)]
    wr_vid = sink.write_item(it_vid, decs[2], asset_vid, ctx)

    records = verify_run(
        [it_bot, it_img, it_vid],
        decs,
        [wr_bot, wr_img, wr_vid],
        [asset_bot, asset_img, asset_vid],
        {"obsidian": sink},
        ctx,
    )
    rec_map = {r.item_id: r for r in records}
    assert rec_map[it_bot.id].verified is False
    assert any("anti_bot" in f for f in rec_map[it_bot.id].failures)

    assert rec_map[it_img.id].verified is False
    assert any("invalid_image_header" in f for f in rec_map[it_img.id].failures)

    assert rec_map[it_vid.id].verified is False
    assert "tier_a_video_missing_transcript" in rec_map[it_vid.id].failures

    # Marking metadata_only=True allows the video to pass
    decs[2].metadata_only = True
    records2 = verify_run(
        [it_vid], [decs[2]], [wr_vid], [asset_vid], {"obsidian": sink}, ctx
    )
    assert records2[0].verified is True


@pytest.mark.asyncio
async def test_cleaner_enforces_gate_whitelist_keep_in_source_and_organize_only(tmp_path: Path) -> None:
    cfg = StashZeroConfig(state_dir=str(tmp_path / "state"))
    cfg.sinks.obsidian.vault_path = str(tmp_path / "vault")
    cfg.cleanup.whitelist_folders = ["Music"]
    state = StateStore(cfg.resolved_state_dir())
    ctx = RunContext(run_id="r-clean", config=cfg, state=state)
    sink = ObsidianSink()

    it_ok = CanonicalItem(
        id="spy-auto:ok",
        connector="spy-auto",
        platform_item_id="ok",
        url="https://example.com/ok",
        title="Ready To Clean",
        source_folder="Inbox",
    )
    it_keep = CanonicalItem(
        id="spy-auto:memo",
        connector="spy-auto",
        platform_item_id="memo",
        url="https://example.com/memo",
        title="Active Memo Kept In Source",
        source_folder="Inbox",
    )
    it_wl = CanonicalItem(
        id="spy-auto:music",
        connector="spy-auto",
        platform_item_id="music",
        url="https://example.com/song",
        title="Favorite Track",
        source_folder="Music",
    )
    it_unver = CanonicalItem(
        id="spy-auto:unver",
        connector="spy-auto",
        platform_item_id="unver",
        url="https://example.com/unver",
        title="Unverified Item",
        source_folder="Inbox",
    )
    it_xhs = CanonicalItem(
        id="xiaohongshu:n1",
        connector="xiaohongshu",
        platform_item_id="n1",
        url="https://www.xiaohongshu.com/explore/65a1b2c3d4e5f60718293a4b",
        title="Tokyo Coffee Guide",
        source_folder="Travel",
    )

    all_items = [it_ok, it_keep, it_wl, it_unver, it_xhs]
    state.save_raw_items("r-clean", all_items, ["spy-auto", "xiaohongshu"])

    decs = [
        ReviewDecision(item_id=it_ok.id, tier=Tier.D, approved=True),
        ReviewDecision(item_id=it_keep.id, tier=Tier.D, approved=True, keep_in_source=True),
        ReviewDecision(item_id=it_wl.id, tier=Tier.D, approved=True),
        ReviewDecision(item_id=it_unver.id, tier=Tier.A, approved=True),  # No write result -> fails verification!
        ReviewDecision(item_id=it_xhs.id, tier=Tier.D, approved=True),
    ]
    v_recs = verify_run(all_items, decs, [], [], {"obsidian": sink}, ctx)

    spy_auto = _SpyAutoConnector()
    spy_xhs = _SpyManualConnector()
    connectors = {"spy-auto": spy_auto, "xiaohongshu": spy_xhs}

    # 1. Organize-only mode: NOTHING cleaned, NO manual guide generated
    org_reports = await run_cleanup(
        all_items, v_recs, connectors, ctx, dry_run=False, decisions=decs, organize_only=True
    )
    assert spy_auto.cleaned_ids == []
    assert all(r.manual_guide_path is None for r in org_reports)

    # 2. Normal apply: ONLY it_ok is cleaned; it_keep, it_wl, it_unver are strictly blocked; xiaohongshu emits manual guide
    reports = await run_cleanup(
        all_items, v_recs, connectors, ctx, dry_run=False, decisions=decs
    )
    by_conn = {r.connector: r for r in reports}
    assert spy_auto.cleaned_ids == [it_ok.id]
    assert by_conn["spy-auto"].cleaned_count == 1
    assert by_conn["spy-auto"].skipped_keep_in_source_count == 1
    assert by_conn["spy-auto"].skipped_whitelisted_count == 1
    assert by_conn["spy-auto"].skipped_unverified_count == 1

    assert by_conn["xiaohongshu"].manual_guide_path is not None
    guide_text = Path(by_conn["xiaohongshu"].manual_guide_path).read_text(encoding="utf-8")
    assert "Tokyo Coffee Guide" in guide_text
    assert "### Folder: Travel" in guide_text
