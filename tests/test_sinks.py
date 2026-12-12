"""Tests for Obsidian, Portable Markdown Folder, and JSON sinks including managed-block protection."""

from __future__ import annotations

import json
from pathlib import Path

from stashzero.config import StashZeroConfig
from stashzero.core.models import (
    ActionItem,
    ActionStatus,
    AttachmentAsset,
    CanonicalItem,
    ExtractedAsset,
    MediaType,
    ReviewDecision,
    Tier,
)
from stashzero.core.state import RunContext, StateStore
from stashzero.sinks.json_sink import JsonSink
from stashzero.sinks.managed_block import BEGIN_MARKER, END_MARKER
from stashzero.sinks.markdown_folder import MarkdownFolderSink
from stashzero.sinks.obsidian import ObsidianSink

# Minimal valid 1x1 PNG bytes
VALID_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc`\x00\x00\x00\x02\x00\x01"
    b"\xe2!\xbc3\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _ctx(tmp_path: Path) -> RunContext:
    cfg = StashZeroConfig(state_dir=str(tmp_path / "state"))
    cfg.sinks.obsidian.vault_path = str(tmp_path / "obsidian-vault")
    cfg.sinks.markdown_folder.output_dir = str(tmp_path / "plain-md")
    cfg.sinks.json_sink.output_path = str(tmp_path / "bundle.jsonl")
    return RunContext(run_id="r-sinks", config=cfg, state=StateStore(cfg.resolved_state_dir()))


def test_obsidian_sink_managed_block_protection_and_anti_fragmentation(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    sink = ObsidianSink()

    img = tmp_path / "sample.png"
    img.write_bytes(VALID_PNG)

    item_a = CanonicalItem(
        id="local-folder:deep1",
        connector="local-folder",
        platform_item_id="deep1",
        url="https://example.com/deep-guide",
        canonical_url="https://example.com/deep-guide",
        title="Deep Engineering Guide",
        author="Alice",
        excerpt="A thorough guide to resilient systems.",
        media_type=MediaType.ARTICLE,
        tags_raw=["architecture"],
    )
    dec_a = ReviewDecision(
        item_id=item_a.id,
        tier=Tier.A,
        action_status=ActionStatus.REFERENCE,
        topic="workflow/dev",
        approved=True,
        summary="Core architectural principles for resilient systems.",
    )
    asset_a = ExtractedAsset(
        item_id=item_a.id,
        extractor_id="web_article",
        body_markdown="# Deep Engineering Guide\n\nDetailed body text with enough content to pass verification.",
        attachments=[AttachmentAsset(local_path=str(img), caption="Architecture diagram")],
    )

    wr1 = sink.write_item(item_a, dec_a, asset_a, ctx)
    target = Path(wr1.target_path)
    source = Path(wr1.source_path)
    assert target.exists() and source.exists()
    assert len(wr1.attachment_paths) == 1
    assert Path(wr1.attachment_paths[0]).exists()

    # Simulate user hand-writing notes outside managed markers AND adding custom YAML key
    original = target.read_text(encoding="utf-8")
    assert BEGIN_MARKER in original and END_MARKER in original
    user_annotated = original.replace(
        "stashzero_id: local-folder:deep1",
        "stashzero_id: local-folder:deep1\nmy_custom_rating: 5",
    ) + "\nUSER HANDWRITTEN REFLECTION: Do not ever overwrite this paragraph!\n"
    target.write_text(user_annotated, encoding="utf-8")

    # Re-ingest with updated summary -> user notes and custom YAML key MUST survive untouched!
    dec_a.summary = "Updated AI digest summary v2."
    wr2 = sink.write_item(item_a, dec_a, asset_a, ctx)
    assert wr2.created is False
    after = target.read_text(encoding="utf-8")
    assert "Updated AI digest summary v2." in after
    assert "USER HANDWRITTEN REFLECTION: Do not ever overwrite this paragraph!" in after
    assert "my_custom_rating: 5" in after

    # Tier B items aggregate into ONE topic rollup instead of fragmented notes
    item_b1 = CanonicalItem(
        id="github-stars:org/tool1",
        connector="github-stars",
        platform_item_id="org/tool1",
        url="https://github.com/org/tool1",
        title="Tool One",
        media_type=MediaType.REPO,
    )
    item_b2 = CanonicalItem(
        id="github-stars:org/tool2",
        connector="github-stars",
        platform_item_id="org/tool2",
        url="https://github.com/org/tool2",
        title="Tool Two",
        media_type=MediaType.REPO,
    )
    dec_b1 = ReviewDecision(
        item_id=item_b1.id, tier=Tier.B, action_status=ActionStatus.TRY_NOW, topic="tools/mac", action_context="Mac", approved=True
    )
    dec_b2 = ReviewDecision(
        item_id=item_b2.id, tier=Tier.B, action_status=ActionStatus.TRY_NOW, topic="tools/mac", action_context="Mac", approved=True
    )
    w_b1 = sink.write_item(item_b1, dec_b1, None, ctx)
    w_b2 = sink.write_item(item_b2, dec_b2, None, ctx)
    assert w_b1.target_path == w_b2.target_path
    rollup_text = Path(w_b1.target_path).read_text(encoding="utf-8")
    assert "Tool One" in rollup_text and "Tool Two" in rollup_text

    # Re-running item_b1 must NOT duplicate its row
    sink.write_item(item_b1, dec_b1, None, ctx)
    assert Path(w_b1.target_path).read_text(encoding="utf-8").count("id:github-stars:org/tool1") == 1

    # Actionable Checklist preserves user-checked [x] state
    cl_wr = sink.update_action_checklist(
        [
            ActionItem(item_id=item_b1.id, title="Tool One", context="Mac", url=item_b1.url),
            ActionItem(item_id=item_b2.id, title="Tool Two", context="Mac", url=item_b2.url),
        ],
        ctx,
    )
    cl_path = Path(cl_wr.target_path)
    cl_text = cl_path.read_text(encoding="utf-8")
    cl_path.write_text(cl_text.replace("- [ ] [Tool One]", "- [x] [Tool One]"), encoding="utf-8")

    # Re-run checklist update: Tool One stays checked [x]
    sink.update_action_checklist(
        [ActionItem(item_id=item_b1.id, title="Tool One", context="Mac", url=item_b1.url)], ctx
    )
    assert "- [x] [Tool One]" in cl_path.read_text(encoding="utf-8")


def test_markdown_folder_sink_has_zero_wikilinks(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    sink = MarkdownFolderSink()

    item = CanonicalItem(
        id="local-folder:portable1",
        connector="local-folder",
        platform_item_id="portable1",
        url="https://example.com/portable",
        title="Portable Note",
        media_type=MediaType.ARTICLE,
    )
    dec = ReviewDecision(
        item_id=item.id,
        tier=Tier.A,
        action_status=ActionStatus.TRY_NOW,
        topic="workflow/dev",
        action_context="Workflow",
        approved=True,
        summary="Clean standard Markdown without wikilinks.",
    )
    asset = ExtractedAsset(
        item_id=item.id,
        extractor_id="passthrough",
        body_markdown="# Portable Note\n\nBody content written in standard Markdown syntax.",
    )
    wr = sink.write_item(item, dec, asset, ctx)
    text = Path(wr.target_path).read_text(encoding="utf-8")
    assert "[[" not in text and "]]" not in text
    assert "[Open Source Note](" in text

    vrec = sink.verify_written(wr, ctx)
    assert vrec.verified is True


def test_json_sink_idempotent_upsert(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    sink = JsonSink()
    item = CanonicalItem(
        id="github-stars:org/demo",
        connector="github-stars",
        platform_item_id="org/demo",
        url="https://github.com/org/demo",
        title="Demo Repo",
    )
    dec = ReviewDecision(item_id=item.id, tier=Tier.B, approved=True)

    wr1 = sink.write_item(item, dec, None, ctx)
    wr2 = sink.write_item(item, dec, None, ctx)
    assert wr1.created is True and wr2.updated is True

    lines = Path(wr2.target_path).read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["stashzero_id"] == item.id
    assert sink.verify_written(wr2, ctx).verified is True
