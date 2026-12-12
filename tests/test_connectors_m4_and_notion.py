"""M4 tests for YouTube, Zhihu, Douyin connectors and Notion API sink."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import httpx
import pytest

from stashzero.config import StashZeroConfig
from stashzero.connectors.douyin import DouyinConnector
from stashzero.connectors.youtube import YouTubeConnector
from stashzero.connectors.zhihu import ZhihuConnector, ZhihuRiskControlError
from stashzero.core.cleaner import run_cleanup
from stashzero.core.models import (
    ActionItem,
    ActionStatus,
    CanonicalItem,
    CleanupMode,
    ExtractedAsset,
    ReviewDecision,
    Tier,
)
from stashzero.core.state import RunContext, StateStore
from stashzero.core.triage import run_triage
from stashzero.core.verifier import verify_run
from stashzero.sinks.notion import NotionSink

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.mark.asyncio
async def test_youtube_json_and_ytdlp_flat_playlist(tmp_path: Path, monkeypatch) -> None:
    cfg = StashZeroConfig(state_dir=str(tmp_path / "state"))
    ctx = RunContext(run_id="r-yt", config=cfg, state=StateStore(cfg.resolved_state_dir()))

    # 1. JSON export
    conn_json = YouTubeConnector({"export_file": str(FIXTURES / "youtube_sample.json")})
    items = await conn_json.export_items(ctx)
    assert len(items) == 2
    assert items[0].canonical_url == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    assert items[1].is_deleted_upstream is True

    # 2. Mocked yt-dlp --flat-playlist
    ctx.extra["mock_ytdlp"] = True
    conn_pl = YouTubeConnector({"playlist_urls": ["https://www.youtube.com/playlist?list=WL"]})
    sample_stdout = (FIXTURES / "youtube_sample.json").read_text(encoding="utf-8")

    def fake_ytdlp(cmd: list[str]) -> subprocess.CompletedProcess[str]:
        assert "--flat-playlist" in cmd
        return subprocess.CompletedProcess(cmd, 0, stdout=sample_stdout, stderr="")

    monkeypatch.setattr(conn_pl, "_run_ytdlp", fake_ytdlp)
    pl_items = await conn_pl.export_items(ctx)
    assert len(pl_items) == 2
    assert pl_items[0].source_folder == "Watch Later"


@pytest.mark.asyncio
async def test_zhihu_export_api_and_circuit_breaker(tmp_path: Path) -> None:
    cfg = StashZeroConfig(state_dir=str(tmp_path / "state"))
    ctx = RunContext(run_id="r-zhihu", config=cfg, state=StateStore(cfg.resolved_state_dir()))

    # Local JSON export
    conn = ZhihuConnector({"export_file": str(FIXTURES / "zhihu_sample.json")})
    items = await conn.export_items(ctx)
    assert len(items) == 2
    assert items[0].canonical_url == "https://www.zhihu.com/question/550011/answer/88001122"
    assert items[1].canonical_url == "https://zhuanlan.zhihu.com/p/99002233"
    assert items[0].source_folder == "Engineering Fundamentals"

    # Mocked Zhihu Collection API + pagination
    def api_ok(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v4/collections/777/items":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "content": {
                                "id": "123456",
                                "type": "article",
                                "title": "Clean Architecture Notes",
                                "author": {"name": "Architect"},
                                "excerpt": "Clean separation of concerns.",
                            }
                        }
                    ],
                    "paging": {"is_end": True},
                },
            )
        return httpx.Response(404)

    ctx_api = RunContext(
        run_id="r-zhihu-api",
        config=cfg,
        state=StateStore(cfg.resolved_state_dir()),
        http_transport=httpx.MockTransport(api_ok),
    )
    conn_api = ZhihuConnector({"collection_ids": ["777"]})
    api_items = await conn_api.export_items(ctx_api)
    assert len(api_items) == 1
    assert api_items[0].canonical_url == "https://zhuanlan.zhihu.com/p/123456"

    # Circuit breaker on 40362 / HTTP 429
    ctx_429 = RunContext(
        run_id="r-zhihu-429",
        config=cfg,
        state=StateStore(cfg.resolved_state_dir()),
        http_transport=httpx.MockTransport(lambda req: httpx.Response(429)),
    )
    with pytest.raises(ZhihuRiskControlError, match="429"):
        await conn_api.export_items(ctx_429)


@pytest.mark.asyncio
async def test_douyin_strict_manual_guide_and_memo_preservation(tmp_path: Path) -> None:
    cfg = StashZeroConfig(state_dir=str(tmp_path / "state"))
    state = StateStore(cfg.resolved_state_dir())
    ctx = RunContext(run_id="r-dy", config=cfg, state=state)

    conn = DouyinConnector({"export_file": str(FIXTURES / "douyin_sample.json")})
    assert conn.capabilities.cleanup_mode == CleanupMode.MANUAL_GUIDE
    assert conn.capabilities.risk_level == "high"

    items = await conn.export_items(ctx)
    assert len(items) == 2
    state.save_raw_items("r-dy", items, ["douyin"])

    triage_res, _ = await run_triage(items, cfg)
    tr_map = {t.item_id: t for t in triage_res}
    # 菜谱 folder triggers memo_hint -> suggested_keep_in_source=True!
    assert tr_map["douyin:7399001122334455667"].suggested_keep_in_source is True

    decs = [
        ReviewDecision(
            item_id=it.id,
            tier=Tier.D,
            approved=True,
            keep_in_source=tr_map[it.id].suggested_keep_in_source,
        )
        for it in items
    ]
    v_recs = verify_run(items, decs, [], [], {}, ctx)
    reports = await run_cleanup(
        items, v_recs, {"douyin": conn}, ctx, dry_run=False, decisions=decs
    )
    rep = reports[0]
    assert rep.skipped_keep_in_source_count == 1
    assert rep.manual_guide_path is not None
    guide = Path(rep.manual_guide_path).read_text(encoding="utf-8")
    assert "MacBook Window Management Shortcuts" in guide
    assert "10-Minute Stir-Fry Noodles Recipe" not in guide


def test_notion_sink_idempotent_upsert_and_verification(tmp_path: Path) -> None:
    store: dict[str, dict[str, object]] = {}
    calls: list[tuple[str, str]] = []

    def notion_handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.method == "POST" and request.url.path == "/v1/databases/db-123/query":
            body = json.loads(request.content.decode("utf-8"))
            target_sid = body["filter"]["rich_text"]["equals"]
            matches = [p for p in store.values() if p["_sid"] == target_sid]
            return httpx.Response(200, json={"results": matches})

        if request.method == "POST" and request.url.path == "/v1/pages":
            body = json.loads(request.content.decode("utf-8"))
            sid = body["properties"]["stashzero_id"]["rich_text"][0]["text"]["content"]
            page_id = f"page-{len(store) + 1}"
            page_obj = {
                "id": page_id,
                "url": f"https://www.notion.so/{page_id}",
                "archived": False,
                "properties": body["properties"],
                "_sid": sid,
            }
            store[page_id] = page_obj
            return httpx.Response(200, json=page_obj)

        if request.method == "PATCH" and request.url.path.startswith("/v1/pages/"):
            page_id = request.url.path.split("/")[-1]
            body = json.loads(request.content.decode("utf-8"))
            store[page_id]["properties"] = body["properties"]
            return httpx.Response(200, json=store[page_id])

        if request.method == "PATCH" and request.url.path.endswith("/children"):
            return httpx.Response(200, json={"results": []})

        if request.method == "GET" and request.url.path.startswith("/v1/pages/"):
            page_id = request.url.path.split("/")[-1]
            if page_id in store:
                return httpx.Response(200, json=store[page_id])
            return httpx.Response(404)

        return httpx.Response(404)

    cfg = StashZeroConfig(state_dir=str(tmp_path / "state"))
    cfg.sinks.notion.database_id = "db-123"
    state = StateStore(cfg.resolved_state_dir())
    ctx = RunContext(
        run_id="r-notion",
        config=cfg,
        state=state,
        http_transport=httpx.MockTransport(notion_handler),
    )

    sink = NotionSink()
    item = CanonicalItem(
        id="zhihu:article_99002233",
        connector="zhihu",
        platform_item_id="article_99002233",
        url="https://zhuanlan.zhihu.com/p/99002233",
        canonical_url="https://zhuanlan.zhihu.com/p/99002233",
        title="Understanding Python Asyncio Concurrency Patterns",
        tags_raw=["python", "asyncio"],
    )
    dec = ReviewDecision(
        item_id=item.id,
        tier=Tier.A,
        action_status=ActionStatus.REFERENCE,
        topic="workflow/dev",
        approved=True,
        summary="Clean guide to asyncio structured concurrency.",
    )
    asset = ExtractedAsset(
        item_id=item.id,
        extractor_id="passthrough",
        body_markdown="# Asyncio\n\nUse TaskGroup and bounded semaphores.",
    )

    # First write creates page
    wr1 = sink.write_item(item, dec, asset, ctx)
    assert wr1.created is True
    assert wr1.updated is False
    assert len(store) == 1

    # Second write finds existing stashzero_id and updates idempotently (NO duplicate page!)
    dec.summary = "Updated summary v2."
    wr2 = sink.write_item(item, dec, asset, ctx)
    assert wr2.created is False
    assert wr2.updated is True
    assert len(store) == 1
    assert wr2.metadata["notion_page_id"] == wr1.metadata["notion_page_id"]

    # Verification gate checks Notion API GET /pages/{id}
    state.save_raw_items("r-notion", [item], ["zhihu"])
    v_recs = verify_run([item], [dec], [wr2], [asset], {"notion": sink}, ctx)
    assert v_recs[0].verified is True

    # Action checklist writes to_do blocks cleanly
    cl_wr = sink.update_action_checklist(
        [ActionItem(item_id=item.id, title=item.title, context="Workflow", url=item.url)],
        ctx,
    )
    assert cl_wr.created is True

    # If Notion page gets archived/deleted remotely, verification MUST fail!
    store[wr2.metadata["notion_page_id"]]["archived"] = True
    v_recs_archived = verify_run([item], [dec], [wr2], [asset], {"notion": sink}, ctx)
    assert v_recs_archived[0].verified is False
    assert "notion_page_archived" in v_recs_archived[0].failures
