"""Notion API sink (optional extra `stashzero[notion]`) with stashzero_id idempotent upsert."""

from __future__ import annotations

import os
from typing import Any

import httpx

from stashzero.config import NotionSinkConfig
from stashzero.core.models import (
    ActionItem,
    CanonicalItem,
    ExtractedAsset,
    ReviewDecision,
    RollupEntry,
    Tier,
    VerificationRecord,
    WriteResult,
)
from stashzero.core.state import RunContext
from stashzero.sinks.base import BaseSink, SinkCapabilities


def _rich_text(text: str, max_len: int = 1900) -> list[dict[str, Any]]:
    content = (text or "")[:max_len]
    return [{"type": "text", "text": {"content": content}}]


def _paragraph_blocks(text: str) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    for para in (text or "").split("\n\n"):
        chunk = para.strip()
        if not chunk:
            continue
        # Notion limits rich_text blocks to 2000 chars per text object
        for i in range(0, len(chunk), 1800):
            part = chunk[i : i + 1800]
            blocks.append(
                {
                    "object": "block",
                    "type": "paragraph",
                    "paragraph": {"rich_text": _rich_text(part)},
                }
            )
    return blocks[:90]


class NotionSink(BaseSink):
    """Writes items idempotently into a Notion Database via official Notion REST API keyed by stashzero_id."""

    sink_id = "notion"
    display_name = "Notion Database (Official API)"
    capabilities = SinkCapabilities(
        sink_id="notion",
        display_name="Notion Database (Official API)",
        supports_attachments=False,
        supports_rollups=True,
        supports_action_checklist=True,
        supports_managed_blocks=False,
    )

    def _cfg(self, ctx: RunContext) -> NotionSinkConfig:
        base = ctx.config.sinks.notion.model_dump()
        base.update(self.sink_config)
        return NotionSinkConfig.model_validate(base)

    def _client(self, ctx: RunContext, cfg: NotionSinkConfig) -> httpx.Client:
        token = os.environ.get(cfg.token_env, "").strip()
        if not token and ctx.http_transport is None:
            raise RuntimeError(
                f"Notion API token missing: set environment variable `{cfg.token_env}`."
            )
        headers = {
            "Authorization": f"Bearer {token or 'mock-token'}",
            "Notion-Version": cfg.notion_version,
            "Content-Type": "application/json",
        }
        kwargs: dict[str, Any] = {
            "base_url": cfg.api_base_url,
            "headers": headers,
            "timeout": httpx.Timeout(20.0),
        }
        if ctx.http_transport is not None:
            kwargs["transport"] = ctx.http_transport
        return httpx.Client(**kwargs)

    def _find_existing_page_id(
        self,
        client: httpx.Client,
        database_id: str,
        stashzero_id: str,
    ) -> str | None:
        resp = client.post(
            f"/databases/{database_id}/query",
            json={
                "filter": {
                    "property": "stashzero_id",
                    "rich_text": {"equals": stashzero_id},
                },
                "page_size": 1,
            },
        )
        resp.raise_for_status()
        results = resp.json().get("results") or []
        if results and isinstance(results[0], dict):
            return str(results[0].get("id") or "")
        return None

    def _build_properties(
        self,
        item: CanonicalItem,
        decision: ReviewDecision,
    ) -> dict[str, Any]:
        tags = list(dict.fromkeys([*decision.tags, *item.tags_raw]))[:10]
        props: dict[str, Any] = {
            "Name": {"title": _rich_text(item.title, max_len=200)},
            "stashzero_id": {"rich_text": _rich_text(item.id, max_len=200)},
            "Source": {"select": {"name": item.connector}},
            "Tier": {"select": {"name": decision.tier.value}},
            "Topic": {"select": {"name": decision.topic or "learning/general"}},
            "Action": {"select": {"name": decision.action_status.value}},
        }
        url = item.canonical_url or item.url
        if url.startswith(("http://", "https://")):
            props["URL"] = {"url": url}
        if tags:
            props["Tags"] = {"multi_select": [{"name": t[:80]} for t in tags if t]}
        return props

    def _upsert_page(
        self,
        ctx: RunContext,
        stashzero_id: str,
        properties: dict[str, Any],
        children: list[dict[str, Any]],
        is_rollup: bool = False,
    ) -> WriteResult:
        cfg = self._cfg(ctx)
        if not cfg.database_id:
            raise ValueError("NotionSink requires `sinks.notion.database_id` in config.")

        with self._client(ctx, cfg) as client:
            existing_id = self._find_existing_page_id(client, cfg.database_id, stashzero_id)
            if existing_id:
                upd_resp = client.patch(
                    f"/pages/{existing_id}",
                    json={"properties": properties},
                )
                upd_resp.raise_for_status()
                if children:
                    blk_resp = client.patch(
                        f"/blocks/{existing_id}/children",
                        json={"children": children},
                    )
                    blk_resp.raise_for_status()
                page_data = upd_resp.json()
                return WriteResult(
                    item_id=stashzero_id,
                    sink_id=self.sink_id,
                    target_path=str(page_data.get("url") or f"notion://{existing_id}"),
                    written_bytes=len(str(children).encode("utf-8")),
                    created=False,
                    updated=True,
                    is_rollup=is_rollup,
                    metadata={"notion_page_id": existing_id},
                )

            create_payload: dict[str, Any] = {
                "parent": {"database_id": cfg.database_id},
                "properties": properties,
            }
            if children:
                create_payload["children"] = children
            create_resp = client.post("/pages", json=create_payload)
            create_resp.raise_for_status()
            page_data = create_resp.json()
            page_id = str(page_data.get("id") or "")
            return WriteResult(
                item_id=stashzero_id,
                sink_id=self.sink_id,
                target_path=str(page_data.get("url") or f"notion://{page_id}"),
                written_bytes=len(str(children).encode("utf-8")),
                created=True,
                updated=False,
                is_rollup=is_rollup,
                metadata={"notion_page_id": page_id},
            )

    def write_item(
        self,
        item: CanonicalItem,
        decision: ReviewDecision,
        asset: ExtractedAsset | None,
        ctx: RunContext,
    ) -> WriteResult:
        props = self._build_properties(item, decision)
        sections: list[str] = []
        if decision.summary:
            sections.append(f"Summary: {decision.summary}")
        if asset and asset.body_markdown.strip():
            sections.append(asset.body_markdown.strip())
        elif item.excerpt:
            sections.append(item.excerpt)
        if asset and asset.transcript_markdown.strip():
            sections.append("## Transcript\n\n" + asset.transcript_markdown.strip())

        children = _paragraph_blocks("\n\n".join(sections))
        return self._upsert_page(
            ctx,
            stashzero_id=item.id,
            properties=props,
            children=children,
            is_rollup=(decision.tier == Tier.B),
        )

    def update_rollup(
        self,
        topic: str,
        entries: list[RollupEntry],
        ctx: RunContext,
    ) -> WriteResult:
        sid = f"rollup:{topic}"
        props = {
            "Name": {"title": _rich_text(f"Topic Collection: {topic}")},
            "stashzero_id": {"rich_text": _rich_text(sid)},
            "Source": {"select": {"name": "stashzero-rollup"}},
            "Tier": {"select": {"name": "B"}},
            "Topic": {"select": {"name": topic}},
        }
        lines = [
            f"- {e.title} ({e.url}) [{e.connector}] {e.summary}" for e in entries
        ]
        children = _paragraph_blocks("\n".join(lines))
        return self._upsert_page(ctx, stashzero_id=sid, properties=props, children=children, is_rollup=True)

    def update_action_checklist(
        self,
        actions: list[ActionItem],
        ctx: RunContext,
    ) -> WriteResult:
        sid = "stashzero:action-checklist"
        props = {
            "Name": {"title": _rich_text("StashZero Actionable Checklist")},
            "stashzero_id": {"rich_text": _rich_text(sid)},
            "Source": {"select": {"name": "stashzero-checklist"}},
            "Action": {"select": {"name": "try_now"}},
        }
        children = [
            {
                "object": "block",
                "type": "to_do",
                "to_do": {
                    "rich_text": _rich_text(f"[{a.context}] {a.title} — {a.url}"),
                    "checked": a.completed,
                },
            }
            for a in actions[:90]
        ]
        return self._upsert_page(ctx, stashzero_id=sid, properties=props, children=children)

    def verify_written(self, result: WriteResult, ctx: RunContext) -> VerificationRecord:
        cfg = self._cfg(ctx)
        page_id = str(result.metadata.get("notion_page_id") or "").strip()
        checks: list[str] = []
        failures: list[str] = []

        if not page_id:
            failures.append("notion_page_id_missing")
            return VerificationRecord(
                item_id=result.item_id,
                sink_id=self.sink_id,
                tier=Tier.A,
                verified=False,
                checks_passed=checks,
                failures=failures,
            )

        try:
            with self._client(ctx, cfg) as client:
                resp = client.get(f"/pages/{page_id}")
                if resp.status_code != 200:
                    failures.append(f"notion_page_http_{resp.status_code}")
                else:
                    data = resp.json()
                    if data.get("archived") is True:
                        failures.append("notion_page_archived")
                    else:
                        checks.append("notion_page_exists_and_active")
                        props = data.get("properties") or {}
                        rt = (props.get("stashzero_id") or {}).get("rich_text") or []
                        plain = "".join(x.get("plain_text", "") or x.get("text", {}).get("content", "") for x in rt)
                        if plain == result.item_id:
                            checks.append("notion_stashzero_id_matched")
                        else:
                            failures.append(f"notion_stashzero_id_mismatch:{plain}")
        except Exception as exc:  # noqa: BLE001
            failures.append(f"notion_verify_error:{exc}")

        return VerificationRecord(
            item_id=result.item_id,
            sink_id=self.sink_id,
            tier=Tier.A,
            verified=len(failures) == 0,
            checks_passed=checks,
            failures=failures,
        )
