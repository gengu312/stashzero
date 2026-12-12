# StashZero Sinks Guide

Sinks are StashZero's **output target plugins**. Core pipeline code never hardcodes Obsidian or any single note-taking app — you can write to Obsidian, portable plain Markdown, Notion, JSONL, multiple sinks at once (`--sinks obsidian,markdown-folder`), or your own custom Sink plugin.

---

## Built-in Sinks (4)

### 1. `obsidian` — Obsidian Vault
- **Configurable layout** (`sinks.obsidian` in `config.yaml`):
  - `20-Knowledge/<topic>/`: synthesized Tier-A digest notes linking to `[[30-Sources/...]]`
  - `20-Knowledge/Collections/<topic>.md`: **anti-fragmentation topic rollup tables** for Tier-B tools/life lists
  - `20-Knowledge/Actionable-Checklist.md`: `try_now` items grouped by device/context (`Mac`, `Windows`, `Workflow`, `Life`) — preserves user-checked `- [x]` boxes across updates
  - `30-Sources/`: full extracted articles, localized images (`Attachments/<YYYY-MM>/`), video transcripts, and keyframes
  - `90-Archive/`: lightweight Tier-C archive notes
- **User-Note Protection**: Strictly isolates generated text inside `<!-- stashzero:begin --> ... <!-- stashzero:end -->` and preserves all custom YAML frontmatter keys and handwritten paragraphs outside the markers.

### 2. `markdown-folder` — Portable Plain Markdown
- **Zero proprietary syntax**: Uses standard relative Markdown links (`[Open Source Note](../../sources/foo.md)`) and standard relative image links (`![](../attachments/2026-06/abc.png)`). Never emits `[[wikilinks]]`.
- Ideal for Logseq, Typora, VS Code, Git repositories, or static site generators.
- Shares the same managed-block user-note protection, B-tier topic rollups, and `Actionable-Checklist.md` merging.

### 3. `notion` — Official Notion Database API (`stashzero[notion]`)
- Install optional extra: `uv tool install ".[notion]"` (or `uv pip install "stashzero[notion]"`).
- Configure `NOTION_TOKEN` environment variable and `sinks.notion.database_id`.
- Expected database properties: `Name` (Title), `stashzero_id` (Rich Text), `URL` (URL), `Source` (Select), `Tier` (Select), `Topic` (Select), `Action` (Select), `Tags` (Multi-select).
- **Idempotent upsert**: Queries the database by `stashzero_id` first — updates properties and appends new blocks if the page already exists, or creates a new page if not.
- **Verification**: Confirms the page exists via `GET /v1/pages/{page_id}`, is not archived, and matches `stashzero_id`.

### 4. `json` — Structured JSONL Bundle
- Writes an idempotent JSONL file keyed by `stashzero_id` (plus `rollups.json` and `actions.json` alongside it), ready for webhooks, search indices, or downstream automation.

---

## Writing a Custom Third-Party Sink Plugin

Register your Sink via Python `entry_points` (`stashzero.sinks`):

```python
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


class WebhookSink(BaseSink):
    sink_id = "webhook"
    display_name = "Custom Webhook Sink"
    capabilities = SinkCapabilities(
        sink_id="webhook",
        display_name="Custom Webhook Sink",
        supports_attachments=False,
        supports_rollups=False,
        supports_action_checklist=False,
        supports_managed_blocks=False,
    )

    def write_item(
        self,
        item: CanonicalItem,
        decision: ReviewDecision,
        asset: ExtractedAsset | None,
        ctx: RunContext,
    ) -> WriteResult:
        # POST payload to your endpoint and return WriteResult
        return WriteResult(item_id=item.id, sink_id=self.sink_id, target_path=f"webhook://{item.id}")

    def update_rollup(self, topic: str, entries: list[RollupEntry], ctx: RunContext) -> WriteResult:
        return WriteResult(item_id=f"rollup:{topic}", sink_id=self.sink_id)

    def update_action_checklist(self, actions: list[ActionItem], ctx: RunContext) -> WriteResult:
        return WriteResult(item_id="action-checklist", sink_id=self.sink_id)

    def verify_written(self, result: WriteResult, ctx: RunContext) -> VerificationRecord:
        return VerificationRecord(
            item_id=result.item_id,
            sink_id=self.sink_id,
            tier=Tier.A,
            verified=bool(result.target_path),
            checks_passed=["webhook_target_recorded"],
        )
```

In your plugin's `pyproject.toml`:

```toml
[project.entry-points."stashzero.sinks"]
webhook = "my_stashzero_webhook.sink:WebhookSink"
```

Run `stashzero plugins list` to confirm discovery, then use `--sinks webhook`.
