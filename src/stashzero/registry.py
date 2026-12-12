"""Plugin registry discovering built-in modules and external importlib.metadata entry points."""

from __future__ import annotations

import importlib.metadata
from typing import Any

from stashzero.connectors.base import BaseConnector
from stashzero.connectors.bilibili import BilibiliConnector
from stashzero.connectors.browser_bookmarks import BrowserBookmarksConnector
from stashzero.connectors.douyin import DouyinConnector
from stashzero.connectors.github_stars import GitHubStarsConnector
from stashzero.connectors.local_folder import LocalFolderConnector
from stashzero.connectors.screenshots import ScreenshotsConnector
from stashzero.connectors.x import XConnector
from stashzero.connectors.xiaohongshu import XiaohongshuConnector
from stashzero.connectors.youtube import YouTubeConnector
from stashzero.connectors.zhihu import ZhihuConnector
from stashzero.extractors.base import BaseExtractor, ExtractorRouter, PassthroughExtractor
from stashzero.extractors.github_repo import GitHubRepoExtractor
from stashzero.extractors.image_post import ImagePostExtractor
from stashzero.extractors.screenshots import ScreenshotsExtractor
from stashzero.extractors.video import VideoExtractor
from stashzero.extractors.web_article import WebArticleExtractor
from stashzero.sinks.base import BaseSink
from stashzero.sinks.json_sink import JsonSink
from stashzero.sinks.markdown_folder import MarkdownFolderSink
from stashzero.sinks.notion import NotionSink
from stashzero.sinks.obsidian import ObsidianSink

EP_CONNECTORS = "stashzero.connectors"
EP_EXTRACTORS = "stashzero.extractors"
EP_SINKS = "stashzero.sinks"


class PluginRegistry:
    """Unified plugin registry for Connectors, Extractors, and Sinks."""

    def __init__(self) -> None:
        self.connectors: dict[str, type[BaseConnector]] = {}
        self.extractors: dict[str, type[BaseExtractor]] = {}
        self.sinks: dict[str, type[BaseSink]] = {}
        self.load_errors: list[str] = []

    def register_connector(self, cls: type[BaseConnector], plugin_id: str | None = None) -> None:
        cid = plugin_id or cls.capabilities.connector_id
        self.connectors[cid] = cls

    def register_extractor(self, cls: type[BaseExtractor], plugin_id: str | None = None) -> None:
        eid = plugin_id or cls.extractor_id
        self.extractors[eid] = cls

    def register_sink(self, cls: type[BaseSink], plugin_id: str | None = None) -> None:
        sid = plugin_id or cls.sink_id
        self.sinks[sid] = cls

    def load_builtins(self) -> None:
        for conn_cls in (
            LocalFolderConnector,
            GitHubStarsConnector,
            BrowserBookmarksConnector,
            ScreenshotsConnector,
            BilibiliConnector,
            XConnector,
            XiaohongshuConnector,
            YouTubeConnector,
            ZhihuConnector,
            DouyinConnector,
        ):
            self.register_connector(conn_cls)

        for ext_cls in (
            GitHubRepoExtractor,
            VideoExtractor,
            ScreenshotsExtractor,
            ImagePostExtractor,
            WebArticleExtractor,
            PassthroughExtractor,
        ):
            self.register_extractor(ext_cls)

        for sink_cls in (
            ObsidianSink,
            MarkdownFolderSink,
            NotionSink,
            JsonSink,
        ):
            self.register_sink(sink_cls)

    def load_entry_points(self) -> None:
        for group, register_fn, base_cls in (
            (EP_CONNECTORS, self.register_connector, BaseConnector),
            (EP_EXTRACTORS, self.register_extractor, BaseExtractor),
            (EP_SINKS, self.register_sink, BaseSink),
        ):
            try:
                eps = importlib.metadata.entry_points(group=group)
            except Exception as exc:  # noqa: BLE001
                self.load_errors.append(f"{group}:{exc}")
                continue
            for ep in eps:
                try:
                    loaded = ep.load()
                    if isinstance(loaded, type) and issubclass(loaded, base_cls):
                        register_fn(loaded, plugin_id=ep.name)
                except Exception as exc:  # noqa: BLE001
                    self.load_errors.append(f"{group}:{ep.name}:{exc}")

    def create_connector(
        self, connector_id: str, config: dict[str, Any] | None = None
    ) -> BaseConnector:
        cls = self.connectors.get(connector_id)
        if cls is None:
            raise KeyError(
                f"Unknown connector '{connector_id}'. Available: {sorted(self.connectors.keys())}"
            )
        return cls(config=config)

    def create_sink(self, sink_id: str, config: dict[str, Any] | None = None) -> BaseSink:
        cls = self.sinks.get(sink_id)
        if cls is None:
            raise KeyError(f"Unknown sink '{sink_id}'. Available: {sorted(self.sinks.keys())}")
        return cls(config=config)

    def create_extractor_router(self) -> ExtractorRouter:
        instances = [cls() for cls in self.extractors.values()]
        return ExtractorRouter(instances)

    def describe(self) -> dict[str, Any]:
        return {
            "connectors": [
                {
                    "id": cid,
                    "display_name": cls.capabilities.display_name,
                    "cleanup_mode": cls.capabilities.cleanup_mode.value,
                    "risk_level": cls.capabilities.risk_level,
                    "supports_whitelist_folders": cls.capabilities.supports_whitelist_folders,
                    "requires_auth": cls.capabilities.requires_auth,
                }
                for cid, cls in sorted(self.connectors.items())
            ],
            "extractors": [
                {
                    "id": eid,
                    "display_name": cls.display_name,
                    "priority": cls.priority,
                }
                for eid, cls in sorted(self.extractors.items(), key=lambda kv: (kv[1].priority, kv[0]))
            ],
            "sinks": [
                {
                    "id": sid,
                    "display_name": cls.display_name,
                    "supports_rollups": cls.capabilities.supports_rollups,
                    "supports_managed_blocks": cls.capabilities.supports_managed_blocks,
                }
                for sid, cls in sorted(self.sinks.items())
            ],
            "load_errors": self.load_errors,
        }


def build_default_registry() -> PluginRegistry:
    reg = PluginRegistry()
    reg.load_builtins()
    reg.load_entry_points()
    return reg
