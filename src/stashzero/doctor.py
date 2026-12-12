"""Environment and optional external dependency health check (`stashzero doctor`)."""

from __future__ import annotations

import os
import shlex
import shutil
import sys
from pathlib import Path
from typing import Any

from stashzero.config import StashZeroConfig


def _check_binary(name: str, command: str) -> dict[str, Any]:
    executable = shlex.split(command)[0] if command.strip() else ""
    path = shutil.which(executable) if executable else None
    return {
        "name": name,
        "command": executable,
        "available": path is not None,
        "path": path or "",
    }


def run_doctor(config: StashZeroConfig) -> dict[str, Any]:
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    py_ok = sys.version_info >= (3, 12)

    tools = [
        _check_binary("defuddle", config.extractors.web_article.defuddle_command),
        _check_binary("yt-dlp", config.extractors.video.ytdlp_command),
        _check_binary("ffmpeg", config.extractors.video.ffmpeg_command),
        _check_binary("ffprobe", config.extractors.video.ffprobe_command),
        _check_binary("gh", "gh"),
    ]

    asr_cmd = config.extractors.video.asr_command.strip()
    if asr_cmd:
        tools.append(_check_binary("asr_hook", asr_cmd))
    else:
        tools.append(
            {
                "name": "asr_hook",
                "command": "(not configured)",
                "available": False,
                "path": "",
            }
        )

    state_dir = config.resolved_state_dir()
    obsidian_vault = Path(config.sinks.obsidian.vault_path).expanduser()
    md_dir = Path(config.sinks.markdown_folder.output_dir).expanduser()

    env_checks = {
        "GITHUB_TOKEN": bool(os.environ.get(config.extractors.github_repo.token_env)),
        "NOTION_TOKEN": bool(os.environ.get(config.sinks.notion.token_env)),
    }

    paths = {
        "state_dir": {"path": str(state_dir), "exists": state_dir.exists()},
        "obsidian_vault": {"path": str(obsidian_vault), "exists": obsidian_vault.exists()},
        "markdown_folder": {"path": str(md_dir), "exists": md_dir.exists()},
    }

    return {
        "ok": py_ok,
        "python": {"version": py_ver, "supported": py_ok},
        "tools": tools,
        "env_tokens": env_checks,
        "paths": paths,
    }
