"""M3 end-to-end & unit tests for Bilibili, X/Twitter, and Xiaohongshu connectors."""

from __future__ import annotations

import base64
from pathlib import Path

import httpx
import pytest

from stashzero.config import StashZeroConfig
from stashzero.connectors.bilibili import BilibiliConnector, BilibiliRiskControlError
from stashzero.connectors.x import XConnector
from stashzero.connectors.xiaohongshu import XiaohongshuConnector
from stashzero.core.cleaner import run_cleanup
from stashzero.core.models import (
    ActionStatus,
    CleanupMode,
    ReviewDecision,
    Tier,
)
from stashzero.core.state import RunContext, StateStore
from stashzero.core.triage import run_triage
from stashzero.core.verifier import verify_run
from stashzero.registry import build_default_registry
from stashzero.sinks.obsidian import ObsidianSink

FIXTURES = Path(__file__).parent / "fixtures"

VALID_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc`\x00\x00\x00\x02\x00\x01"
    b"\xe2!\xbc3\x00\x00\x00\x00IEND\xaeB`\x82"
    + b"\x00" * 2500
)


@pytest.mark.asyncio
async def test_bilibili_api_export_circuit_breaker_and_batch_unfav(tmp_path: Path) -> None:
    batch_del_calls: list[str] = []

    def handler_ok(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/x/v3/fav/folder/created/list-all":
            return httpx.Response(
                200,
                json={"code": 0, "data": {"list": [{"id": 555, "title": "Tech"}]}},
            )
        if request.url.path == "/x/v3/fav/resource/list":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "has_more": False,
                        "medias": [
                            {
                                "id": 12345,
                                "bvid": "BV1xx411c7mD",
                                "type": 2,
                                "title": "Python Tips",
                                "intro": "Great tips",
                                "upper": {"name": "Coder"},
                                "attr": 0,
                            }
                        ],
                    },
                },
            )
        if request.url.path == "/x/v3/fav/resource/batch-del":
            batch_del_calls.append(request.content.decode("utf-8"))
            return httpx.Response(200, json={"code": 0, "data": {}})
        return httpx.Response(404)

    cfg = StashZeroConfig(state_dir=str(tmp_path / "state"))
    ctx = RunContext(
        run_id="r-bili",
        config=cfg,
        state=StateStore(cfg.resolved_state_dir()),
        http_transport=httpx.MockTransport(handler_ok),
    )

    conn = BilibiliConnector({"uid": "10001"})
    items = await conn.export_items(ctx)
    assert len(items) == 1
    assert items[0].source_folder == "Tech"
    assert items[0].canonical_url == "https://www.bilibili.com/video/BV1xx411c7mD"

    # Dry-run must NOT POST batch-del
    dry = await conn.cleanup(items, ctx, dry_run=True)
    assert dry.would_clean_count == 1
    assert batch_del_calls == []

    # Live apply posts batch-del
    live = await conn.cleanup(items, ctx, dry_run=False)
    assert live.cleaned_count == 1
    assert len(batch_del_calls) == 1
    assert "12345%3A2" in batch_del_calls[0] or "12345:2" in batch_del_calls[0]

    # Circuit breaker test on -412 risk control code
    def handler_412(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": -412, "message": "request was banned"})

    ctx_412 = RunContext(
        run_id="r-bili-412",
        config=cfg,
        state=StateStore(cfg.resolved_state_dir()),
        http_transport=httpx.MockTransport(handler_412),
    )
    with pytest.raises(BilibiliRiskControlError, match="-412"):
        await conn.export_items(ctx_412)

    # Circuit breaker on cleanup halts cleanly with failure warning
    fail_rep = await conn.cleanup(items, ctx_412, dry_run=False)
    assert fail_rep.failed_count == 1
    assert any("-412" in w for w in fail_rep.warnings)


@pytest.mark.asyncio
async def test_social_platforms_e2e_dedup_extract_verify_and_flexible_cleanup(
    tmp_path: Path,
) -> None:
    readme_b64 = base64.b64encode(b"# Awesome Mac CLI\n\nFast Rust utilities.\n").decode("ascii")

    def mock_http(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://t.co/essay123":
            return httpx.Response(301, headers={"location": "https://blog.example.com/durable-pkm"})
        if url == "https://t.co/repo456":
            return httpx.Response(301, headers={"location": "https://github.com/example-org/awesome-mac-cli"})
        if url == "https://blog.example.com/durable-pkm":
            return httpx.Response(
                200,
                text="<html><body><h1>Durable Knowledge Systems</h1><p>Capture, triage, verify, then clear your inbox.</p></body></html>",
                headers={"content-type": "text/html"},
            )
        if request.url.host == "api.github.com" and request.url.path == "/repos/example-org/awesome-mac-cli":
            return httpx.Response(
                200,
                json={
                    "full_name": "example-org/awesome-mac-cli",
                    "html_url": "https://github.com/example-org/awesome-mac-cli",
                    "description": "Fast Rust CLI",
                    "stargazers_count": 4200,
                    "language": "Rust",
                    "archived": False,
                    "pushed_at": "2026-10-15T00:00:00Z",
                    "license": {"spdx_id": "MIT"},
                },
            )
        if request.url.host == "api.github.com" and request.url.path == "/repos/example-org/awesome-mac-cli/readme":
            return httpx.Response(200, json={"content": readme_b64})
        if request.url.host == "img.example.com":
            return httpx.Response(200, content=VALID_PNG, headers={"content-type": "image/png"})
        if request.url.path == "/x/v3/fav/resource/batch-del":
            return httpx.Response(200, json={"code": 0, "data": {}})
        return httpx.Response(404)

    cfg = StashZeroConfig(state_dir=str(tmp_path / "state"))
    cfg.sinks.obsidian.vault_path = str(tmp_path / "vault")
    cfg.cleanup.whitelist_folders = ["Music"]
    state = StateStore(cfg.resolved_state_dir())
    ctx = RunContext(
        run_id="r-social",
        config=cfg,
        state=state,
        http_transport=httpx.MockTransport(mock_http),
    )

    bili = BilibiliConnector({"export_file": str(FIXTURES / "bilibili_sample.json")})
    x_conn = XConnector({"export_file": str(FIXTURES / "x_bookmarks_sample.json")})
    xhs = XiaohongshuConnector({"export_file": str(FIXTURES / "xiaohongshu_sample.json")})

    assert xhs.capabilities.cleanup_mode == CleanupMode.MANUAL_GUIDE
    assert xhs.capabilities.risk_level == "high"
    assert x_conn.capabilities.cleanup_mode == CleanupMode.MANUAL_GUIDE

    bili_items = await bili.export_items(ctx)
    x_items = await x_conn.export_items(ctx)
    xhs_items = await xhs.export_items(ctx)
    all_items = bili_items + x_items + xhs_items

    # Verify t.co links expanded into outbound_urls
    x_essay = next(it for it in x_items if it.platform_item_id == "1890000000000000001")
    assert "https://blog.example.com/durable-pkm" in x_essay.outbound_urls
    assert "https://github.com/example-org/awesome-mac-cli" in x_essay.outbound_urls

    # Save raw snapshot backup
    state.save_raw_items("r-social", all_items, ["bilibili", "x", "xiaohongshu"])

    # Triage
    triage_results, _clusters = await run_triage(all_items, cfg)
    tr_map = {t.item_id: t for t in triage_results}

    # Deleted Bilibili video flagged D automatically
    assert tr_map["bilibili:BV1dead00001"].suggested_tier == Tier.D
    # Xiaohongshu 探店 coffee guide detected as active memo (keep_in_source suggested!)
    assert tr_map["xiaohongshu:65a1b2c3d4e5f60718293a4b"].suggested_keep_in_source is True

    # Build approved decisions (keeping XHS 探店 note in source as memo!)
    decisions: list[ReviewDecision] = []
    for it in all_items:
        tr = tr_map[it.id]
        decisions.append(
            ReviewDecision(
                item_id=it.id,
                tier=Tier.A if it.id in (x_essay.id, "bilibili:BV1xx411c7mD") else tr.suggested_tier,
                action_status=ActionStatus.TRY_NOW if "desk" in it.title.lower() else tr.suggested_action,
                topic=tr.suggested_topic,
                action_context=tr.action_context,
                approved=True,
                keep_in_source=tr.suggested_keep_in_source,
                metadata_only=(it.id == "bilibili:BV1music0001"),
                summary=f"Digest for {it.title}",
            )
        )

    # Extract via default registry router + write to Obsidian
    reg = build_default_registry()
    router = reg.create_extractor_router()
    sink = ObsidianSink()
    item_map = {it.id: it for it in all_items}

    assets = []
    writes = []
    for dec in decisions:
        if dec.tier == Tier.D:
            continue
        it = item_map[dec.item_id]
        asset = await router.extract(it, dec, ctx)
        assets.append(asset)
        writes.append(sink.write_item(it, dec, asset, ctx))

    # Verify X essay got BOTH GitHub repo enrichment AND linked web article enrichment!
    x_asset = next(a for a in assets if a.item_id == x_essay.id)
    assert x_asset.repo_meta.get("full_name") == "example-org/awesome-mac-cli"
    assert "Durable Knowledge Systems" in x_asset.body_markdown
    assert "Fast Rust utilities." in x_asset.body_markdown

    # Verify XHS image post localized its images!
    xhs_desk_asset = next(
        a for a in assets if a.item_id == "xiaohongshu:65a1b2c3d4e5f60718293a4c"
    )
    assert len(xhs_desk_asset.attachments) == 1

    # Hard Verification Gate MUST PASS for every item
    v_recs = verify_run(all_items, decisions, writes, assets, {"obsidian": sink}, ctx)
    assert all(r.verified for r in v_recs), [r for r in v_recs if not r.verified]

    # Cleanup (apply):
    # - Bilibili cleans AI Workflow videos (2 items) while Music folder is whitelisted!
    # - X emits manual guide
    # - Xiaohongshu emits manual guide ONLY for Desk Gear; 探店 memo is skipped (keep_in_source=True)!
    reports = await run_cleanup(
        all_items,
        v_recs,
        {"bilibili": bili, "x": x_conn, "xiaohongshu": xhs},
        ctx,
        dry_run=False,
        decisions=decisions,
    )
    by_conn = {r.connector: r for r in reports}

    assert by_conn["bilibili"].cleaned_count == 2
    assert by_conn["bilibili"].skipped_whitelisted_count == 1

    assert by_conn["x"].manual_guide_path is not None
    assert Path(by_conn["x"].manual_guide_path).exists()

    assert by_conn["xiaohongshu"].skipped_keep_in_source_count == 1
    assert by_conn["xiaohongshu"].manual_guide_path is not None
    xhs_guide = Path(by_conn["xiaohongshu"].manual_guide_path).read_text(encoding="utf-8")
    assert "Minimalist Mechanical Keyboard Desk Setup" in xhs_guide
    assert "Osaka Coffee & Ramen Guide" not in xhs_guide


@pytest.mark.asyncio
async def test_xiaohongshu_html_export(tmp_path: Path) -> None:
    html_file = tmp_path / "xhs.html"
    html_file.write_text(
        '<div><a href="https://www.xiaohongshu.com/explore/65a1b2c3d4e5f60718293a4f?xsec_token=abc">Handmade Ceramic Cups</a></div>',
        encoding="utf-8",
    )
    cfg = StashZeroConfig(state_dir=str(tmp_path / "state"))
    ctx = RunContext(run_id="r-xhs-html", config=cfg, state=StateStore(cfg.resolved_state_dir()))
    conn = XiaohongshuConnector({"export_file": str(html_file)})
    items = await conn.export_items(ctx)
    assert len(items) == 1
    assert items[0].platform_item_id == "65a1b2c3d4e5f60718293a4f"
    assert items[0].title == "Handmade Ceramic Cups"
