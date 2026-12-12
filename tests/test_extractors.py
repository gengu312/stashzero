"""Tests for M2 multimodal extractors: web_article, video (subtitle/ASR/keyframes), github_repo, image_post, screenshots."""

from __future__ import annotations

import base64
import json
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from stashzero.config import StashZeroConfig
from stashzero.connectors.screenshots import ScreenshotsConnector
from stashzero.core.dedup import deduplicate_items
from stashzero.core.models import CanonicalItem, MediaType, ReviewDecision, Tier
from stashzero.core.state import RunContext, StateStore
from stashzero.core.verifier import verify_run
from stashzero.extractors.base import ExtractorRouter, PassthroughExtractor
from stashzero.extractors.github_repo import GitHubRepoExtractor
from stashzero.extractors.image_post import ImagePostExtractor
from stashzero.extractors.screenshots import ScreenshotsExtractor
from stashzero.extractors.video import VideoExtractor, parse_subtitle_to_markdown
from stashzero.extractors.web_article import WebArticleExtractor, is_ignored_image_url
from stashzero.sinks.obsidian import ObsidianSink

# Valid PNG padded above min_image_bytes for testing real image localization
VALID_PNG_HEADER = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc`\x00\x00\x00\x02\x00\x01"
    b"\xe2!\xbc3\x00\x00\x00\x00IEND\xaeB`\x82"
)
LARGE_VALID_PNG = VALID_PNG_HEADER + b"\x00" * 3000


def _make_ctx(tmp_path: Path, transport: httpx.AsyncBaseTransport | None = None) -> RunContext:
    cfg = StashZeroConfig(state_dir=str(tmp_path / "state"))
    cfg.sinks.obsidian.vault_path = str(tmp_path / "vault")
    return RunContext(
        run_id="r-m2",
        config=cfg,
        state=StateStore(cfg.resolved_state_dir()),
        http_transport=transport,
    )


@pytest.mark.asyncio
async def test_web_article_fallback_and_image_filtering_and_antibot_rejection(tmp_path: Path) -> None:
    assert is_ignored_image_url("https://cdn.example.com/user-avatar.png") is True
    assert is_ignored_image_url("https://cdn.example.com/pixel-1x1.gif") is True
    assert is_ignored_image_url("https://cdn.example.com/architecture-diagram.png") is False

    html_ok = """
    <html>
      <head><title>Resilient Systems Design</title></head>
      <body>
        <nav>Skip this nav</nav>
        <article>
          <h1>Resilient Systems Design</h1>
          <p>Always verify invariants before mutating external state.</p>
          <img src="/images/avatar-author.png" alt="Avatar" />
          <img src="/images/tiny-pixel.png" alt="Pixel" />
          <img src="/images/diagram.png" alt="Core Diagram" />
        </article>
      </body>
    </html>
    """
    html_antibot = "<html><body><h1>Just a moment...</h1><p>Checking your browser before accessing... Verify you are human.</p></body></html>"

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/good":
            return httpx.Response(200, text=html_ok, headers={"content-type": "text/html"})
        if path == "/bot":
            return httpx.Response(200, text=html_antibot, headers={"content-type": "text/html"})
        if path == "/images/diagram.png":
            return httpx.Response(200, content=LARGE_VALID_PNG, headers={"content-type": "image/png"})
        if path == "/images/tiny-pixel.png":
            return httpx.Response(200, content=VALID_PNG_HEADER, headers={"content-type": "image/png"})
        return httpx.Response(404)

    ctx = _make_ctx(tmp_path, transport=httpx.MockTransport(handler))
    ext = WebArticleExtractor()

    good_item = CanonicalItem(
        id="browser-bookmarks:good",
        connector="browser-bookmarks",
        platform_item_id="good",
        url="https://example.com/good",
        canonical_url="https://example.com/good",
        title="Resilient Systems Design",
        media_type=MediaType.ARTICLE,
    )
    dec_good = ReviewDecision(item_id=good_item.id, tier=Tier.A, approved=True)
    asset = await ext.extract(good_item, dec_good, ctx)

    assert "Always verify invariants" in asset.body_markdown
    assert "Skip this nav" not in asset.body_markdown
    # Avatar skipped by URL filter, tiny pixel skipped by min_image_bytes, diagram downloaded!
    assert len(asset.attachments) == 1
    assert Path(asset.attachments[0].local_path).exists()
    assert asset.attachments[0].local_path in asset.body_markdown

    # Anti-bot page extracted -> Verifier MUST reject it!
    bot_item = CanonicalItem(
        id="browser-bookmarks:bot",
        connector="browser-bookmarks",
        platform_item_id="bot",
        url="https://example.com/bot",
        canonical_url="https://example.com/bot",
        title="Protected Article",
        media_type=MediaType.ARTICLE,
    )
    dec_bot = ReviewDecision(item_id=bot_item.id, tier=Tier.A, approved=True)
    bot_asset = await ext.extract(bot_item, dec_bot, ctx)

    ctx.state.save_raw_items("r-m2", [good_item, bot_item], ["browser-bookmarks"])
    sink = ObsidianSink()
    wr_good = sink.write_item(good_item, dec_good, asset, ctx)
    wr_bot = sink.write_item(bot_item, dec_bot, bot_asset, ctx)

    recs = verify_run(
        [good_item, bot_item],
        [dec_good, dec_bot],
        [wr_good, wr_bot],
        [asset, bot_asset],
        {"obsidian": sink},
        ctx,
    )
    by_id = {r.item_id: r for r in recs}
    assert by_id[good_item.id].verified is True
    assert by_id[bot_item.id].verified is False
    assert any("anti_bot" in f for f in by_id[bot_item.id].failures)


@pytest.mark.asyncio
async def test_video_subtitle_first_parsing(tmp_path: Path, monkeypatch) -> None:
    sample_vtt = """WEBVTT

00:00:01.000 --> 00:00:04.000
Hello world

00:00:04.000 --> 00:00:07.000
Hello world

00:00:07.000 --> 00:00:11.000
<b>Second line</b> of tutorial
"""
    parsed = parse_subtitle_to_markdown(sample_vtt)
    assert parsed.count("Hello world") == 1
    assert "`00:07` Second line of tutorial" in parsed

    ctx = _make_ctx(tmp_path)
    ctx.extra["mock_video_tools"] = True
    ext = VideoExtractor()
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], timeout: int = 300) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        if "--write-sub" in cmd:
            out_idx = cmd.index("-o") + 1
            sub_dir = Path(cmd[out_idx]).parent
            (sub_dir / "video.zh-CN.vtt").write_text(sample_vtt, encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(ext, "_run_subprocess", fake_run)

    item = CanonicalItem(
        id="bilibili:BV1xx411c7mD",
        connector="bilibili",
        platform_item_id="BV1xx411c7mD",
        url="https://www.bilibili.com/video/BV1xx411c7mD",
        title="Bilibili Tutorial",
        media_type=MediaType.VIDEO,
    )
    dec = ReviewDecision(item_id=item.id, tier=Tier.A, approved=True)
    asset = await ext.extract(item, dec, ctx)

    assert asset.transcript_source == "subtitle"
    assert "Second line of tutorial" in asset.transcript_markdown
    # Because subtitles succeeded, audio download must NOT have been called
    assert all("-x" not in c for c in calls)


@pytest.mark.asyncio
async def test_video_asr_fallback_and_temp_audio_deletion_invariant(
    tmp_path: Path, monkeypatch
) -> None:
    """Verify temp audio is ALWAYS deleted immediately after ASR (both on success AND on error)."""
    ctx = _make_ctx(tmp_path)
    ctx.enable_asr = True
    ctx.enable_keyframes = True
    ctx.config.extractors.video.asr_command = "fake-asr --input {audio} --output {out}"
    ctx.config.extractors.video.max_keyframes = 3
    ctx.extra["mock_video_tools"] = True

    ext = VideoExtractor()
    created_temp_audio_paths: list[Path] = []
    created_temp_video_paths: list[Path] = []

    def fake_run(cmd: list[str], timeout: int = 300) -> subprocess.CompletedProcess[str]:
        if "--write-sub" in cmd:
            # No subtitles available -> force ASR fallback
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        if "-x" in cmd and "--audio-format" in cmd:
            out_idx = cmd.index("-o") + 1
            audio_dir = Path(cmd[out_idx]).parent
            wav_file = audio_dir / "audio.wav"
            wav_file.write_bytes(b"RIFF....WAVEfakeaudio")
            created_temp_audio_paths.append(wav_file)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        if cmd[0] == "fake-asr":
            out_idx = cmd.index("--output") + 1
            Path(cmd[out_idx]).write_text("Transcribed speech via local ASR engine.", encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        if "--dump-single-json" in cmd:
            chapters = [
                {"start_time": i * 30.0, "title": f"Chapter {i + 1}"} for i in range(6)
            ]
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"chapters": chapters}), stderr="")
        if "worstvideo[height>=360]" in " ".join(cmd):
            out_idx = cmd.index("-o") + 1
            vdir = Path(cmd[out_idx]).parent
            vfile = vdir / "video.mp4"
            vfile.write_bytes(b"fakevideo")
            created_temp_video_paths.append(vfile)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        if cmd[0] == "ffmpeg":
            out_frame = Path(cmd[-1])
            out_frame.write_bytes(LARGE_VALID_PNG)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(ext, "_run_subprocess", fake_run)

    item = CanonicalItem(
        id="youtube:abc123456",
        connector="youtube",
        platform_item_id="abc123456",
        url="https://www.youtube.com/watch?v=abc123456",
        title="Visual Architecture Walkthrough",
        media_type=MediaType.VIDEO,
    )
    dec = ReviewDecision(item_id=item.id, tier=Tier.A, approved=True)
    asset = await ext.extract(item, dec, ctx)

    assert asset.transcript_source == "asr"
    assert "Transcribed speech via local ASR engine." in asset.transcript_markdown
    # Keyframes strictly capped at max_keyframes=3 even though video had 6 chapters
    assert len(asset.keyframes) == 3
    assert all(Path(kf.local_path).exists() for kf in asset.keyframes)

    # HARD INVARIANT: temp audio & temp video MUST be deleted immediately!
    assert len(created_temp_audio_paths) == 1
    assert not created_temp_audio_paths[0].exists()
    assert len(created_temp_video_paths) == 1
    assert not created_temp_video_paths[0].exists()

    # Also test invariant when ASR raises an unexpected error!
    fail_audio_paths: list[Path] = []

    def fake_run_crash(cmd: list[str], timeout: int = 300) -> subprocess.CompletedProcess[str]:
        if "-x" in cmd:
            audio_dir = Path(cmd[cmd.index("-o") + 1]).parent
            wf = audio_dir / "audio.wav"
            wf.write_bytes(b"RIFF....WAVE")
            fail_audio_paths.append(wf)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        if cmd[0] == "fake-asr":
            raise RuntimeError("ASR OOM crash")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(ext, "_run_subprocess", fake_run_crash)
    with pytest.raises(RuntimeError, match="ASR OOM crash"):
        ext._run_audio_asr_with_guaranteed_cleanup(
            item.url, "yt-dlp", "fake-asr --input {audio} --output {out}", tmp_path / "crash_work"
        )
    assert len(fail_audio_paths) == 1
    assert not fail_audio_paths[0].exists()


@pytest.mark.asyncio
async def test_github_repo_outbound_enrichment(tmp_path: Path) -> None:
    readme_b64 = base64.b64encode(b"# SuperTool\n\nAutomates your workflow cleanly.\n").decode("ascii")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/repos/demo-org/supertool":
            return httpx.Response(
                200,
                json={
                    "full_name": "demo-org/supertool",
                    "html_url": "https://github.com/demo-org/supertool",
                    "description": "Fast workflow tool",
                    "stargazers_count": 9876,
                    "language": "Python",
                    "archived": False,
                    "pushed_at": "2026-11-01T00:00:00Z",
                    "license": {"spdx_id": "MIT"},
                    "topics": ["cli", "workflow"],
                },
            )
        if request.url.path == "/repos/demo-org/supertool/readme":
            return httpx.Response(200, json={"content": readme_b64})
        return httpx.Response(404)

    ctx = _make_ctx(tmp_path, transport=httpx.MockTransport(handler))
    router = ExtractorRouter([GitHubRepoExtractor(), PassthroughExtractor()])

    tweet = CanonicalItem(
        id="x:999",
        connector="x",
        platform_item_id="999",
        url="https://x.com/alice/status/999",
        title="Check out this awesome workflow CLI!",
        excerpt="Just discovered demo-org/supertool — saves hours every week.",
        media_type=MediaType.THREAD,
        outbound_urls=["https://github.com/demo-org/supertool"],
        raw_meta={"body_markdown": "Just discovered demo-org/supertool — saves hours every week."},
    )
    dec = ReviewDecision(item_id=tweet.id, tier=Tier.A, approved=True)
    asset = await router.extract(tweet, dec, ctx)

    assert asset.extractor_id == "passthrough"
    assert asset.repo_meta["stargazers_count"] == 9876
    assert "Automates your workflow cleanly." in asset.body_markdown
    assert "Just discovered demo-org/supertool" in asset.body_markdown


@pytest.mark.asyncio
async def test_image_post_and_screenshots_dedup_and_ocr_hook(tmp_path: Path) -> None:
    # Create two identical screenshots and one distinct screenshot
    shots_dir = tmp_path / "shots"
    shots_dir.mkdir()
    (shots_dir / "shot_a.png").write_bytes(LARGE_VALID_PNG)
    (shots_dir / "shot_a_copy.png").write_bytes(LARGE_VALID_PNG)
    (shots_dir / "shot_b.png").write_bytes(VALID_PNG_HEADER + b"\x01" * 2500)

    # Tiny Python OCR hook script
    ocr_script = tmp_path / "fake_ocr.py"
    ocr_script.write_text(
        "import sys; from pathlib import Path\n"
        "Path(sys.argv[2]).write_text(f'OCR text from {Path(sys.argv[1]).name}', encoding='utf-8')\n",
        encoding="utf-8",
    )

    ctx = _make_ctx(tmp_path)
    ctx.config.extractors.screenshots.ocr_command = f"{sys.executable} {ocr_script} {{image}} {{out}}"
    ctx.config.extractors.image_post.ocr_command = f"{sys.executable} {ocr_script} {{image}} {{out}}"

    conn = ScreenshotsConnector({"paths": [str(shots_dir)]})
    shot_items = await conn.export_items(ctx)
    assert len(shot_items) == 3

    # Content-hash dedup collapses shot_a and shot_a_copy into 1 cluster!
    clusters, dup_map = deduplicate_items(shot_items)
    assert len(clusters) == 1
    assert clusters[0].reason == "content_hash"
    assert len(dup_map) == 1

    # Screenshots extractor copies image and runs OCR hook
    s_ext = ScreenshotsExtractor()
    s_asset = await s_ext.extract(
        shot_items[0], ReviewDecision(item_id=shot_items[0].id, tier=Tier.B, approved=True), ctx
    )
    assert len(s_asset.attachments) == 1
    assert "OCR text from" in s_asset.ocr_text

    # ImagePostExtractor deduplicates duplicate images inside one multi-image post
    post_item = CanonicalItem(
        id="xiaohongshu:post1",
        connector="xiaohongshu",
        platform_item_id="post1",
        url="https://www.xiaohongshu.com/explore/65a1b2c3d4e5f60718293a4b",
        title="Desk Setup Inspiration",
        media_type=MediaType.IMAGE_POST,
        raw_meta={
            "images": [
                str(shots_dir / "shot_a.png"),
                str(shots_dir / "shot_a_copy.png"),  # identical hash -> deduplicated!
                str(shots_dir / "shot_b.png"),
            ]
        },
    )
    ip_ext = ImagePostExtractor()
    ip_asset = await ip_ext.extract(
        post_item, ReviewDecision(item_id=post_item.id, tier=Tier.A, approved=True), ctx
    )
    assert len(ip_asset.attachments) == 2
    assert "OCR text from" in ip_asset.ocr_text
