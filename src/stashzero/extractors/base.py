"""BaseExtractor ABC, PassthroughExtractor, and ExtractorRouter."""

from __future__ import annotations

import hashlib
from abc import ABC, abstractmethod

from stashzero.core.models import CanonicalItem, ExtractedAsset, ReviewDecision
from stashzero.core.state import RunContext


class BaseExtractor(ABC):
    """Abstract base class for all StashZero multimodal content extractors."""

    extractor_id: str = "base"
    display_name: str = "Base Extractor"
    priority: int = 50  # Lower runs first

    @abstractmethod
    def can_handle(self, item: CanonicalItem) -> bool:
        """Return True if this extractor should process the given item."""

    @abstractmethod
    async def extract(
        self,
        item: CanonicalItem,
        decision: ReviewDecision,
        ctx: RunContext,
    ) -> ExtractedAsset:
        """Extract Markdown body, transcripts, images, keyframes, or metadata."""


class PassthroughExtractor(BaseExtractor):
    """Fallback extractor that synthesizes clean Markdown from item metadata/local body."""

    extractor_id = "passthrough"
    display_name = "Metadata & Local Body Passthrough"
    priority = 1000

    def can_handle(self, item: CanonicalItem) -> bool:
        return True

    async def extract(
        self,
        item: CanonicalItem,
        decision: ReviewDecision,
        ctx: RunContext,
    ) -> ExtractedAsset:
        body = str(item.raw_meta.get("body_markdown", "") or "").strip()
        if not body:
            parts = [f"# {item.title}", ""]
            if item.url:
                parts.append(f"- **Source URL**: {item.canonical_url or item.url}")
            if item.author:
                parts.append(f"- **Author**: {item.author}")
            if item.source_folder:
                parts.append(f"- **Original Folder**: {item.source_folder}")
            parts.append("")
            if decision.summary:
                parts.append(decision.summary)
                parts.append("")
            if item.excerpt:
                parts.append(item.excerpt)
            body = "\n".join(parts).strip()

        digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
        return ExtractedAsset(
            item_id=item.id,
            extractor_id=self.extractor_id,
            body_markdown=body,
            summary_markdown=decision.summary or item.excerpt,
            content_sha256=digest,
        )


class ExtractorRouter:
    """Routes items to the highest-priority matching extractor plus outbound-link enrichers."""

    def __init__(self, extractors: list[BaseExtractor]) -> None:
        self.extractors = sorted(extractors, key=lambda e: e.priority)
        self._by_id = {e.extractor_id: e for e in self.extractors}

    async def extract(
        self,
        item: CanonicalItem,
        decision: ReviewDecision,
        ctx: RunContext,
    ) -> ExtractedAsset:
        primary: BaseExtractor | None = None
        for ext in self.extractors:
            if ext.can_handle(item):
                primary = ext
                break

        if primary is None:
            primary = PassthroughExtractor()

        asset = await primary.extract(item, decision, ctx)

        # Outbound GitHub repo enrichment (e.g. X tweet or Bilibili video linking to a repo)
        gh_ext = self._by_id.get("github_repo")
        can_enrich_gh = (
            gh_ext is not None
            and primary.extractor_id != "github_repo"
            and item.outbound_urls
            and (
                getattr(gh_ext, "can_enrich_outbound", None) is not None
                and gh_ext.can_enrich_outbound(item)  # type: ignore[attr-defined]
            )
        )
        if can_enrich_gh:
            try:
                enriched = await gh_ext.extract(item, decision, ctx)
                if enriched.repo_meta:
                    asset.repo_meta = enriched.repo_meta
                if enriched.body_markdown:
                    asset.body_markdown = (
                        (asset.body_markdown.rstrip() + "\n\n---\n\n" + enriched.body_markdown)
                        if asset.body_markdown.strip()
                        else enriched.body_markdown
                    )
                asset.warnings.extend(enriched.warnings)
            except Exception as exc:  # noqa: BLE001
                asset.warnings.append(f"github_repo_enrichment_failed:{exc}")

        # Outbound web article enrichment for social posts/threads linking to articles
        web_ext = self._by_id.get("web_article")
        if (
            web_ext is not None
            and primary.extractor_id != "web_article"
            and item.outbound_urls
            and not (ctx.offline and ctx.http_transport is None)
        ):
            from stashzero.core.models import MediaType
            from stashzero.core.url_norm import extract_github_repo

            for ou in item.outbound_urls[:1]:
                if extract_github_repo(ou) is not None:
                    continue
                synthetic = item.model_copy(
                    update={
                        "url": ou,
                        "canonical_url": ou,
                        "media_type": MediaType.ARTICLE,
                        "raw_meta": {},
                    }
                )
                if web_ext.can_handle(synthetic):
                    try:
                        web_asset = await web_ext.extract(synthetic, decision, ctx)
                        if web_asset.body_markdown.strip():
                            asset.body_markdown = (
                                asset.body_markdown.rstrip()
                                + f"\n\n---\n\n## Linked Article ({ou})\n\n"
                                + web_asset.body_markdown.strip()
                            )
                        asset.attachments.extend(web_asset.attachments)
                        asset.warnings.extend(web_asset.warnings)
                    except Exception as exc:  # noqa: BLE001
                        asset.warnings.append(f"outbound_article_enrichment_failed:{exc}")

        return asset
