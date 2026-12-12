"""Layered configuration loader for StashZero."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field

DEFAULT_CONFIG_PATH = Path("~/.config/stashzero/config.yaml")


class TaxonomyRule(BaseModel):
    topic: str
    keywords: list[str] = Field(default_factory=list)
    action_context: str = ""
    default_tier: str = "B"


def _default_taxonomy() -> list[TaxonomyRule]:
    return [
        TaxonomyRule(
            topic="tools/mac",
            keywords=["macos", "mac", "raycast", "alfred", "brew", "homebrew", "karabiner"],
            action_context="Mac",
            default_tier="B",
        ),
        TaxonomyRule(
            topic="tools/windows",
            keywords=["windows", "wsl", "winget", "powershell", "autohotkey"],
            action_context="Windows",
            default_tier="B",
        ),
        TaxonomyRule(
            topic="tools/cross-platform",
            keywords=["cli", "terminal", "docker", "git", "neovim", "vscode", "tool", "utility"],
            action_context="Workflow",
            default_tier="B",
        ),
        TaxonomyRule(
            topic="workflow/ai",
            keywords=["ai", "llm", "agent", "mcp", "claude", "codex", "whisper", "asr", "rag"],
            action_context="Workflow",
            default_tier="A",
        ),
        TaxonomyRule(
            topic="workflow/productivity",
            keywords=["obsidian", "notion", "pkm", "workflow", "automation", "bookmark", "note"],
            action_context="Workflow",
            default_tier="A",
        ),
        TaxonomyRule(
            topic="workflow/dev",
            keywords=["python", "rust", "typescript", "go", "architecture", "database", "testing"],
            action_context="Workflow",
            default_tier="A",
        ),
        TaxonomyRule(
            topic="learning/general",
            keywords=["tutorial", "course", "paper", "guide", "book", "lecture", "deep dive"],
            action_context="",
            default_tier="A",
        ),
        TaxonomyRule(
            topic="life/food-travel",
            keywords=["recipe", "food", "restaurant", "coffee", "travel", "hotel", "itinerary"],
            action_context="Life",
            default_tier="B",
        ),
        TaxonomyRule(
            topic="life/gear-shopping",
            keywords=["keyboard", "desk", "monitor", "gear", "buying guide", "edc", "shopping"],
            action_context="Life",
            default_tier="B",
        ),
        TaxonomyRule(
            topic="life/health",
            keywords=["fitness", "workout", "sleep", "running", "stretch", "health"],
            action_context="Life",
            default_tier="B",
        ),
        TaxonomyRule(
            topic="life/entertainment",
            keywords=["music", "movie", "game", "anime", "podcast"],
            action_context="Life",
            default_tier="C",
        ),
    ]


class TriageConfig(BaseModel):
    fast_decay_months: int = 18
    github_inactive_months: int = 24
    fast_decay_keywords: list[str] = Field(
        default_factory=lambda: [
            "llm",
            "gpt",
            "ai tool",
            "stable diffusion",
            "prompt",
            "agent",
            "plugin",
            "workaround",
            "crack",
            "beta",
            "nightly",
            "homebrew",
            "mac app",
            "ios tweak",
        ]
    )
    slow_decay_keywords: list[str] = Field(
        default_factory=lambda: [
            "algorithm",
            "architecture",
            "design pattern",
            "book",
            "recipe",
            "cooking",
            "travel",
            "fitness",
            "health",
            "fundamentals",
            "history",
            "essay",
        ]
    )
    action_contexts: list[str] = Field(
        default_factory=lambda: ["Mac", "Windows", "Workflow", "Life"]
    )
    memo_keywords: list[str] = Field(
        default_factory=lambda: [
            "memo",
            "checklist",
            "cheat sheet",
            "cheatsheet",
            "recipe",
            "restaurant",
            "itinerary",
            "备忘",
            "探店",
            "菜谱",
            "攻略",
            "常用",
            "速查",
            "清单",
        ]
    )
    taxonomy: list[TaxonomyRule] = Field(default_factory=_default_taxonomy)


class WebArticleExtractorConfig(BaseModel):
    use_defuddle: bool = True
    defuddle_command: str = "defuddle"
    download_images: bool = True
    min_image_bytes: int = 2048
    timeout_sec: int = 20


class VideoExtractorConfig(BaseModel):
    ytdlp_command: str = "yt-dlp"
    ffmpeg_command: str = "ffmpeg"
    ffprobe_command: str = "ffprobe"
    subtitle_langs: list[str] = Field(default_factory=lambda: ["zh-Hans", "zh-CN", "zh", "en"])
    asr_command: str = ""
    enable_keyframes: bool = False
    max_keyframes: int = 8
    scene_threshold: float = 0.35


class GitHubRepoExtractorConfig(BaseModel):
    use_gh_cli: bool = True
    token_env: str = "GITHUB_TOKEN"


class ImagePostExtractorConfig(BaseModel):
    ocr_command: str = ""


class ScreenshotsExtractorConfig(BaseModel):
    ocr_command: str = ""
    vision_command: str = ""


class ExtractorsConfig(BaseModel):
    web_article: WebArticleExtractorConfig = Field(default_factory=WebArticleExtractorConfig)
    video: VideoExtractorConfig = Field(default_factory=VideoExtractorConfig)
    github_repo: GitHubRepoExtractorConfig = Field(default_factory=GitHubRepoExtractorConfig)
    image_post: ImagePostExtractorConfig = Field(default_factory=ImagePostExtractorConfig)
    screenshots: ScreenshotsExtractorConfig = Field(default_factory=ScreenshotsExtractorConfig)


class VerifierConfig(BaseModel):
    min_markdown_bytes: int = 80
    min_rollup_markdown_bytes: int = 40
    anti_bot_signatures: list[str] = Field(
        default_factory=lambda: [
            "verify you are human",
            "checking your browser before accessing",
            "enable javascript and cookies to continue",
            "just a moment...",
            "access denied",
            "403 forbidden",
            "captcha required",
            "please log in to view",
            "sign in to continue",
            "请先登录",
            "登录后查看",
            "人机验证",
            "安全验证",
            "访问受限",
            "系统检测到您的网络存在异常",
        ]
    )


class CleanupConfig(BaseModel):
    # Global default policy: "ask" | "organize_only" | "clean_verified"
    default_policy: str = "ask"
    # Per-platform override, e.g. {"xiaohongshu": "organize_only", "bilibili": "clean_verified"}
    platform_policies: dict[str, str] = Field(default_factory=dict)
    whitelist_folders: list[str] = Field(default_factory=list)
    manual_guide_dir: str = ""


class ObsidianSinkConfig(BaseModel):
    vault_path: str = "~/my-vault"
    inbox_dir: str = "00-Inbox"
    knowledge_dir: str = "20-Knowledge"
    sources_dir: str = "30-Sources"
    archive_dir: str = "90-Archive"
    attachments_dir: str = "Attachments"
    topic_rollup_dir: str = "20-Knowledge/Collections"
    action_checklist_path: str = "20-Knowledge/Actionable-Checklist.md"


class MarkdownFolderSinkConfig(BaseModel):
    output_dir: str = "~/my-knowledge-base"
    items_dir: str = "knowledge"
    sources_dir: str = "sources"
    archive_dir: str = "archive"
    attachments_dir: str = "attachments"
    rollups_dir: str = "collections"
    action_checklist_path: str = "Actionable-Checklist.md"


class NotionSinkConfig(BaseModel):
    token_env: str = "NOTION_TOKEN"
    database_id: str = ""
    api_base_url: str = "https://api.notion.com/v1"
    notion_version: str = "2022-06-28"


class JsonSinkConfig(BaseModel):
    output_path: str = "~/exports/stashzero-bundle.jsonl"


class SinksConfig(BaseModel):
    obsidian: ObsidianSinkConfig = Field(default_factory=ObsidianSinkConfig)
    markdown_folder: MarkdownFolderSinkConfig = Field(
        default_factory=MarkdownFolderSinkConfig, alias="markdown-folder"
    )
    notion: NotionSinkConfig = Field(default_factory=NotionSinkConfig)
    json_sink: JsonSinkConfig = Field(default_factory=JsonSinkConfig, alias="json")
    extra: dict[str, dict[str, Any]] = Field(default_factory=dict)

    model_config = {"populate_by_name": True}


class StashZeroConfig(BaseModel):
    state_dir: str = "~/.local/share/stashzero"
    default_sources: list[str] = Field(
        default_factory=lambda: ["local-folder", "github-stars", "browser-bookmarks"]
    )
    default_sinks: list[str] = Field(default_factory=lambda: ["obsidian"])
    triage: TriageConfig = Field(default_factory=TriageConfig)
    extractors: ExtractorsConfig = Field(default_factory=ExtractorsConfig)
    verifier: VerifierConfig = Field(default_factory=VerifierConfig)
    cleanup: CleanupConfig = Field(default_factory=CleanupConfig)
    connectors: dict[str, dict[str, Any]] = Field(default_factory=dict)
    sinks: SinksConfig = Field(default_factory=SinksConfig)

    def resolved_state_dir(self) -> Path:
        return Path(self.state_dir).expanduser().resolve()

    def get_connector_config(self, connector_id: str) -> dict[str, Any]:
        return dict(self.connectors.get(connector_id, {}))


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        if key in merged and isinstance(merged[key], dict) and isinstance(value, dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _load_yaml_file(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"Config file must be a YAML mapping: {path}")
    return raw


def load_config(config_path: str | Path | None = None) -> StashZeroConfig:
    """Load layered config: defaults -> ~/.config/stashzero/config.yaml -> env -> --config."""
    merged: dict[str, Any] = {}

    default_path = DEFAULT_CONFIG_PATH.expanduser()
    if default_path.exists():
        merged = _deep_merge(merged, _load_yaml_file(default_path))

    env_path = os.environ.get("STASHZERO_CONFIG")
    if env_path:
        p = Path(env_path).expanduser()
        if p.exists():
            merged = _deep_merge(merged, _load_yaml_file(p))

    if config_path is not None:
        explicit = Path(config_path).expanduser()
        if not explicit.exists():
            raise FileNotFoundError(f"Config file not found: {explicit}")
        merged = _deep_merge(merged, _load_yaml_file(explicit))

    return StashZeroConfig.model_validate(merged)


def write_default_config(target_path: str | Path | None = None, force: bool = False) -> Path:
    """Write starter config YAML to target_path (defaults to ~/.config/stashzero/config.yaml)."""
    dest = Path(target_path or DEFAULT_CONFIG_PATH).expanduser()
    if dest.exists() and not force:
        raise FileExistsError(f"Config file already exists: {dest} (pass --force to overwrite)")
    dest.parent.mkdir(parents=True, exist_ok=True)

    # Prefer copying config.example.yaml if shipped alongside repo, else dump model defaults
    repo_example = Path(__file__).resolve().parents[2] / "config.example.yaml"
    if repo_example.exists():
        dest.write_text(repo_example.read_text(encoding="utf-8"), encoding="utf-8")
    else:
        cfg = StashZeroConfig()
        dumped = yaml.safe_dump(
            cfg.model_dump(by_alias=True),
            sort_keys=False,
            allow_unicode=True,
        )
        dest.write_text(dumped, encoding="utf-8")
    return dest
