"""Tests for Pydantic models, layered config loading, and plugin registry discovery."""

from __future__ import annotations

import importlib.metadata
from pathlib import Path

from stashzero.config import StashZeroConfig, load_config, write_default_config
from stashzero.connectors.base import BaseConnector, ConnectorCapabilities
from stashzero.core.models import CanonicalItem, CleanupMode, ReviewDecision, Tier
from stashzero.core.state import RunContext
from stashzero.registry import PluginRegistry, build_default_registry


class _DummyCustomConnector(BaseConnector):
    capabilities = ConnectorCapabilities(
        connector_id="custom-ep-demo",
        display_name="Custom EntryPoint Demo",
        cleanup_mode=CleanupMode.WATERMARK_ONLY,
    )

    async def export_items(self, ctx: RunContext) -> list[CanonicalItem]:
        return []


def test_layered_config_loading_and_init(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.yaml"
    written = write_default_config(cfg_file)
    assert written == cfg_file
    assert cfg_file.exists()

    cfg = load_config(cfg_file)
    assert isinstance(cfg, StashZeroConfig)
    assert cfg.triage.fast_decay_months == 18
    assert "obsidian" in cfg.default_sinks

    # Override via custom YAML
    override = tmp_path / "override.yaml"
    override.write_text(
        f"state_dir: {tmp_path / 'state'}\n"
        "triage:\n"
        "  fast_decay_months: 12\n"
        "cleanup:\n"
        "  platform_policies:\n"
        "    xiaohongshu: organize_only\n",
        encoding="utf-8",
    )
    loaded = load_config(override)
    assert loaded.triage.fast_decay_months == 12
    assert loaded.cleanup.platform_policies["xiaohongshu"] == "organize_only"
    assert loaded.resolved_state_dir() == (tmp_path / "state").resolve()


def test_plugin_registry_builtins_and_entry_points(monkeypatch) -> None:
    class _FakeEP:
        name = "custom-ep-demo"

        def load(self):
            return _DummyCustomConnector

    orig_eps = importlib.metadata.entry_points

    def _fake_entry_points(*, group: str):
        if group == "stashzero.connectors":
            return [_FakeEP()]
        return orig_eps(group=group)

    monkeypatch.setattr(importlib.metadata, "entry_points", _fake_entry_points)

    reg = build_default_registry()
    assert "local-folder" in reg.connectors
    assert "github-stars" in reg.connectors
    assert "browser-bookmarks" in reg.connectors
    assert "custom-ep-demo" in reg.connectors
    assert "obsidian" in reg.sinks
    assert "markdown-folder" in reg.sinks
    assert "json" in reg.sinks

    desc = reg.describe()
    assert any(c["id"] == "custom-ep-demo" for c in desc["connectors"])


def test_model_roundtrip() -> None:
    item = CanonicalItem(
        id="local-folder:abc",
        connector="local-folder",
        platform_item_id="abc",
        url="https://example.com/a",
        title="Example",
    )
    restored = CanonicalItem.model_validate_json(item.model_dump_json())
    assert restored.id == item.id

    dec = ReviewDecision(item_id="local-folder:abc", tier=Tier.B, approved=True, keep_in_source=True)
    assert dec.keep_in_source is True
    assert PluginRegistry().connectors == {}
