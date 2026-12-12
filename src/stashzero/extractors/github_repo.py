"""GitHub repository enricher for direct repo bookmarks and outbound GitHub links."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import subprocess
from typing import Any

import httpx

from stashzero.core.models import (
    CanonicalItem,
    ExtractedAsset,
    MediaType,
    ReviewDecision,
)
from stashzero.core.state import RunContext
from stashzero.core.url_norm import extract_github_repo
from stashzero.extractors.base import BaseExtractor


class GitHubRepoExtractor(BaseExtractor):
    """Detects GitHub repo URLs (direct or outbound) and enriches with stars, activity, license, and README summary."""

    extractor_id = "github_repo"
    display_name = "GitHub Repository Enricher"
    priority = 15

    def _find_repo_slug(self, item: CanonicalItem) -> tuple[str, str] | None:
        direct = extract_github_repo(item.canonical_url or item.url)
        if direct is not None:
            return direct
        for u in item.outbound_urls:
            found = extract_github_repo(u)
            if found is not None:
                return found
        return None

    def can_handle(self, item: CanonicalItem) -> bool:
        if item.media_type == MediaType.REPO:
            return True
        return extract_github_repo(item.canonical_url or item.url) is not None

    def can_enrich_outbound(self, item: CanonicalItem) -> bool:
        return any(extract_github_repo(u) is not None for u in item.outbound_urls)

    async def _fetch_repo_and_readme(
        self,
        owner: str,
        repo: str,
        ctx: RunContext,
    ) -> tuple[dict[str, Any], str, list[str]]:
        cfg = ctx.config.extractors.github_repo
        token = os.environ.get(cfg.token_env, "").strip()
        warnings: list[str] = []

        if token or ctx.http_transport is not None:
            headers = {
                "Accept": "application/vnd.github+json",
                "User-Agent": "StashZero/0.1",
            }
            if token:
                headers["Authorization"] = f"Bearer {token}"
            client_kwargs: dict[str, Any] = {
                "base_url": "https://api.github.com",
                "headers": headers,
                "timeout": httpx.Timeout(15.0),
            }
            if ctx.http_transport is not None:
                client_kwargs["transport"] = ctx.http_transport

            async with httpx.AsyncClient(**client_kwargs) as client:
                repo_resp = await client.get(f"/repos/{owner}/{repo}")
                if repo_resp.status_code >= 400:
                    warnings.append(f"github_repo_http_{repo_resp.status_code}")
                    return {}, "", warnings
                meta = repo_resp.json()
                readme_text = ""
                rd_resp = await client.get(f"/repos/{owner}/{repo}/readme")
                if rd_resp.status_code == 200:
                    rd_json = rd_resp.json()
                    raw_b64 = rd_json.get("content", "")
                    if raw_b64:
                        try:
                            readme_text = base64.b64decode(raw_b64).decode("utf-8", errors="ignore")
                        except Exception:  # noqa: BLE001
                            readme_text = ""
                return meta, readme_text, warnings

        if cfg.use_gh_cli and shutil.which("gh"):
            p1 = subprocess.run(
                ["gh", "api", f"/repos/{owner}/{repo}"],
                capture_output=True,
                text=True,
                check=False,
            )
            if p1.returncode == 0 and p1.stdout.strip():
                meta = json.loads(p1.stdout)
                readme_text = ""
                p2 = subprocess.run(
                    ["gh", "api", f"/repos/{owner}/{repo}/readme"],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if p2.returncode == 0 and p2.stdout.strip():
                    rd_json = json.loads(p2.stdout)
                    raw_b64 = rd_json.get("content", "")
                    if raw_b64:
                        try:
                            readme_text = base64.b64decode(raw_b64).decode("utf-8", errors="ignore")
                        except Exception:  # noqa: BLE001
                            readme_text = ""
                return meta, readme_text, warnings

        return {}, "", warnings

    async def extract(
        self,
        item: CanonicalItem,
        decision: ReviewDecision,
        ctx: RunContext,
    ) -> ExtractedAsset:
        slug = self._find_repo_slug(item)
        warnings: list[str] = []
        meta: dict[str, Any] = {}
        readme = ""

        if slug is not None:
            owner, repo = slug
            # Prefer live fetch when token/transport available, else fall back to item.raw_meta
            if ctx.offline and ctx.http_transport is None:
                fetched_meta, fetched_readme, fetch_warnings = {}, "", []
            else:
                fetched_meta, fetched_readme, fetch_warnings = await self._fetch_repo_and_readme(
                    owner, repo, ctx
                )
            warnings.extend(fetch_warnings)
            if fetched_meta:
                meta = fetched_meta
                readme = fetched_readme
            else:
                meta = {
                    "full_name": item.raw_meta.get("full_name") or f"{owner}/{repo}",
                    "html_url": f"https://github.com/{owner}/{repo}",
                    "description": item.excerpt,
                    "stargazers_count": item.raw_meta.get("stargazers_count", 0),
                    "language": item.raw_meta.get("language", ""),
                    "archived": item.raw_meta.get("archived", False),
                    "pushed_at": item.raw_meta.get("pushed_at", ""),
                    "topics": item.raw_meta.get("topics", item.tags_raw),
                    "license": item.raw_meta.get("license", ""),
                }

        full_name = str(meta.get("full_name") or item.title)
        html_url = str(meta.get("html_url") or item.canonical_url or item.url)
        desc = str(meta.get("description") or item.excerpt or "").strip()
        stars = meta.get("stargazers_count", 0)
        lang = meta.get("language") or "N/A"
        archived = bool(meta.get("archived", False))
        pushed_at = meta.get("pushed_at") or "unknown"
        topics = meta.get("topics") or []
        lic_raw = meta.get("license")
        lic_name = (
            lic_raw.get("spdx_id") or lic_raw.get("name", "N/A")
            if isinstance(lic_raw, dict)
            else str(lic_raw or "N/A")
        )

        lines = [
            f"## GitHub Repository: `{full_name}`",
            "",
            f"- **URL**: {html_url}",
            f"- **Description**: {desc or 'No description'}",
            f"- **Stars**: `{stars}` | **Language**: `{lang}` | **License**: `{lic_name}`",
            f"- **Last Push**: `{pushed_at}` | **Archived**: `{archived}`",
        ]
        if topics:
            lines.append(f"- **Topics**: {', '.join(str(t) for t in topics)}")
        if readme.strip():
            excerpt_rd = "\n".join(readme.strip().splitlines()[:30])
            lines.extend(["", "### README Excerpt", "", excerpt_rd])

        body_md = "\n".join(lines).strip()
        digest = hashlib.sha256(body_md.encode("utf-8")).hexdigest()
        return ExtractedAsset(
            item_id=item.id,
            extractor_id=self.extractor_id,
            body_markdown=body_md,
            summary_markdown=decision.summary or desc,
            repo_meta={
                "full_name": full_name,
                "html_url": html_url,
                "stargazers_count": stars,
                "language": lang,
                "archived": archived,
                "pushed_at": pushed_at,
                "license": lic_name,
                "topics": topics,
            },
            content_sha256=digest,
            warnings=warnings,
        )
