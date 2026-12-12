"""BaseConnector ABC and ConnectorCapabilities contract."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Literal

from pydantic import BaseModel

from stashzero.core.models import (
    CanonicalItem,
    CleanupActionRecord,
    CleanupMode,
    CleanupReport,
    ExtractedAsset,
)
from stashzero.core.state import RunContext


class ConnectorCapabilities(BaseModel):
    connector_id: str
    display_name: str
    supports_export: bool = True
    supports_fetch: bool = False
    cleanup_mode: CleanupMode = CleanupMode.MANUAL_GUIDE
    supports_whitelist_folders: bool = False
    requires_auth: bool = False
    risk_level: Literal["low", "medium", "high"] = "low"


class BaseConnector(ABC):
    """Abstract base class for all StashZero input connectors."""

    capabilities: ConnectorCapabilities

    def __init__(self, config: dict[str, object] | None = None) -> None:
        self.connector_config: dict[str, object] = dict(config or {})

    @abstractmethod
    async def export_items(self, ctx: RunContext) -> list[CanonicalItem]:
        """Harvest metadata-only CanonicalItems from this platform/source."""

    async def fetch_detail(self, item: CanonicalItem, ctx: RunContext) -> ExtractedAsset | None:
        """Optional connector-native detail fetcher. Defaults to generic ExtractorRouter."""
        return None

    async def cleanup(
        self,
        verified_items: list[CanonicalItem],
        ctx: RunContext,
        dry_run: bool = True,
    ) -> CleanupReport:
        """Default safe cleanup implementation (dry-run / no-op unless overridden by AUTO connector)."""
        actions = [
            CleanupActionRecord(
                item_id=item.id,
                connector=self.capabilities.connector_id,
                platform_item_id=item.platform_item_id,
                title=item.title,
                source_folder=item.source_folder,
                url=item.canonical_url or item.url,
                status="would_clean" if dry_run else "watermark_only",
                reason="Default safe no-op cleanup",
            )
            for item in verified_items
        ]
        return CleanupReport(
            connector=self.capabilities.connector_id,
            cleanup_mode=self.capabilities.cleanup_mode,
            dry_run=dry_run,
            would_clean_count=len(verified_items) if dry_run else 0,
            actions=actions,
        )
