"""State ledger (processed-index.json), raw backup snapshots, and run staging store."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from stashzero.config import StashZeroConfig
from stashzero.core.models import (
    CanonicalItem,
    CleanupReport,
    DedupCluster,
    ExtractedAsset,
    LedgerEntry,
    ReviewDecision,
    TriageResult,
    VerificationRecord,
    WriteResult,
)


def generate_run_id() -> str:
    return datetime.now(UTC).strftime("%Y%m%d-%H%M%S")


class StateStore:
    """Manages persistent ledger, immutable raw snapshot backups, and per-run staging."""

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = state_dir.expanduser().resolve()
        self.runs_dir = self.state_dir / "runs"
        self.backups_dir = self.state_dir / "backups"
        self.ledger_path = self.state_dir / "processed-index.json"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.backups_dir.mkdir(parents=True, exist_ok=True)

    # --- Ledger (processed-index.json) ---

    def load_ledger(self) -> dict[str, LedgerEntry]:
        if not self.ledger_path.exists():
            return {}
        data = json.loads(self.ledger_path.read_text(encoding="utf-8"))
        entries_raw = data.get("items", {}) if isinstance(data, dict) else {}
        return {k: LedgerEntry.model_validate(v) for k, v in entries_raw.items()}

    def save_ledger(self, ledger: dict[str, LedgerEntry]) -> Path:
        payload = {
            "version": 1,
            "updated_at": datetime.now(UTC).isoformat(),
            "items": {k: v.model_dump(mode="json") for k, v in sorted(ledger.items())},
        }
        tmp = self.ledger_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.ledger_path)
        return self.ledger_path

    def is_processed(self, item_id: str, ledger: dict[str, LedgerEntry] | None = None) -> bool:
        table = ledger if ledger is not None else self.load_ledger()
        entry = table.get(item_id)
        return bool(entry and (entry.cleaned or entry.verified))

    # --- Run Directories & Raw Backup Snapshots ---

    def run_dir(self, run_id: str) -> Path:
        d = self.runs_dir / run_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    def backup_dir(self, run_id: str) -> Path:
        d = self.backups_dir / run_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    def snapshot_path(self, run_id: str) -> Path:
        return self.backup_dir(run_id) / "raw_snapshot.jsonl"

    def has_valid_snapshot(self, run_id: str) -> bool:
        p = self.snapshot_path(run_id)
        return p.exists() and p.is_file() and p.stat().st_size > 0

    def save_raw_items(
        self,
        run_id: str,
        items: list[CanonicalItem],
        sources: list[str],
    ) -> tuple[Path, Path]:
        """Persist 01_raw.jsonl AND immutable backup snapshot before any triage/cleanup."""
        rdir = self.run_dir(run_id)
        raw_path = rdir / "01_raw.jsonl"
        lines = [item.model_dump_json() for item in items]
        content = ("\n".join(lines) + "\n") if lines else ""
        raw_path.write_text(content, encoding="utf-8")

        # Immutable raw backup snapshot
        bdir = self.backup_dir(run_id)
        snap_path = bdir / "raw_snapshot.jsonl"
        snap_path.write_text(content, encoding="utf-8")

        manifest = {
            "run_id": run_id,
            "created_at": datetime.now(UTC).isoformat(),
            "sources": sources,
            "item_count": len(items),
            "snapshot_file": str(snap_path),
        }
        (bdir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return raw_path, snap_path

    def load_raw_items(self, run_id: str) -> list[CanonicalItem]:
        raw_path = self.run_dir(run_id) / "01_raw.jsonl"
        if not raw_path.exists():
            raise FileNotFoundError(f"Raw export not found for run '{run_id}': {raw_path}")
        items: list[CanonicalItem] = []
        for line in raw_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            items.append(CanonicalItem.model_validate_json(line))
        return items

    # --- Triage ---

    def save_triage(
        self,
        run_id: str,
        results: list[TriageResult],
        clusters: list[DedupCluster],
    ) -> Path:
        path = self.run_dir(run_id) / "02_triage.json"
        payload = {
            "run_id": run_id,
            "generated_at": datetime.now(UTC).isoformat(),
            "dedup_clusters": [c.model_dump(mode="json") for c in clusters],
            "results": [r.model_dump(mode="json") for r in results],
        }
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    def load_triage(self, run_id: str) -> tuple[list[TriageResult], list[DedupCluster]]:
        path = self.run_dir(run_id) / "02_triage.json"
        if not path.exists():
            raise FileNotFoundError(f"Triage results not found for run '{run_id}': {path}")
        data = json.loads(path.read_text(encoding="utf-8"))
        results = [TriageResult.model_validate(x) for x in data.get("results", [])]
        clusters = [DedupCluster.model_validate(x) for x in data.get("dedup_clusters", [])]
        return results, clusters

    # --- Decisions ---

    def save_decisions(self, run_id: str, decisions: list[ReviewDecision]) -> Path:
        path = self.run_dir(run_id) / "03_decisions.json"
        payload = {
            "run_id": run_id,
            "updated_at": datetime.now(UTC).isoformat(),
            "decisions": [d.model_dump(mode="json") for d in decisions],
        }
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    def load_decisions(self, run_id: str) -> list[ReviewDecision]:
        path = self.run_dir(run_id) / "03_decisions.json"
        if not path.exists():
            raise FileNotFoundError(f"Decisions not found for run '{run_id}': {path}")
        data = json.loads(path.read_text(encoding="utf-8"))
        return [ReviewDecision.model_validate(x) for x in data.get("decisions", [])]

    # --- Extracted Assets & Sink Writes ---

    def save_ingest_artifacts(
        self,
        run_id: str,
        assets: list[ExtractedAsset],
        writes: list[WriteResult],
        sinks: list[str],
    ) -> tuple[Path, Path]:
        rdir = self.run_dir(run_id)
        assets_path = rdir / "04_extracted.json"
        writes_path = rdir / "04_writes.json"
        assets_path.write_text(
            json.dumps(
                {
                    "run_id": run_id,
                    "assets": [a.model_dump(mode="json") for a in assets],
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        writes_path.write_text(
            json.dumps(
                {
                    "run_id": run_id,
                    "sinks": sinks,
                    "writes": [w.model_dump(mode="json") for w in writes],
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        return assets_path, writes_path

    def load_extracted_assets(self, run_id: str) -> list[ExtractedAsset]:
        path = self.run_dir(run_id) / "04_extracted.json"
        if not path.exists():
            return []
        data = json.loads(path.read_text(encoding="utf-8"))
        return [ExtractedAsset.model_validate(x) for x in data.get("assets", [])]

    def load_write_results(self, run_id: str) -> tuple[list[WriteResult], list[str]]:
        path = self.run_dir(run_id) / "04_writes.json"
        if not path.exists():
            return [], []
        data = json.loads(path.read_text(encoding="utf-8"))
        writes = [WriteResult.model_validate(x) for x in data.get("writes", [])]
        sinks = list(data.get("sinks", []))
        return writes, sinks

    # --- Verification ---

    def save_verification(self, run_id: str, records: list[VerificationRecord]) -> Path:
        path = self.run_dir(run_id) / "05_verification.json"
        payload = {
            "run_id": run_id,
            "verified_at": datetime.now(UTC).isoformat(),
            "all_passed": all(r.verified for r in records) and len(records) > 0,
            "records": [r.model_dump(mode="json") for r in records],
        }
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    def load_verification(self, run_id: str) -> list[VerificationRecord]:
        path = self.run_dir(run_id) / "05_verification.json"
        if not path.exists():
            return []
        data = json.loads(path.read_text(encoding="utf-8"))
        return [VerificationRecord.model_validate(x) for x in data.get("records", [])]

    # --- Cleanup Reports ---

    def save_cleanup_reports(self, run_id: str, reports: list[CleanupReport]) -> Path:
        path = self.run_dir(run_id) / "06_cleanup_report.json"
        payload = {
            "run_id": run_id,
            "executed_at": datetime.now(UTC).isoformat(),
            "reports": [r.model_dump(mode="json") for r in reports],
        }
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return path


@dataclass
class RunContext:
    """Shared context passed into connectors, extractors, sinks, verifier, and cleaner."""

    run_id: str
    config: StashZeroConfig
    state: StateStore
    enable_keyframes: bool = False
    enable_asr: bool = False
    offline: bool = False
    whitelist_folders: list[str] = field(default_factory=list)
    http_transport: Any = None  # Optional httpx AsyncBaseTransport/BaseTransport for testing
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def run_dir(self) -> Path:
        return self.state.run_dir(self.run_id)

    @property
    def staging_attachments_dir(self) -> Path:
        d = self.run_dir / "staging_attachments"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def effective_whitelist_folders(self, connector_id: str | None = None) -> set[str]:
        folders: set[str] = {
            f.strip().lower() for f in self.config.cleanup.whitelist_folders if f.strip()
        }
        folders.update(f.strip().lower() for f in self.whitelist_folders if f.strip())
        if connector_id:
            conn_cfg = self.config.get_connector_config(connector_id)
            for f in conn_cfg.get("whitelist_folders", []):
                if isinstance(f, str) and f.strip():
                    folders.add(f.strip().lower())
        return folders
