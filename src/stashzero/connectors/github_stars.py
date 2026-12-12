"""GitHub Stars connector supporting local JSON export, GitHub REST API, and `gh` CLI."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from stashzero.connectors.base import BaseConnector, ConnectorCapabilities
from stashzero.core.models import (
    CanonicalItem,
    CleanupActionRecord,
    CleanupMode,
    CleanupReport,
    MediaType,
)
from stashzero.core.state import RunContext
from stashzero.core.url_norm import normalize_url


def _parse_iso(val: str | None) -> datetime | None:
    if not val:
        return None
    try:
        dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


class GitHubStarsConnector(BaseConnector):
    """Harvests GitHub starred repositories with rich staleness metadata and safe auto-unstar."""

    capabilities = ConnectorCapabilities(
        connector_id="github-stars",
        display_name="GitHub Stars",
        supports_export=True,
        supports_fetch=False,
        cleanup_mode=CleanupMode.AUTO,
        supports_whitelist_folders=True,
        requires_auth=True,
        risk_level="low",
    )

    def _cfg(self, ctx: RunContext) -> dict[str, Any]:
        merged = ctx.config.get_connector_config(self.capabilities.connector_id)
        merged.update(self.connector_config)
        return merged

    def _token(self, cfg: dict[str, Any]) -> str:
        env_name = str(cfg.get("token_env") or "GITHUB_TOKEN")
        return os.environ.get(env_name, "").strip()

    def _record_to_item(self, rec: dict[str, Any]) -> CanonicalItem:
        # Support both raw repo dicts and star-timestamp envelopes {"starred_at": ..., "repo": {...}}
        starred_at = rec.get("starred_at")
        repo = rec["repo"] if "repo" in rec and isinstance(rec["repo"], dict) else rec

        full_name = str(repo.get("full_name") or "").strip()
        if not full_name:
            owner_obj = repo.get("owner") or {}
            owner_login = owner_obj.get("login", "unknown") if isinstance(owner_obj, dict) else str(owner_obj)
            full_name = f"{owner_login}/{repo.get('name', 'repo')}"

        html_url = str(repo.get("html_url") or f"https://github.com/{full_name}")
        description = str(repo.get("description") or "").strip()
        language = str(repo.get("language") or "").strip()
        topics = [str(t) for t in (repo.get("topics") or []) if str(t).strip()]
        if language and language.lower() not in [t.lower() for t in topics]:
            topics.append(language.lower())

        license_info = repo.get("license")
        license_name = (
            license_info.get("spdx_id") or license_info.get("name", "")
            if isinstance(license_info, dict)
            else str(license_info or "")
        )
        owner = full_name.split("/")[0] if "/" in full_name else ""
        stars = int(repo.get("stargazers_count") or 0)
        archived = bool(repo.get("archived", False))
        pushed_at = repo.get("pushed_at")

        excerpt_parts = [description] if description else []
        meta_bits = []
        if stars:
            meta_bits.append(f"Stars: {stars}")
        if language:
            meta_bits.append(f"Language: {language}")
        if archived:
            meta_bits.append("ARCHIVED")
        if meta_bits:
            excerpt_parts.append(" | ".join(meta_bits))

        body_md = (
            f"# {full_name}\n\n"
            f"{description or 'No description provided.'}\n\n"
            f"- **Repository**: {html_url}\n"
            f"- **Stars**: {stars}\n"
            f"- **Language**: {language or 'N/A'}\n"
            f"- **License**: {license_name or 'N/A'}\n"
            f"- **Archived**: `{archived}`\n"
            f"- **Last Push**: `{pushed_at or 'unknown'}`\n"
            f"- **Topics**: {', '.join(topics) if topics else 'none'}\n"
        )

        return CanonicalItem(
            id=f"{self.capabilities.connector_id}:{full_name.lower()}",
            connector=self.capabilities.connector_id,
            platform_item_id=full_name,
            url=html_url,
            canonical_url=normalize_url(html_url),
            title=f"{full_name} — {description[:80]}" if description else full_name,
            author=owner,
            excerpt=" — ".join(excerpt_parts)[:240],
            media_type=MediaType.REPO,
            source_folder=str(rec.get("source_folder") or language or "GitHub Stars"),
            tags_raw=topics,
            outbound_urls=[html_url],
            created_at=_parse_iso(repo.get("created_at")),
            captured_at=_parse_iso(starred_at) or _parse_iso(repo.get("updated_at")),
            is_deleted_upstream=bool(repo.get("disabled", False)),
            raw_meta={
                "full_name": full_name,
                "stargazers_count": stars,
                "language": language,
                "license": license_name,
                "archived": archived,
                "pushed_at": pushed_at,
                "topics": topics,
                "homepage": repo.get("homepage") or "",
                "body_markdown": body_md,
            },
        )

    async def export_items(self, ctx: RunContext) -> list[CanonicalItem]:
        cfg = self._cfg(ctx)
        export_file = str(cfg.get("export_file") or "").strip()
        if export_file:
            p = Path(export_file).expanduser().resolve()
            data = json.loads(p.read_text(encoding="utf-8"))
            records = data if isinstance(data, list) else data.get("items", [])
            return [self._record_to_item(r) for r in records if isinstance(r, dict)]

        token = self._token(cfg)
        max_items = int(cfg.get("max_items", 500))
        if token or ctx.http_transport is not None:
            headers = {
                "Accept": "application/vnd.github.star+json",
                "User-Agent": "StashZero/0.1",
            }
            if token:
                headers["Authorization"] = f"Bearer {token}"
            client_kwargs: dict[str, Any] = {
                "base_url": str(cfg.get("api_base_url") or "https://api.github.com"),
                "headers": headers,
                "timeout": httpx.Timeout(20.0),
            }
            if ctx.http_transport is not None:
                client_kwargs["transport"] = ctx.http_transport
            records: list[dict[str, Any]] = []
            async with httpx.AsyncClient(**client_kwargs) as client:
                page = 1
                while len(records) < max_items:
                    resp = await client.get(
                        "/user/starred", params={"per_page": 100, "page": page}
                    )
                    resp.raise_for_status()
                    batch = resp.json()
                    if not isinstance(batch, list) or not batch:
                        break
                    records.extend(batch)
                    if len(batch) < 100:
                        break
                    page += 1
            return [self._record_to_item(r) for r in records[:max_items] if isinstance(r, dict)]

        if cfg.get("use_gh_cli", True) and shutil.which("gh"):
            proc = subprocess.run(
                [
                    "gh",
                    "api",
                    "/user/starred",
                    "--paginate",
                    "-H",
                    "Accept: application/vnd.github.star+json",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                data = json.loads(proc.stdout)
                if isinstance(data, list):
                    return [self._record_to_item(r) for r in data[:max_items] if isinstance(r, dict)]

        return []

    async def cleanup(
        self,
        verified_items: list[CanonicalItem],
        ctx: RunContext,
        dry_run: bool = True,
    ) -> CleanupReport:
        cfg = self._cfg(ctx)
        actions: list[CleanupActionRecord] = []
        cleaned = 0
        would_clean = 0
        failed = 0
        warnings: list[str] = []

        if dry_run:
            for item in verified_items:
                would_clean += 1
                actions.append(
                    CleanupActionRecord(
                        item_id=item.id,
                        connector=self.capabilities.connector_id,
                        platform_item_id=item.platform_item_id,
                        title=item.title,
                        source_folder=item.source_folder,
                        url=item.canonical_url or item.url,
                        status="would_clean",
                        reason=f"DRY-RUN: would DELETE /user/starred/{item.platform_item_id}",
                    )
                )
            return CleanupReport(
                connector=self.capabilities.connector_id,
                cleanup_mode=self.capabilities.cleanup_mode,
                dry_run=True,
                would_clean_count=would_clean,
                actions=actions,
            )

        token = self._token(cfg)
        if token or ctx.http_transport is not None:
            headers = {
                "Accept": "application/vnd.github+json",
                "User-Agent": "StashZero/0.1",
            }
            if token:
                headers["Authorization"] = f"Bearer {token}"
            client_kwargs: dict[str, Any] = {
                "base_url": str(cfg.get("api_base_url") or "https://api.github.com"),
                "headers": headers,
                "timeout": httpx.Timeout(20.0),
            }
            if ctx.http_transport is not None:
                client_kwargs["transport"] = ctx.http_transport

            async with httpx.AsyncClient(**client_kwargs) as client:
                for item in verified_items:
                    repo_path = item.platform_item_id.strip("/")
                    try:
                        resp = await client.delete(f"/user/starred/{repo_path}")
                        if resp.status_code in (200, 204, 404):
                            cleaned += 1
                            actions.append(
                                CleanupActionRecord(
                                    item_id=item.id,
                                    connector=self.capabilities.connector_id,
                                    platform_item_id=item.platform_item_id,
                                    title=item.title,
                                    source_folder=item.source_folder,
                                    url=item.canonical_url or item.url,
                                    status="cleaned",
                                    reason=f"Unstarred {repo_path} via GitHub API ({resp.status_code})",
                                )
                            )
                        else:
                            failed += 1
                            actions.append(
                                CleanupActionRecord(
                                    item_id=item.id,
                                    connector=self.capabilities.connector_id,
                                    platform_item_id=item.platform_item_id,
                                    title=item.title,
                                    source_folder=item.source_folder,
                                    url=item.canonical_url or item.url,
                                    status="failed",
                                    reason=f"GitHub API returned {resp.status_code}",
                                )
                            )
                    except httpx.HTTPError as exc:
                        failed += 1
                        actions.append(
                            CleanupActionRecord(
                                item_id=item.id,
                                connector=self.capabilities.connector_id,
                                platform_item_id=item.platform_item_id,
                                title=item.title,
                                source_folder=item.source_folder,
                                url=item.canonical_url or item.url,
                                status="failed",
                                reason=str(exc),
                            )
                        )
        elif cfg.get("use_gh_cli", True) and shutil.which("gh"):
            for item in verified_items:
                repo_path = item.platform_item_id.strip("/")
                proc = subprocess.run(
                    ["gh", "api", "-X", "DELETE", f"/user/starred/{repo_path}"],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if proc.returncode == 0:
                    cleaned += 1
                    actions.append(
                        CleanupActionRecord(
                            item_id=item.id,
                            connector=self.capabilities.connector_id,
                            platform_item_id=item.platform_item_id,
                            title=item.title,
                            source_folder=item.source_folder,
                            url=item.canonical_url or item.url,
                            status="cleaned",
                            reason=f"Unstarred {repo_path} via gh CLI",
                        )
                    )
                else:
                    failed += 1
                    actions.append(
                        CleanupActionRecord(
                            item_id=item.id,
                            connector=self.capabilities.connector_id,
                            platform_item_id=item.platform_item_id,
                            title=item.title,
                            source_folder=item.source_folder,
                            url=item.canonical_url or item.url,
                            status="failed",
                            reason=proc.stderr.strip() or "gh api failed",
                        )
                    )
        else:
            warnings.append("Neither GITHUB_TOKEN nor `gh` CLI is available for live unstar.")
            for item in verified_items:
                failed += 1
                actions.append(
                    CleanupActionRecord(
                        item_id=item.id,
                        connector=self.capabilities.connector_id,
                        platform_item_id=item.platform_item_id,
                        title=item.title,
                        source_folder=item.source_folder,
                        url=item.canonical_url or item.url,
                        status="failed",
                        reason="Missing GITHUB_TOKEN or gh CLI",
                    )
                )

        return CleanupReport(
            connector=self.capabilities.connector_id,
            cleanup_mode=self.capabilities.cleanup_mode,
            dry_run=False,
            cleaned_count=cleaned,
            failed_count=failed,
            actions=actions,
            warnings=warnings,
        )
