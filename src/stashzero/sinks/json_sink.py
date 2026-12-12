"""Structured JSONL export sink for downstream tools, webhooks, and programmatic pipelines."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from stashzero.config import JsonSinkConfig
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


class JsonSink(BaseSink):
    """Idempotent JSONL bundle sink keyed by stashzero_id."""

    sink_id = "json"
    display_name = "Structured JSONL Bundle"
    capabilities = SinkCapabilities(
        sink_id="json",
        display_name="Structured JSONL Bundle",
        supports_attachments=False,
        supports_rollups=True,
        supports_action_checklist=True,
        supports_managed_blocks=False,
    )

    def _output_path(self, ctx: RunContext) -> Path:
        base = ctx.config.sinks.json_sink.model_dump()
        base.update(self.sink_config)
        cfg = JsonSinkConfig.model_validate(base)
        p = Path(cfg.output_path).expanduser().resolve()
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    def _load_records(self, path: Path) -> dict[str, dict[str, Any]]:
        if not path.exists():
            return {}
        records: dict[str, dict[str, Any]] = {}
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            sid = obj.get("stashzero_id")
            if sid:
                records[str(sid)] = obj
        return records

    def _save_records(self, path: Path, records: dict[str, dict[str, Any]]) -> int:
        lines = [json.dumps(records[k], ensure_ascii=False) for k in sorted(records.keys())]
        content = ("\n".join(lines) + "\n") if lines else ""
        path.write_text(content, encoding="utf-8")
        return len(content.encode("utf-8"))

    def write_item(
        self,
        item: CanonicalItem,
        decision: ReviewDecision,
        asset: ExtractedAsset | None,
        ctx: RunContext,
    ) -> WriteResult:
        out_path = self._output_path(ctx)
        records = self._load_records(out_path)
        existed = item.id in records
        records[item.id] = {
            "stashzero_id": item.id,
            "updated_at": datetime.now(UTC).isoformat(),
            "item": item.model_dump(mode="json"),
            "decision": decision.model_dump(mode="json"),
            "asset": asset.model_dump(mode="json") if asset else None,
        }
        nbytes = self._save_records(out_path, records)
        return WriteResult(
            item_id=item.id,
            sink_id=self.sink_id,
            target_path=str(out_path),
            written_bytes=nbytes,
            created=not existed,
            updated=existed,
            is_rollup=(decision.tier == Tier.B),
        )

    def update_rollup(
        self,
        topic: str,
        entries: list[RollupEntry],
        ctx: RunContext,
    ) -> WriteResult:
        out_path = self._output_path(ctx).with_name("rollups.json")
        existing: dict[str, list[dict[str, Any]]] = {}
        if out_path.exists():
            existing = json.loads(out_path.read_text(encoding="utf-8"))
        by_id = {e["item_id"]: e for e in existing.get(topic, [])}
        for entry in entries:
            by_id[entry.item_id] = entry.model_dump(mode="json")
        existing[topic] = [by_id[k] for k in sorted(by_id.keys())]
        content = json.dumps(existing, ensure_ascii=False, indent=2)
        out_path.write_text(content, encoding="utf-8")
        return WriteResult(
            item_id=f"rollup:{topic}",
            sink_id=self.sink_id,
            target_path=str(out_path),
            written_bytes=len(content.encode("utf-8")),
            is_rollup=True,
        )

    def update_action_checklist(
        self,
        actions: list[ActionItem],
        ctx: RunContext,
    ) -> WriteResult:
        out_path = self._output_path(ctx).with_name("actions.json")
        existing: dict[str, dict[str, Any]] = {}
        if out_path.exists():
            raw = json.loads(out_path.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                existing = {a["item_id"]: a for a in raw if "item_id" in a}
        for act in actions:
            existing[act.item_id] = act.model_dump(mode="json")
        content = json.dumps([existing[k] for k in sorted(existing.keys())], ensure_ascii=False, indent=2)
        out_path.write_text(content, encoding="utf-8")
        return WriteResult(
            item_id="action-checklist",
            sink_id=self.sink_id,
            target_path=str(out_path),
            written_bytes=len(content.encode("utf-8")),
        )

    def verify_written(self, result: WriteResult, ctx: RunContext) -> VerificationRecord:
        checks: list[str] = []
        failures: list[str] = []
        p = Path(result.target_path) if result.target_path else None
        if p is None or not p.exists():
            failures.append(f"json_sink_missing:{result.target_path}")
        else:
            try:
                records = self._load_records(p)
                checks.append("json_sink_valid_jsonl")
                if result.item_id in records:
                    checks.append("json_sink_item_present")
                else:
                    failures.append(f"json_sink_item_missing:{result.item_id}")
            except (json.JSONDecodeError, OSError) as exc:
                failures.append(f"json_sink_parse_error:{exc}")
        return VerificationRecord(
            item_id=result.item_id,
            sink_id=self.sink_id,
            tier=Tier.A,
            verified=len(failures) == 0,
            checks_passed=checks,
            failures=failures,
        )
