"""Unified Pydantic v2 data contracts for StashZero."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field


class MediaType(StrEnum):
    ARTICLE = "article"
    VIDEO = "video"
    IMAGE_POST = "image_post"
    THREAD = "thread"
    REPO = "repo"
    SCREENSHOT = "screenshot"
    NOTE = "note"
    LINK = "link"


class Tier(StrEnum):
    A = "A"  # Deep digest / full extraction
    B = "B"  # Light reference / topic rollup table
    C = "C"  # Archive only / low urgency
    D = "D"  # Discard / dead / duplicate / obsolete


class ActionStatus(StrEnum):
    TRY_NOW = "try_now"
    REFERENCE = "reference"
    NONE = "none"


class CleanupMode(StrEnum):
    AUTO = "auto"
    MANUAL_GUIDE = "manual_guide"
    WATERMARK_ONLY = "watermark"


class CleanupPolicy(StrEnum):
    ASK = "ask"  # Prompt/review per-item or per-platform before cleaning
    ORGANIZE_ONLY = "organize_only"  # Organize into KB only; never remove from source
    CLEAN_VERIFIED = "clean_verified"  # Clean verified, non-whitelisted, non-kept items


class DecayProfile(StrEnum):
    FAST_DECAY = "fast_decay"
    SLOW_DECAY = "slow_decay"


class LinkStatus(StrEnum):
    UNKNOWN = "unknown"
    OK = "ok"
    DEAD = "dead"
    REDIRECTED = "redirected"
    RATE_LIMITED = "rate_limited"
    LOGIN_WALL = "login_wall"


class CanonicalItem(BaseModel):
    """Normalized bookmark/favorite record emitted by any Connector."""

    id: str = Field(..., description="Globally unique ID: '<connector>:<platform_item_id>'")
    connector: str = Field(..., description="Source connector ID")
    platform_item_id: str = Field(..., description="Native platform item ID for dedup & cleanup")
    url: str
    canonical_url: str = ""
    title: str
    author: str = ""
    excerpt: str = ""
    media_type: MediaType = MediaType.LINK
    source_folder: str = ""
    tags_raw: list[str] = Field(default_factory=list)
    outbound_urls: list[str] = Field(default_factory=list)
    created_at: datetime | None = None
    captured_at: datetime | None = None
    is_deleted_upstream: bool = False
    raw_meta: dict[str, Any] = Field(default_factory=dict)


class DedupCluster(BaseModel):
    """Group of duplicate items across one or more platforms."""

    primary_id: str
    duplicate_ids: list[str] = Field(default_factory=list)
    reason: Literal["canonical_url", "title_similarity", "content_hash", "outbound_entity"] = (
        "canonical_url"
    )
    canonical_url: str = ""


class TriageResult(BaseModel):
    """Automated pre-triage recommendation for a CanonicalItem."""

    item_id: str
    suggested_tier: Tier
    suggested_action: ActionStatus = ActionStatus.NONE
    suggested_topic: str = "learning/general"
    action_context: str = ""
    decay_profile: DecayProfile = DecayProfile.SLOW_DECAY
    link_status: LinkStatus = LinkStatus.UNKNOWN
    possibly_stale: bool = False
    stale_reasons: list[str] = Field(default_factory=list)
    is_duplicate: bool = False
    duplicate_of: str | None = None
    suggested_keep_in_source: bool = False
    memo_hint: str = ""
    notes: str = ""


class ReviewDecision(BaseModel):
    """Human or Agent-confirmed triage decision for an item."""

    item_id: str
    tier: Tier
    action_status: ActionStatus = ActionStatus.NONE
    topic: str = "learning/general"
    action_context: str = ""
    approved: bool = False
    keep_in_source: bool = False
    metadata_only: bool = False
    summary: str = ""
    tags: list[str] = Field(default_factory=list)
    reviewer_notes: str = ""


class AttachmentAsset(BaseModel):
    """Localized image, keyframe, or supporting file."""

    local_path: str
    source_url: str = ""
    sha256: str = ""
    mime_type: str = ""
    kind: Literal["image", "keyframe", "transcript", "attachment"] = "image"
    timestamp_sec: float | None = None
    caption: str = ""


class ExtractedAsset(BaseModel):
    """Multimodal extracted payload ready to be written to any Sink."""

    item_id: str
    extractor_id: str
    body_markdown: str = ""
    transcript_markdown: str = ""
    transcript_source: Literal["", "subtitle", "asr"] = ""
    summary_markdown: str = ""
    attachments: list[AttachmentAsset] = Field(default_factory=list)
    keyframes: list[AttachmentAsset] = Field(default_factory=list)
    repo_meta: dict[str, Any] = Field(default_factory=dict)
    ocr_text: str = ""
    content_sha256: str = ""
    warnings: list[str] = Field(default_factory=list)
    extracted_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class RollupEntry(BaseModel):
    """Single row/entry inside a topic rollup table (anti-fragmentation for B-tier items)."""

    item_id: str
    title: str
    url: str
    connector: str
    author: str = ""
    summary: str = ""
    action_status: ActionStatus = ActionStatus.NONE
    source_note_relpath: str | None = None
    tags: list[str] = Field(default_factory=list)


class ActionItem(BaseModel):
    """Actionable item for Actionable-Checklist.md grouped by context/device."""

    item_id: str
    title: str
    context: str = "Workflow"
    url: str
    topic: str = ""
    note_relpath: str | None = None
    summary: str = ""
    completed: bool = False


class WriteResult(BaseModel):
    """Result returned by a Sink after writing an item or rollup."""

    item_id: str
    sink_id: str
    target_path: str = ""
    source_path: str = ""
    attachment_paths: list[str] = Field(default_factory=list)
    transcript_path: str = ""
    written_bytes: int = 0
    created: bool = True
    updated: bool = False
    is_rollup: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)


class VerificationRecord(BaseModel):
    """Hard verification gate record checked before any cleanup is allowed."""

    item_id: str
    sink_id: str
    tier: Tier
    verified: bool
    checks_passed: list[str] = Field(default_factory=list)
    failures: list[str] = Field(default_factory=list)
    checked_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class CleanupActionRecord(BaseModel):
    """Per-item cleanup audit record."""

    item_id: str
    connector: str
    platform_item_id: str
    title: str = ""
    source_folder: str = ""
    url: str = ""
    status: Literal[
        "would_clean",
        "cleaned",
        "skipped_unverified",
        "skipped_whitelisted",
        "skipped_keep_in_source",
        "skipped_organize_only",
        "manual_guide",
        "watermark_only",
        "failed",
    ]
    reason: str = ""


class CleanupReport(BaseModel):
    """Connector-level cleanup execution report."""

    connector: str
    cleanup_mode: CleanupMode
    cleanup_policy: CleanupPolicy = CleanupPolicy.ASK
    dry_run: bool
    cleaned_count: int = 0
    would_clean_count: int = 0
    skipped_unverified_count: int = 0
    skipped_whitelisted_count: int = 0
    skipped_keep_in_source_count: int = 0
    skipped_organize_only_count: int = 0
    manual_guide_path: str | None = None
    failed_count: int = 0
    actions: list[CleanupActionRecord] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class LedgerEntry(BaseModel):
    """Persistent entry inside processed-index.json."""

    item_id: str
    connector: str
    platform_item_id: str
    canonical_url: str = ""
    title: str = ""
    first_seen_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    last_run_id: str = ""
    tier: Tier | None = None
    verified: bool = False
    cleaned: bool = False
    cleaned_at: datetime | None = None
    sink_targets: dict[str, str] = Field(default_factory=dict)
