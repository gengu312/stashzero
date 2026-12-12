"""Tests verifying scripts/audit_privacy.py passes on repo and catches redline violations."""

from __future__ import annotations

import importlib.util
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_audit_module():
    import sys

    spec = importlib.util.spec_from_file_location(
        "audit_privacy", REPO_ROOT / "scripts" / "audit_privacy.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["audit_privacy"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_repo_passes_privacy_audit() -> None:
    mod = _load_audit_module()
    findings = mod.scan_repository(REPO_ROOT)
    assert findings == [], f"Privacy audit failed: {findings}"


def test_privacy_audit_detects_personal_paths_secrets_and_redlines(tmp_path: Path) -> None:
    mod = _load_audit_module()

    # Personal path violation
    (tmp_path / "bad_path.txt").write_text("vault = /" + "Users/realperson99/Vault\n", encoding="utf-8")
    # Placeholder path should be allowed
    (tmp_path / "ok_path.txt").write_text("vault = /" + "Users/example/Vault\n", encoding="utf-8")
    # Fake token violation
    (tmp_path / "bad_token.txt").write_text("tok = " + "ghp_" + "A1B2C3D4E5F6G7H8I9J0K1L2\n", encoding="utf-8")
    # Forbidden reverse-engineering term violation
    (tmp_path / "bad_re.txt").write_text("import " + "pywx" + "dump\n", encoding="utf-8")
    # Forbidden private filename
    (tmp_path / "cookies.json").write_text("{}", encoding="utf-8")

    findings = mod.scan_repository(tmp_path)
    rules = {(f.file, f.rule) for f in findings}
    assert ("bad_path.txt", "macos_user_path") in rules
    assert all(f.file != "ok_path.txt" for f in findings)
    assert ("bad_token.txt", "github_token") in rules
    assert ("bad_re.txt", "forbidden_re_or_decryption") in rules
    assert ("cookies.json", "private_or_secret_file") in rules
