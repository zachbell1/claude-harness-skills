#!/usr/bin/env python3
"""pickup-verify.py — Phase 1 evidence collector for outro Step 5.5.

Reads a project's prior pickup hint JSON and runs a fixed 9-method battery of
evidence-gathering checks per item, in parallel. Writes a raw evidence trace
JSON file. The script collects raw evidence only — it does NOT classify, score,
count "positive" findings, or label evidence direction. Phase 2 (model + rules
engine) does all semantic interpretation.

See ~/.claude/docs/outro-design.md for the full specification.

Usage:
    pickup-verify.py --hint <hint.json> --project <slug> --repo <path> [--out <path>]

Exit codes:
    0  success — trace written
    2  bad arguments
    3  hint file missing or malformed
    4  trace write failed
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import httpx

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

SCHEMA_VERSION = 1

TRACE_DIR = Path.home() / ".claude" / "state" / "pickup-traces"
METHOD_MAP_PATH = Path.home() / ".claude" / "scripts" / "pickup-verify-method-map.json"
OB_ENV_FILE = Path(
    os.environ.get("OPEN_BRAIN_ENV", str(Path.home() / "Desktop" / "open-brain" / ".env"))
).expanduser()

# Per the DESIGN.md, the 9 methods every item must record
METHODS: tuple[str, ...] = (
    "path-existence",
    "git-log-keyword",
    "git-log-path",
    "git-show-recent",
    "repo-grep",
    "ob-search",
    "obsidian-qmd",
    "referenced-file-read",
    "repo-state",
)

# Bounded read parameters
MAX_FILES_PER_ITEM = 5
MAX_BYTES_PER_FILE = 4096
READ_TIMEOUT_SECONDS = 2

# Git log cache parameters
GIT_LOG_BATCH = 200
GIT_LOG_PATH_LIMIT = 20
GIT_SHOW_TOP_K = 5
GIT_TIMEOUT_SECONDS = 10

# Repo grep parameters
GREP_EXCLUDE_DIRS = (
    ".git", "node_modules", "venv", ".venv",
    "__pycache__", "dist", "build", ".next",
    "tasks", "plugins", "projects", "logs", "state", "skill-drafts",
)
GREP_MAX_RESULTS_PER_QUERY = 15
GREP_TIMEOUT_SECONDS = 4

# Known rg locations to fall back on when not on PATH (shell aliases don't count)
RG_FALLBACK_PATHS = (
    "/opt/homebrew/bin/rg",
    "/usr/local/bin/rg",
    str(Path.home() / ".npm-global/lib/node_modules/@anthropic-ai/claude-code/vendor/ripgrep/arm64-darwin/rg"),
)

# Open Brain — direct Supabase HTTP query (keyword ilike on content; no embedding cost)
OB_TOP_K_PER_ITEM = 3
OB_TIMEOUT_SECONDS = 15

# Obsidian / qmd
QMD_TOP_K_PER_ITEM = 5
QMD_TIMEOUT_SECONDS = 5

# Concurrency
MAX_WORKERS = 16

# ASCII stopwords for noun-phrase extraction
STOPWORDS = frozenset({
    "the", "and", "for", "with", "from", "this", "that", "have", "into",
    "more", "than", "then", "when", "what", "where", "which", "while",
    "still", "needs", "need", "must", "should", "shall", "will",
    "via", "like", "use", "uses", "used", "see", "set", "got",
    "now", "old", "next", "last", "first", "before", "after",
    "any", "all", "some", "one", "two", "three", "many", "few",
    "session", "sessions", "fix", "fixes", "fixed",
    "todo", "done", "open", "close", "closed", "task", "tasks",
    "phase", "step", "note", "notes", "item", "items",
    "still", "broken", "carry", "still",
})

# Path token regex: allow ~/, /, dotted segments, common extensions
PATH_TOKEN_RE = re.compile(
    r"(?<![\w/.~-])([~./\w-][\w./~-]*\.[a-zA-Z][a-zA-Z0-9]{0,5})(?![\w/.-])"
)
QUOTED_PATH_RE = re.compile(r"`([^`\s][^`]*)`")
SNAKE_CASE_RE = re.compile(r"\b([a-z][a-z0-9_]*_[a-z0-9_]+)\b")
CAMEL_CASE_RE = re.compile(r"\b([A-Z][a-zA-Z0-9]+(?:[A-Z][a-zA-Z0-9]+)+)\b")
# Plain lowercase identifiers (5+ chars, no underscores). Captures common
# function/command names like `mktemp`, `timeout`, `posttooluse` that the
# snake_case + CamelCase patterns miss. Filtered against STOPWORDS in
# extract_symbols() so prose words don't crowd out the 3-symbol grep cap.
LOWER_IDENT_RE = re.compile(r"\b([a-z][a-z0-9]{4,})\b")
KEYWORD_RE = re.compile(r"\b([A-Za-z][A-Za-z0-9-]{3,})\b")

UTC = dt.timezone.utc


# ---------------------------------------------------------------------------
# Time / IO helpers
# ---------------------------------------------------------------------------

def now_iso() -> str:
    return dt.datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def log(msg: str) -> None:
    print(f"[pickup-verify] {msg}", file=sys.stderr, flush=True)


def load_env_file(path: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    if not path.exists():
        return env
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        env[k.strip()] = v.strip().strip('"').strip("'")
    return env


# ---------------------------------------------------------------------------
# Token extraction
# ---------------------------------------------------------------------------

def extract_paths(text: str) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for m in PATH_TOKEN_RE.finditer(text):
        tok = m.group(1).rstrip(".,;:)")
        if "/" in tok or tok.endswith((
            ".md", ".py", ".sh", ".js", ".ts", ".json", ".toml",
            ".yml", ".yaml", ".jsonl", ".tsx", ".html", ".css",
        )):
            if tok not in seen:
                seen.add(tok)
                out.append(tok)
    for m in QUOTED_PATH_RE.finditer(text):
        tok = m.group(1).strip().rstrip(".,;:)")
        if (("/" in tok) or ("." in tok)) and tok not in seen and len(tok) < 200:
            seen.add(tok)
            out.append(tok)
    return out


def extract_symbols(text: str) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for m in SNAKE_CASE_RE.finditer(text):
        tok = m.group(1)
        if tok not in seen and not tok.endswith(".md"):
            seen.add(tok)
            out.append(tok)
    for m in CAMEL_CASE_RE.finditer(text):
        tok = m.group(1)
        # CAMEL_CASE_RE backtracks into all-caps tokens like SKILL/BROKEN/XXXXX
        # because [a-zA-Z0-9]+ matches uppercase too. Require at least one
        # lowercase letter to distinguish real CamelCase from screaming caps.
        if tok in seen or not any(c.islower() for c in tok):
            continue
        seen.add(tok)
        out.append(tok)
    # Run plain-lowercase identifiers last so the stronger snake_case and
    # CamelCase signals get first claim on the downstream 3-symbol grep cap.
    for m in LOWER_IDENT_RE.finditer(text):
        tok = m.group(1)
        if tok in seen or tok in STOPWORDS:
            continue
        seen.add(tok)
        out.append(tok)
    return out


def extract_keywords(text: str) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for m in KEYWORD_RE.finditer(text):
        tok = m.group(1).lower()
        if len(tok) >= 4 and tok not in STOPWORDS and tok not in seen:
            seen.add(tok)
            out.append(tok)
    return out


def extract_carry_prefix(text: str) -> str | None:
    """Return the leading carry-count prefix like '[?:2]' if present."""
    m = re.match(r"^\s*(\[\?(?::\d+)?\])", text)
    return m.group(1) if m else None


# ---------------------------------------------------------------------------
# Path resolution
# ---------------------------------------------------------------------------

def resolve_path_in_repo(repo: Path, raw: str) -> Path | None:
    """Resolve a raw path token (which may be ~/, absolute, or repo-relative)
    to an existing path. Returns None if it cannot be resolved.

    Resolution strategy:
      1. Direct (expanded) — handles ~/foo and absolute paths
      2. Repo-relative — handles foo/bar.md
      3. Common-prefix glob — handles "foo/SKILL.md" → "skills/foo/SKILL.md"
         (cheap two-segment globbing in the repo)
    """
    if not raw:
        return None
    expanded = os.path.expanduser(raw)
    p = Path(expanded)
    candidates: list[Path] = []
    if p.is_absolute():
        candidates.append(p)
    else:
        candidates.append(repo / p)
        if raw.startswith(".claude/") or raw.startswith(".codex/"):
            candidates.append(Path.home() / raw)
    for c in candidates:
        try:
            if c.exists():
                return c
        except OSError:
            continue
    # Glob fallback — bounded and cheap. Tries:
    #   skills/<raw>, scripts/<raw>, agents/<raw>
    #   <last_segment_dir>/**/<basename> (only if raw has 1-2 segments)
    if not p.is_absolute() and "/" in raw:
        for prefix in ("skills", "scripts", "agents", "rules", "commands"):
            cand = repo / prefix / raw
            try:
                if cand.exists():
                    return cand
            except OSError:
                continue
    return None


def to_repo_relative_path(repo: Path, raw: str) -> str | None:
    """Map a raw path token to a repo-relative path that git understands.

    Routes through resolve_path_in_repo() so shorthand forms like
    `foo/SKILL.md` get normalized to `skills/foo/SKILL.md` before being
    handed to git log / git status. Returns None if the path cannot be
    located inside the repo.
    """
    if not raw:
        return None
    resolved = resolve_path_in_repo(repo, raw)
    if resolved is not None:
        try:
            return str(resolved.resolve().relative_to(repo.resolve()))
        except (ValueError, OSError):
            return None
    # Resolution failed: pass through repo-relative-shaped tokens so git can
    # do its own existence check (handles deleted files still in history).
    if raw.startswith("/") or raw.startswith("~/"):
        return None
    return raw


# ---------------------------------------------------------------------------
# Cached subprocess helpers (run once per script invocation)
# ---------------------------------------------------------------------------

class GitContext:
    """Pre-computed git state shared across all per-item methods."""

    def __init__(self, repo: Path) -> None:
        self.repo = repo
        self.is_git = (repo / ".git").exists() or (repo / ".git").is_file()
        self.log_lines: list[tuple[str, str]] = []  # (sha, subject)
        self.status_lines: list[str] = []
        self.diff_stat_lines: list[str] = []
        self.stash_lines: list[str] = []
        self.worktree_lines: list[str] = []
        self.branch: str = ""
        self.errors: list[str] = []

    def populate(self) -> None:
        if not self.is_git:
            return
        self.log_lines = self._git_log()
        self.status_lines = self._git_lines(["status", "--porcelain"])
        self.diff_stat_lines = self._git_lines(["diff", "--stat", "HEAD"])
        self.stash_lines = self._git_lines(["stash", "list"])
        self.worktree_lines = self._git_lines(["worktree", "list"])
        branch = self._git_text(["branch", "--show-current"])
        self.branch = branch.strip() if branch else ""

    def _git_lines(self, args: list[str]) -> list[str]:
        text = self._git_text(args)
        if text is None:
            return []
        return [line for line in text.splitlines() if line]

    def _git_text(self, args: list[str]) -> str | None:
        try:
            result = subprocess.run(
                ["git", "-C", str(self.repo), *args],
                capture_output=True,
                text=True,
                timeout=GIT_TIMEOUT_SECONDS,
                check=False,
            )
        except (subprocess.TimeoutExpired, FileNotFoundError, OSError) as e:
            self.errors.append(f"git {' '.join(args)}: {e}")
            return None
        if result.returncode != 0:
            return None
        return result.stdout

    def _git_log(self) -> list[tuple[str, str]]:
        text = self._git_text([
            "log", "--all", "--oneline", "--no-color", f"-{GIT_LOG_BATCH}",
        ])
        if not text:
            return []
        out: list[tuple[str, str]] = []
        for line in text.splitlines():
            parts = line.split(" ", 1)
            if len(parts) == 2:
                out.append((parts[0], parts[1]))
        return out

    def show_body(self, sha: str) -> str | None:
        return self._git_text(["show", "-s", "--format=%B", sha])

    def log_for_path(self, path: str) -> list[dict[str, str]]:
        text = self._git_text([
            "log", "--oneline", f"-{GIT_LOG_PATH_LIMIT}",
            "--pretty=format:%h\x1f%s\x1f%cI", "--", path,
        ])
        if not text:
            return []
        out: list[dict[str, str]] = []
        for line in text.splitlines():
            parts = line.split("\x1f")
            if len(parts) == 3:
                out.append({"sha": parts[0], "subject": parts[1], "date": parts[2]})
        return out


# ---------------------------------------------------------------------------
# qmd binary discovery
# ---------------------------------------------------------------------------

def find_qmd_binary() -> str | None:
    """Locate the qmd CLI binary. Prefers the npx cache (no cold start)."""
    on_path = shutil.which("qmd")
    if on_path:
        return on_path
    npx_root = Path.home() / ".npm" / "_npx"
    if npx_root.exists():
        for entry in npx_root.iterdir():
            cand = entry / "node_modules" / ".bin" / "qmd"
            if cand.exists():
                return str(cand)
    return None


def find_rg_binary() -> str | None:
    """Locate the ripgrep binary. Falls back through known install paths
    when rg is only available as a shell alias (which Python cannot see).
    """
    on_path = shutil.which("rg")
    if on_path:
        return on_path
    for cand in RG_FALLBACK_PATHS:
        if Path(cand).exists():
            return cand
    return None


# ---------------------------------------------------------------------------
# Open Brain client (direct Supabase HTTP, no MCP)
# ---------------------------------------------------------------------------

class OpenBrainClient:
    """Direct Supabase HTTP client for ob-search method.

    Uses ilike content search (keyword) for v1. Vector search would require
    OpenAI embeddings round-trip per item; ilike is sufficient for the
    Phase 1 anchor since the model can deep-search supplementally.
    """

    def __init__(self) -> None:
        env = load_env_file(OB_ENV_FILE)
        self.url = env.get("SUPABASE_URL", "")
        self.key = env.get("SUPABASE_SERVICE_ROLE_KEY", "")
        self.enabled = bool(self.url and self.key)
        self._client: httpx.Client | None = None
        if self.enabled:
            self._client = httpx.Client(
                timeout=OB_TIMEOUT_SECONDS,
                headers={
                    "apikey": self.key,
                    "Authorization": f"Bearer {self.key}",
                },
            )

    def search(self, keywords: list[str]) -> tuple[list[dict[str, Any]], str | None]:
        """Return (results, error_string). Empty list with no error means no hits."""
        if not self.enabled or self._client is None:
            return [], "OB credentials missing"
        if not keywords:
            return [], None
        # Use the longest keyword as the primary search term (most discriminative).
        # Supabase REST ilike escaping uses % wildcards.
        primary = max(keywords, key=len)
        primary_escaped = primary.replace("%", "").replace("*", "")
        if not primary_escaped:
            return [], None
        try:
            response = self._client.get(
                f"{self.url}/rest/v1/thoughts",
                params={
                    "select": "id,content,project,source,created_at",
                    "content": f"ilike.*{primary_escaped}*",
                    "order": "created_at.desc",
                    "limit": str(OB_TOP_K_PER_ITEM),
                },
            )
            if response.status_code != 200:
                return [], f"HTTP {response.status_code}: {response.text[:200]}"
            data = response.json()
        except (httpx.HTTPError, json.JSONDecodeError) as e:
            return [], f"{type(e).__name__}: {e}"
        out: list[dict[str, Any]] = []
        for row in data:
            out.append({
                "thought_id": row.get("id"),
                "score": None,
                "body": row.get("content", "")[:500],
                "project": row.get("project"),
                "created_at": row.get("created_at"),
            })
        return out, None

    def close(self) -> None:
        if self._client is not None:
            self._client.close()


# ---------------------------------------------------------------------------
# Per-item method runners
# ---------------------------------------------------------------------------

def make_evidence(
    method: str,
    query: str,
    has_data: bool,
    result: Any,
    error: str | None = None,
    *,
    skipped: bool = False,
    skip_reason: str | None = None,
) -> dict[str, Any]:
    ev: dict[str, Any] = {
        "method": method,
        "ran": not skipped,
        "ran_at": now_iso() if not skipped else None,
        "query": query,
        "has_data": has_data,
        "result": result,
        "error": error,
    }
    if skipped:
        ev["skipped"] = True
        ev["skip_reason"] = skip_reason
    return ev


def run_path_existence(item: dict[str, Any], repo: Path) -> dict[str, Any]:
    paths = item["tokens_extracted"]["paths"]
    if not paths:
        return make_evidence("path-existence", "", False, [])
    results: list[dict[str, Any]] = []
    for raw in paths:
        resolved = resolve_path_in_repo(repo, raw)
        if resolved is not None:
            try:
                size = resolved.stat().st_size
            except OSError:
                size = -1
            results.append({"path": raw, "exists": True, "size_bytes": size})
        else:
            results.append({"path": raw, "exists": False, "size_bytes": 0})
    has_data = any(r["exists"] for r in results)
    return make_evidence("path-existence", " ".join(paths), has_data, results)


def run_git_log_keyword(item: dict[str, Any], git: GitContext) -> dict[str, Any]:
    keywords = item["tokens_extracted"]["keywords"]
    if not git.is_git:
        return make_evidence("git-log-keyword", " ".join(keywords), False, [],
                             error="not a git repo" if not git.is_git else None)
    if not keywords or not git.log_lines:
        return make_evidence("git-log-keyword", " ".join(keywords), False, [])
    matches: list[dict[str, str]] = []
    seen_shas: set[str] = set()
    for sha, subject in git.log_lines:
        subject_lower = subject.lower()
        if any(kw in subject_lower for kw in keywords):
            if sha not in seen_shas:
                seen_shas.add(sha)
                matches.append({"sha": sha, "subject": subject})
    return make_evidence(
        "git-log-keyword", " ".join(keywords), bool(matches), matches,
    )


def run_git_log_path(item: dict[str, Any], git: GitContext) -> dict[str, Any]:
    paths = item["tokens_extracted"]["paths"]
    if not git.is_git:
        return make_evidence("git-log-path", " ".join(paths), False, [],
                             error="not a git repo")
    if not paths:
        return make_evidence("git-log-path", "", False, [])
    all_results: list[dict[str, str]] = []
    seen_keys: set[tuple[str, str]] = set()
    queried_rels: set[str] = set()
    for raw in paths:
        rel = to_repo_relative_path(git.repo, raw)
        if rel is None or rel in queried_rels:
            continue
        queried_rels.add(rel)
        for row in git.log_for_path(rel):
            key = (row.get("sha", ""), row.get("subject", ""))
            if key in seen_keys:
                continue
            seen_keys.add(key)
            all_results.append(row)
    return make_evidence(
        "git-log-path", " ".join(paths), bool(all_results), all_results,
    )


def run_git_show_recent(
    item: dict[str, Any],
    git: GitContext,
    keyword_evidence: dict[str, Any],
) -> dict[str, Any]:
    if not git.is_git:
        return make_evidence("git-show-recent", "", False, [],
                             error="not a git repo")
    matches = keyword_evidence.get("result") or []
    if not isinstance(matches, list) or not matches:
        return make_evidence("git-show-recent", "", False, [])
    top = matches[:GIT_SHOW_TOP_K]
    bodies: list[dict[str, str]] = []
    for entry in top:
        sha = entry.get("sha", "")
        if not sha:
            continue
        body = git.show_body(sha)
        if body is not None:
            bodies.append({"sha": sha, "body": body.strip()})
    has_data = bool(bodies)
    query = " ".join(b["sha"] for b in bodies) or " ".join(e.get("sha", "") for e in top)
    return make_evidence("git-show-recent", query, has_data, bodies)


def run_repo_grep(
    item: dict[str, Any], repo: Path, rg: str | None,
) -> dict[str, Any]:
    symbols = item["tokens_extracted"]["symbols"]
    if not symbols:
        return make_evidence("repo-grep", "", False, [])
    if rg is None:
        # Hard requirement: ripgrep must be available. We do not fall back to
        # BSD/GNU grep because the flag dialect varies enough that a silent
        # mismatch can return zero hits without erroring (Codex round 1 P2).
        return make_evidence(
            "repo-grep", " ".join(symbols), False, [],
            error="ripgrep not found on PATH or vendor fallback paths",
        )
    matches: list[dict[str, Any]] = []
    queried: list[str] = []
    errors: list[str] = []
    for sym in symbols[:3]:  # cap symbols per item to bound wall time
        queried.append(sym)
        cmd = [
            rg, "--no-heading", "--line-number",
            "--max-count", str(GREP_MAX_RESULTS_PER_QUERY),
            "--fixed-strings", "--no-messages",
        ]
        for ed in GREP_EXCLUDE_DIRS:
            cmd.extend(["--glob", f"!{ed}/**"])
        cmd.extend(["-e", sym, str(repo)])
        try:
            result = subprocess.run(
                cmd, capture_output=True, text=True,
                timeout=GREP_TIMEOUT_SECONDS, check=False,
            )
        except subprocess.TimeoutExpired:
            errors.append(f"{sym}: timeout after {GREP_TIMEOUT_SECONDS}s")
            continue
        except (FileNotFoundError, OSError) as e:
            errors.append(f"{sym}: {type(e).__name__}: {e}")
            continue
        for line in result.stdout.splitlines()[:GREP_MAX_RESULTS_PER_QUERY]:
            parts = line.split(":", 2)
            if len(parts) == 3:
                try:
                    matches.append({
                        "file": parts[0],
                        "line": int(parts[1]),
                        "text": parts[2][:300],
                    })
                except ValueError:
                    continue
    err_str = "; ".join(errors) if errors else None
    return make_evidence(
        "repo-grep", " ".join(queried), bool(matches), matches, error=err_str,
    )


def run_ob_search(item: dict[str, Any], ob: OpenBrainClient) -> dict[str, Any]:
    keywords = item["tokens_extracted"]["keywords"]
    results, error = ob.search(keywords)
    return make_evidence(
        "ob-search",
        " ".join(keywords),
        bool(results),
        results,
        error=error,
    )


def run_obsidian_qmd(item: dict[str, Any], qmd_bin: str | None) -> dict[str, Any]:
    keywords = item["tokens_extracted"]["keywords"]
    if not keywords:
        return make_evidence("obsidian-qmd", "", False, [])
    if qmd_bin is None:
        return make_evidence(
            "obsidian-qmd", " ".join(keywords), False, [],
            error="qmd binary not found",
        )
    query = " ".join(keywords[:5])
    try:
        result = subprocess.run(
            [qmd_bin, "search", query, "--collection", "brain"],
            capture_output=True, text=True,
            timeout=QMD_TIMEOUT_SECONDS, check=False,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError) as e:
        return make_evidence(
            "obsidian-qmd", query, False, [], error=f"{type(e).__name__}: {e}",
        )
    hits = parse_qmd_search_output(result.stdout, limit=QMD_TOP_K_PER_ITEM)
    return make_evidence("obsidian-qmd", query, bool(hits), hits)


def parse_qmd_search_output(stdout: str, limit: int) -> list[dict[str, Any]]:
    """Parse qmd search output into a list of {path, score, snippet} hits.

    qmd search output format (simplified):
        qmd://brain/path/to/note.md:LINE #hash
        Title: <title>
        Score:   <pct>%

        @@ -A,B @@ (X before, Y after)
        ...snippet lines...
    """
    hits: list[dict[str, Any]] = []
    if not stdout or "No results" in stdout:
        return hits
    blocks = re.split(r"\n(?=qmd://)", stdout)
    for block in blocks:
        block = block.strip()
        if not block.startswith("qmd://"):
            continue
        first_line, _, rest = block.partition("\n")
        # Strip the qmd:// prefix and trailing :LINE / #hash
        path = re.sub(r" #[0-9a-f]+$", "", first_line)
        path = re.sub(r":\d+$", "", path)
        path = path.removeprefix("qmd://brain/")
        score_match = re.search(r"Score:\s*([\d.]+)%", rest)
        score = float(score_match.group(1)) / 100.0 if score_match else None
        # Use the first ~3 non-header lines of the snippet
        snippet_lines: list[str] = []
        for line in rest.splitlines():
            if line.startswith(("Title:", "Score:", "@@", "qmd://")):
                continue
            if line.strip():
                snippet_lines.append(line.strip())
            if len(snippet_lines) >= 3:
                break
        hits.append({
            "path": path,
            "score": score,
            "snippet": " ".join(snippet_lines)[:300],
        })
        if len(hits) >= limit:
            break
    return hits


def run_referenced_file_read(item: dict[str, Any], repo: Path) -> dict[str, Any]:
    paths = item["tokens_extracted"]["paths"]
    if not paths:
        return make_evidence("referenced-file-read", "", False, [])
    results: list[dict[str, Any]] = []
    files_read = 0
    for raw in paths:
        if files_read >= MAX_FILES_PER_ITEM:
            break
        resolved = resolve_path_in_repo(repo, raw)
        if resolved is None or not resolved.is_file():
            continue
        try:
            with open(resolved, "rb") as f:
                data = f.read(MAX_BYTES_PER_FILE + 1)
        except OSError as e:
            results.append({
                "path": raw, "content": "", "truncated": False,
                "bytes_returned": 0, "error": f"{type(e).__name__}: {e}",
            })
            continue
        truncated = len(data) > MAX_BYTES_PER_FILE
        if truncated:
            data = data[:MAX_BYTES_PER_FILE]
        try:
            content = data.decode("utf-8", errors="replace")
        except UnicodeDecodeError:
            content = "<binary>"
        results.append({
            "path": raw,
            "content": content,
            "truncated": truncated,
            "bytes_returned": len(data),
        })
        files_read += 1
    return make_evidence(
        "referenced-file-read",
        " ".join(paths),
        bool(results),
        results,
    )


def run_repo_state(item: dict[str, Any], git: GitContext) -> dict[str, Any]:
    if not git.is_git:
        return make_evidence(
            "repo-state", "", False,
            {"branch": "", "status": [], "diff_stat": [], "stash": [], "worktrees": []},
            error="not a git repo",
        )
    paths = item["tokens_extracted"]["paths"]
    # Build candidate set: raw tokens + resolved repo-relative forms.
    # Resolved forms catch shorthand like "foo/SKILL.md" that maps to
    # "skills/foo/SKILL.md" in git status / git diff output.
    candidate_paths: list[str] = list(paths)
    for raw in paths:
        rel = to_repo_relative_path(git.repo, raw)
        if rel is not None and rel != raw and rel not in candidate_paths:
            candidate_paths.append(rel)
    matched_status: list[str] = []
    matched_diff: list[str] = []
    if candidate_paths:
        for line in git.status_lines:
            if any(p in line for p in candidate_paths):
                matched_status.append(line)
        for line in git.diff_stat_lines:
            if any(p in line for p in candidate_paths):
                matched_diff.append(line)
    has_data = bool(matched_status or matched_diff)
    return make_evidence(
        "repo-state",
        " ".join(paths),
        has_data,
        {
            "branch": git.branch,
            "status": matched_status,
            "diff_stat": matched_diff,
            "stash": git.stash_lines,
            "worktrees": git.worktree_lines,
        },
    )


# ---------------------------------------------------------------------------
# Item processing
# ---------------------------------------------------------------------------

def build_item_record(item_id: str, prior_text: str) -> dict[str, Any]:
    return {
        "item_id": item_id,
        "prior_text": prior_text,
        "prior_carry_prefix": extract_carry_prefix(prior_text),
        "tokens_extracted": {
            "paths": extract_paths(prior_text),
            "symbols": extract_symbols(prior_text),
            "keywords": extract_keywords(prior_text),
        },
        "evidence": [],
        "summary": {},
    }


def _count_distinct_normed_with_data(results: dict[str, dict[str, Any]]) -> int:
    """Count distinct normalized method groups that have data.

    Uses the same normalization as the method map:
      read: path-existence, referenced-file-read
      grep: repo-grep
      git-history: git-log-keyword, git-log-path, git-show-recent
      repo-state: repo-state
    """
    NORM = {
        "path-existence": "read", "referenced-file-read": "read",
        "repo-grep": "grep",
        "git-log-keyword": "git-history", "git-log-path": "git-history",
        "git-show-recent": "git-history",
        "repo-state": "repo-state",
        "ob-search": "ob", "obsidian-qmd": "obsidian",
    }
    seen: set[str] = set()
    for name, ev in results.items():
        if ev.get("ran") and ev.get("has_data") and not ev.get("error"):
            norm = NORM.get(name, name)
            seen.add(norm)
    return len(seen)


# Minimum distinct normalized methods with data before skipping expensive calls.
_CHEAP_SUFFICIENCY_THRESHOLD = 2


def process_item(
    item: dict[str, Any],
    repo: Path,
    git: GitContext,
    ob: OpenBrainClient,
    qmd_bin: str | None,
    rg_bin: str | None,
) -> dict[str, Any]:
    """Run evidence methods for a single item, tiered by cost.

    Tier 1 (cheap/local): path-existence, git-log-*, repo-grep,
    referenced-file-read, repo-state. All run in parallel.

    Tier 2 (expensive/network): ob-search, obsidian-qmd. Only run
    if Tier 1 didn't produce enough distinct methods with data to
    meet the R5 threshold (>=2 distinct normalized methods).
    """
    # --- Tier 1: cheap local methods ---
    cheap_methods = {
        "path-existence":         lambda: run_path_existence(item, repo),
        "git-log-keyword":        lambda: run_git_log_keyword(item, git),
        "git-log-path":           lambda: run_git_log_path(item, git),
        "repo-grep":              lambda: run_repo_grep(item, repo, rg_bin),
        "referenced-file-read":   lambda: run_referenced_file_read(item, repo),
        "repo-state":             lambda: run_repo_state(item, git),
    }
    results: dict[str, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=len(cheap_methods)) as ex:
        future_to_name = {ex.submit(fn): name for name, fn in cheap_methods.items()}
        for fut in as_completed(future_to_name):
            name = future_to_name[fut]
            try:
                results[name] = fut.result()
            except Exception as e:
                results[name] = make_evidence(
                    name, "", False, None, error=f"{type(e).__name__}: {e}",
                )
    # git-show-recent depends on git-log-keyword's output, so run it after.
    results["git-show-recent"] = run_git_show_recent(
        item, git, results["git-log-keyword"]
    )

    # --- Tier 2: expensive methods (only if cheap evidence is insufficient) ---
    cheap_distinct = _count_distinct_normed_with_data(results)
    if cheap_distinct >= _CHEAP_SUFFICIENCY_THRESHOLD:
        # Cheap methods already meet R5 threshold — record expensive methods as skipped.
        results["ob-search"] = make_evidence(
            "ob-search", "", False, None,
            skipped=True, skip_reason=f"cheap_sufficiency_met (distinct={cheap_distinct})",
        )
        results["obsidian-qmd"] = make_evidence(
            "obsidian-qmd", "", False, None,
            skipped=True, skip_reason=f"cheap_sufficiency_met (distinct={cheap_distinct})",
        )
    else:
        # Need more evidence — run expensive methods.
        expensive_methods = {
            "ob-search":     lambda: run_ob_search(item, ob),
            "obsidian-qmd":  lambda: run_obsidian_qmd(item, qmd_bin),
        }
        with ThreadPoolExecutor(max_workers=len(expensive_methods)) as ex:
            future_to_name = {ex.submit(fn): name for name, fn in expensive_methods.items()}
            for fut in as_completed(future_to_name):
                name = future_to_name[fut]
                try:
                    results[name] = fut.result()
                except Exception as e:
                    results[name] = make_evidence(
                        name, "", False, None, error=f"{type(e).__name__}: {e}",
                    )

    # Assemble evidence in canonical METHODS order.
    item["evidence"] = [results[m] for m in METHODS]
    item["summary"] = compute_summary(item["evidence"])
    return item


def compute_summary(evidence: list[dict[str, Any]]) -> dict[str, Any]:
    methods_run = sum(1 for e in evidence if e.get("ran"))
    methods_failed = sum(
        1 for e in evidence if e.get("ran") and e.get("error") is not None
    )
    methods_with_data = sum(
        1 for e in evidence if e.get("ran") and e.get("has_data") and e.get("error") is None
    )
    methods_with_no_data = methods_run - methods_with_data - methods_failed
    return {
        "methods_run": methods_run,
        "methods_with_data": methods_with_data,
        "methods_with_no_data": methods_with_no_data,
        "methods_failed": methods_failed,
        "fallback_eligible": methods_failed > 0,
    }


# ---------------------------------------------------------------------------
# Output path resolution
# ---------------------------------------------------------------------------

SESSION_ID_ALLOWED_RE = re.compile(r"[a-zA-Z0-9]+")


def resolve_session_id() -> str:
    """Return a filesystem-safe session ID short suffix.

    Strips any character outside [a-zA-Z0-9] from $CLAUDE_SESSION_ID before
    truncating to 8 chars. This prevents directory traversal and prefix
    injection if the env var is unexpectedly malformed.
    """
    raw = os.environ.get("CLAUDE_SESSION_ID", "")
    if raw:
        cleaned = "".join(SESSION_ID_ALLOWED_RE.findall(raw))
        if cleaned:
            return cleaned[:8]
    return f"pid-{os.getpid()}"


def resolve_out_path(out_arg: str | None, slug: str) -> Path:
    if out_arg:
        return Path(out_arg).expanduser().resolve()
    TRACE_DIR.mkdir(parents=True, exist_ok=True)
    now = dt.datetime.now(UTC)
    date_part = now.strftime("%Y-%m-%d")
    time_part = now.strftime("%H%M%S")
    sid = resolve_session_id()
    base = TRACE_DIR / f"{slug}-{date_part}-{time_part}-{sid}.json"
    if not base.exists():
        return base
    # Collision: append -2, -3 ...
    n = 2
    while True:
        cand = TRACE_DIR / f"{slug}-{date_part}-{time_part}-{sid}-{n}.json"
        if not cand.exists():
            return cand
        n += 1


# ---------------------------------------------------------------------------
# Hint loading
# ---------------------------------------------------------------------------

def load_hint(hint_path: Path) -> dict[str, Any]:
    if not hint_path.exists():
        log(f"hint file does not exist: {hint_path}")
        sys.exit(3)
    try:
        return json.loads(hint_path.read_text())
    except (OSError, json.JSONDecodeError) as e:
        log(f"failed to read hint: {e}")
        sys.exit(3)


def hint_open_items(hint: dict[str, Any]) -> list[str]:
    items = hint.get("open_items", [])
    if not isinstance(items, list):
        return []
    return [str(x) for x in items]


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(
        description="Phase 1 evidence collector for outro Step 5.5",
    )
    parser.add_argument("--hint", required=True, help="path to prior pickup hint JSON")
    parser.add_argument("--project", required=True, help="project slug")
    parser.add_argument("--repo", required=True, help="absolute path to project repo")
    parser.add_argument("--out", default=None, help="output trace JSON path (auto if omitted)")
    parser.add_argument("--quiet", action="store_true", help="suppress progress logging")
    args = parser.parse_args()

    start = time.monotonic()

    hint_path = Path(args.hint).expanduser().resolve()
    repo_path = Path(args.repo).expanduser().resolve()
    if not repo_path.exists():
        log(f"repo path does not exist: {repo_path}")
        return 2

    out_path = resolve_out_path(args.out, args.project)

    if not args.quiet:
        log(f"hint:    {hint_path}")
        log(f"project: {args.project}")
        log(f"repo:    {repo_path}")
        log(f"out:     {out_path}")

    hint = load_hint(hint_path)
    open_items_text = hint_open_items(hint)
    if not args.quiet:
        log(f"items:   {len(open_items_text)}")

    # Build item records (token extraction)
    items: list[dict[str, Any]] = []
    for idx, text in enumerate(open_items_text):
        items.append(build_item_record(f"i{idx}", text))

    # Pre-compute git context once
    git = GitContext(repo_path)
    git.populate()
    if not args.quiet:
        log(f"git:     is_git={git.is_git} log_lines={len(git.log_lines)} branch={git.branch!r}")

    # Open Brain client
    ob = OpenBrainClient()
    if not args.quiet:
        log(f"ob:      enabled={ob.enabled}")

    # qmd binary
    qmd_bin = find_qmd_binary()
    if not args.quiet:
        log(f"qmd:     {qmd_bin or '<not found>'}")

    # rg binary (Python can't see shell aliases, so check fallback paths too)
    rg_bin = find_rg_binary()
    if not args.quiet:
        log(f"rg:      {rg_bin or '<not found, falling back to grep>'}")

    # Process items in parallel batches
    try:
        with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, max(len(items), 1))) as ex:
            futures = {
                ex.submit(process_item, item, repo_path, git, ob, qmd_bin, rg_bin): item["item_id"]
                for item in items
            }
            for fut in as_completed(futures):
                item_id = futures[fut]
                try:
                    fut.result()
                except Exception as e:
                    log(f"item {item_id} failed: {e}")
    finally:
        ob.close()

    # Build the trace document
    trace = {
        "version": SCHEMA_VERSION,
        "generated_at": now_iso(),
        "hint_path": str(hint_path),
        "project": args.project,
        "repo": str(repo_path),
        "items": items,
    }

    # Write atomically
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = out_path.with_suffix(out_path.suffix + ".tmp")
        tmp.write_text(json.dumps(trace, indent=2))
        tmp.replace(out_path)
    except OSError as e:
        log(f"failed to write trace: {e}")
        return 4

    elapsed = time.monotonic() - start
    if not args.quiet:
        log(f"done in {elapsed:.2f}s — wrote {out_path}")
    # Print the output path on stdout for the model to read
    print(str(out_path))
    return 0


if __name__ == "__main__":
    sys.exit(main())
