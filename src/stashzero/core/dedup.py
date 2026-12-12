"""Cross-platform URL normalization, content-hash, and title/entity deduplication."""

from __future__ import annotations

import difflib
import re

from stashzero.core.models import CanonicalItem, DedupCluster
from stashzero.core.url_norm import normalize_url

_CONNECTOR_PRIORITY: dict[str, int] = {
    "github-stars": 90,
    "bilibili": 80,
    "youtube": 80,
    "local-folder": 75,
    "zhihu": 70,
    "xiaohongshu": 65,
    "x": 60,
    "douyin": 60,
    "screenshots": 55,
    "browser-bookmarks": 40,
}


def _normalize_title(title: str) -> str:
    cleaned = re.sub(r"[\W_]+", " ", (title or "").lower()).strip()
    return re.sub(r"\s+", " ", cleaned)


def _item_rank(item: CanonicalItem) -> tuple[int, int, int, int]:
    """Higher tuple wins as the primary representative in a dedup cluster."""
    not_deleted = 0 if item.is_deleted_upstream else 1
    conn_score = _CONNECTOR_PRIORITY.get(item.connector, 50)
    richness = len(item.excerpt or "") + len(item.author or "") * 5 + len(item.tags_raw) * 10
    has_meta = 1 if item.raw_meta else 0
    return (not_deleted, conn_score, has_meta, richness)


def deduplicate_items(
    items: list[CanonicalItem],
    title_similarity_threshold: float = 0.90,
) -> tuple[list[DedupCluster], dict[str, str]]:
    """Detect duplicates across platforms via canonical URL, content hash, and title similarity.

    Returns:
        clusters: List of DedupCluster objects.
        duplicate_map: Mapping of duplicate item_id -> primary item_id.
    """
    # Ensure canonical_url is populated
    for item in items:
        if not item.canonical_url:
            item.canonical_url = normalize_url(item.url)

    clusters: list[DedupCluster] = []
    duplicate_map: dict[str, str] = {}

    # Pass 1: Exact canonical URL match
    by_url: dict[str, list[CanonicalItem]] = {}
    for item in items:
        key = item.canonical_url.strip()
        if key and not key.startswith(("local://", "screenshot://")):
            by_url.setdefault(key, []).append(item)

    for url_key, group in by_url.items():
        if len(group) < 2:
            continue
        ordered = sorted(group, key=_item_rank, reverse=True)
        primary = ordered[0]
        dups = [x.id for x in ordered[1:]]
        for dup in ordered[1:]:
            duplicate_map[dup.id] = primary.id
            # Merge outbound URLs & tags onto primary metadata non-destructively
            for u in dup.outbound_urls:
                if u not in primary.outbound_urls:
                    primary.outbound_urls.append(u)
        clusters.append(
            DedupCluster(
                primary_id=primary.id,
                duplicate_ids=dups,
                reason="canonical_url",
                canonical_url=url_key,
            )
        )

    # Pass 2: Exact content SHA-256 hash match (e.g. duplicate screenshots or local files)
    by_hash: dict[str, list[CanonicalItem]] = {}
    for item in items:
        if item.id in duplicate_map:
            continue
        sha = str(item.raw_meta.get("sha256", "")).strip()
        if sha:
            by_hash.setdefault(sha, []).append(item)

    for _sha, group in by_hash.items():
        if len(group) < 2:
            continue
        ordered = sorted(group, key=_item_rank, reverse=True)
        primary = ordered[0]
        dups = [x.id for x in ordered[1:]]
        for dup in ordered[1:]:
            duplicate_map[dup.id] = primary.id
        clusters.append(
            DedupCluster(
                primary_id=primary.id,
                duplicate_ids=dups,
                reason="content_hash",
                canonical_url=primary.canonical_url,
            )
        )

    # Pass 3: Near-identical title similarity on remaining primary items (long enough titles)
    remaining = [item for item in items if item.id not in duplicate_map]
    norm_titles = {item.id: _normalize_title(item.title) for item in remaining}
    claimed: set[str] = set()

    for idx, left in enumerate(remaining):
        if left.id in claimed or left.id in duplicate_map:
            continue
        lt = norm_titles[left.id]
        if len(lt) < 16:
            continue
        matched: list[CanonicalItem] = [left]
        for right in remaining[idx + 1 :]:
            if right.id in claimed or right.id in duplicate_map:
                continue
            rt = norm_titles[right.id]
            if len(rt) < 16:
                continue
            ratio = difflib.SequenceMatcher(None, lt, rt).ratio()
            if ratio >= title_similarity_threshold:
                matched.append(right)
        if len(matched) >= 2:
            ordered = sorted(matched, key=_item_rank, reverse=True)
            primary = ordered[0]
            dups = [x.id for x in ordered[1:]]
            for dup in ordered[1:]:
                duplicate_map[dup.id] = primary.id
                claimed.add(dup.id)
            claimed.add(primary.id)
            clusters.append(
                DedupCluster(
                    primary_id=primary.id,
                    duplicate_ids=dups,
                    reason="title_similarity",
                    canonical_url=primary.canonical_url,
                )
            )

    return clusters, duplicate_map
