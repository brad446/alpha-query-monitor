#!/usr/bin/env python3
"""Offline verification for the Alpha Query Monitor catalog.

One command: python3 harness/verify.py
Exit 0 when every check passes, 1 on a new failure, 2 when the recorded
dead-end state already contains that failure (stall).
"""

from __future__ import annotations

import json
import os
import py_compile
import re
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import loop

ROOT = Path(__file__).resolve().parents[1]
CATALOG_PATH = ROOT / "docs" / "pdf-catalog.json"
AGENTS_PATH = ROOT / "AGENTS.md"
STATE_PATH = ROOT / ".harness" / "state.json"
WORKFLOW_PATH = ROOT / ".github" / "workflows" / "verify.yml"

MAX_AGENTS_LINES = 80
VERIFY_COMMAND = "python3 harness/verify.py"
STATE_KEY_LINE = (
    "State file keys: goal, attempt, max_attempts, dead_ends, last_saw, fence."
)

SKIP_DIRS = {".git", ".harness", "__pycache__", ".venv", "node_modules"}
CODE_SUFFIXES = {".py", ".js", ".jsx", ".ts", ".tsx", ".go", ".rb", ".php", ".java"}
SECRET_SUFFIXES = {".pem", ".p12", ".pfx", ".key"}
SECRET_NAMES = {".env", "credentials.json", "secrets.json", "id_rsa", "id_ed25519"}

TOP_KEYS = {"metadata", "by_date", "by_category"}
META_KEYS = {"version", "last_updated", "total_pdfs", "categories"}
BUCKET_KEYS = {"description", "files"}
SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

AGENTS_PHRASES = (
    VERIFY_COMMAND,
    "goal:",
    "inputs:",
    "output:",
    "constraints:",
    "done_when:",
    "EXPECTED",
    "SAW",
    "FENCE",
    "DEAD ENDS",
    STATE_KEY_LINE,
    "3 attempts",
    "same SAW",
    "twice",
    "looks good",
    "deploy",
    "live alerts",
    "auth or access",
    "secrets or credentials",
    "deleting or migrating",
    "docs/pdf-catalog.json",
    "harness/loop.py",
    "harness/verify.py",
    ".github/workflows/verify.yml",
    ".harness/state.json",
    ".gitattributes",
    "docs/INDEX.md",
    "README.md",
    "@AGENTS.md",
    "contents: read",
)

WORKFLOW_FORBIDDEN = (
    "deploy",
    "slack",
    "twilio",
    "notify",
    "npm publish",
    "docker",
    "aws-actions",
    "ibkr",
    "brokerage",
    "curl",
    "wget",
    "secrets.",
)

SECRET_PATTERNS = (
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    (
        "private_key",
        re.compile(r"-----BEGIN (?:RSA |OPENSSH |EC |DSA )?PRIVATE KEY-----"),
    ),
    ("github_token", re.compile(r"\bghp_[A-Za-z0-9]{20,}\b")),
    ("github_fine_grained", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}")),
    ("live_secret_key", re.compile(r"\bsk_live_[A-Za-z0-9]{16,}\b")),
    ("bearer_token", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]{20,}")),
    (
        "assigned_secret",
        re.compile(
            r"(?i)\b(?:api[_-]?key|secret|password|token)\b\s*[:=]\s*['\"][^'\"]{8,}['\"]"
        ),
    ),
)

AUTH_PATTERNS = (
    ("skip_auth", re.compile(r"\bskip[_-]?auth\b", re.I)),
    ("auth_disabled", re.compile(r"\bauth(?:entication)?\s*[:=]\s*false\b", re.I)),
    ("verify_disabled", re.compile(r"\bverify\s*[:=]\s*false\b", re.I)),
    ("allow_unauthenticated", re.compile(r"\ballowUnauthenticated\b")),
    ("disabled_auth", re.compile(r"\bdisable(?:d)?Auth\b")),
)


@dataclass(frozen=True)
class Check:
    name: str
    passed: bool
    expected: str
    saw: str
    fence: str


def format_failure(result: Check, dead_ends: str) -> str:
    return (
        f"FAILED    {result.name}\n"
        f"EXPECTED  {result.expected}\n"
        f"SAW       {result.saw}\n"
        f"FENCE     {result.fence}\n"
        f"DEAD ENDS {dead_ends}\n"
    )


def ok(name: str, fence: str) -> Check:
    return Check(name, True, "", "", fence)


def fail(name: str, expected: str, saw: str, fence: str) -> Check:
    return Check(name, False, expected, saw, fence)


def iter_files() -> list[Path]:
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [name for name in dirnames if name not in SKIP_DIRS]
        for name in filenames:
            found.append(Path(dirpath) / name)
    return found


def read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict:
    seen: dict[str, object] = {}
    for key, value in pairs:
        if key in seen:
            raise ValueError(f"duplicate key {key}")
        seen[key] = value
    return seen


def load_catalog() -> tuple[dict | None, str | None]:
    try:
        text = CATALOG_PATH.read_text(encoding="utf-8")
    except OSError as exc:
        return None, str(exc)
    try:
        data = json.loads(text, object_pairs_hook=reject_duplicate_keys)
    except (json.JSONDecodeError, ValueError) as exc:
        return None, str(exc)
    if not isinstance(data, dict):
        return None, "catalog root is not an object"
    return data, None


def _is_int(value: object) -> bool:
    return type(value) is int


def _resolve_pdf(rel: str) -> tuple[Path | None, str | None]:
    if not isinstance(rel, str) or not rel or rel.startswith("/") or "\\" in rel:
        return None, f"path {rel!r} is not a relative repo path"
    path = Path(rel)
    if path.is_absolute() or ".." in path.parts or rel.startswith("./"):
        return None, f"path {rel!r} is not a relative repo path"
    if path.suffix.lower() != ".pdf":
        return None, f"path {rel!r} is not a .pdf"
    full = (ROOT / path).resolve()
    try:
        full.relative_to(ROOT)
    except ValueError:
        return None, f"path {rel!r} escapes the repo"
    return full, None


def catalog_problems(data: dict) -> list[str]:
    """Return human-readable invariant breaks. Empty means the catalog agrees."""
    problems: list[str] = []
    extra_top = sorted(set(data) - TOP_KEYS)
    missing_top = sorted(TOP_KEYS - set(data))
    if missing_top:
        problems.append("missing top-level keys: " + ", ".join(missing_top))
    if extra_top:
        problems.append("unexpected top-level keys: " + ", ".join(extra_top))
    if problems:
        return problems

    meta = data["metadata"]
    by_category = data["by_category"]
    by_date = data["by_date"]
    if not isinstance(meta, dict) or not isinstance(by_category, dict) or not isinstance(by_date, dict):
        return ["metadata, by_category, and by_date must be objects"]

    extra_meta = sorted(set(meta) - META_KEYS)
    missing_meta = sorted(META_KEYS - set(meta))
    if missing_meta:
        problems.append("missing metadata keys: " + ", ".join(missing_meta))
    if extra_meta:
        problems.append("unexpected metadata keys: " + ", ".join(extra_meta))

    version = meta.get("version")
    if not isinstance(version, str) or not version.strip():
        problems.append(f"version is {version!r}, expected a non-empty string")
    last_updated = meta.get("last_updated")
    if not isinstance(last_updated, str) or not _valid_date(last_updated):
        problems.append(f"last_updated is {last_updated!r}, expected YYYY-MM-DD")
    total = meta.get("total_pdfs")
    if not _is_int(total) or total < 0:
        problems.append(f"total_pdfs is {total!r}, expected a non-negative integer")

    categories = meta.get("categories")
    if not isinstance(categories, list) or not all(isinstance(item, str) for item in categories):
        problems.append("metadata.categories is not a list of strings")
        categories = []
    elif len(categories) != len(set(categories)):
        problems.append("metadata.categories contains a duplicate slug")

    listed: list[str] = []
    if set(categories) != set(by_category):
        missing = sorted(set(categories) - set(by_category))
        extra = sorted(set(by_category) - set(categories))
        problems.append(
            "metadata.categories and by_category keys differ"
            f" (missing buckets {missing or '[]'}, extra buckets {extra or '[]'})"
        )

    for slug, bucket in by_category.items():
        if not isinstance(slug, str) or not SLUG.fullmatch(slug):
            problems.append(f"category slug {slug!r} is not a lowercase hyphenated name")
        if not isinstance(bucket, dict):
            problems.append(f"by_category.{slug} is not an object")
            continue
        extra_bucket = sorted(set(bucket) - BUCKET_KEYS)
        missing_bucket = sorted(BUCKET_KEYS - set(bucket))
        if missing_bucket or extra_bucket:
            problems.append(
                f"by_category.{slug} keys differ"
                f" (missing {missing_bucket or '[]'}, extra {extra_bucket or '[]'})"
            )
        description = bucket.get("description")
        if not isinstance(description, str) or not description.strip():
            problems.append(f"by_category.{slug}.description is empty")
        files = bucket.get("files")
        if not isinstance(files, list):
            problems.append(f"by_category.{slug}.files is not a list")
            continue
        for rel in files:
            _full, path_error = _resolve_pdf(rel) if isinstance(rel, str) else (None, f"path {rel!r} is not a string")
            if path_error:
                problems.append(f"by_category.{slug}: {path_error}")
                continue
            listed.append(rel)

    if len(listed) != len(set(listed)):
        dupes = sorted(path for path, count in Counter(listed).items() if count > 1)
        problems.append("duplicate catalog paths: " + ", ".join(dupes))
    if _is_int(total) and total != len(listed):
        problems.append(f"total_pdfs is {total} but {len(listed)} files are listed")

    dated = _dated_paths(by_date, problems)
    if Counter(dated) != Counter(listed):
        problems.append(
            "by_date paths and by_category paths differ"
            f" (by_date {sorted(dated)}, by_category {sorted(listed)})"
        )

    for rel in sorted(set(listed)):
        full, path_error = _resolve_pdf(rel)
        if path_error or full is None:
            continue
        if not full.is_file():
            problems.append(f"listed file is missing on disk: {rel}")
    return problems


def _valid_date(value: str) -> bool:
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        return False
    return True


def _dated_paths(by_date: dict, problems: list[str]) -> list[str]:
    dated: list[str] = []
    for year, months in by_date.items():
        if not isinstance(year, str) or not re.fullmatch(r"\d{4}", year) or not isinstance(months, dict):
            problems.append(f"by_date year {year!r} is not a YYYY object")
            continue
        for month, days in months.items():
            if not isinstance(month, str) or not isinstance(days, dict):
                problems.append(f"by_date.{year}.{month!r} is not an MM object")
                continue
            for day, files in days.items():
                stamp = f"{year}-{month}-{day}"
                if not isinstance(day, str) or not _valid_date(stamp):
                    problems.append(f"by_date date {stamp} is not a real YYYY-MM-DD")
                    continue
                if not isinstance(files, list):
                    problems.append(f"by_date.{stamp} is not a list")
                    continue
                for rel in files:
                    if not isinstance(rel, str):
                        problems.append(f"by_date.{stamp} contains non-string {rel!r}")
                        continue
                    dated.append(rel)
    return dated


def check_required_files() -> Check:
    fence = "repo root"
    required = (
        "README.md",
        "docs/INDEX.md",
        "docs/pdf-catalog.json",
        "AGENTS.md",
        "CLAUDE.md",
        ".gitignore",
        ".gitattributes",
        "harness/loop.py",
        "harness/verify.py",
        ".github/workflows/verify.yml",
    )
    missing = [rel for rel in required if not (ROOT / rel).is_file()]
    if missing:
        return fail(
            "required_files",
            "map files exist: " + ", ".join(required),
            "missing " + ", ".join(missing),
            fence,
        )
    return ok("required_files", fence)


def check_claude_pointer() -> Check:
    fence = "CLAUDE.md"
    text = read_text(ROOT / "CLAUDE.md")
    if text is None:
        return fail("claude_pointer", "@AGENTS.md", "CLAUDE.md is unreadable", fence)
    if text.strip() != "@AGENTS.md" or text.splitlines() != ["@AGENTS.md"]:
        return fail(
            "claude_pointer",
            "CLAUDE.md contains only @AGENTS.md",
            "extra or different content in CLAUDE.md",
            fence,
        )
    return ok("claude_pointer", fence)


def check_agents_map() -> Check:
    fence = "AGENTS.md"
    text = read_text(AGENTS_PATH)
    if text is None:
        return fail("agents_map", "AGENTS.md is readable", "unreadable", fence)
    lines = text.splitlines()
    if len(lines) > MAX_AGENTS_LINES:
        return fail(
            "agents_map",
            f"AGENTS.md stays within {MAX_AGENTS_LINES} lines",
            f"{len(lines)} lines",
            fence,
        )
    missing = [phrase for phrase in AGENTS_PHRASES if phrase not in text]
    if missing:
        return fail(
            "agents_map",
            "AGENTS.md states the contract, loop, gates, and verify command",
            "missing phrases: " + " | ".join(missing),
            fence,
        )
    if not text.startswith("# AGENTS.md\n"):
        return fail("agents_map", "AGENTS.md starts with its title", lines[0] if lines else "(empty)", fence)
    return ok("agents_map", fence)


def check_readme() -> Check:
    fence = "README.md"
    text = read_text(ROOT / "README.md") or ""
    expected = "organizing and indexing PDF documents"
    if expected not in text or VERIFY_COMMAND not in text or "AGENTS.md" not in text:
        return fail(
            "readme",
            "README keeps the PDF-index purpose and points at AGENTS.md and the verify command",
            "purpose sentence or pointer missing",
            fence,
        )
    return ok("readme", fence)


def check_doc_toolchain() -> Check:
    fence = "docs"
    problems: list[str] = []
    docs = [ROOT / "README.md", ROOT / "AGENTS.md", ROOT / "CLAUDE.md", *sorted((ROOT / "docs").glob("*.md"))]
    package_json = ROOT / "package.json"
    guidelines = ROOT / "guidelines.md"
    for path in docs:
        text = read_text(path)
        if text is None:
            continue
        rel = path.relative_to(ROOT).as_posix()
        for line_no, line in enumerate(text.splitlines(), start=1):
            if not package_json.is_file() and re.search(r"\bnpm (install|start)\b", line):
                problems.append(f"{rel}:{line_no} says npm install/start and package.json is absent")
            if "guidelines.md" in line and not guidelines.is_file() and not (ROOT / "docs" / "guidelines.md").is_file():
                problems.append(f"{rel}:{line_no} references guidelines.md, which is absent")
    if problems:
        return fail(
            "doc_toolchain",
            "docs describe the files and commands that exist",
            "; ".join(problems),
            fence,
        )
    return ok("doc_toolchain", fence)


def check_gitignore() -> Check:
    fence = ".gitignore"
    text = read_text(ROOT / ".gitignore") or ""
    ignored = {line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("#")}
    if ".harness/" not in ignored and ".harness" not in ignored:
        return fail(
            "gitignore_state",
            ".gitignore ignores .harness/",
            "loop state would be committable",
            fence,
        )
    return ok("gitignore_state", fence)


def _check_attr(*args: str) -> str:
    completed = subprocess.run(
        ["git", "check-attr", *args],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        return completed.stderr.strip() or completed.stdout.strip() or "git check-attr failed"
    return completed.stdout


def check_lfs() -> Check:
    fence = ".gitattributes"
    text = read_text(ROOT / ".gitattributes") or ""
    pdf_rule = "*.pdf filter=lfs diff=lfs merge=lfs -text"
    if pdf_rule not in text:
        return fail("lfs_pdfs", pdf_rule, "PDF LFS rule missing", fence)
    attrs = _check_attr(
        "diff",
        "text",
        "filter",
        "merge",
        "--",
        "README.md",
        "docs/pdf-catalog.json",
        "docs/example.pdf",
    )
    expected = {
        "README.md: diff: unspecified",
        "README.md: text: set",
        "README.md: filter: unset",
        "README.md: merge: unspecified",
        "docs/pdf-catalog.json: diff: unspecified",
        "docs/pdf-catalog.json: text: set",
        "docs/pdf-catalog.json: filter: unset",
        "docs/pdf-catalog.json: merge: unspecified",
        "docs/example.pdf: filter: lfs",
        "docs/example.pdf: diff: lfs",
        "docs/example.pdf: merge: lfs",
        "docs/example.pdf: text: unset",
    }
    missing = sorted(line for line in expected if line not in attrs)
    if missing:
        return fail(
            "lfs_pdfs",
            "markdown and JSON stay text in git; PDFs stay on Git LFS",
            "missing " + " | ".join(missing),
            fence,
        )
    return ok("lfs_pdfs", fence)


def check_catalog() -> Check:
    fence = "docs/pdf-catalog.json"
    data, error = load_catalog()
    if error or data is None:
        return fail("catalog_invariants", "catalog JSON parses", error or "empty", fence)
    problems = catalog_problems(data)
    if problems:
        return fail(
            "catalog_invariants",
            "categories, by_date, by_category, and total_pdfs agree; PDF paths stay inside the repo",
            "; ".join(problems),
            fence,
        )
    return ok("catalog_invariants", fence)


def _sample_catalog() -> dict:
    return {
        "metadata": {
            "version": "1.0",
            "last_updated": "2026-02-23",
            "total_pdfs": 0,
            "categories": ["market-analysis"],
        },
        "by_date": {"2026": {"02": {"23": []}}},
        "by_category": {"market-analysis": {"description": "Markets", "files": []}},
    }


def check_invariant_detector() -> Check:
    """The catalog checker must be able to fail. A check that cannot fail is not a check."""
    fence = "harness/verify.py"
    sample = _sample_catalog()
    if catalog_problems(sample):
        return fail(
            "invariant_detector",
            "a consistent sample catalog has zero problems",
            "; ".join(catalog_problems(sample)),
            fence,
        )
    bad_total = _sample_catalog()
    bad_total["metadata"]["total_pdfs"] = 4
    bad_categories = _sample_catalog()
    bad_categories["metadata"]["categories"] = ["market-analysis", "missing-topic"]
    bad_path = _sample_catalog()
    bad_path["by_category"]["market-analysis"]["files"] = ["../secret.pdf"]
    bad_path["metadata"]["total_pdfs"] = 1
    bad_date = _sample_catalog()
    bad_date["metadata"]["last_updated"] = "2026-02-31"
    bad_missing = _sample_catalog()
    bad_missing["metadata"]["total_pdfs"] = 1
    bad_missing["by_category"]["market-analysis"]["files"] = ["docs/missing.pdf"]
    bad_missing["by_date"]["2026"]["02"]["23"] = ["docs/missing.pdf"]
    bad_index = _sample_catalog()
    bad_index["by_date"]["2026"]["02"]["23"] = ["docs/only-in-date.pdf"]
    bad_dupe = _sample_catalog()
    bad_dupe["metadata"]["total_pdfs"] = 2
    bad_dupe["by_category"]["market-analysis"]["files"] = ["docs/a.pdf", "docs/a.pdf"]
    bad_dupe["by_date"]["2026"]["02"]["23"] = ["docs/a.pdf", "docs/a.pdf"]
    cases = {
        "total_pdfs": bad_total,
        "categories": bad_categories,
        "relative": bad_path,
        "YYYY-MM-DD": bad_date,
        "missing on disk": bad_missing,
        "by_date paths": bad_index,
        "duplicate catalog paths": bad_dupe,
    }
    missed = [name for name, data in cases.items() if not any(name in problem for problem in catalog_problems(data))]
    if missed:
        return fail(
            "invariant_detector",
            "contradictory catalogs report " + ", ".join(cases),
            "detector stayed quiet for " + ", ".join(missed),
            fence,
        )
    return ok("invariant_detector", fence)


def _pattern_hits(text: str, patterns: tuple[tuple[str, re.Pattern[str]], ...]) -> list[str]:
    hits: list[str] = []
    for name, pattern in patterns:
        if pattern.search(text):
            hits.append(name)
    return hits


def check_secret_scan() -> Check:
    fence = "repo tree"
    planted_key = "AKIA" + "IOSFODNN7EXAMPLE"
    planted_pem = "-----BEGIN " + "PRIVATE KEY-----"
    planted_assignment = "password" + " = " + "'supersecretvalue'"
    benign = "reach out to your-email@example.com about secrets or credentials"
    if not _pattern_hits(planted_key, SECRET_PATTERNS):
        return fail("secret_scan", "aws_access_key detector fires", "planted key was ignored", fence)
    if not _pattern_hits(planted_pem, SECRET_PATTERNS):
        return fail("secret_scan", "private_key detector fires", "planted key header was ignored", fence)
    if not _pattern_hits(planted_assignment, SECRET_PATTERNS):
        return fail("secret_scan", "assigned_secret detector fires", "planted assignment was ignored", fence)
    if _pattern_hits(benign, SECRET_PATTERNS):
        return fail("secret_scan", "benign prose is ignored", "false hit on prose", fence)

    hits: list[str] = []
    for path in iter_files():
        rel = path.relative_to(ROOT).as_posix()
        name = path.name
        if name in SECRET_NAMES or (name.startswith(".env.") and name != ".env.example"):
            hits.append(f"{rel} credential filename")
            continue
        if path.suffix.lower() in SECRET_SUFFIXES:
            hits.append(f"{rel} credential suffix")
            continue
        text = read_text(path)
        if text is None:
            continue
        for pattern_name in _pattern_hits(text, SECRET_PATTERNS):
            hits.append(f"{rel} matched {pattern_name}")
    if hits:
        return fail("secret_scan", "no credential material in the tree", "; ".join(hits), fence)
    return ok("secret_scan", fence)


def check_auth_hygiene() -> Check:
    fence = "route and auth modules"
    planted = "skip" + "Auth = true"
    benign = "def authenticate(user):\n    return user.ok\n"
    if "skip_auth" not in _pattern_hits(planted, AUTH_PATTERNS):
        return fail("auth_hygiene", "skip_auth detector fires", "planted bypass was ignored", fence)
    if _pattern_hits(benign, AUTH_PATTERNS):
        return fail("auth_hygiene", "ordinary auth function is ignored", "false hit", fence)

    hits: list[str] = []
    for path in iter_files():
        if "harness" in path.relative_to(ROOT).parts:
            continue
        if path.suffix.lower() not in CODE_SUFFIXES:
            continue
        text = read_text(path)
        if text is None:
            continue
        rel = path.relative_to(ROOT).as_posix()
        for pattern_name in _pattern_hits(text, AUTH_PATTERNS):
            hits.append(f"{rel} matched {pattern_name}")
    if hits:
        return fail(
            "auth_hygiene",
            "no auth bypass in code outside the harness",
            "; ".join(hits),
            fence,
        )
    return ok("auth_hygiene", fence)


def check_stall_loop() -> Check:
    fence = "harness/loop.py"
    if loop.MAX_ATTEMPTS != 3:
        return fail("stall_loop", "MAX_ATTEMPTS is 3", str(loop.MAX_ATTEMPTS), fence)

    state = loop.fresh_state("catalog")
    status, state = loop.step(state, passed=False, saw="total mismatch")
    if status != "continue" or state["attempt"] != 1 or state["dead_ends"] != ["total mismatch"]:
        return fail("stall_loop", "first new SAW continues and is recorded", f"{status} {state}", fence)

    status, again = loop.step(state, passed=False, saw="total mismatch")
    if status != "stall" or again["dead_ends"] != ["total mismatch"] or again["attempt"] != 1:
        return fail(
            "stall_loop",
            "the same SAW twice stalls without appending again",
            f"{status} attempt={again['attempt']} dead_ends={again['dead_ends']}",
            fence,
        )

    status, state = loop.step(state, passed=False, saw="path mismatch")
    if status != "continue" or state["attempt"] != 2:
        return fail("stall_loop", "a different second SAW continues", f"{status} {state}", fence)
    status, state = loop.step(state, passed=False, saw="date mismatch")
    if status != "stall" or state["attempt"] != 3 or state["dead_ends"] != [
        "total mismatch",
        "path mismatch",
        "date mismatch",
    ]:
        return fail("stall_loop", "the third failed attempt stalls and keeps all three SAWs", f"{status} {state}", fence)

    status, held = loop.step(state, passed=False, saw="yet another")
    if status != "stall" or held["dead_ends"] != state["dead_ends"]:
        return fail(
            "stall_loop",
            "a fourth SAW stalls and leaves dead_ends unchanged",
            f"{status} {held['dead_ends']}",
            fence,
        )
    status, empty_state = loop.step(loop.fresh_state(), passed=False, saw="  ")
    if status != "continue" or empty_state["last_saw"] != "(no evidence)":
        return fail(
            "stall_loop",
            "a blank SAW is recorded as (no evidence)",
            f"{status} {empty_state['last_saw']!r}",
            fence,
        )
    status, empty_again = loop.step(empty_state, passed=False, saw="")
    if status != "stall" or empty_again["attempt"] != 1:
        return fail(
            "stall_loop",
            "the same blank SAW stalls on the second sighting",
            f"{status} attempt={empty_again['attempt']}",
            fence,
        )

    status, passed_state = loop.step(loop.fresh_state(), passed=True, saw="")
    if status != "pass" or passed_state["attempt"] != 0:
        return fail("stall_loop", "green evidence returns pass", f"{status} {passed_state}", fence)

    broken = loop.fresh_state()
    broken["max_attempts"] = 99
    schema_errors = loop.validate_state(broken)
    if not any("max_attempts" in error for error in schema_errors):
        return fail("stall_loop", "max_attempts other than 3 is rejected", str(schema_errors), fence)
    return ok("stall_loop", fence)


def check_failure_format() -> Check:
    fence = "harness/verify.py"
    sample = fail("catalog_totals", "total_pdfs == 0", "total_pdfs == 4", "docs/pdf-catalog.json")
    text = format_failure(sample, "(none)")
    expected_bits = (
        "FAILED    catalog_totals\n",
        "EXPECTED  total_pdfs == 0\n",
        "SAW       total_pdfs == 4\n",
        "FENCE     docs/pdf-catalog.json\n",
        "DEAD ENDS (none)\n",
    )
    missing = [bit.strip() for bit in expected_bits if bit not in text]
    if missing:
        return fail("failure_format", "failure blocks quote EXPECTED and SAW", "missing " + " | ".join(missing), fence)
    return ok("failure_format", fence)


def check_workflow() -> Check:
    fence = ".github/workflows/verify.yml"
    workflow_dir = ROOT / ".github" / "workflows"
    names = sorted(path.name for path in workflow_dir.glob("*") if path.is_file())
    if names != ["verify.yml"]:
        return fail("ci_workflow", "the only workflow is verify.yml", "workflows: " + ", ".join(names), fence)
    text = read_text(WORKFLOW_PATH) or ""
    if f"run: {VERIFY_COMMAND}" not in text:
        return fail("ci_workflow", f"workflow runs {VERIFY_COMMAND}", "verify command missing", fence)
    if "contents: read" not in text:
        return fail("ci_workflow", "permissions: contents: read", "workflow is not read-only", fence)
    lowered = text.lower()
    forbidden = [token for token in WORKFLOW_FORBIDDEN if token in lowered]
    if forbidden:
        return fail("ci_workflow", "workflow does not deploy or notify", "found " + ", ".join(forbidden), fence)
    return ok("ci_workflow", fence)


def check_compile() -> Check:
    fence = "harness"
    try:
        py_compile.compile(str(ROOT / "harness" / "loop.py"), doraise=True)
        py_compile.compile(str(ROOT / "harness" / "verify.py"), doraise=True)
    except py_compile.PyCompileError as exc:
        return fail("compile", "harness modules compile", str(exc), fence)
    return ok("compile", fence)


def load_dead_ends() -> list[str]:
    if not STATE_PATH.is_file():
        return []
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if loop.validate_state(data):
        return []
    return list(data["dead_ends"])


def check_loop_state() -> Check:
    fence = ".harness/state.json"
    if not STATE_PATH.is_file():
        return ok("loop_state", fence)
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return fail("loop_state", "state file matches the loop schema", str(exc), fence)
    errors = loop.validate_state(data)
    if errors:
        return fail("loop_state", "state file matches the loop schema", "; ".join(errors), fence)
    return ok("loop_state", fence)


CHECKS = (
    check_required_files,
    check_claude_pointer,
    check_agents_map,
    check_readme,
    check_doc_toolchain,
    check_gitignore,
    check_lfs,
    check_catalog,
    check_invariant_detector,
    check_secret_scan,
    check_auth_hygiene,
    check_stall_loop,
    check_failure_format,
    check_loop_state,
    check_workflow,
    check_compile,
)


def run_all() -> list[Check]:
    results: list[Check] = []
    for fn in CHECKS:
        name = fn.__name__.removeprefix("check_")
        try:
            results.append(fn())
        except Exception as exc:  # noqa: BLE001 — surface checker bugs as EXPECTED vs SAW
            results.append(fail(name, "check completes", f"{type(exc).__name__}: {exc}", "harness/verify.py"))
    return results


def main() -> int:
    dead_ends = load_dead_ends()
    results = run_all()
    failed = 0
    stalled = False
    for result in results:
        if result.passed:
            print(f"PASS {result.name}")
            continue
        failed += 1
        signature = result.saw
        if signature in dead_ends:
            stalled = True
            dead = signature
        else:
            dead = "(none)" if not dead_ends else "; ".join(dead_ends)
        print(format_failure(result, dead), end="")
    if failed:
        print(f"FAILED {failed} of {len(results)}")
        return 2 if stalled else 1
    print(f"OK {len(results)} checks")
    return 0


if __name__ == "__main__":
    sys.exit(main())
