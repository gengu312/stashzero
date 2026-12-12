"""Managed-block read/merge utilities protecting user-authored text in Markdown files."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

BEGIN_MARKER = "<!-- stashzero:begin -->"
END_MARKER = "<!-- stashzero:end -->"

_FRONTMATTER_RE = re.compile(r"^---\n(.*?)\n---\n?", re.DOTALL)


def slugify(text: str, fallback: str = "untitled", max_len: int = 72) -> str:
    """Create a filesystem-safe, deterministic filename slug preserving CJK & ASCII words."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", (text or "").strip())
    cleaned = re.sub(r"\s+", "-", cleaned).strip("-.")
    if not cleaned:
        return fallback
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip("-.")
    return cleaned or fallback


def render_frontmatter(data: dict[str, Any]) -> str:
    dumped = yaml.safe_dump(data, sort_keys=False, allow_unicode=True).strip()
    return f"---\n{dumped}\n---\n"


def _merge_frontmatter(existing_text: str, new_frontmatter: dict[str, Any] | None) -> tuple[str, str]:
    """Return (frontmatter_block, body_without_frontmatter), preserving user custom YAML keys."""
    m = _FRONTMATTER_RE.match(existing_text)
    existing_fm: dict[str, Any] = {}
    body = existing_text
    if m:
        body = existing_text[m.end() :]
        try:
            loaded = yaml.safe_load(m.group(1))
            if isinstance(loaded, dict):
                existing_fm = loaded
        except yaml.YAMLError:
            existing_fm = {}

    if new_frontmatter is None:
        if m:
            return existing_text[: m.end()], body
        return "", body

    # Preserve any custom user keys in frontmatter while updating StashZero-managed keys
    merged = dict(existing_fm)
    merged.update(new_frontmatter)
    return render_frontmatter(merged), body


def write_managed_markdown(
    path: Path,
    managed_body: str,
    frontmatter: dict[str, Any] | None = None,
    default_user_footer: str = "\n## My Notes\n\n",
) -> tuple[bool, bool, int]:
    """Write or update a Markdown file while strictly preserving user text outside markers.

    Returns:
        (created, updated, written_bytes)
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    managed_block = f"{BEGIN_MARKER}\n{managed_body.strip()}\n{END_MARKER}"

    if not path.exists():
        fm_str = render_frontmatter(frontmatter) if frontmatter else ""
        content = f"{fm_str}\n{managed_block}\n{default_user_footer.lstrip('\n')}"
        if not fm_str:
            content = f"{managed_block}\n\n{default_user_footer.lstrip('\n')}"
        path.write_text(content, encoding="utf-8")
        return True, False, len(content.encode("utf-8"))

    existing = path.read_text(encoding="utf-8")
    fm_str, body = _merge_frontmatter(existing, frontmatter)

    begin_idx = body.find(BEGIN_MARKER)
    end_idx = body.find(END_MARKER)

    if begin_idx != -1 and end_idx != -1 and end_idx > begin_idx:
        before = body[:begin_idx]
        after = body[end_idx + len(END_MARKER) :]
        new_body = f"{before}{managed_block}{after}"
    else:
        # Existing file had no markers: preserve ALL user content untouched and append managed block
        sep = "\n\n" if body and not body.endswith("\n\n") else ("\n" if body and not body.endswith("\n") else "")
        new_body = f"{body}{sep}{managed_block}\n"

    new_content = f"{fm_str}{new_body}"
    changed = new_content != existing
    if changed:
        path.write_text(new_content, encoding="utf-8")
    return False, changed, len(new_content.encode("utf-8"))


def parse_checked_item_ids(path: Path) -> set[str]:
    """Inspect an existing Actionable-Checklist.md to preserve user-checked `[x]` items."""
    if not path.exists():
        return set()
    checked: set[str] = set()
    pattern = re.compile(r"^\s*-\s*\[[xX]\]\s+.*<!--\s*id:([^\s]+)\s*-->")
    for line in path.read_text(encoding="utf-8").splitlines():
        m = pattern.match(line)
        if m:
            checked.add(m.group(1))
    return checked
