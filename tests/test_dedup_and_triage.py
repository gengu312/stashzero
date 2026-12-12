"""Tests for URL normalization, cross-platform deduplication, staleness, memo hints, and review sheets."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from stashzero.config import StashZeroConfig
from stashzero.core.dedup import deduplicate_items
from stashzero.core.models import CanonicalItem, DecayProfile, LinkStatus, MediaType, Tier
from stashzero.core.review import export_review_sheet, parse_review_file
from stashzero.core.triage import run_triage
from stashzero.core.url_norm import extract_github_repo, normalize_url


def test_url_normalization_across_platforms() -> None:
    assert (
        normalize_url("https://m.bilibili.com/video/BV1xx411c7mD/?vd_source=abc&spm_id_from=333")
        == "https://www.bilibili.com/video/BV1xx411c7mD"
    )
    assert (
        normalize_url("https://youtu.be/dQw4w9WgXcQ?si=tracking123")
        == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    )
    assert (
        normalize_url("https://mobile.twitter.com/alice/status/123456789?s=20&t=xyz")
        == "https://x.com/alice/status/123456789"
    )
    assert (
        normalize_url("https://github.com/Example-Org/Repo.git/?utm_source=x")
        == "https://github.com/example-org/repo"
    )
    assert extract_github_repo("https://github.com/Example-Org/Repo.git") == (
        "Example-Org",
        "Repo",
    )
    assert (
        normalize_url("https://www.xiaohongshu.com/discovery/item/65a1b2c3d4e5f60718293a4b?xsec_token=foo")
        == "https://www.xiaohongshu.com/explore/65a1b2c3d4e5f60718293a4b"
    )
    assert (
        normalize_url("https://example.com/blog/post/?utm_source=a&b=2&a=1&fbclid=xyz")
        == "https://example.com/blog/post?a=1&b=2"
    )


def test_cross_platform_deduplication() -> None:
    gh = CanonicalItem(
        id="github-stars:example-org/repo",
        connector="github-stars",
        platform_item_id="example-org/repo",
        url="https://github.com/example-org/repo",
        title="example-org/repo — Great CLI",
        excerpt="Fast CLI utility",
        media_type=MediaType.REPO,
    )
    bm = CanonicalItem(
        id="browser-bookmarks:1234",
        connector="browser-bookmarks",
        platform_item_id="1234",
        url="https://github.com/example-org/repo?utm_source=twitter",
        title="Great CLI",
        media_type=MediaType.ARTICLE,
    )
    clusters, dup_map = deduplicate_items([bm, gh])
    assert len(clusters) == 1
    assert clusters[0].primary_id == gh.id
    assert dup_map[bm.id] == gh.id


@pytest.mark.asyncio
async def test_triage_domain_aware_staleness_dead_links_and_memo_hints() -> None:
    cfg = StashZeroConfig()
    now = datetime(2026, 12, 1, tzinfo=UTC)

    items = [
        # Fast-decay old AI workaround -> possibly_stale
        CanonicalItem(
            id="browser-bookmarks:old-ai",
            connector="browser-bookmarks",
            platform_item_id="old-ai",
            url="https://example.com/old-llm-plugin",
            title="Old GPT LLM Plugin Workaround",
            created_at=datetime(2024, 1, 1, tzinfo=UTC),
            media_type=MediaType.ARTICLE,
        ),
        # Slow-decay old recipe & travel memo -> NEVER flagged stale by age, gets memo_hint
        CanonicalItem(
            id="local-folder:recipe",
            connector="local-folder",
            platform_item_id="recipe",
            url="local://探店/ramen.md",
            title="Classic Kyoto Ramen Recipe & Checklist",
            source_folder="探店",
            created_at=datetime(2019, 5, 1, tzinfo=UTC),
            media_type=MediaType.NOTE,
        ),
        # Dead link (HTTP 404)
        CanonicalItem(
            id="browser-bookmarks:dead",
            connector="browser-bookmarks",
            platform_item_id="dead",
            url="https://example.com/gone",
            title="Deleted Guide",
            media_type=MediaType.ARTICLE,
        ),
        # Archived GitHub repo
        CanonicalItem(
            id="github-stars:old/repo",
            connector="github-stars",
            platform_item_id="old/repo",
            url="https://github.com/old/repo",
            title="old/repo",
            media_type=MediaType.REPO,
            raw_meta={"archived": True, "pushed_at": "2023-01-01T00:00:00Z"},
        ),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if "gone" in str(request.url):
            return httpx.Response(404)
        return httpx.Response(200)

    transport = httpx.MockTransport(handler)
    results, _clusters = await run_triage(
        items, cfg, check_links=True, now=now, http_transport=transport
    )
    by_id = {r.item_id: r for r in results}

    assert by_id["browser-bookmarks:old-ai"].decay_profile == DecayProfile.FAST_DECAY
    assert by_id["browser-bookmarks:old-ai"].possibly_stale is True

    assert by_id["local-folder:recipe"].decay_profile == DecayProfile.SLOW_DECAY
    assert by_id["local-folder:recipe"].possibly_stale is False
    assert by_id["local-folder:recipe"].suggested_keep_in_source is True
    assert by_id["local-folder:recipe"].memo_hint != ""

    assert by_id["browser-bookmarks:dead"].link_status == LinkStatus.DEAD
    assert by_id["browser-bookmarks:dead"].suggested_tier == Tier.D

    assert by_id["github-stars:old/repo"].possibly_stale is True
    assert "github_repo_archived" in by_id["github-stars:old/repo"].stale_reasons


@pytest.mark.asyncio
async def test_review_sheet_export_and_apply_all_formats(tmp_path: Path) -> None:
    cfg = StashZeroConfig()
    items = [
        CanonicalItem(
            id="local-folder:memo1",
            connector="local-folder",
            platform_item_id="memo1",
            url="local://探店/coffee.md",
            title="Coffee Shop Memo",
            source_folder="探店",
            media_type=MediaType.NOTE,
        )
    ]
    results, _ = await run_triage(items, cfg)

    # Markdown roundtrip with user edit
    md_path = tmp_path / "review.md"
    export_review_sheet(items, results, "md", md_path)
    md_text = md_path.read_text(encoding="utf-8").replace("| no | local-folder:memo1", "| yes | local-folder:memo1")
    md_path.write_text(md_text, encoding="utf-8")
    md_decs = parse_review_file(md_path)
    assert len(md_decs) == 1
    assert md_decs[0].approved is True
    assert md_decs[0].keep_in_source is True

    # CSV roundtrip
    csv_path = tmp_path / "review.csv"
    export_review_sheet(items, results, "csv", csv_path)
    csv_decs = parse_review_file(csv_path)
    assert len(csv_decs) == 1
    assert csv_decs[0].keep_in_source is True

    # JSON roundtrip
    json_path = tmp_path / "review.json"
    export_review_sheet(items, results, "json", json_path)
    json_decs = parse_review_file(json_path)
    assert len(json_decs) == 1
    assert json_decs[0].keep_in_source is True
