"""Dead-link probing, domain-aware staleness heuristics, and A/B/C/D pre-triage."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import httpx

from stashzero.config import StashZeroConfig, TaxonomyRule
from stashzero.core.dedup import deduplicate_items
from stashzero.core.models import (
    ActionStatus,
    CanonicalItem,
    DecayProfile,
    DedupCluster,
    LinkStatus,
    MediaType,
    Tier,
    TriageResult,
)
from stashzero.core.url_norm import normalize_url


def _months_since(dt: datetime | None, now: datetime) -> float | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    delta_days = (now - dt).total_seconds() / 86400.0
    return delta_days / 30.4375


def _parse_iso_datetime(val: str | None) -> datetime | None:
    if not val:
        return None
    try:
        parsed = datetime.fromisoformat(val.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    except ValueError:
        return None


def _match_taxonomy(item: CanonicalItem, rules: list[TaxonomyRule]) -> TaxonomyRule | None:
    haystack = " ".join(
        [
            item.title,
            item.excerpt,
            item.source_folder,
            " ".join(item.tags_raw),
            item.url,
        ]
    ).lower()
    best_rule: TaxonomyRule | None = None
    best_hits = 0
    for rule in rules:
        hits = sum(1 for kw in rule.keywords if kw.lower() in haystack)
        if hits > best_hits:
            best_hits = hits
            best_rule = rule
    return best_rule


def _classify_decay_profile(item: CanonicalItem, topic: str, cfg: StashZeroConfig) -> DecayProfile:
    haystack = " ".join(
        [
            topic,
            item.title,
            item.excerpt,
            item.source_folder,
            " ".join(item.tags_raw),
        ]
    ).lower()

    # Slow-decay keywords take explicit protection so timeless classics are not falsely flagged
    if any(kw.lower() in haystack for kw in cfg.triage.slow_decay_keywords):
        return DecayProfile.SLOW_DECAY
    if topic.startswith("life/food-travel") or topic.startswith("life/health"):
        return DecayProfile.SLOW_DECAY

    if any(kw.lower() in haystack for kw in cfg.triage.fast_decay_keywords):
        return DecayProfile.FAST_DECAY
    if topic in {"workflow/ai", "tools/mac", "tools/windows"}:
        return DecayProfile.FAST_DECAY

    return DecayProfile.SLOW_DECAY


async def probe_link(
    url: str,
    client: httpx.AsyncClient,
    semaphore: asyncio.Semaphore,
) -> LinkStatus:
    """Safely probe a URL with HEAD (falling back to lightweight GET) without bypassing anti-bot."""
    if not url or not url.startswith(("http://", "https://")):
        return LinkStatus.UNKNOWN
    async with semaphore:
        try:
            resp = await client.head(url, follow_redirects=True)
            if resp.status_code == 405:
                resp = await client.get(url, follow_redirects=True)
            if resp.status_code in (404, 410):
                return LinkStatus.DEAD
            if resp.status_code == 429:
                return LinkStatus.RATE_LIMITED
            if resp.status_code in (401, 403):
                return LinkStatus.LOGIN_WALL
            if 200 <= resp.status_code < 400:
                return LinkStatus.OK
            return LinkStatus.UNKNOWN
        except httpx.HTTPError:
            return LinkStatus.UNKNOWN


async def run_triage(
    items: list[CanonicalItem],
    config: StashZeroConfig,
    check_links: bool = False,
    now: datetime | None = None,
    http_transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[list[TriageResult], list[DedupCluster]]:
    """Run cross-platform deduplication, optional dead-link check, staleness, and A/B/C/D pre-triage."""
    current_time = now or datetime.now(UTC)

    for item in items:
        if not item.canonical_url:
            item.canonical_url = normalize_url(item.url)

    clusters, duplicate_map = deduplicate_items(items)

    link_statuses: dict[str, LinkStatus] = {}
    if check_links:
        sem = asyncio.Semaphore(6)
        client_kwargs: dict[str, object] = {
            "timeout": httpx.Timeout(8.0),
            "headers": {"User-Agent": "StashZero/0.1 (Bookmark Triage)"},
        }
        if http_transport is not None:
            client_kwargs["transport"] = http_transport
        async with httpx.AsyncClient(**client_kwargs) as client:  # type: ignore[arg-type]
            tasks = {
                item.id: asyncio.create_task(probe_link(item.canonical_url or item.url, client, sem))
                for item in items
                if not item.is_deleted_upstream and item.id not in duplicate_map
            }
            for item_id, task in tasks.items():
                link_statuses[item_id] = await task

    results: list[TriageResult] = []
    for item in items:
        is_dup = item.id in duplicate_map
        dup_of = duplicate_map.get(item.id)

        if item.is_deleted_upstream:
            lstatus = LinkStatus.DEAD
        else:
            lstatus = link_statuses.get(item.id, LinkStatus.UNKNOWN)

        rule = _match_taxonomy(item, config.triage.taxonomy)
        topic = rule.topic if rule else "learning/general"
        action_context = rule.action_context if rule else ""
        decay_profile = _classify_decay_profile(item, topic, config)

        possibly_stale = False
        stale_reasons: list[str] = []

        # GitHub repo archived / inactive staleness checks
        if item.raw_meta.get("archived") is True:
            possibly_stale = True
            stale_reasons.append("github_repo_archived")

        pushed_at = _parse_iso_datetime(item.raw_meta.get("pushed_at"))
        if pushed_at is not None:
            inactive_months = _months_since(pushed_at, current_time)
            if inactive_months is not None and inactive_months >= config.triage.github_inactive_months:
                possibly_stale = True
                stale_reasons.append(f"github_inactive_{int(inactive_months)}m")

        # Domain-aware age check (ONLY for fast_decay; slow_decay is never auto-flagged by age)
        if decay_profile == DecayProfile.FAST_DECAY:
            ref_date = item.created_at or item.captured_at
            age_months = _months_since(ref_date, current_time)
            if age_months is not None and age_months >= config.triage.fast_decay_months:
                possibly_stale = True
                stale_reasons.append(f"fast_decay_age_{int(age_months)}m")

        # Bucket & Actionability suggestion
        notes_parts: list[str] = []
        if is_dup:
            tier = Tier.D
            action = ActionStatus.NONE
            notes_parts.append(f"duplicate of {dup_of}")
        elif lstatus == LinkStatus.DEAD:
            tier = Tier.D
            action = ActionStatus.NONE
            notes_parts.append("dead or deleted upstream")
        elif possibly_stale:
            tier = Tier.C
            action = ActionStatus.NONE
            notes_parts.append("possibly stale: " + ", ".join(stale_reasons))
        else:
            if rule is not None:
                tier = Tier(rule.default_tier)
            elif item.media_type in (MediaType.REPO, MediaType.SCREENSHOT):
                tier = Tier.B
            elif item.media_type in (MediaType.ARTICLE, MediaType.VIDEO, MediaType.NOTE, MediaType.THREAD):
                tier = Tier.A
            else:
                tier = Tier.B

            if topic.startswith("tools/") or item.media_type == MediaType.REPO:
                action = ActionStatus.TRY_NOW
                if not action_context:
                    action_context = "Workflow"
            elif tier in (Tier.A, Tier.B):
                action = ActionStatus.REFERENCE
            else:
                action = ActionStatus.NONE

        # Detect active mobile memo / frequent-lookup items (suggest keeping in source app)
        memo_haystack = " ".join(
            [item.source_folder, item.title, " ".join(item.tags_raw)]
        ).lower()
        matched_memo_kw = next(
            (kw for kw in config.triage.memo_keywords if kw.lower() in memo_haystack),
            "",
        )
        suggested_keep = bool(matched_memo_kw) and not is_dup and lstatus != LinkStatus.DEAD
        memo_hint = (
            f"Looks like an active memo/lookup item (matched '{matched_memo_kw}'); "
            "consider keeping in source while still organizing into your KB."
            if suggested_keep
            else ""
        )
        if memo_hint:
            notes_parts.append(f"memo_hint:{matched_memo_kw}")

        results.append(
            TriageResult(
                item_id=item.id,
                suggested_tier=tier,
                suggested_action=action,
                suggested_topic=topic,
                action_context=action_context,
                decay_profile=decay_profile,
                link_status=lstatus,
                possibly_stale=possibly_stale,
                stale_reasons=stale_reasons,
                is_duplicate=is_dup,
                duplicate_of=dup_of,
                suggested_keep_in_source=suggested_keep,
                memo_hint=memo_hint,
                notes="; ".join(notes_parts),
            )
        )

    return results, clusters
