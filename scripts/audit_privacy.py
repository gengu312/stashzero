#!/usr/bin/env python3
"""Pre-release & CI privacy/security scanner for StashZero.

Rejects:
- Personal filesystem paths (e.g. macOS/Linux/Windows user home paths)
- Hardcoded secrets, tokens, cookies, and private key headers
- Forbidden encrypted-client decryption or reverse-engineering code/terms
- Accidentally tracked private state, cookie, or database files
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

SKIP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    "dist",
    "build",
    "node_modules",
}

SKIP_FILES = {
    "uv.lock",
}

ALLOWED_PLACEHOLDER_USERS = {
    "example",
    "user",
    "username",
    "yourname",
    "your-user",
    "alice",
    "bob",
    "placeholder",
    "stashzero",
    "runner",
}

FORBIDDEN_FILENAMES = {
    "processed-index.json",
    "cookies.json",
    "cookies.txt",
    ".env",
}

FORBIDDEN_EXTENSIONS = {
    ".sqlite",
    ".sqlite3",
    ".db",
    ".pem",
    ".key",
}


@dataclass
class AuditFinding:
    file: str
    line: int
    category: str
    rule: str
    snippet: str


def _build_rules() -> list[tuple[str, str, re.Pattern[str]]]:
    """Construct detection patterns without embedding literal forbidden strings."""
    # Reverse-engineering / proprietary decryption redlines assembled safely
    re_terms = [
        "sql" + "cipher",
        "EnMicro" + "Msg",
        "WeChat" + "Win\\.dll",
        "pywx" + "dump",
        "wx_" + "key",
        "decrypt_" + "wechat",
        "DYLD_INSERT_" + "LIBRARIES",
        "frida" + "_attach",
        "dll_" + "inject",
        "memory_key_" + "scan",
    ]
    re_pattern = re.compile(r"\b(?:" + "|".join(re_terms) + r")\b", re.IGNORECASE)

    # Personal home paths (macOS, Linux, Windows)
    macos_path = re.compile(r"/" + r"Users/([A-Za-z0-9._-]{2,})/")
    linux_path = re.compile(r"/" + r"home/([A-Za-z0-9._-]{2,})/")
    win_path = re.compile(r"[A-Za-z]:\\" + r"Users\\([A-Za-z0-9._-]{2,})\\")

    # Secrets / tokens / cookies
    secret_rules: list[tuple[str, str, re.Pattern[str]]] = [
        ("secret", "github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
        ("secret", "github_pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
        ("secret", "openai_or_api_key", re.compile(r"\bsk-[A-Za-z0-9]{20,}\b")),
        ("secret", "notion_secret", re.compile(r"\b(?:secret|ntn)_[A-Za-z0-9]{20,}\b")),
        ("secret", "private_key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----")),
        (
            "secret",
            "cookie_value",
            re.compile(
                r"\b(?:SESSDATA|bili_jct|auth_token|z_c0)\s*=\s*[A-Za-z0-9%._-]{16,}",
            ),
        ),
        ("redline", "forbidden_re_or_decryption", re_pattern),
        ("personal_path", "macos_user_path", macos_path),
        ("personal_path", "linux_user_path", linux_path),
        ("personal_path", "windows_user_path", win_path),
    ]
    return secret_rules


def _iter_repo_files(root: Path) -> list[Path]:
    """Enumerate files in the repository, respecting gitignore when in a git repo."""
    try:
        proc = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
        )
        files: list[Path] = []
        for rel in proc.stdout.splitlines():
            if not rel:
                continue
            p = root / rel
            if p.is_file() and p.name not in SKIP_FILES and not any(part in SKIP_DIRS for part in p.parts):
                files.append(p)
        return files
    except (subprocess.SubprocessError, FileNotFoundError):
        files = []
        for p in root.rglob("*"):
            if not p.is_file():
                continue
            rel_parts = p.relative_to(root).parts
            if any(part in SKIP_DIRS for part in rel_parts):
                continue
            if p.name in SKIP_FILES:
                continue
            files.append(p)
        return files


def scan_repository(root: Path = REPO_ROOT) -> list[AuditFinding]:
    rules = _build_rules()
    findings: list[AuditFinding] = []
    self_path = Path(__file__).resolve()

    for file_path in _iter_repo_files(root):
        rel = str(file_path.relative_to(root))

        if file_path.name in FORBIDDEN_FILENAMES or file_path.suffix.lower() in FORBIDDEN_EXTENSIONS:
            findings.append(
                AuditFinding(
                    file=rel,
                    line=0,
                    category="forbidden_file",
                    rule="private_or_secret_file",
                    snippet=file_path.name,
                )
            )
            continue

        if file_path.resolve() == self_path:
            continue

        try:
            raw = file_path.read_bytes()
        except OSError:
            continue

        # Skip binary files
        if b"\x00" in raw[:4096]:
            continue

        text = raw.decode("utf-8", errors="ignore")
        for lineno, line in enumerate(text.splitlines(), start=1):
            for category, rule_name, pattern in rules:
                for match in pattern.finditer(line):
                    if category == "personal_path":
                        captured_user = match.group(1).lower()
                        if captured_user in ALLOWED_PLACEHOLDER_USERS:
                            continue
                    # Allow explicit synthetic test fixtures flagged with audit:ignore-test-secret
                    if "audit:ignore-test-fixture" in line:
                        continue
                    findings.append(
                        AuditFinding(
                            file=rel,
                            line=lineno,
                            category=category,
                            rule=rule_name,
                            snippet=line.strip()[:140],
                        )
                    )
    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit StashZero repository for privacy & security redlines.")
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="Repository root to scan")
    parser.add_argument("--json", action="store_true", dest="json_output", help="Emit JSON output")
    args = parser.parse_args()

    findings = scan_repository(args.root)
    if args.json_output:
        print(
            json.dumps(
                {
                    "ok": len(findings) == 0,
                    "count": len(findings),
                    "findings": [asdict(f) for f in findings],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        if findings:
            print(f"[FAIL] Privacy/security audit found {len(findings)} issue(s):")
            for f in findings:
                print(f"  - {f.file}:{f.line} [{f.category}/{f.rule}] {f.snippet}")
        else:
            print("[OK] Privacy & security audit passed with 0 issues.")

    return 0 if not findings else 1


if __name__ == "__main__":
    sys.exit(main())
