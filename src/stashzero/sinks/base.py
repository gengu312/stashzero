"""BaseSink ABC and SinkCapabilities contract."""

from __future__ import annotations

from abc import ABC, abstractmethod

from pydantic import BaseModel

from stashzero.core.models import (
    ActionItem,
    CanonicalItem,
    ExtractedAsset,
    ReviewDecision,
    RollupEntry,
    VerificationRecord,
    WriteResult,
)
from stashzero.core.state import RunContext


class SinkCapabilities(BaseModel):
    sink_id: str
    display_name: str
    supports_attachments: bool = True
    supports_rollups: bool = True
    supports_action_checklist: bool = True
    supports_managed_blocks: bool = True


class BaseSink(ABC):
    """Abstract base class for all StashZero output target sinks."""

    sink_id: str
    display_name: str
    capabilities: SinkCapabilities

    def __init__(self, config: dict[str, object] | None = None) -> None:
        self.sink_config: dict[str, object] = dict(config or {})

    @abstractmethod
    def write_item(
        self,
        item: CanonicalItem,
        decision: ReviewDecision,
        asset: ExtractedAsset | None,
        ctx: RunContext,
    ) -> WriteResult:
        """Write an item (Tier A/B/C) to the target knowledge base idempotently."""

    @abstractmethod
    def update_rollup(
        self,
        topic: str,
        entries: list[RollupEntry],
        ctx: RunContext,
    ) -> WriteResult:
        """Create or update a topic rollup note/table for B-tier items (anti-fragmentation)."""

    @abstractmethod
    def update_action_checklist(
        self,
        actions: list[ActionItem],
        ctx: RunContext,
    ) -> WriteResult:
        """Create or update Actionable-Checklist grouped by context/device."""

    @abstractmethod
    def verify_written(self, result: WriteResult, ctx: RunContext) -> VerificationRecord:
        """Verify that a written target actually exists and is readable in this sink."""
