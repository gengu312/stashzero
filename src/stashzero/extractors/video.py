"""Video extractor: yt-dlp subtitles first -> audio-only + pluggable ASR hook -> immediate audio cleanup -> optional ffmpeg keyframes."""

from __future__ import annotations

import hashlib
import json
import re
import shlex
import shutil
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from stashzero.core.models import (
    AttachmentAsset,
    CanonicalItem,
    ExtractedAsset,
    MediaType,
    ReviewDecision,
    Tier,
)
from stashzero.core.state import RunContext
from stashzero.core.verifier import is_valid_image_file
from stashzero.extractors.base import BaseExtractor

_VIDEO_HOSTS = {
    "bilibili.com",
    "www.bilibili.com",
    "m.bilibili.com",
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "youtu.be",
    "douyin.com",
    "www.douyin.com",
}

_VTT_TIMESTAMP_RE = re.compile(
    r"^(?:(\d{2}):)?(\d{2}):(\d{2})[.,]\d{3}\s*-->\s*(?:(?:\d{2}:)?\d{2}:\d{2}[.,]\d{3})"
)
_TAG_RE = re.compile(r"<[^>]+>")


def parse_subtitle_to_markdown(raw_text: str) -> str:
    """Parse WebVTT or SRT subtitle file into clean, deduplicated timestamped Markdown."""
    lines_out: list[str] = []
    last_spoken = ""
    current_ts = ""

    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith(("WEBVTT", "Kind:", "Language:", "NOTE")):
            continue
        if line.isdigit():
            # SRT sequence number
            continue
        m = _VTT_TIMESTAMP_RE.match(line)
        if m:
            hh = m.group(1) or "00"
            mm = m.group(2)
            ss = m.group(3)
            current_ts = f"{hh}:{mm}:{ss}" if hh != "00" else f"{mm}:{ss}"
            continue

        cleaned = _TAG_RE.sub("", line).strip()
        cleaned = re.sub(r"\s+", " ", cleaned)
        if not cleaned or cleaned == last_spoken:
            continue
        last_spoken = cleaned
        if current_ts:
            lines_out.append(f"- `{current_ts}` {cleaned}")
        else:
            lines_out.append(f"- {cleaned}")

    return "\n".join(lines_out).strip()


def _format_cmd_template(template: str, replacements: dict[str, str]) -> list[str]:
    """Safely tokenize an external CLI command template without using shell=True."""
    tokens = shlex.split(template)
    resolved: list[str] = []
    for tok in tokens:
        out = tok
        for key, val in replacements.items():
            out = out.replace("{" + key + "}", val)
        resolved.append(out)
    return resolved


class VideoExtractor(BaseExtractor):
    """Extracts video transcripts (subtitle-first, ASR fallback with guaranteed temp-audio deletion) and optional keyframes."""

    extractor_id = "video"
    display_name = "Video (yt-dlp Subtitles -> Pluggable ASR -> Optional Keyframes)"
    priority = 20

    def can_handle(self, item: CanonicalItem) -> bool:
        if item.media_type == MediaType.VIDEO:
            return True
        url = (item.canonical_url or item.url or "").strip()
        if url.startswith(("http://", "https://")):
            host = urlsplit(url).netloc.lower()
            if host in _VIDEO_HOSTS:
                return True
        return False

    def _run_subprocess(
        self,
        cmd: list[str],
        timeout: int = 300,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )

    def _try_fetch_subtitles(
        self,
        url: str,
        ytdlp: str,
        langs: list[str],
        work_dir: Path,
    ) -> str:
        sub_dir = work_dir / "subs"
        sub_dir.mkdir(parents=True, exist_ok=True)
        cmd = [
            ytdlp,
            "--skip-download",
            "--write-sub",
            "--write-auto-sub",
            "--sub-langs",
            ",".join(langs),
            "--sub-format",
            "vtt/srt/best",
            "-o",
            str(sub_dir / "video.%(ext)s"),
            url,
        ]
        self._run_subprocess(cmd, timeout=120)

        # Look for preferred languages in order, then any .vtt/.srt
        sub_files = sorted(
            [p for p in sub_dir.glob("*") if p.suffix.lower() in {".vtt", ".srt"}]
        )
        if not sub_files:
            return ""

        def _lang_rank(path: Path) -> int:
            name_low = path.name.lower()
            for idx, lang in enumerate(langs):
                if f".{lang.lower()}." in name_low:
                    return idx
            return len(langs) + 1

        chosen = sorted(sub_files, key=_lang_rank)[0]
        raw = chosen.read_text(encoding="utf-8", errors="ignore")
        return parse_subtitle_to_markdown(raw)

    def _run_audio_asr_with_guaranteed_cleanup(
        self,
        url: str,
        ytdlp: str,
        asr_template: str,
        work_dir: Path,
    ) -> tuple[str, list[Path], list[str]]:
        """Download audio-only to temp dir, invoke configured ASR hook, and ALWAYS delete temp audio immediately."""
        warnings: list[str] = []
        audio_dir = work_dir / "temp_audio"
        audio_dir.mkdir(parents=True, exist_ok=True)
        transcript_out = work_dir / "asr_transcript.txt"
        created_audio_files: list[Path] = []

        try:
            dl_cmd = [
                ytdlp,
                "-f",
                "bestaudio/best",
                "-x",
                "--audio-format",
                "wav",
                "-o",
                str(audio_dir / "audio.%(ext)s"),
                url,
            ]
            dl_proc = self._run_subprocess(dl_cmd, timeout=300)
            audio_candidates = sorted(
                p
                for p in audio_dir.glob("*")
                if p.is_file() and p.suffix.lower() in {".wav", ".mp3", ".m4a", ".opus", ".webm", ".ogg", ".flac"}
            )
            created_audio_files = list(audio_candidates)
            if not audio_candidates:
                warnings.append(
                    f"audio_download_failed:{dl_proc.stderr.strip()[:120] or 'no_audio_file'}"
                )
                return "", created_audio_files, warnings

            audio_file = audio_candidates[0]
            asr_cmd = _format_cmd_template(
                asr_template,
                {
                    "audio": str(audio_file),
                    "out": str(transcript_out),
                    "dir": str(work_dir),
                },
            )
            asr_proc = self._run_subprocess(asr_cmd, timeout=600)
            transcript = ""
            if transcript_out.exists():
                transcript = transcript_out.read_text(encoding="utf-8", errors="ignore").strip()
            if not transcript:
                # Some ASR tools write <stem>.txt inside {dir}
                alt_txt = work_dir / f"{audio_file.stem}.txt"
                if alt_txt.exists():
                    transcript = alt_txt.read_text(encoding="utf-8", errors="ignore").strip()
            if not transcript and asr_proc.returncode == 0 and asr_proc.stdout.strip():
                transcript = asr_proc.stdout.strip()

            if not transcript:
                warnings.append(f"asr_empty_output:rc={asr_proc.returncode}")
            return transcript, created_audio_files, warnings
        finally:
            # HARD INVARIANT: immediately remove ALL temporary audio files no matter what happens
            for p in audio_dir.glob("*"):
                if p.is_file():
                    p.unlink(missing_ok=True)
            shutil.rmtree(audio_dir, ignore_errors=True)

    def _extract_keyframes_with_cleanup(
        self,
        url: str,
        ytdlp: str,
        ffmpeg: str,
        max_keyframes: int,
        scene_threshold: float,
        work_dir: Path,
        dest_dir: Path,
    ) -> tuple[list[AttachmentAsset], list[str]]:
        """Extract chapter or scene-change keyframes (capped at max_keyframes) and delete temp video immediately."""
        warnings: list[str] = []
        video_dir = work_dir / "temp_video"
        frames_dir = work_dir / "frames"
        video_dir.mkdir(parents=True, exist_ok=True)
        frames_dir.mkdir(parents=True, exist_ok=True)
        keyframes: list[AttachmentAsset] = []

        try:
            # 1. Inspect metadata for chapters
            chapters: list[dict[str, object]] = []
            meta_proc = self._run_subprocess(
                [ytdlp, "--dump-single-json", "--skip-download", url], timeout=60
            )
            if meta_proc.returncode == 0 and meta_proc.stdout.strip():
                try:
                    meta = json.loads(meta_proc.stdout)
                    if isinstance(meta, dict) and isinstance(meta.get("chapters"), list):
                        chapters = meta["chapters"]
                except json.JSONDecodeError:
                    pass

            # 2. Download lightweight temporary video stream
            dl_cmd = [
                ytdlp,
                "-f",
                "worstvideo[height>=360]/worst[ext=mp4]/best[height<=480]/best",
                "-o",
                str(video_dir / "video.%(ext)s"),
                url,
            ]
            self._run_subprocess(dl_cmd, timeout=300)
            video_files = sorted(p for p in video_dir.glob("*") if p.is_file())
            if not video_files:
                warnings.append("keyframe_temp_video_unavailable")
                return [], warnings

            video_file = video_files[0]
            dest_dir.mkdir(parents=True, exist_ok=True)

            if chapters:
                for idx, ch in enumerate(chapters[:max_keyframes]):
                    ts = float(ch.get("start_time", 0.0) or 0.0)
                    title = str(ch.get("title", "") or f"Chapter {idx + 1}")
                    frame_tmp = frames_dir / f"chapter_{idx:02d}.png"
                    self._run_subprocess(
                        [
                            ffmpeg,
                            "-y",
                            "-ss",
                            f"{ts:.2f}",
                            "-i",
                            str(video_file),
                            "-frames:v",
                            "1",
                            str(frame_tmp),
                        ],
                        timeout=60,
                    )
                    if frame_tmp.exists():
                        ok_img, _ = is_valid_image_file(frame_tmp)
                        if ok_img:
                            sha = hashlib.sha256(frame_tmp.read_bytes()).hexdigest()
                            final_path = dest_dir / f"kf_{sha[:12]}_{int(ts)}s.png"
                            shutil.copy2(frame_tmp, final_path)
                            keyframes.append(
                                AttachmentAsset(
                                    local_path=str(final_path),
                                    source_url=url,
                                    sha256=sha,
                                    mime_type="image/png",
                                    kind="keyframe",
                                    timestamp_sec=ts,
                                    caption=title,
                                )
                            )
            else:
                # Scene-change detection capped at max_keyframes
                self._run_subprocess(
                    [
                        ffmpeg,
                        "-y",
                        "-i",
                        str(video_file),
                        "-vf",
                        f"select='gt(scene,{scene_threshold})'",
                        "-vsync",
                        "vfr",
                        "-frames:v",
                        str(max_keyframes),
                        str(frames_dir / "scene_%03d.png"),
                    ],
                    timeout=180,
                )
                scene_files = sorted(frames_dir.glob("scene_*.png"))[:max_keyframes]
                for idx, sf in enumerate(scene_files):
                    ok_img, _ = is_valid_image_file(sf)
                    if ok_img:
                        sha = hashlib.sha256(sf.read_bytes()).hexdigest()
                        final_path = dest_dir / f"kf_{sha[:12]}_{idx:02d}.png"
                        shutil.copy2(sf, final_path)
                        keyframes.append(
                            AttachmentAsset(
                                local_path=str(final_path),
                                source_url=url,
                                sha256=sha,
                                mime_type="image/png",
                                kind="keyframe",
                                timestamp_sec=float(idx * 10),
                                caption=f"Scene {idx + 1}",
                            )
                        )
            return keyframes[:max_keyframes], warnings
        finally:
            # HARD INVARIANT: never leave temporary video stream on disk
            for p in video_dir.glob("*"):
                if p.is_file():
                    p.unlink(missing_ok=True)
            shutil.rmtree(video_dir, ignore_errors=True)

    async def extract(
        self,
        item: CanonicalItem,
        decision: ReviewDecision,
        ctx: RunContext,
    ) -> ExtractedAsset:
        cfg = ctx.config.extractors.video
        url = item.canonical_url or item.url
        warnings: list[str] = []

        # Allow pre-supplied subtitle/transcript in raw_meta (useful for exports/tests)
        pre_transcript = str(item.raw_meta.get("transcript_markdown") or "").strip()
        transcript_md = pre_transcript
        transcript_source: str = "subtitle" if pre_transcript else ""
        keyframes: list[AttachmentAsset] = []

        has_ytdlp = bool(shutil.which(cfg.ytdlp_command)) or bool(ctx.extra.get("mock_video_tools"))
        with tempfile.TemporaryDirectory(prefix="stashzero_video_") as tmp:
            work_dir = Path(tmp)

            # Step 1: Subtitles first (no video/audio downloaded)
            if not transcript_md and has_ytdlp:
                transcript_md = self._try_fetch_subtitles(
                    url, cfg.ytdlp_command, cfg.subtitle_langs, work_dir
                )
                if transcript_md:
                    transcript_source = "subtitle"

            # Step 2: Fallback audio-only + configurable ASR hook + guaranteed temp-audio deletion
            asr_enabled = ctx.enable_asr or bool(cfg.asr_command.strip())
            if not transcript_md and asr_enabled and cfg.asr_command.strip() and has_ytdlp:
                asr_text, _deleted_paths, asr_warnings = self._run_audio_asr_with_guaranteed_cleanup(
                    url, cfg.ytdlp_command, cfg.asr_command, work_dir
                )
                warnings.extend(asr_warnings)
                if asr_text:
                    transcript_md = asr_text
                    transcript_source = "asr"
            elif not transcript_md and not has_ytdlp:
                warnings.append("yt_dlp_not_installed")

            # Step 3: Optional keyframes for Tier A visual tutorials
            want_keyframes = (
                decision.tier == Tier.A
                and (ctx.enable_keyframes or cfg.enable_keyframes)
                and has_ytdlp
                and (bool(shutil.which(cfg.ffmpeg_command)) or bool(ctx.extra.get("mock_video_tools")))
            )
            if want_keyframes:
                month_bucket = datetime.now(UTC).strftime("%Y-%m")
                dest_dir = ctx.staging_attachments_dir / month_bucket
                keyframes, kf_warnings = self._extract_keyframes_with_cleanup(
                    url=url,
                    ytdlp=cfg.ytdlp_command,
                    ffmpeg=cfg.ffmpeg_command,
                    max_keyframes=cfg.max_keyframes,
                    scene_threshold=cfg.scene_threshold,
                    work_dir=work_dir,
                    dest_dir=dest_dir,
                )
                warnings.extend(kf_warnings)

        body_parts = [f"# {item.title}", ""]
        body_parts.append(f"- **Video URL**: {url}")
        if item.author:
            body_parts.append(f"- **Creator**: {item.author}")
        if item.source_folder:
            body_parts.append(f"- **Folder**: {item.source_folder}")
        if item.excerpt:
            body_parts.extend(["", item.excerpt])
        body_md = "\n".join(body_parts).strip()

        digest = hashlib.sha256((body_md + "\n" + transcript_md).encode("utf-8")).hexdigest()
        return ExtractedAsset(
            item_id=item.id,
            extractor_id=self.extractor_id,
            body_markdown=body_md,
            transcript_markdown=transcript_md,
            transcript_source=transcript_source if transcript_source in ("subtitle", "asr") else "",
            summary_markdown=decision.summary or item.excerpt,
            keyframes=keyframes,
            content_sha256=digest,
            warnings=warnings,
        )
