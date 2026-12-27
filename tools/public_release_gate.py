#!/usr/bin/env python3
"""Public release gate for the SO101 repository.

Checks tracked files and every unpushed commit (``origin/master..HEAD``) for
personal paths, secrets, Wi-Fi credentials, private LAN/Tailscale addresses,
personal emails/identities and runtime junk, and verifies relative links in
README.md before publishing.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator
from urllib.parse import unquote


def _join(*parts: str) -> str:
    return "".join(parts)


# Build sensitive literals at runtime so this gate does not trip over itself.
_PERSONAL_USER = _join("mu", "qiao")
_PERSONAL_WIN_USER = _join("116", "14")
_PERSONAL_NAME_TERMS = (
    _join("\u9b4f", "\u5b87", "\u9633"),
    _join("mu", "qiao", "qiao"),
    _join("mu", "qiao", "215"),
    _join("238", "822", "818"),
)
_SLOT_OWNER = _join("qiaoqiao", "2521")
_ALLOWED_PUBLIC_REPOS = ("so101",)
_ALLOWED_PUBLIC_REPO_REF_RE = re.compile(
    r"(?i)"
    + re.escape(_SLOT_OWNER)
    + r"/(?:"
    + "|".join(re.escape(repo) for repo in _ALLOWED_PUBLIC_REPOS)
    + r")(?:\.git)?(?![A-Za-z0-9_.-])"
)
_OWNER_RE = re.compile(re.escape(_SLOT_OWNER), re.I)
_PERSONAL_NAME_RE = re.compile(
    "|".join(
        re.escape(term)
        for term in sorted(_PERSONAL_NAME_TERMS, key=len, reverse=True)
    ),
    re.I,
)

_PERSONAL_HOME_RE = re.compile(
    r"(?i)(?:"
    r"/home/" + re.escape(_PERSONAL_USER) + r"(?![A-Za-z0-9_-])|"
    r"/users/" + re.escape(_PERSONAL_USER) + r"(?![A-Za-z0-9_-])|"
    r"/mnt/[a-z]/users/" + re.escape(_PERSONAL_WIN_USER) + r"(?![A-Za-z0-9_-])|"
    r"[A-Za-z]:[\\/]{1,4}users[\\/]{1,4}" + re.escape(_PERSONAL_USER) + r"(?![A-Za-z0-9_-])|"
    r"[A-Za-z]:[\\/]{1,4}users[\\/]{1,4}" + re.escape(_PERSONAL_WIN_USER) + r"(?![A-Za-z0-9_-])"
    r")"
)

_WIFI_SECRETS = (
    _join("zxc", "vbnm"),
    _join("mu", "qiao", "123"),
    _join("wifi", "_", "pswd"),
)
_WIFI_SECRET_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    + "|".join(re.escape(term) for term in _WIFI_SECRETS)
    + r")(?![A-Za-z0-9])",
    re.I,
)
_PERSONAL_SSID_RE = re.compile(
    r"\bMU" + r"QIAO(?:-[A-Za-z0-9._-]+)?\b|\bMuqiaobot\b|\b"
    + _join("8888", "8888")
    + r"\b"
)

_SECRET_PATTERNS = (
    ("private_key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----", re.I)),
    ("api_token", re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9]{20,}(?![A-Za-z0-9])")),
    ("api_token", re.compile(r"(?<![A-Za-z0-9_])ghp_[A-Za-z0-9]{20,}(?![A-Za-z0-9])")),
    ("api_token", re.compile(r"(?<![A-Za-z0-9_])github_pat_[A-Za-z0-9_]{20,}")),
    ("api_token", re.compile(r"(?<![A-Za-z0-9_-])AIza[0-9A-Za-z_-]{20,}")),
    ("api_token", re.compile(r"(?<![A-Za-z0-9_-])xoxb-[A-Za-z0-9-]{4,}")),
)

_PERSONAL_EMAIL_RE = re.compile(
    r"(?<![\w.+-])([A-Za-z0-9._%+-]+)@"
    r"((?:gmail|googlemail|qq|163|126|foxmail|outlook|hotmail|yahoo|icloud|protonmail|todo)"
    r"\.(?:com|cn))(?![\w.-])",
    re.I,
)
_PERSONAL_USER_EMAIL_RE = re.compile(
    r"(?<![\w.+-])" + re.escape(_PERSONAL_USER) + r"@[A-Za-z0-9.-]+\.[A-Za-z]{2,}",
    re.I,
)
_PLACEHOLDER_EMAIL_LOCALS = {
    "example", "user", "test", "demo", "name", "email", "you", "your",
    "someone", "noreply", "no-reply", "foo", "bar", "baz", "maintainer",
}

_IPV4_RE = re.compile(
    r"(?<![\w.])(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})(?![\w.])"
)
_TEST_NET_PREFIXES = {(192, 0, 2), (198, 51, 100), (203, 0, 113)}
_VERSION_BEFORE_RE = re.compile(
    r"(?i)(?:"
    r"\b(?:version|ver|release|build|revision|rev|python|node|nodejs|npm|"
    r"pytest|plugin|skill|app|so101|hardware)\b"
    r"|[\"']version[\"']"
    r")\s*[:=]?\s*[\"']?\s*$"
)

_LOCKFILE_ALLOWLIST = {
    "package-lock.json", "npm-shrinkwrap.json", "uv.lock", "poetry.lock",
    "yarn.lock", "cargo.lock", "pipfile.lock", "composer.lock",
}

_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
_MD_LINK_RE = re.compile(
    r"!?\[[^\]]*\]\(\s*(<[^>]+>|[^)\s]+)(?:\s+[\"'][^)]*[\"'])?\s*\)"
)


@dataclass(frozen=True)
class Detection:
    rule: str
    category: str
    start: int
    end: int
    text: str


def _is_personal_email(local: str) -> bool:
    lowered = local.lower()
    return lowered not in _PLACEHOLDER_EMAIL_LOCALS and not lowered.startswith("example")


def _looks_like_version(line: str, start: int, end: int) -> bool:
    if start > 0 and line[start - 1] in "vV":
        if start == 1 or not line[start - 2].isalnum():
            return True
    before = line[max(0, start - 60):start]
    return bool(_VERSION_BEFORE_RE.search(before))


def _is_disallowed_ipv4(match: re.Match[str], line: str) -> bool:
    text = match.group(1)
    parts = [int(piece) for piece in text.split(".")]
    if any(piece > 255 for piece in parts):
        return False
    a, b, c, d = parts
    if a in (0, 127):
        return False
    if (a, b, c) in _TEST_NET_PREFIXES:
        return False
    if (a, b, c, d) == (192, 168, 4, 1):
        # Generic ESP32 soft-AP default address.
        return False
    if _looks_like_version(line, match.start(1), match.end(1)):
        return False
    if a == 10:
        return True
    if a == 172 and 16 <= b <= 31:
        return True
    if a == 192 and b == 168:
        return True
    if a == 100 and 64 <= b <= 127:
        return True
    return False


def detect_line(line: str) -> list[Detection]:
    """Return all sensitive matches on one line of text."""
    found: list[Detection] = []

    def add(rule: str, category: str, match: re.Match[str]) -> None:
        found.append(Detection(rule, category, match.start(), match.end(), match.group(0)))

    for match in _PERSONAL_HOME_RE.finditer(line):
        add("P1", "personal_home_path", match)

    for category, pattern in _SECRET_PATTERNS:
        for match in pattern.finditer(line):
            add("P2", category, match)

    for match in _WIFI_SECRET_RE.finditer(line):
        add("P2", "wifi_secret", match)

    for match in _PERSONAL_SSID_RE.finditer(line):
        add("P2", "personal_ssid", match)

    for match in _PERSONAL_EMAIL_RE.finditer(line):
        if _is_personal_email(match.group(1)):
            add("P2", "personal_email", match)
    for match in _PERSONAL_USER_EMAIL_RE.finditer(line):
        add("P2", "personal_email", match)

    for match in _IPV4_RE.finditer(line):
        if _is_disallowed_ipv4(match, line):
            add("P2", "disallowed_ipv4", match)

    for match in _PERSONAL_NAME_RE.finditer(line):
        add("P2", "personal_slot_name", match)

    allowed_owner_spans = [
        (match.start(), match.end())
        for match in _ALLOWED_PUBLIC_REPO_REF_RE.finditer(line)
    ]
    for match in _OWNER_RE.finditer(line):
        if any(start <= match.start() and match.end() <= end for start, end in allowed_owner_spans):
            continue
        add("P2", "personal_slot_name", match)

    found.sort(key=lambda item: (item.start, item.end, item.rule, item.category))
    deduped: list[Detection] = []
    seen = set()
    for item in found:
        key = (item.rule, item.category, item.start, item.end)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)
    return deduped


def _redact_token(category: str, text: str) -> str:
    if category == "personal_home_path":
        return re.sub(re.escape(_PERSONAL_USER), "***", text, flags=re.I)
    if category == "private_key":
        return "-----BEGIN *** PRIVATE KEY-----"
    if category == "api_token":
        for prefix in ("xoxb-", "sk-", "ghp_", "github_pat_", "AIza"):
            if text.startswith(prefix):
                return prefix + "***REDACTED***"
        return "***REDACTED***"
    if category in {"personal_email", "wifi_secret", "personal_ssid", "personal_slot_name"}:
        return text[:2] + "***"
    if category == "disallowed_ipv4":
        return text.split(".", 1)[0] + ".***.***.***"
    return "***REDACTED***"


def _redacted_preview(line: str, target: Detection, detections: list[Detection]) -> str:
    radius = 70
    window_start = max(0, target.start - radius)
    window_end = min(len(line), target.end + radius)
    for item in detections:
        if item.end > window_start and item.start < window_end:
            window_start = min(window_start, item.start)
            window_end = max(window_end, item.end)

    pieces: list[str] = []
    cursor = window_start
    for item in detections:
        if item.end <= window_start or item.start >= window_end:
            continue
        if item.start < cursor:
            continue
        if item.start > cursor:
            pieces.append(line[cursor:item.start])
        pieces.append(_redact_token(item.category, item.text))
        cursor = item.end
    pieces.append(line[cursor:window_end])
    preview = re.sub(r"\s+", " ", "".join(pieces)).strip()
    if len(preview) > 220:
        preview = preview[:219] + "…"
    if window_start > 0:
        preview = "…" + preview
    if window_end < len(line):
        preview = preview + "…"
    return preview


def _line_findings(
    line: str,
    line_no: int | None,
    *,
    phase: str,
    path: str,
    location: str,
    commit: str | None = None,
) -> list[dict[str, object]]:
    detections = detect_line(line)
    results: list[dict[str, object]] = []
    for item in detections:
        finding: dict[str, object] = {
            "rule": item.rule,
            "category": item.category,
            "phase": phase,
            "path": path,
            "line": line_no,
            "location": location,
            "preview": _redacted_preview(line, item, detections),
        }
        if commit is not None:
            finding["commit"] = commit
        results.append(finding)
    return results


def _is_p3_junk(path: str) -> bool:
    normalized = path.replace("\\", "/")
    basename = normalized.rsplit("/", 1)[-1]
    lower = basename.lower()
    if lower in _LOCKFILE_ALLOWLIST:
        return False
    if "__pycache__" in normalized.split("/"):
        return True
    if lower.endswith(".pyc"):
        return True
    if lower.endswith(".log") or lower.endswith(".pid"):
        return True
    if re.search(r"\.bak(?:-.*)?$", lower):
        return True
    if re.search(r"\.sqlite", lower):
        return True
    if lower.endswith(".db"):
        return True
    return False


def _run_git(repo: Path, args: list[str], *, check: bool = True) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), "-c", "core.quotepath=off", *args],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    stdout = result.stdout.decode("utf-8", "replace")
    stderr = result.stderr.decode("utf-8", "replace")
    if check and result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {stderr.strip()}")
    return stdout


def _tracked_paths(repo: Path) -> list[str]:
    output = _run_git(repo, ["ls-files", "-z"])
    return [entry for entry in output.split("\0") if entry]


def _read_text(path: Path) -> str | None:
    try:
        if path.is_symlink() or not path.is_file():
            return None
        data = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in data[:8192]:
        return None
    return data.decode("utf-8", "replace")


def _commit_parents(repo: Path, sha: str) -> list[str]:
    line = _run_git(repo, ["rev-list", "--parents", "-n", "1", sha]).strip()
    return line.split()[1:]


def _diff_arguments(repo: Path, sha: str) -> list[str]:
    parents = _commit_parents(repo, sha)
    if parents:
        return ["diff", "--unified=0", "--no-color", "--no-ext-diff", "--no-prefix",
                parents[0], sha]
    return ["show", "--format=", "--unified=0", "--no-color", "--no-ext-diff",
            "--no-prefix", "--root", sha]


def _changed_paths(repo: Path, sha: str) -> list[tuple[str, str]]:
    parents = _commit_parents(repo, sha)
    if parents:
        args = ["diff-tree", "--no-commit-id", "--name-status", "-r", "-z",
                parents[0], sha]
    else:
        args = ["diff-tree", "--root", "--no-commit-id", "--name-status", "-r", "-z", sha]
    tokens = _run_git(repo, args).split("\0")
    paths: list[tuple[str, str]] = []
    index = 0
    while index < len(tokens):
        status = tokens[index]
        index += 1
        if not status:
            continue
        if status[0] in {"R", "C"}:
            if index + 1 >= len(tokens):
                break
            paths.append((status, tokens[index + 1]))
            index += 2
        else:
            if index >= len(tokens):
                break
            paths.append((status, tokens[index]))
            index += 1
    return paths


def _iter_added_diff_lines(diff_text: str) -> Iterator[tuple[str | None, int, str]]:
    current_path: str | None = None
    in_hunk = False
    new_line = 0
    for raw in diff_text.splitlines():
        if raw.startswith("diff --git "):
            in_hunk = False
            current_path = None
            continue
        if not in_hunk and raw.startswith("+++ "):
            candidate = raw[4:]
            if candidate.startswith('"') and candidate.endswith('"'):
                try:
                    candidate = json.loads(candidate)
                except json.JSONDecodeError:
                    candidate = candidate[1:-1]
            current_path = None if candidate == "/dev/null" else candidate
            if current_path and current_path.startswith("b/"):
                current_path = current_path[2:]
            continue
        if not in_hunk and raw.startswith("--- "):
            continue
        if raw.startswith("@@ "):
            match = _HUNK_RE.match(raw)
            if match:
                new_line = int(match.group(1))
                in_hunk = True
            continue
        if not in_hunk:
            continue
        if raw.startswith("+"):
            yield current_path, new_line, raw[1:]
            new_line += 1
        elif raw.startswith("-"):
            continue
        elif raw.startswith("\\"):
            continue
        else:
            new_line += 1


def _p3_finding(path: str, *, phase: str, location: str, commit: str | None = None) -> dict[str, object]:
    finding: dict[str, object] = {
        "rule": "P3", "category": "tracked_junk", "phase": phase,
        "path": path, "line": None, "location": location,
        "preview": f"{location}: {path}",
    }
    if commit is not None:
        finding["commit"] = commit
    return finding


def _readme_link_findings(repo: Path) -> list[dict[str, object]]:
    readme = repo / "README.md"
    text = _read_text(readme)
    if text is None:
        return []
    findings: list[dict[str, object]] = []
    for line_no, line in enumerate(text.splitlines(), 1):
        for match in _MD_LINK_RE.finditer(line):
            raw = match.group(1)
            target = raw[1:-1] if raw.startswith("<") and raw.endswith(">") else raw
            if not target or target.startswith("#"):
                continue
            if re.match(r"(?i)^[a-z][a-z0-9+.-]*:", target) or target.startswith("//"):
                continue
            path_part = unquote(target.split("#", 1)[0].split("?", 1)[0])
            if not path_part:
                continue
            resolved = (repo / path_part).resolve()
            inside = path_part.startswith("/") is False
            try:
                inside = inside and resolved.is_relative_to(repo.resolve())
            except AttributeError:
                inside = inside and str(resolved).startswith(str(repo.resolve()))
            if not inside or not resolved.exists():
                findings.append({
                    "rule": "R4", "category": "broken_readme_link",
                    "phase": "worktree", "path": "README.md", "line": line_no,
                    "location": "relative_link",
                    "preview": f"README.md:{line_no}: missing link target {path_part}",
                })
    return findings


def scan_repository(repo: Path, base: str = "origin/master") -> dict[str, object]:
    repo = repo.resolve()
    if not (repo / ".git").exists():
        raise RuntimeError(f"not a git repository: {repo}")
    _run_git(repo, ["rev-parse", "--verify", f"{base}^{{commit}}"])

    findings: list[dict[str, object]] = []
    findings.extend(_readme_link_findings(repo))

    for rel in _tracked_paths(repo):
        if _is_p3_junk(rel):
            findings.append(_p3_finding(rel, phase="worktree", location="tracked_path"))
        text = _read_text(repo / rel)
        if text is None:
            continue
        for line_no, line in enumerate(text.splitlines(), 1):
            findings.extend(_line_findings(
                line, line_no, phase="worktree", path=rel, location="tracked_file",
            ))

    commits = [
        sha for sha in _run_git(repo, ["rev-list", "--reverse", f"{base}..HEAD"]).splitlines()
        if sha.strip()
    ]
    for sha in commits:
        message = _run_git(repo, ["show", "-s", "--format=%B", sha])
        for line_no, line in enumerate(message.splitlines(), 1):
            findings.extend(_line_findings(
                line, line_no, phase="P4", path="<commit-message>",
                location="commit_message", commit=sha,
            ))
        for status, path in _changed_paths(repo, sha):
            if status[:1] in {"A", "R", "C"} and _is_p3_junk(path):
                findings.append(_p3_finding(path, phase="P4", location="added_path", commit=sha))
        diff_text = _run_git(repo, _diff_arguments(repo, sha))
        for path, line_no, line in _iter_added_diff_lines(diff_text):
            if path is None:
                continue
            findings.extend(_line_findings(
                line, line_no, phase="P4", path=path,
                location="diff_added_line", commit=sha,
            ))

    summary = _summarize(findings, commits)
    return {
        "repo": str(repo), "base": base, "unpushed_commits": commits,
        "summary": summary, "findings": findings,
    }


def _summarize(findings: list[dict[str, object]], commits: list[str]) -> dict[str, object]:
    worktree_counts = {"P1": 0, "P2": 0, "P3": 0, "R4": 0}
    history_counts = {"P1": 0, "P2": 0, "P3": 0}
    worktree_files: dict[str, set[str]] = {"P1": set(), "P2": set(), "P3": set(), "R4": set()}
    history_files: set[str] = set()
    offending_commits: set[str] = set()
    for finding in findings:
        rule = str(finding["rule"])
        if finding.get("phase") == "P4":
            if rule in history_counts:
                history_counts[rule] += 1
            path = str(finding.get("path", ""))
            if path and path != "<commit-message>":
                history_files.add(path)
            commit = finding.get("commit")
            if commit:
                offending_commits.add(str(commit))
        else:
            if rule in worktree_counts:
                worktree_counts[rule] += 1
            path = str(finding.get("path", ""))
            if path:
                worktree_files.setdefault(rule, set()).add(path)
    return {
        "P1": worktree_counts["P1"], "P2": worktree_counts["P2"],
        "P3": worktree_counts["P3"], "P4": sum(history_counts.values()),
        "R4": worktree_counts["R4"], "total": len(findings),
        "unpushed_commit_count": len(commits),
        "offending_commits": sorted(offending_commits),
        "history_by_rule": history_counts,
        "worktree_files": {rule: sorted(paths) for rule, paths in worktree_files.items()},
        "history_files": sorted(history_files),
    }


def _git_fixture(repo: Path, *args: str) -> str:
    return _run_git(repo, list(args))


def _write_fixture(repo: Path, rel: str, content: str) -> None:
    target = repo / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


def _synthetic_email() -> str:
    return _join("alice.smith", "@", "gmail.com")


def _synthetic_ip(*octets: int) -> str:
    return ".".join(str(item) for item in octets)


def _self_calibrate() -> tuple[dict[str, object], bool]:
    allowed_slug = f"{_SLOT_OWNER}/{_ALLOWED_PUBLIC_REPOS[0]}"
    checks_spec = [
        ("P1 personal home path", "P1", "personal_home_path", "mutations/p1_home.txt"),
        ("P2 private key", "P2", "private_key", "mutations/p2_private_key.txt"),
        ("P2 API token", "P2", "api_token", "mutations/p2_api_token.txt"),
        ("P2 personal email", "P2", "personal_email", "mutations/p2_email.txt"),
        ("P2 Wi-Fi secret", "P2", "wifi_secret", "mutations/p2_wifi.txt"),
        ("P2 personal SSID", "P2", "personal_ssid", "mutations/p2_ssid.txt"),
        ("P2 private LAN IP", "P2", "disallowed_ipv4", "mutations/p2_private_ip.txt"),
        ("P2 Tailscale IP", "P2", "disallowed_ipv4", "mutations/p2_tailscale_ip.txt"),
        ("P2 personal slot name", "P2", "personal_slot_name", "mutations/p2_slot.txt"),
        ("P3 tracked sqlite", "P3", "tracked_junk", "mutations/junk.sqlite"),
        ("P3 tracked log", "P3", "tracked_junk", "mutations/junk.log"),
        ("P3 tracked bak", "P3", "tracked_junk", "mutations/junk.bak"),
        ("P4 reverted history leak", "P1", "personal_home_path", "history/leak.txt"),
        ("R4 broken README relative link", "R4", "broken_readme_link", "README.md"),
    ]

    with tempfile.TemporaryDirectory(prefix="public-release-gate-") as temp:
        repo = Path(temp)
        _git_fixture(repo, "init", "-q")
        _git_fixture(repo, "symbolic-ref", "HEAD", "refs/heads/master")
        _git_fixture(repo, "config", "user.name", "Release Gate Calibration")
        _git_fixture(repo, "config", "user.email", "gate@example.invalid")

        safe_readme = "\n".join((
            "loopback=127.0.0.1",
            "bind=0.0.0.0",
            "placeholder=user@example.com",
            "rfc5737=192.0.2.10",
            "version 1.2.3.4",
            "generic-home=/home/user/project",
            "generic-lan=192.168.1.x",
            "esp32-ap=192.168.4.1",
            'WIFI_PASSWORD = "12345678"',
            "tmp=/tmp/work/note.txt",
            f"public-repo=https://github.com/{allowed_slug}.git",
            f"public-ref={allowed_slug}",
        ))
        _write_fixture(repo, "README.md", safe_readme + "\n")
        _git_fixture(repo, "add", "-f", "-A")
        _git_fixture(repo, "commit", "-q", "-m", "calibration baseline")
        base_sha = _git_fixture(repo, "rev-parse", "HEAD").strip()
        _git_fixture(repo, "update-ref", "refs/remotes/origin/master", base_sha)

        home_leak = _join("/", "home/", _PERSONAL_USER, "/private-note.txt")
        private_key = _join("-----BEGIN RSA ", "PRIVATE KEY-----", "\n", "MIIBFAKEKEYBODY")
        api_token = _join("sk-", "A" * 28)
        email_address = _synthetic_email()
        private_ip = _synthetic_ip(192, 168, 50, 23)
        tailscale_ip = _synthetic_ip(100, 82, 13, 77)
        wifi_secret = _join("zxc", "vbnm")
        personal_ssid = _join("MU", "QIAO-5G")
        slot_text = _SLOT_OWNER

        _write_fixture(repo, "mutations/p1_home.txt", f"home={home_leak}\n")
        _write_fixture(repo, "mutations/p2_private_key.txt", private_key + "\n")
        _write_fixture(repo, "mutations/p2_api_token.txt", f"token={api_token}\n")
        _write_fixture(repo, "mutations/p2_email.txt", f"mail={email_address}\n")
        _write_fixture(repo, "mutations/p2_wifi.txt", f"wifi={wifi_secret}\n")
        _write_fixture(repo, "mutations/p2_ssid.txt", f"ssid={personal_ssid}\n")
        _write_fixture(repo, "mutations/p2_private_ip.txt", f"host={private_ip}\n")
        _write_fixture(repo, "mutations/p2_tailscale_ip.txt", f"host={tailscale_ip}\n")
        _write_fixture(repo, "mutations/p2_slot.txt", f"slot={slot_text}\n")
        _write_fixture(repo, "mutations/junk.sqlite", "sqlite placeholder\n")
        _write_fixture(repo, "mutations/junk.log", "log placeholder\n")
        _write_fixture(repo, "mutations/junk.bak", "backup placeholder\n")
        _write_fixture(repo, "history/leak.txt", f"leaked={home_leak}\n")
        _write_fixture(repo, "README.md",
                       safe_readme + "\n" + "[broken](docs/does-not-exist.md)\n")
        _git_fixture(repo, "add", "-f", "-A")
        _git_fixture(repo, "commit", "-q", "-m", "plant calibration mutations")
        leak_commit = _git_fixture(repo, "rev-parse", "HEAD").strip()

        _git_fixture(repo, "rm", "-q", "history/leak.txt")
        _git_fixture(repo, "commit", "-q", "-m", "remove history leak")

        result = scan_repository(repo, "origin/master")
        findings = list(result["findings"])  # type: ignore[arg-type]

        checks: list[dict[str, object]] = []
        for name, rule, category, path in checks_spec:
            if path == "history/leak.txt":
                detected = any(
                    item.get("phase") == "P4" and item.get("commit") == leak_commit
                    and item.get("rule") == rule and item.get("category") == category
                    and item.get("path") == path
                    for item in findings
                )
            else:
                detected = any(
                    item.get("phase") == "worktree" and item.get("rule") == rule
                    and item.get("category") == category and item.get("path") == path
                    for item in findings
                )
            checks.append({
                "name": name, "rule": rule, "category": category,
                "expected_path": path, "detected": detected,
            })

        safe_false_positives = [
            item for item in findings
            if item.get("path") == "README.md" and item.get("rule") != "R4"
        ]
        detected_count = sum(1 for check in checks if check["detected"])
        total = len(checks)
        passed = detected_count == total and not safe_false_positives
        payload: dict[str, object] = {
            "mode": "self-calibrate", "detected": detected_count, "total": total,
            "passed": passed, "checks": checks,
            "safe_baseline_false_positives": safe_false_positives,
            "unpushed_commit_count": result["unpushed_commits"],
            "leak_commit": leak_commit,
        }
        return payload, passed


def _print_scan_human(result: dict[str, object]) -> None:
    summary = result["summary"]  # type: ignore[assignment]
    assert isinstance(summary, dict)
    print(f"repo: {result['repo']}")
    print(f"base: {result['base']}")
    print(f"unpushed commits: {summary['unpushed_commit_count']}")
    print(f"P1 personal home paths: {summary['P1']} finding(s)")
    print(f"P2 secrets/emails/IPs/SSIDs/slots: {summary['P2']} finding(s)")
    print(f"P3 tracked junk: {summary['P3']} finding(s)")
    print(f"P4 unpushed history: {summary['P4']} finding(s)")
    print(f"R4 README relative links: {summary['R4']} finding(s)")
    history = summary["history_by_rule"]
    print(f"P4 by underlying rule: P1={history['P1']} P2={history['P2']} P3={history['P3']}")
    print(f"total findings: {summary['total']}")
    offending = summary["offending_commits"]
    if offending:
        print("offending commits: " + " ".join(offending))
    if summary["total"]:
        for finding in result["findings"]:  # type: ignore[index]
            print(
                f"  [{finding['rule']}/{finding['category']}] {finding['phase']} "
                f"{finding['path']}:{finding['line']}: {finding['preview']}"
            )


def _print_calibration_human(payload: dict[str, object]) -> None:
    for check in payload["checks"]:  # type: ignore[union-attr]
        status = "PASS" if check["detected"] else "FAIL"
        print(f"[{status}] {check['name']} ({check['rule']}/{check['category']})")
    print(f"{payload['detected']}/{payload['total']} detected")
    if payload.get("safe_baseline_false_positives"):
        print("SAFE BASELINE FALSE POSITIVES:")
        for item in payload["safe_baseline_false_positives"]:  # type: ignore[union-attr]
            print(f"  {item}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Gate an SO101 repository before pushing commits publicly."
    )
    parser.add_argument("--repo", default=".", help="repository path (default: .)")
    parser.add_argument("--base", default="origin/master",
                        help="base revision to compare against (default: origin/master)")
    parser.add_argument("--self-calibrate", action="store_true",
                        help="verify the gate against synthetic leaks in an isolated temp repo")
    parser.add_argument("--fail-on-error", action="store_true",
                        help="exit non-zero when any finding is present")
    parser.add_argument("--json", action="store_true", help="emit JSON output")
    args = parser.parse_args(argv)

    if args.self_calibrate:
        payload, passed = _self_calibrate()
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            _print_calibration_human(payload)
        return 0 if passed else 1

    try:
        result = scan_repository(Path(args.repo), args.base)
    except RuntimeError as error:
        if args.json:
            print(json.dumps({"error": str(error)}, ensure_ascii=False))
        else:
            print(f"error: {error}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _print_scan_human(result)

    summary = result["summary"]
    assert isinstance(summary, dict)
    if args.fail_on_error and summary["total"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
