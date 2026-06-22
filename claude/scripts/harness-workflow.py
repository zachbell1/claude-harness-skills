#!/usr/bin/env python3
"""Deterministic pickup/checkpoint kernel for harness continuity."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


VERSION = 1
DEFAULT_HOME = Path.home()


@dataclass(frozen=True)
class Paths:
    home: Path
    claude_dir: Path
    codex_dir: Path
    codex_app_support: Path
    codex_cache: Path
    state_dir: Path
    registry: Path
    pickup_dir: Path
    sessions_dir: Path
    focus: Path
    workflow_instances_dir: Path


@dataclass(frozen=True)
class Project:
    slug: str
    path: Path
    initiative: str
    keywords: tuple[str, ...]
    parent: str


class HarnessWorkflowError(Exception):
    """Expected user-facing error."""


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Shared harness workflow kernel.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    pickup = subparsers.add_parser("pickup", help="Load project continuity state.")
    pickup.add_argument("project", help="Project slug or keyword.")
    pickup.add_argument("--fast", action="store_true", help="Emit concise fast-path state.")
    pickup.add_argument("--topic", default="", help="Optional current request or topic for advisor ranking.")

    checkpoint = subparsers.add_parser("checkpoint", help="Write a fast handoff checkpoint.")
    checkpoint.add_argument("project", help="Project slug or keyword.")
    checkpoint.add_argument("--fast", action="store_true", help="Use the fast checkpoint contract.")
    checkpoint.add_argument("--summary", help="Checkpoint summary.")
    checkpoint.add_argument("--next-step", help="Recommended next step.")
    checkpoint.add_argument(
        "--open-item",
        action="append",
        default=[],
        help="Open item to carry forward. Repeat as needed.",
    )
    checkpoint.add_argument("--dry-run", action="store_true", help="Validate and print without writing.")

    hygiene = subparsers.add_parser("codex-hygiene", help="Read-only Codex local-state hygiene report.")
    hygiene.add_argument("--fast", action="store_true", help="Emit concise read-only report.")
    hygiene.add_argument(
        "--format",
        choices=("json", "text"),
        default="json",
        help="Output format. Defaults to json for machine consumers.",
    )
    hygiene.add_argument(
        "--archive-older-than-days",
        type=int,
        default=10,
        help="Age threshold used only for reporting archive candidates.",
    )
    hygiene.add_argument(
        "--top",
        type=int,
        default=10,
        help="Maximum top files/directories to include per section.",
    )

    def add_agent_briefing_args(subparser: argparse.ArgumentParser) -> None:
        subparser.add_argument(
            "project",
            nargs="?",
            default="agentic-workflow-os",
            help="Project slug or keyword. Defaults to agentic-workflow-os.",
        )
        subparser.add_argument("--fast", action="store_true", help="Emit concise read-only report.")
        subparser.add_argument(
            "--format",
            choices=("json", "text"),
            default="json",
            help="Output format. Defaults to json for machine consumers.",
        )
        subparser.add_argument(
            "--top",
            type=int,
            default=5,
            help="Maximum recent decisions/artifacts to include per section.",
        )
        subparser.add_argument("--topic", default="", help="Optional current request or topic for advisor ranking.")

    index = subparsers.add_parser(
        "operational-index",
        help="Legacy alias for the read-only Agent Briefing Index report.",
    )
    add_agent_briefing_args(index)
    briefing = subparsers.add_parser(
        "agent-briefing-index",
        help="Read-only agent briefing report derived from workflow artifacts.",
    )
    add_agent_briefing_args(briefing)

    workflow = subparsers.add_parser("workflow", help="Manual Workflow Instance state commands.")
    workflow_actions = workflow.add_subparsers(dest="workflow_action", required=True)

    workflow_start = workflow_actions.add_parser("start", help="Start a manual Workflow Instance.")
    workflow_start.add_argument("project", help="Project slug or keyword.")
    workflow_start.add_argument("--fast", action="store_true", help="Use the manual state prototype.")
    workflow_start.add_argument("--goal", required=True, help="Concrete workflow goal.")
    workflow_start.add_argument("--lane", default="build", help="Workflow lane.")
    workflow_start.add_argument("--owner", default="main-agent", help="Current owner.")
    workflow_start.add_argument("--phase-boundary", default="", help="Where this workflow stops.")
    workflow_start.add_argument("--definition-of-done", default="", help="Evidence required to close.")
    workflow_start.add_argument("--next-action", default="", help="Next permitted action.")
    workflow_start.add_argument(
        "--allowed-surface",
        action="append",
        default=[],
        help="Allowed file, repo, command, tool, or system. Repeat as needed.",
    )
    workflow_start.add_argument(
        "--forbidden-surface",
        action="append",
        default=[],
        help="Forbidden file, repo, command, tool, or system. Repeat as needed.",
    )
    workflow_start.add_argument(
        "--advisor-candidate",
        action="append",
        default=[],
        help="Relevant advisor candidate. Repeat as needed.",
    )
    workflow_start.add_argument("--dry-run", action="store_true", help="Validate and print without writing.")

    workflow_status = workflow_actions.add_parser("status", help="Show a Workflow Instance.")
    workflow_status.add_argument("workflow_id", help="Workflow Instance ID.")
    workflow_status.add_argument("--fast", action="store_true", help="Use the manual state prototype.")
    workflow_status.add_argument(
        "--format",
        choices=("json", "text"),
        default="json",
        help="Output format. Defaults to json for machine consumers.",
    )

    workflow_list = workflow_actions.add_parser("list", help="List Workflow Instances.")
    workflow_list.add_argument("--fast", action="store_true", help="Use the manual state prototype.")
    workflow_list.add_argument("--project", default="", help="Optional project slug or keyword filter.")
    workflow_list.add_argument("--status", default="", help="Optional status filter.")
    workflow_list.add_argument(
        "--format",
        choices=("json", "text"),
        default="json",
        help="Output format. Defaults to json for machine consumers.",
    )
    workflow_list.add_argument("--top", type=int, default=20, help="Maximum instances to list.")

    workflow_checkpoint = workflow_actions.add_parser("checkpoint", help="Update Workflow Instance state.")
    workflow_checkpoint.add_argument("workflow_id", help="Workflow Instance ID.")
    workflow_checkpoint.add_argument("--fast", action="store_true", help="Use the manual state prototype.")
    workflow_checkpoint.add_argument(
        "--status",
        choices=("planned", "active", "blocked", "checkpointed", "completed", "abandoned"),
        help="New workflow status.",
    )
    workflow_checkpoint.add_argument("--owner", help="New owner.")
    workflow_checkpoint.add_argument("--active-step", help="Current active step.")
    workflow_checkpoint.add_argument("--next-action", help="Next permitted action.")
    workflow_checkpoint.add_argument("--blocker", help="Current blocker, or empty string to clear.")
    workflow_checkpoint.add_argument("--receipt", help="Receipt path or summary.")
    workflow_checkpoint.add_argument("--event", required=True, help="Append-only event summary.")
    workflow_checkpoint.add_argument("--dry-run", action="store_true", help="Validate and print without writing.")

    return parser.parse_args(argv)


def workflow_paths() -> Paths:
    home = Path(os.environ.get("HARNESS_WORKFLOW_HOME", str(DEFAULT_HOME))).expanduser()
    claude_dir = Path(os.environ.get("HARNESS_WORKFLOW_CLAUDE_DIR", str(home / ".claude"))).expanduser()
    state_dir = Path(os.environ.get("HARNESS_WORKFLOW_STATE_DIR", str(claude_dir / "state"))).expanduser()
    sessions_dir = Path(
        os.environ.get("HARNESS_WORKFLOW_SESSIONS_DIR", str(home / "Brain" / "sessions"))
    ).expanduser()
    return Paths(
        home=home,
        claude_dir=claude_dir,
        codex_dir=Path(os.environ.get("HARNESS_WORKFLOW_CODEX_DIR", str(home / ".codex"))).expanduser(),
        codex_app_support=Path(
            os.environ.get(
                "HARNESS_WORKFLOW_CODEX_APP_SUPPORT",
                str(home / "Library" / "Application Support" / "Codex"),
            )
        ).expanduser(),
        codex_cache=Path(
            os.environ.get(
                "HARNESS_WORKFLOW_CODEX_CACHE",
                str(home / "Library" / "Caches" / "com.openai.codex"),
            )
        ).expanduser(),
        state_dir=state_dir,
        registry=Path(
            os.environ.get(
                "HARNESS_WORKFLOW_REGISTRY",
                str(state_dir / "project-registry.json"),
            )
        ).expanduser(),
        pickup_dir=Path(
            os.environ.get("HARNESS_WORKFLOW_PICKUP_DIR", str(claude_dir / ".pickup-hints"))
        ).expanduser(),
        sessions_dir=sessions_dir,
        focus=Path(
            os.environ.get("HARNESS_WORKFLOW_FOCUS", str(state_dir / "current-focus.json"))
        ).expanduser(),
        workflow_instances_dir=Path(
            os.environ.get(
                "HARNESS_WORKFLOW_INSTANCES_DIR",
                str(state_dir / "workflow-instances"),
            )
        ).expanduser(),
    )


def read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text())
    except FileNotFoundError as exc:
        raise HarnessWorkflowError(f"missing required file: {path}") from exc
    except json.JSONDecodeError as exc:
        raise HarnessWorkflowError(f"invalid JSON in {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise HarnessWorkflowError(f"expected object in {path}")
    return value


def read_optional_json(path: Path) -> tuple[dict[str, Any] | None, str]:
    try:
        value = json.loads(path.read_text())
    except FileNotFoundError:
        return None, ""
    except json.JSONDecodeError as exc:
        return None, f"invalid JSON in {path}: {exc}"
    if not isinstance(value, dict):
        return None, f"expected object in {path}"
    return value, ""


def load_projects(paths: Paths) -> list[Project]:
    registry = read_json(paths.registry)
    raw_projects = registry.get("projects")
    if not isinstance(raw_projects, dict):
        raise HarnessWorkflowError(f"{paths.registry} missing projects object")
    projects: list[Project] = []
    for slug, raw in raw_projects.items():
        if not isinstance(slug, str) or not isinstance(raw, dict):
            continue
        path_text = raw.get("path")
        if not isinstance(path_text, str):
            continue
        keywords = raw.get("keywords", [])
        if not isinstance(keywords, list):
            keywords = []
        projects.append(
            Project(
                slug=slug,
                path=expand_project_path(path_text, paths.home),
                initiative=str(raw.get("initiative") or ""),
                keywords=tuple(str(keyword) for keyword in keywords),
                parent=str(raw.get("parent") or ""),
            )
        )
    if not projects:
        raise HarnessWorkflowError(f"no usable projects in {paths.registry}")
    return projects


def expand_project_path(path_text: str, home: Path) -> Path:
    if path_text == "~":
        return home
    if path_text.startswith("~/"):
        return home / path_text[2:]
    return Path(path_text).expanduser()


def resolve_project(query: str, projects: list[Project]) -> Project:
    normalized = normalize(query)
    for project in projects:
        if normalize(project.slug) == normalized:
            return project
    contains = [project for project in projects if normalized in normalize(project.slug)]
    if len(contains) == 1:
        return contains[0]
    keyword_matches = [
        project
        for project in projects
        if any(normalized in normalize(keyword) for keyword in project.keywords)
    ]
    if len(keyword_matches) == 1:
        return keyword_matches[0]
    if contains or keyword_matches:
        slugs = sorted({project.slug for project in contains + keyword_matches})
        raise HarnessWorkflowError(f"ambiguous project '{query}': {', '.join(slugs)}")
    known = ", ".join(project.slug for project in projects)
    raise HarnessWorkflowError(f"unknown project '{query}'. Known projects: {known}")


def normalize(value: str) -> str:
    return "".join(char.lower() for char in value if char.isalnum())


def pickup_path(paths: Paths, slug: str) -> Path:
    return paths.pickup_dir / f"{slug}.json"


def load_pickup(paths: Paths, slug: str) -> dict[str, Any] | None:
    path = pickup_path(paths, slug)
    if not path.exists():
        return None
    return read_json(path)


def git_snapshot(project_path: Path) -> dict[str, Any]:
    root_result = run_git(project_path, ["rev-parse", "--show-toplevel"])
    if root_result["returncode"] != 0:
        return {
            "available": False,
            "path": str(project_path),
            "error": root_result["stderr"] or root_result["stdout"],
        }
    root = Path(str(root_result["stdout"]).strip())
    branch = run_git(root, ["branch", "--show-current"])
    status = run_git(root, ["status", "--porcelain=v1"])
    stash = run_git(root, ["stash", "list"])
    ahead = run_git(root, ["rev-list", "--count", "@{upstream}..HEAD"])
    return {
        "available": True,
        "root": str(root),
        "branch": clean_stdout(branch),
        "dirty": bool(clean_stdout(status)),
        "status": clean_stdout(status).splitlines(),
        "stash_count": len(clean_stdout(stash).splitlines()) if stash["returncode"] == 0 else None,
        "ahead": int(clean_stdout(ahead)) if clean_stdout(ahead).isdigit() else None,
    }


def run_git(cwd: Path, args: list[str]) -> dict[str, Any]:
    try:
        completed = subprocess.run(
            ["git", "-C", str(cwd), *args],
            check=False,
            text=True,
            capture_output=True,
        )
    except OSError as exc:
        return {"returncode": 127, "stdout": "", "stderr": str(exc)}
    return {
        "returncode": completed.returncode,
        "stdout": completed.stdout,
        "stderr": completed.stderr,
    }


def clean_stdout(result: dict[str, Any]) -> str:
    if result.get("returncode") != 0:
        return ""
    return str(result.get("stdout") or "").strip()


def pickup_payload(
    paths: Paths,
    project: Project,
    args: argparse.Namespace,
    projects: list[Project] | None = None,
) -> dict[str, Any]:
    hint = load_pickup(paths, project.slug)
    git = git_snapshot(project.path)
    focus = focus_payload(paths, project.slug)
    open_items = hint_open_items(hint)
    related = related_pickups(paths, project, projects or [], hint)
    promotion_preview = promotion_preview_for_project(paths, projects or [], project)
    promotion_guidance = promotion_guidance_view(promotion_preview)
    ranked_open_items = promotion_ranked_open_items(open_items, promotion_guidance)
    payload = {
        "schema_version": VERSION,
        "command": "pickup",
        "mode": "fast",
        "project": project_block(project),
        "git": git,
        "focus": focus,
        "advisor_check": advisor_check_view(
            project,
            paths.claude_dir / "docs" / "agentic-workflow-os",
            hint=hint,
            topic_context=str(getattr(args, "topic", "")),
        ),
        "pickup": {
            "available": hint is not None,
            "path": str(pickup_path(paths, project.slug)),
            "summary": str((hint or {}).get("summary") or ""),
            "next_step": str((hint or {}).get("next_step") or "no hint on file"),
            "session_file": str((hint or {}).get("session_file") or ""),
            "top_open_items": ranked_open_items[:3],
            "open_item_count": len(open_items),
        },
        "effort_hint": (hint or {}).get("effort_hint") if hint else None,
        "promotion_guidance": promotion_guidance,
        "related_pickups": related,
        "blocker": promotion_current_blocker(open_items, promotion_guidance),
        "recommended_next_command": recommended_next_command(project.slug, hint, git),
        "scope_warnings": scope_warnings(hint, git, focus),
    }
    validate_pickup_payload(payload)
    return payload


def related_pickups(
    paths: Paths,
    project: Project,
    projects: list[Project],
    hint: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    candidate_slugs = related_pickup_candidate_slugs(paths, project, projects, hint)
    related: list[dict[str, Any]] = []
    for slug in candidate_slugs:
        peer_hint = load_pickup(paths, slug)
        if peer_hint is None:
            continue
        items = related_open_items(project, peer_hint)
        next_step = str(peer_hint.get("next_step") or "")
        if not items and not text_mentions_project(next_step, project):
            continue
        related.append(
            {
                "project": slug,
                "path": str(pickup_path(paths, slug)),
                "summary": str(peer_hint.get("summary") or ""),
                "next_step": next_step,
                "top_open_items": items[:3],
                "open_item_count": len(items),
                "relation": related_pickup_relation(project, slug, projects, peer_hint),
            }
        )
    return related


def related_pickup_candidate_slugs(
    paths: Paths,
    project: Project,
    projects: list[Project],
    hint: dict[str, Any] | None,
) -> list[str]:
    slugs: list[str] = []
    if project.parent:
        slugs.append(project.parent)
    slugs.extend(child.slug for child in projects if child.parent == project.slug)
    if hint:
        slugs.extend(session_peers(hint))
    for path in sorted(paths.pickup_dir.glob("*.json")):
        slug = path.stem
        if slug == project.slug:
            continue
        peer_hint, error = read_optional_json(path)
        if error or peer_hint is None:
            continue
        if project.slug in session_peers(peer_hint):
            slugs.append(slug)
    return unique_slugs(slug for slug in slugs if slug and slug != project.slug)


def session_peers(hint: dict[str, Any]) -> list[str]:
    peers = hint.get("session_peers", [])
    if not isinstance(peers, list):
        return []
    return [str(peer) for peer in peers if str(peer)]


def unique_slugs(slugs: Any) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for slug in slugs:
        if slug in seen:
            continue
        seen.add(slug)
        ordered.append(slug)
    return ordered


def related_open_items(project: Project, hint: dict[str, Any]) -> list[str]:
    items = hint_open_items(hint)
    return [item for item in items if text_mentions_project(item, project)]


def text_mentions_project(text: str, project: Project) -> bool:
    normalized_text = normalize(text)
    candidates = [project.slug, *project.keywords]
    if project.parent:
        candidates.append(project.parent)
    return any(normalize(candidate) and normalize(candidate) in normalized_text for candidate in candidates)


def related_pickup_relation(
    project: Project,
    slug: str,
    projects: list[Project],
    hint: dict[str, Any],
) -> str:
    if slug == project.parent:
        return "parent"
    if any(child.slug == slug and child.parent == project.slug for child in projects):
        return "child"
    if slug in session_peers(hint):
        return "direct_peer"
    return "reverse_peer"


def codex_hygiene_payload(paths: Paths, args: argparse.Namespace) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    threshold_days = max(0, int(args.archive_older_than_days))
    top_n = max(1, int(args.top))
    sessions_dir = paths.codex_dir / "sessions"
    logs_dir = paths.codex_dir / "logs"
    payload = {
        "schema_version": VERSION,
        "command": "codex-hygiene",
        "mode": "fast",
        "read_only": True,
        "generated_at": now.isoformat(),
        "policy": {
            "mutates": False,
            "archive_older_than_days": threshold_days,
            "apply_allowed": False,
            "apply_blockers": [],
            "required_before_apply": [
                "close Codex Desktop and Codex CLI/MCP writers",
                "create handoff docs or mark candidate sessions disposable",
                "back up state before any move/archive/rotate/prune action",
                "verify config and local state after any future apply",
            ],
        },
        "paths": {
            "codex_dir": str(paths.codex_dir),
            "sessions_dir": str(sessions_dir),
            "logs_dir": str(logs_dir),
            "app_support": str(paths.codex_app_support),
            "app_cache": str(paths.codex_cache),
        },
        "processes": codex_process_snapshot(),
        "codex_cli_state": {
            "codex_dir": path_report(paths.codex_dir, top_n),
            "sessions": session_report(sessions_dir, now, threshold_days, top_n),
            "logs": path_report(logs_dir, top_n),
            "log_files": codex_log_files_report(paths.codex_dir, top_n),
            "archived_sessions": path_report(paths.codex_dir / "archived_sessions", top_n),
            "archived_worktrees": path_report(paths.codex_dir / "archived_worktrees", top_n),
            "archived_logs": path_report(paths.codex_dir / "archived_logs", top_n),
            "worktree_candidates": worktree_candidates(paths.codex_dir, now, threshold_days, top_n),
        },
        "codex_app_state": {
            "application_support": path_report(paths.codex_app_support, top_n),
            "cache": path_report(paths.codex_cache, top_n),
        },
        "config": codex_config_report(paths.codex_dir / "config.toml"),
    }
    if payload["processes"]["codex_running"]:
        payload["policy"]["apply_blockers"].append("Codex process is running")
    add_codex_hygiene_classifications(payload)
    validate_codex_hygiene_payload(payload)
    return payload


def operational_index_payload(
    paths: Paths,
    project: Project,
    args: argparse.Namespace,
    projects: list[Project],
) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    top_n = max(1, int(args.top))
    hint = load_pickup(paths, project.slug)
    open_items = hint_open_items(hint)
    git = git_snapshot(project.path)
    focus = focus_payload(paths, project.slug)
    docs_dir = paths.claude_dir / "docs" / "agentic-workflow-os"
    recent_sessions = recent_session_notes(paths.sessions_dir, project.slug, top_n)
    receipts = recent_receipts(docs_dir, top_n)
    artifacts = workflow_artifacts(docs_dir, receipts, top_n)
    warnings = scope_warnings(hint, git, focus)
    promotion_preview = promotion_preview_for_project(paths, projects, project)
    promotion_guidance = promotion_guidance_view(promotion_preview)
    blocked_open_items = promotion_blocked_open_items(open_items, promotion_guidance)
    payload = {
        "schema_version": VERSION,
        "command": "operational-index",
        "display_name": "Agent Briefing Index",
        "legacy_command": "operational-index",
        "preferred_command": "agent-briefing-index",
        "mode": "fast",
        "read_only": True,
        "generated_at": now.isoformat(),
        "policy": {
            "mutates": False,
            "auto_calls_advisors": False,
            "runtime_control": False,
            "canonical_source": False,
            "non_goals": [
                "mutate files",
                "start or stop processes",
                "run hooks",
                "change MCP allowlists",
                "change secrets, auth, or trust config",
                "auto-call source advisors",
            ],
        },
        "project": project_block(project),
        "views": {
            "now": now_view(project, hint, focus, git, promotion_guidance),
            "effort_check": effort_check_view(hint),
            "advisor_check": advisor_check_view(
                project,
                docs_dir,
                hint=hint,
                topic_context=str(getattr(args, "topic", "")),
            ),
            "promotion_preview": promotion_preview,
            "promotion_guidance": promotion_guidance,
            "blocked": blocked_view(blocked_open_items, warnings, git, focus),
            "recent_decisions": recent_decisions_view(hint, receipts, recent_sessions, top_n),
            "loop_health": loop_health_view(hint, focus, git, warnings),
            "artifacts": artifacts,
        },
        "sources": {
            "registry": str(paths.registry),
            "focus": str(paths.focus),
            "pickup_hint": str(pickup_path(paths, project.slug)),
            "sessions_dir": str(paths.sessions_dir),
            "docs_dir": str(docs_dir),
        },
    }
    validate_operational_index_payload(payload)
    return payload


def workflow_start_payload(paths: Paths, project: Project, args: argparse.Namespace) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    workflow_id = workflow_id_for(now, project.slug)
    instance = {
        "schema_version": VERSION,
        "object_type": "workflow_instance",
        "workflow_id": workflow_id,
        "project": project_block(project),
        "lane": str(args.lane),
        "status": "active",
        "owner": str(args.owner),
        "created_at": now.isoformat(),
        "updated_at": now.isoformat(),
        "revision": 1,
        "goal": str(args.goal),
        "phase_boundary": str(args.phase_boundary),
        "definition_of_done": str(args.definition_of_done),
        "active_step": "",
        "next_action": str(args.next_action),
        "blocker": "",
        "scope": {
            "allowed_surface": [str(item) for item in args.allowed_surface],
            "forbidden_surface": [str(item) for item in args.forbidden_surface],
            "mutation_policy": "manual-state",
            "approval_required_for": [
                "scope expansion",
                "automatic advisor calls",
                "agent dispatch",
                "runtime/process control",
                "hooks or MCP allowlist changes",
                "secrets, auth, or trust config changes",
            ],
        },
        "advisors": {
            "candidates": [str(item) for item in args.advisor_candidate],
            "consults": [],
            "skips": [],
            "policy": "manual consults only; no automatic advisor calls",
        },
        "evidence": {
            "git": git_snapshot(project.path),
            "runtime_state": "out of scope unless explicitly added by checkpoint",
        },
        "board": [],
        "events": [
            {
                "revision": 1,
                "timestamp": now.isoformat(),
                "event": "workflow instance started",
                "owner": str(args.owner),
            }
        ],
        "receipts": [],
        "open_items": [],
        "policy": {
            "manual_state_only": True,
            "orchestrates": False,
            "spawns_agents": False,
            "auto_calls_advisors": False,
            "runtime_control": False,
        },
    }
    payload = {
        "schema_version": VERSION,
        "command": "workflow",
        "action": "start",
        "mode": "fast",
        "dry_run": bool(args.dry_run),
        "writes": {"instance": str(workflow_instance_path(paths, workflow_id))},
        "instance": instance,
    }
    validate_workflow_payload(payload)
    return payload


def workflow_status_payload(paths: Paths, args: argparse.Namespace) -> dict[str, Any]:
    instance = load_workflow_instance(paths, args.workflow_id)
    payload = {
        "schema_version": VERSION,
        "command": "workflow",
        "action": "status",
        "mode": "fast",
        "read_only": True,
        "instance": instance,
    }
    validate_workflow_payload(payload)
    return payload


def workflow_list_payload(
    paths: Paths,
    projects: list[Project],
    args: argparse.Namespace,
) -> dict[str, Any]:
    project_slug = ""
    if args.project:
        project_slug = resolve_project(args.project, projects).slug
    instances = load_workflow_instances(paths)
    if project_slug:
        instances = [item for item in instances if item.get("project", {}).get("slug") == project_slug]
    if args.status:
        instances = [item for item in instances if item.get("status") == args.status]
    instances = sorted(instances, key=lambda item: str(item.get("updated_at") or ""), reverse=True)
    top_n = max(1, int(args.top))
    payload = {
        "schema_version": VERSION,
        "command": "workflow",
        "action": "list",
        "mode": "fast",
        "read_only": True,
        "filters": {
            "project": project_slug,
            "status": str(args.status or ""),
            "top": top_n,
        },
        "count": len(instances),
        "instances": [workflow_summary(item) for item in instances[:top_n]],
        "sources": {"workflow_instances_dir": str(paths.workflow_instances_dir)},
    }
    validate_workflow_list_payload(payload)
    return payload


def workflow_checkpoint_payload(paths: Paths, args: argparse.Namespace) -> dict[str, Any]:
    previous = load_workflow_instance(paths, args.workflow_id)
    now = datetime.now(timezone.utc)
    instance = dict(previous)
    revision = int(instance.get("revision") or 0) + 1
    instance["revision"] = revision
    instance["updated_at"] = now.isoformat()
    if args.status is not None:
        instance["status"] = str(args.status)
    if args.owner is not None:
        instance["owner"] = str(args.owner)
    if args.active_step is not None:
        instance["active_step"] = str(args.active_step)
    if args.next_action is not None:
        instance["next_action"] = str(args.next_action)
    if args.blocker is not None:
        instance["blocker"] = str(args.blocker)
    receipts = list(dict.fromkeys(str(item) for item in instance.get("receipts") or []))
    if args.receipt:
        if str(args.receipt) not in receipts:
            receipts.append(str(args.receipt))
    instance["receipts"] = receipts
    project_path = Path(str(instance.get("project", {}).get("path") or ".")).expanduser()
    evidence = dict(instance.get("evidence") or {})
    evidence["git"] = git_snapshot(project_path)
    instance["evidence"] = evidence
    events = list(instance.get("events") or [])
    events.append(
        {
            "revision": revision,
            "timestamp": now.isoformat(),
            "event": str(args.event),
            "owner": str(instance.get("owner") or ""),
            "status": str(instance.get("status") or ""),
        }
    )
    instance["events"] = events
    payload = {
        "schema_version": VERSION,
        "command": "workflow",
        "action": "checkpoint",
        "mode": "fast",
        "dry_run": bool(args.dry_run),
        "writes": {"instance": str(workflow_instance_path(paths, str(instance["workflow_id"])))},
        "instance": instance,
    }
    validate_workflow_payload(payload)
    return payload


def workflow_id_for(now: datetime, slug: str) -> str:
    return f"{now.strftime('%Y%m%d%H%M%S')}-{normalize(slug)[:32]}"


def workflow_instance_path(paths: Paths, workflow_id: str) -> Path:
    safe_id = "".join(char for char in workflow_id if char.isalnum() or char in {"-", "_"})
    if not safe_id:
        raise HarnessWorkflowError("workflow_id is required")
    return paths.workflow_instances_dir / f"{safe_id}.json"


def load_workflow_instance(paths: Paths, workflow_id: str) -> dict[str, Any]:
    path = workflow_instance_path(paths, workflow_id)
    instance = read_json(path)
    validate_workflow_instance(instance)
    return instance


def load_workflow_instances(paths: Paths) -> list[dict[str, Any]]:
    if not paths.workflow_instances_dir.exists():
        return []
    instances = []
    try:
        paths_list = sorted(paths.workflow_instances_dir.glob("*.json"))
    except OSError:
        return []
    for path in paths_list:
        try:
            instance = read_json(path)
            validate_workflow_instance(instance)
        except HarnessWorkflowError:
            continue
        instances.append(instance)
    return instances


def write_workflow_instance(paths: Paths, payload: dict[str, Any]) -> None:
    instance = payload["instance"]
    paths.workflow_instances_dir.mkdir(parents=True, exist_ok=True)
    path = workflow_instance_path(paths, str(instance["workflow_id"]))
    path.write_text(json.dumps(instance, indent=2, sort_keys=False) + "\n")


def workflow_summary(instance: dict[str, Any]) -> dict[str, Any]:
    return {
        "workflow_id": instance.get("workflow_id", ""),
        "project": instance.get("project", {}),
        "lane": instance.get("lane", ""),
        "status": instance.get("status", ""),
        "owner": instance.get("owner", ""),
        "goal": instance.get("goal", ""),
        "next_action": instance.get("next_action", ""),
        "blocker": instance.get("blocker", ""),
        "updated_at": instance.get("updated_at", ""),
        "revision": instance.get("revision", 0),
    }


def validate_workflow_payload(payload: dict[str, Any]) -> None:
    require_keys(payload, ["schema_version", "command", "action", "mode", "instance"])
    if payload["command"] != "workflow" or payload["mode"] != "fast":
        raise HarnessWorkflowError("workflow payload command/mode mismatch")
    validate_workflow_instance(payload["instance"])


def validate_workflow_list_payload(payload: dict[str, Any]) -> None:
    require_keys(payload, ["schema_version", "command", "action", "mode", "instances"])
    if payload["command"] != "workflow" or payload["action"] != "list":
        raise HarnessWorkflowError("workflow list payload command/action mismatch")
    if not isinstance(payload["instances"], list):
        raise HarnessWorkflowError("workflow list instances must be a list")


def validate_workflow_instance(instance: dict[str, Any]) -> None:
    require_keys(
        instance,
        [
            "schema_version",
            "object_type",
            "workflow_id",
            "project",
            "lane",
            "status",
            "owner",
            "goal",
            "revision",
            "events",
            "policy",
        ],
    )
    if instance["object_type"] != "workflow_instance":
        raise HarnessWorkflowError("workflow instance object_type mismatch")
    require_project(instance["project"])
    if not str(instance["workflow_id"]).strip():
        raise HarnessWorkflowError("workflow instance workflow_id is required")
    if not str(instance["goal"]).strip():
        raise HarnessWorkflowError("workflow instance goal is required")
    if instance["status"] not in {"planned", "active", "blocked", "checkpointed", "completed", "abandoned"}:
        raise HarnessWorkflowError(f"unsupported workflow status: {instance['status']}")
    if not isinstance(instance["events"], list):
        raise HarnessWorkflowError("workflow instance events must be a list")
    policy = instance["policy"]
    if policy.get("orchestrates") is not False:
        raise HarnessWorkflowError("workflow instance must not orchestrate in v0")
    if policy.get("spawns_agents") is not False:
        raise HarnessWorkflowError("workflow instance must not spawn agents in v0")
    if policy.get("auto_calls_advisors") is not False:
        raise HarnessWorkflowError("workflow instance must not auto-call advisors in v0")


def emit_workflow(payload: dict[str, Any], output_format: str = "json") -> None:
    if output_format == "text":
        print(render_workflow_text(payload), end="")
        return
    emit(payload)


def render_workflow_text(payload: dict[str, Any]) -> str:
    if payload.get("action") == "list":
        lines = ["Workflow Instances", f"Count: {payload.get('count', 0)}", ""]
        for item in payload.get("instances", []):
            blocker = f"; blocker: {item['blocker']}" if item.get("blocker") else ""
            lines.append(
                f"- {item['workflow_id']} [{item['status']}] {item['project'].get('slug', '')}: "
                f"{item['goal']} (owner: {item['owner']}; next: {item['next_action'] or 'none'}{blocker})"
            )
        if not payload.get("instances"):
            lines.append("- None")
        return "\n".join(lines) + "\n"
    instance = payload["instance"]
    blocker = instance.get("blocker") or "None"
    lines = [
        "Workflow Instance",
        f"ID: {instance['workflow_id']}",
        f"Project: {instance['project']['slug']} ({instance['project']['path']})",
        f"Lane: {instance['lane']}",
        f"Status: {instance['status']}",
        f"Owner: {instance['owner']}",
        f"Revision: {instance['revision']}",
        f"Goal: {instance['goal']}",
        f"Next action: {instance.get('next_action') or 'None'}",
        f"Blocker: {blocker}",
        "",
        "Policy:",
        "- manual state only",
        "- no orchestration",
        "- no automatic advisor calls",
        "- no runtime control",
        "",
        "Recent Events:",
    ]
    events = list(instance.get("events") or [])[-5:]
    if not events:
        lines.append("- None")
    for event in events:
        lines.append(f"- r{event.get('revision')}: {event.get('event')} ({event.get('timestamp')})")
    return "\n".join(lines) + "\n"


def now_view(
    project: Project,
    hint: dict[str, Any] | None,
    focus: dict[str, Any],
    git: dict[str, Any],
    promotion_guidance: dict[str, Any] | None = None,
) -> dict[str, Any]:
    next_action = str((hint or {}).get("next_step") or "no hint on file")
    guided_next_action = str((promotion_guidance or {}).get("next_step_item") or "").strip()
    if guided_next_action:
        next_action = guided_next_action
    return {
        "active_projects": focus.get("active_projects", []),
        "active_status": focus.get("active_status", ""),
        "active_project": focus.get("active_project"),
        "project": {
            "slug": project.slug,
            "summary": str((hint or {}).get("summary") or ""),
            "next_action": next_action,
            "branch": str(git.get("branch") or ""),
            "dirty": bool(git.get("dirty")),
        },
    }


def effort_check_view(hint: dict[str, Any] | None) -> dict[str, Any]:
    next_step = str((hint or {}).get("next_step") or "").strip()
    raw_hint = (hint or {}).get("effort_hint")
    effort_hint = raw_hint if isinstance(raw_hint, dict) else {}
    suggested = str(effort_hint.get("next_step_suggested_effort") or "").strip()
    reason = str(effort_hint.get("reason") or "").strip()
    raw_flags = effort_hint.get("escalate_if", [])
    escalation_flags = [
        str(item).strip()
        for item in raw_flags
        if str(item).strip()
    ] if isinstance(raw_flags, list) else []
    available = bool(next_step and suggested)
    return {
        "available": available,
        "visible_next_step": bool(next_step),
        "next_step": next_step,
        "suggested_effort": suggested if available else "",
        "reason": reason if available else "",
        "escalation_flags": escalation_flags if available else [],
        "runtime_effect": "advisory_only",
        "source": "pickup" if available else "none",
        "last_session_pattern": str(effort_hint.get("last_session_pattern") or "").strip() if available else "",
    }


def promotion_preview_view(paths: Paths, projects: list[Project]) -> dict[str, Any]:
    # CROSS-REPO SEAM (deliberate, documented exception):
    # This .claude-owned kernel reaches into the agent-workbench repo to render
    # promotion guidance -- it resolves the agent-workbench path via the registry
    # and shells out to <workbench>/bin/promotion-scout against the ledger at
    # <workbench>/manifests/workflow-features.json. The dependency is READ-ONLY
    # and FAILS SOFT: a missing project, missing binary, missing ledger, or a
    # failed/timed-out subprocess all return base with `available: False` and an
    # `unavailable_reason` -- never an exception. The ledger and promotion-scout
    # ABI are owned by agent-workbench; this kernel only consumes them. Migration
    # of this kernel into agent-workbench was considered and rejected (it is the
    # harness continuity kernel for every project, not just workflow-os).
    # See agent-workbench docs/planning/architecture.md -> Integration Points and
    # the "No runtime dependency (one documented exception)" key constraint.
    base = {
        "available": False,
        "mode": "recommend_only",
        "source": "promotion_scout",
        "autonomy_rung": "Recommend",
        "auto_executes": False,
        "mutates": False,
        "summary": {},
        "candidates": [],
        "full_report_command": "",
        "warnings": [],
        "unavailable_reason": "",
    }
    try:
        workbench = resolve_project("agent-workbench", projects)
    except HarnessWorkflowError as exc:
        return {**base, "unavailable_reason": str(exc)}

    scout = workbench.path / "bin" / "promotion-scout"
    ledger = workbench.path / "manifests" / "workflow-features.json"
    full_report_command = (
        f"cd {workbench.path} && ./bin/promotion-scout --limit 8 --evidence-limit 3"
    )
    if not scout.exists():
        return {
            **base,
            "full_report_command": full_report_command,
            "unavailable_reason": f"promotion-scout command missing: {scout}",
        }
    if not ledger.exists():
        return {
            **base,
            "full_report_command": full_report_command,
            "unavailable_reason": f"workflow feature ledger missing: {ledger}",
        }

    command = [
        str(scout),
        "--ledger",
        str(ledger),
        "--home",
        str(paths.home),
        "--json",
        "--limit",
        "8",
        "--evidence-limit",
        "1",
    ]
    try:
        completed = subprocess.run(
            command,
            cwd=str(workbench.path),
            check=False,
            text=True,
            capture_output=True,
            timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {
            **base,
            "full_report_command": full_report_command,
            "unavailable_reason": f"promotion-scout unavailable: {exc}",
        }

    if completed.returncode != 0:
        error = completed.stderr.strip() or completed.stdout.strip() or "unknown error"
        return {
            **base,
            "full_report_command": full_report_command,
            "unavailable_reason": f"promotion-scout exited {completed.returncode}: {error}",
        }
    try:
        report = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        return {
            **base,
            "full_report_command": full_report_command,
            "unavailable_reason": f"promotion-scout returned invalid JSON: {exc}",
        }

    raw_features = report.get("features")
    features = raw_features if isinstance(raw_features, list) else []
    actionable = [
        feature for feature in features if promotion_preview_actionable(feature)
    ]
    candidates = [
        promotion_preview_candidate(feature)
        for feature in sorted(actionable, key=promotion_preview_sort_key)[:1]
    ]
    warnings = promotion_preview_warnings(features)
    return {
        **base,
        "available": True,
        "summary": report.get("summary") if isinstance(report.get("summary"), dict) else {},
        "candidates": candidates,
        "full_report_command": full_report_command,
        "warnings": warnings,
        "unavailable_reason": "",
    }


def promotion_preview_for_project(
    paths: Paths,
    projects: list[Project],
    project: Project,
) -> dict[str, Any]:
    if project.slug not in {"agentic-workflow-os", "ai-harnesses", "agent-workbench"}:
        return {
            "available": False,
            "mode": "recommend_only",
            "source": "promotion_scout",
            "autonomy_rung": "Recommend",
            "auto_executes": False,
            "mutates": False,
            "summary": {},
            "candidates": [],
            "full_report_command": "",
            "warnings": [],
            "unavailable_reason": "promotion guidance is scoped to workflow-os harness projects",
        }
    return promotion_preview_view(paths, projects)


def promotion_guidance_view(view: dict[str, Any]) -> dict[str, Any]:
    base = {
        "available": False,
        "source": str(view.get("source") or "promotion_scout") if view else "promotion_scout",
        "candidate": {},
        "next_step_item": "",
        "blocker_item": "",
    }
    if not view or not view.get("available"):
        return base
    candidates = view.get("candidates") if isinstance(view.get("candidates"), list) else []
    if not candidates:
        return base
    candidate = candidates[0] if isinstance(candidates[0], dict) else {}
    feature_id = str(candidate.get("feature_id") or "").strip()
    next_rung = str(candidate.get("next_rung") or "").strip()
    approval = str(candidate.get("approval_class") or "").strip()
    current = str(candidate.get("current_state") or "").strip()
    recommended = str(candidate.get("recommended_state") or "").strip()
    blocker = str(candidate.get("blocker") or "").strip()
    if not feature_id or not next_rung:
        return base
    next_step_item = (
        f"Promotion guidance: scope first {next_rung}-rung pilot for `{feature_id}` "
        f"({current} -> {recommended}); approval {approval}."
    )
    blocker_item = ""
    if blocker:
        blocker_item = f"Promotion blocker: `{feature_id}` requires {approval}; {blocker}."
    return {
        **base,
        "available": True,
        "candidate": candidate,
        "next_step_item": next_step_item,
        "blocker_item": blocker_item,
    }


def promotion_ranked_open_items(
    open_items: list[str],
    promotion_guidance: dict[str, Any],
) -> list[str]:
    guided = str(promotion_guidance.get("next_step_item") or "").strip()
    return unique_non_empty([guided, *open_items])


def promotion_blocked_open_items(
    open_items: list[str],
    promotion_guidance: dict[str, Any],
) -> list[str]:
    blocked = str(promotion_guidance.get("blocker_item") or "").strip()
    return unique_non_empty([blocked, *open_items])


def promotion_current_blocker(
    open_items: list[str],
    promotion_guidance: dict[str, Any],
) -> str:
    existing = current_blocker(open_items)
    promoted = str(promotion_guidance.get("blocker_item") or "").strip()
    if existing and promoted:
        return f"{existing} | {promoted}"
    return existing or promoted


def unique_non_empty(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        value = str(item).strip()
        if not value or value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result


def promotion_preview_actionable(feature: Any) -> bool:
    if not isinstance(feature, dict):
        return False
    return str(feature.get("recommended_state") or "") in {
        "promotion_candidate",
        "needs_scoped_goal",
        "downgrade_candidate",
        "blocked",
    }


def promotion_preview_sort_key(feature: dict[str, Any]) -> tuple[int, int, int, int, str]:
    state_rank = {
        "promotion_candidate": 0,
        "needs_scoped_goal": 1,
        "downgrade_candidate": 2,
        "blocked": 3,
    }
    current_rank = {
        "manual_experiment": 0,
        "idea": 1,
        "promotion_candidate": 2,
        "default_surfaced": 3,
    }
    recommended = str(feature.get("recommended_state") or "")
    current = str(feature.get("state") or "")
    warnings = feature.get("non_portable_configured_sources")
    warning_rank = 1 if isinstance(warnings, list) and warnings else 0
    try:
        evidence_count = int(feature.get("evidence_count") or 0)
    except (TypeError, ValueError):
        evidence_count = 0
    try:
        receipt_count = int(feature.get("receipt_count") or 0)
    except (TypeError, ValueError):
        receipt_count = 0
    return (
        current_rank.get(current, 99),
        state_rank.get(recommended, 99),
        warning_rank,
        -receipt_count,
        f"{-evidence_count}:{feature.get('feature_id') or ''}",
    )


def promotion_preview_candidate(feature: dict[str, Any]) -> dict[str, Any]:
    recommended_state = str(feature.get("recommended_state") or "")
    return {
        "feature_id": str(feature.get("feature_id") or ""),
        "current_state": str(feature.get("state") or ""),
        "recommended_state": recommended_state,
        "risk_tier": str(feature.get("risk_tier") or ""),
        "action_class": "Recommend",
        "next_rung": promotion_preview_next_rung(recommended_state),
        "approval_class": promotion_preview_approval_class(recommended_state),
        "rationale": str(feature.get("recommended_action") or ""),
        "blocker": promotion_preview_blocker(feature),
        "evidence_count": feature.get("evidence_count", 0),
        "receipt_count": feature.get("receipt_count", 0),
    }


def promotion_preview_next_rung(recommended_state: str) -> str:
    if recommended_state in {"promotion_candidate", "needs_scoped_goal", "downgrade_candidate"}:
        return "Ask"
    if recommended_state == "blocked":
        return "Ask"
    return "Observe"


def promotion_preview_approval_class(recommended_state: str) -> str:
    if recommended_state == "promotion_candidate":
        return "goal_brief_required_before_action"
    if recommended_state == "needs_scoped_goal":
        return "scoped_goal_required"
    if recommended_state == "downgrade_candidate":
        return "review_before_downgrade"
    if recommended_state == "blocked":
        return "separate_explicit_approval_required"
    return "observe_only"


def promotion_preview_blocker(feature: dict[str, Any]) -> str:
    warnings = feature.get("non_portable_configured_sources")
    if isinstance(warnings, list) and warnings:
        return "configured source warnings must be resolved before action"
    recommended_state = str(feature.get("recommended_state") or "")
    if recommended_state == "promotion_candidate":
        return "automatic writes are out of scope; create a Goal Brief before action"
    if recommended_state == "needs_scoped_goal":
        return "implementation requires a scoped goal"
    if recommended_state == "downgrade_candidate":
        return "review stale or noisy evidence before downgrade"
    if recommended_state == "blocked":
        return "hard-stop policy requires separate explicit approval"
    return ""


def promotion_preview_warnings(features: list[Any]) -> list[str]:
    warnings: list[str] = []
    for feature in features:
        if not isinstance(feature, dict):
            continue
        sources = feature.get("non_portable_configured_sources")
        if not isinstance(sources, list) or not sources:
            continue
        feature_id = str(feature.get("feature_id") or "unknown")
        warnings.append(f"{feature_id}: configured source warnings")
    return warnings


def advisor_definitions() -> list[dict[str, str]]:
    return [
        {
            "id": "nate-intel",
            "stage": "manual",
            "use_when": "agent workflow, Open Brain, browser automation, source-advisor, harness-routing questions",
            "command": 'nate-intel advise "<question>"',
        },
        {
            "id": "globalflows",
            "stage": "manual",
            "use_when": "market-regime, portfolio framing, macro/ticker conflict, watchlist comparison",
            "command": 'globalflows_intel.py advise "<question>"  # configure path for your own advisor (optional, Tier B)',
        },
        {
            "id": "alea",
            "stage": "manual",
            "use_when": "Alea-mentioned tickers, stock/watchlist review, source-thesis, play-eligibility questions",
            "command": 'alea_intel.py advise "<stock/watchlist question>"  # configure path for your own advisor (optional, Tier B)',
        },
    ]


def advisor_rules() -> dict[str, dict[str, list[str]]]:
    return {
        "nate-intel": {
            "strong": [
                "agent workflow",
                "open brain",
                "browser automation",
                "source-advisor",
                "source advisor",
                "harness-routing",
                "harness routing",
                "agent harness",
                "workflow routing",
                "context portability",
                "model-routing",
                "model routing",
                "memory feedback",
                "advisor routing",
                "agent-workbench",
                "$intro",
                "/goal",
                "$outro",
            ],
            "project": ["agent", "harness", "workflow", "open brain", "codex", "claude"],
        },
        "globalflows": {
            "strong": ["globalflows", "market-regime", "market regime", "portfolio", "macro", "ticker conflict"],
            "project": ["market", "portfolio", "macro", "watchlist"],
        },
        "alea": {
            "strong": ["alea", "alea-mentioned", "stock", "ticker", "watchlist", "play-eligibility", "play eligibility"],
            "project": ["stock", "ticker", "watchlist", "play"],
        },
    }


def advisor_check_view(
    project: Project,
    docs_dir: Path,
    hint: dict[str, Any] | None = None,
    topic_context: str = "",
) -> dict[str, Any]:
    advisors = advisor_definitions()
    return {
        "required": True,
        "mode": "surface_decision_only",
        "auto_executes": False,
        "project": project.slug,
        "operating_loop": str(docs_dir / "manual-advisor-operating-loop.md"),
        "registry": str(docs_dir / "advisor-registry.md"),
        "decision_required": "consult, skip, or defer",
        "record_in": "Evidence Pack, session receipt, or outro handoff when material",
        "advisors": advisors,
        "ranked_candidates": ranked_advisor_candidates(project, advisors, hint, topic_context),
        "capture_fields": [
            "advisor",
            "decision",
            "question",
            "claims_used",
            "evidence_anchors",
            "coverage_gaps",
            "downstream_policy",
            "effect_on_session",
        ],
        "hard_stops": [
            "automatic advisor execution",
            "hooks or MCP allowlist changes",
            "secrets, auth, or trust config changes",
            "runtime process control",
            "dashboard, portfolio, play, or trade mutation",
        ],
    }


def ranked_advisor_candidates(
    project: Project,
    advisors: list[dict[str, str]],
    hint: dict[str, Any] | None,
    topic_context: str,
) -> list[dict[str, Any]]:
    strong_text = advisor_strong_text(hint, topic_context)
    project_text = " ".join([project.slug, project.initiative, *project.keywords]).lower()
    ranked = [rank_advisor(advisor, strong_text, project_text) for advisor in advisors]
    ordered = sorted(ranked, key=lambda item: (-int(item["score"]), item["id"]))
    return [{**item, "rank": index + 1} for index, item in enumerate(ordered)]


def advisor_strong_text(hint: dict[str, Any] | None, topic_context: str) -> str:
    if topic_context.strip():
        return topic_context.lower()
    fields: list[str] = []
    if hint:
        fields.extend([str(hint.get("summary") or ""), str(hint.get("next_step") or "")])
        fields.extend(str(item) for item in hint_open_items(hint))
    return " ".join(fields).lower()


def rank_advisor(advisor: dict[str, str], strong_text: str, project_text: str) -> dict[str, Any]:
    rules = advisor_rules().get(advisor["id"], {"strong": [], "project": []})
    strong_matches = matched_terms(strong_text, rules["strong"])
    project_matches = matched_terms(project_text, rules["project"])
    score = (2 * len(strong_matches)) + len(project_matches)
    decision = advisor_decision(score, bool(strong_matches))
    return {
        "id": advisor["id"],
        "stage": advisor["stage"],
        "rank": 0,
        "decision": decision,
        "confidence": advisor_confidence(score, decision),
        "score": score,
        "matched_terms": sorted(set(strong_matches + project_matches)),
        "reason": advisor_reason(advisor["id"], decision, strong_matches, project_matches),
        "command": advisor["command"],
    }


def matched_terms(text: str, terms: list[str]) -> list[str]:
    return [term for term in terms if term in text]


def advisor_decision(score: int, has_strong_match: bool) -> str:
    if has_strong_match and score >= 2:
        return "consult"
    if score > 0:
        return "defer"
    return "skip"


def advisor_confidence(score: int, decision: str) -> float:
    if decision == "consult":
        return min(0.95, 0.76 + (score * 0.03))
    if decision == "defer":
        return min(0.72, 0.52 + (score * 0.04))
    return 0.9


def advisor_reason(
    advisor_id: str,
    decision: str,
    strong_matches: list[str],
    project_matches: list[str],
) -> str:
    matches = sorted(set(strong_matches + project_matches))
    if decision == "consult":
        return f"{advisor_id} matches current topic terms: {', '.join(matches)}."
    if decision == "defer":
        return f"{advisor_id} matches project context only; consult manually if it can change this phase."
    return f"{advisor_id} does not match the current topic or project context."


def blocked_view(
    open_items: list[str],
    warnings: list[str],
    git: dict[str, Any],
    focus: dict[str, Any],
) -> dict[str, Any]:
    blockers = [
        {
            "kind": "open_item",
            "severity": "blocker",
            "summary": item,
        }
        for item in open_items
        if is_blocking_open_item(item)
    ]
    decisions = [
        {
            "kind": "open_item",
            "severity": "decision",
            "summary": item,
        }
        for item in open_items
        if is_decision_open_item(item) and not is_blocking_open_item(item)
    ]
    attention = [{"kind": "scope_warning", "severity": "warning", "summary": item} for item in warnings]
    attention.extend(decisions)
    if git.get("dirty"):
        attention.append(
            {
                "kind": "git_dirty",
                "severity": "warning",
                "summary": "repo has uncommitted changes",
                "files": git.get("status", []),
            }
        )
    if focus.get("valid") is False:
        attention.append(
            {
                "kind": "focus_invalid",
                "severity": "warning",
                "summary": "focus state is invalid",
                "warnings": focus.get("warnings", []),
            }
        )
    return {
        "blocked": bool(blockers),
        "blockers": blockers,
        "attention": attention,
    }


def is_blocking_open_item(item: str) -> bool:
    lowered = item.lower()
    return any(term in lowered for term in ("blocker", "blocked", "blocking", "cannot proceed", "stuck"))


def is_decision_open_item(item: str) -> bool:
    lowered = item.lower()
    return any(term in lowered for term in ("decide", "decision", "confirm", "choose"))


def recent_decisions_view(
    hint: dict[str, Any] | None,
    receipts: list[dict[str, Any]],
    sessions: list[dict[str, Any]],
    top_n: int,
) -> list[dict[str, Any]]:
    decisions = []
    if hint:
        decisions.append(
            {
                "kind": "pickup",
                "date": str(hint.get("date") or ""),
                "summary": str(hint.get("summary") or ""),
                "evidence": str(hint.get("session_file") or ""),
                "next_action": str(hint.get("next_step") or ""),
            }
        )
    decisions.extend(
        {
            "kind": "receipt",
            "date": str(item.get("created") or item.get("date") or item.get("modified_at") or ""),
            "summary": str(item.get("title") or Path(str(item.get("path"))).name),
            "evidence": str(item.get("path") or ""),
            "status": str(item.get("status") or ""),
        }
        for item in receipts
    )
    decisions.extend(
        {
            "kind": "session",
            "date": str(item.get("modified_at") or ""),
            "summary": str(item.get("title") or Path(str(item.get("path"))).name),
            "evidence": str(item.get("path") or ""),
        }
        for item in sessions
    )
    return decisions[:top_n]


def loop_health_view(
    hint: dict[str, Any] | None,
    focus: dict[str, Any],
    git: dict[str, Any],
    warnings: list[str],
) -> dict[str, Any]:
    return {
        "pickup_available": hint is not None,
        "focus_available": bool(focus.get("available")),
        "focus_valid": bool(focus.get("valid")),
        "git_available": bool(git.get("available")),
        "git_branch": str(git.get("branch") or ""),
        "git_dirty": bool(git.get("dirty")),
        "git_status": git.get("status", []),
        "stash_count": git.get("stash_count"),
        "ahead": git.get("ahead"),
        "warnings": warnings,
    }


def workflow_artifacts(docs_dir: Path, receipts: list[dict[str, Any]], top_n: int) -> list[dict[str, Any]]:
    names = [
        ("NORTH_STAR.md", "north-star framing"),
        ("advisor-registry.md", "source advisor consult rules"),
        ("useful-enough-gate.md", "advisor graduation gate"),
        ("workflow-contract.md", "session boundary contract"),
        ("workflow-instance.md", "manual workflow state contract"),
        ("work-primitives.md", "agent-native action semantics"),
        ("evidence-pack.md", "session evidence schema"),
        ("manual-advisor-operating-loop.md", "default advisor consult/skip/defer loop"),
        ("operational-index.md", "read-only agent briefing specification"),
        ("advisor-launch-playbook.md", "source advisor launch path"),
        ("task-breakdown.md", "phase and open-work tracker"),
    ]
    artifacts = []
    for filename, reason in names:
        path = docs_dir / filename
        meta = markdown_frontmatter(path)
        artifacts.append(
            {
                "kind": "doc",
                "path": str(path),
                "exists": path.exists(),
                "title": meta.get("title", filename),
                "status": meta.get("status", ""),
                "why": reason,
            }
        )
    for receipt in receipts[:top_n]:
        item = dict(receipt)
        item["kind"] = "receipt"
        item["why"] = "durable completion evidence"
        artifacts.append(item)
    return artifacts


def recent_receipts(docs_dir: Path, top_n: int) -> list[dict[str, Any]]:
    if not docs_dir.exists():
        return []
    try:
        paths = [path for path in docs_dir.glob("receipt-*.md") if path.is_file()]
    except OSError:
        return []
    return [markdown_artifact(path) for path in sorted(paths, key=file_mtime, reverse=True)[:top_n]]


def recent_session_notes(sessions_dir: Path, slug: str, top_n: int) -> list[dict[str, Any]]:
    if not sessions_dir.exists():
        return []
    try:
        paths = [path for path in sessions_dir.glob(f"*{slug}*.md") if path.is_file()]
    except OSError:
        return []
    return [markdown_artifact(path) for path in sorted(paths, key=file_mtime, reverse=True)[:top_n]]


def markdown_artifact(path: Path) -> dict[str, Any]:
    meta = markdown_frontmatter(path)
    return {
        "path": str(path),
        "title": meta.get("title") or first_markdown_heading(path) or path.name,
        "created": meta.get("created", ""),
        "date": meta.get("date", ""),
        "status": meta.get("status", ""),
        "modified_at": modified_at(path),
    }


def markdown_frontmatter(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return {}
    if not lines or lines[0].strip() != "---":
        return {}
    meta: dict[str, str] = {}
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        meta[key.strip()] = value.strip().strip('"')
    return meta


def first_markdown_heading(path: Path) -> str:
    try:
        for line in path.read_text().splitlines():
            if line.startswith("# "):
                return line[2:].strip()
    except OSError:
        return ""
    return ""


def file_mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def modified_at(path: Path) -> str:
    timestamp = file_mtime(path)
    if not timestamp:
        return ""
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


def add_codex_hygiene_classifications(payload: dict[str, Any]) -> None:
    codex_running = bool(payload["processes"].get("codex_running"))
    cli = payload["codex_cli_state"]
    app = payload["codex_app_state"]
    labeled: list[dict[str, Any]] = []
    for item in cli["sessions"].get("oldest_candidates", []):
        labeled.append(classify_entry(item, "session_candidate", codex_running))
    for item in cli.get("worktree_candidates", []):
        labeled.append(classify_entry(item, "worktree_candidate", codex_running))
    for item in cli["log_files"].get("largest_files", []):
        labeled.append(classify_entry(item, "log_file", codex_running))
    for item in app["cache"].get("top_entries", []):
        labeled.append(classify_entry(item, "app_cache", codex_running))
    payload["classifications"] = {
        "labels": {
            "blocked-live-state": "Do not touch while Codex writers may be active.",
            "needs-handoff": "Inspect or create a handoff before any future archive decision.",
            "archive-safe-later": "Candidate for a later backed-up archive pass after blockers clear.",
            "safe-to-ignore": "Report-only noise or cache surface; no action needed for continuity.",
        },
        "summary": classification_summary(labeled),
        "candidates": labeled,
    }


def classify_entry(entry: dict[str, Any], kind: str, codex_running: bool) -> dict[str, Any]:
    label, reason = classification_for(entry, kind, codex_running)
    enriched = dict(entry)
    enriched.update({"kind": kind, "classification": label, "classification_reason": reason})
    return enriched


def classification_for(entry: dict[str, Any], kind: str, codex_running: bool) -> tuple[str, str]:
    path = str(entry.get("path") or "")
    name = Path(path).name.lower()
    if codex_running and kind in {"log_file", "worktree_candidate"}:
        return "blocked-live-state", "Codex is running, so live logs/worktrees are not safe archive targets."
    if kind == "session_candidate":
        return "needs-handoff", "Session JSONL may contain recoverable continuity context."
    if kind == "worktree_candidate":
        return "needs-handoff", "Worktree directories require explicit repo-state inspection first."
    if kind == "log_file":
        return "archive-safe-later", "Log/state file can only be considered after backup and writer shutdown."
    if kind == "app_cache":
        if "sparkle" in path.lower() or name.startswith("cache.db"):
            return "safe-to-ignore", "Application cache does not carry project handoff state."
        return "archive-safe-later", "Cache entry is report-only until a backed-up cleanup policy exists."
    return "needs-handoff", "Unknown candidate type requires manual classification."


def classification_summary(entries: list[dict[str, Any]]) -> dict[str, int]:
    labels = ("blocked-live-state", "needs-handoff", "archive-safe-later", "safe-to-ignore")
    summary = {label: 0 for label in labels}
    for entry in entries:
        label = str(entry.get("classification") or "")
        if label in summary:
            summary[label] += 1
    return summary


def path_report(path: Path, top_n: int) -> dict[str, Any]:
    exists = path.exists()
    report = {
        "exists": exists,
        "path": str(path),
        "size_bytes": directory_size(path) if exists else 0,
        "top_entries": top_child_entries(path, top_n) if exists and path.is_dir() else [],
    }
    return report


def directory_size(path: Path) -> int:
    try:
        if path.is_file():
            return path.stat().st_size
        total = 0
        for root, dirs, files in os.walk(path):
            dirs[:] = [item for item in dirs if not Path(root, item).is_symlink()]
            for name in files:
                file_path = Path(root, name)
                if file_path.is_symlink():
                    continue
                try:
                    total += file_path.stat().st_size
                except OSError:
                    continue
        return total
    except OSError:
        return 0


def top_child_entries(path: Path, limit: int) -> list[dict[str, Any]]:
    try:
        entries = list(path.iterdir())
    except OSError:
        return []
    ranked = []
    for entry in entries:
        ranked.append(file_entry(entry, directory_size(entry)))
    return sorted(ranked, key=lambda item: item["size_bytes"], reverse=True)[:limit]


def session_report(path: Path, now: datetime, threshold_days: int, top_n: int) -> dict[str, Any]:
    base = path_report(path, top_n)
    files = file_inventory(path, "*.jsonl", now)
    candidates = [item for item in files if item["age_days"] >= threshold_days]
    base.update(
        {
            "file_count": len(files),
            "archive_candidate_count": len(candidates),
            "largest_files": sorted(files, key=lambda item: item["size_bytes"], reverse=True)[:top_n],
            "oldest_candidates": sorted(candidates, key=lambda item: item["age_days"], reverse=True)[:top_n],
        }
    )
    return base


def codex_log_files_report(codex_dir: Path, top_n: int) -> dict[str, Any]:
    candidates = []
    for pattern in ("logs_2.sqlite*", "log", "log.*"):
        candidates.extend(file_inventory(codex_dir, pattern, datetime.now(timezone.utc)))
    deduped = {item["path"]: item for item in candidates}
    files = sorted(deduped.values(), key=lambda item: item["size_bytes"], reverse=True)
    return {
        "exists": bool(files),
        "path": str(codex_dir),
        "file_count": len(files),
        "size_bytes": sum(int(item["size_bytes"]) for item in files),
        "largest_files": files[:top_n],
    }


def file_inventory(path: Path, pattern: str, now: datetime) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    results = []
    try:
        iterator = path.rglob(pattern)
        for item in iterator:
            if not item.is_file() or item.is_symlink():
                continue
            try:
                stat = item.stat()
            except OSError:
                continue
            results.append(file_entry(item, stat.st_size, now, stat.st_mtime))
    except OSError:
        return []
    return results


def file_entry(path: Path, size_bytes: int, now: datetime | None = None, mtime: float | None = None) -> dict[str, Any]:
    stat_mtime = mtime
    if stat_mtime is None:
        try:
            stat_mtime = path.stat().st_mtime
        except OSError:
            stat_mtime = 0.0
    modified = datetime.fromtimestamp(stat_mtime, timezone.utc) if stat_mtime else None
    entry = {
        "path": str(path),
        "size_bytes": int(size_bytes),
        "modified_at": modified.isoformat() if modified else "",
    }
    if now and modified:
        entry["age_days"] = max(0, int((now - modified).total_seconds() // 86400))
    return entry


def worktree_candidates(codex_dir: Path, now: datetime, threshold_days: int, top_n: int) -> list[dict[str, Any]]:
    candidates = []
    for directory in possible_worktree_dirs(codex_dir):
        if not directory.exists() or not directory.is_dir():
            continue
        try:
            children = list(directory.iterdir())
        except OSError:
            continue
        for child in children:
            if not child.is_dir() or child.is_symlink():
                continue
            try:
                modified = child.stat().st_mtime
            except OSError:
                continue
            entry = file_entry(child, directory_size(child), now, modified)
            if entry.get("age_days", 0) >= threshold_days:
                candidates.append(entry)
    return sorted(candidates, key=lambda item: item["age_days"], reverse=True)[:top_n]


def possible_worktree_dirs(codex_dir: Path) -> list[Path]:
    return [
        codex_dir / "worktrees",
        codex_dir / "workspace",
        codex_dir / "workspaces",
        codex_dir / "tmp" / "worktrees",
    ]


def codex_process_snapshot() -> dict[str, Any]:
    try:
        completed = subprocess.run(
            ["ps", "-axo", "pid=,comm=,args="],
            check=False,
            text=True,
            capture_output=True,
        )
    except OSError as exc:
        return {"available": False, "error": str(exc), "codex_running": False, "count": 0, "items": []}
    if completed.returncode != 0:
        return {
            "available": False,
            "error": completed.stderr.strip(),
            "codex_running": False,
            "count": 0,
            "items": [],
        }
    items = [parse_process_line(line) for line in completed.stdout.splitlines() if is_codex_process(line)]
    return {
        "available": True,
        "error": "",
        "codex_running": bool(items),
        "count": len(items),
        "items": items,
    }


def is_codex_process(line: str) -> bool:
    lowered = line.lower()
    if "harness-workflow.py" in lowered or "codex_companion" in lowered:
        return False
    needles = (
        "/applications/codex.app",
        "com.openai.codex",
        "/.npm-global/bin/codex",
        "@openai/codex",
        "/codex/codex ",
        "/codex/codex",
    )
    return any(needle in lowered for needle in needles)


def parse_process_line(line: str) -> dict[str, str]:
    parts = line.strip().split(None, 2)
    pid = parts[0] if parts else ""
    command = parts[1] if len(parts) > 1 else ""
    args = parts[2] if len(parts) > 2 else ""
    return {"pid": pid, "command": command, "args": args[:240]}


def codex_config_report(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"exists": False, "path": str(path), "size_bytes": 0, "project_blocks": 0, "missing_projects": []}
    try:
        text = path.read_text()
    except OSError as exc:
        return {
            "exists": True,
            "path": str(path),
            "size_bytes": path.stat().st_size if path.exists() else 0,
            "error": str(exc),
            "project_blocks": 0,
            "missing_projects": [],
        }
    project_paths = config_project_paths(text)
    missing = [item for item in project_paths if not Path(item).exists()]
    return {
        "exists": True,
        "path": str(path),
        "size_bytes": path.stat().st_size,
        "project_blocks": len(project_paths),
        "missing_projects": missing,
    }


def config_project_paths(text: str) -> list[str]:
    paths = []
    prefix = '[projects."'
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith(prefix) or not stripped.endswith('"]'):
            continue
        paths.append(stripped[len(prefix) : -2])
    return paths


def validate_codex_hygiene_payload(payload: dict[str, Any]) -> None:
    require_keys(
        payload,
        [
            "schema_version",
            "command",
            "mode",
            "read_only",
            "policy",
            "paths",
            "processes",
            "codex_cli_state",
            "codex_app_state",
            "config",
            "classifications",
        ],
    )
    if payload["command"] != "codex-hygiene" or payload["mode"] != "fast":
        raise HarnessWorkflowError("codex hygiene payload command/mode mismatch")
    if payload["read_only"] is not True:
        raise HarnessWorkflowError("codex hygiene payload must be read-only")
    if payload["policy"].get("mutates") is not False:
        raise HarnessWorkflowError("codex hygiene policy must not mutate")
    classifications = payload["classifications"]
    if not isinstance(classifications.get("candidates"), list):
        raise HarnessWorkflowError("codex hygiene classifications missing candidates list")


def validate_operational_index_payload(payload: dict[str, Any]) -> None:
    require_keys(
        payload,
        [
            "schema_version",
            "command",
            "mode",
            "read_only",
            "generated_at",
            "policy",
            "project",
            "views",
            "sources",
        ],
    )
    if payload["command"] != "operational-index" or payload["mode"] != "fast":
        raise HarnessWorkflowError("operational index payload command/mode mismatch")
    if payload["read_only"] is not True:
        raise HarnessWorkflowError("operational index payload must be read-only")
    if payload["policy"].get("mutates") is not False:
        raise HarnessWorkflowError("operational index policy must not mutate")
    require_project(payload["project"])
    views = payload["views"]
    require_keys(
        views,
        [
            "now",
            "effort_check",
            "advisor_check",
            "promotion_preview",
            "promotion_guidance",
            "blocked",
            "recent_decisions",
            "loop_health",
            "artifacts",
        ],
    )
    require_keys(
        views["effort_check"],
        ["available", "suggested_effort", "reason", "escalation_flags", "runtime_effect", "source"],
    )
    if views["effort_check"].get("runtime_effect") != "advisory_only":
        raise HarnessWorkflowError("effort_check must be advisory-only")
    if not isinstance(views["effort_check"].get("escalation_flags"), list):
        raise HarnessWorkflowError("effort_check escalation_flags must be a list")
    if views["effort_check"].get("available") and not views["effort_check"].get("suggested_effort"):
        raise HarnessWorkflowError("available effort_check must include suggested_effort")
    require_keys(
        views["advisor_check"],
        ["required", "mode", "auto_executes", "decision_required", "advisors", "ranked_candidates"],
    )
    if views["advisor_check"].get("auto_executes") is not False:
        raise HarnessWorkflowError("advisor_check must not auto-execute advisors")
    if not isinstance(views["advisor_check"]["advisors"], list):
        raise HarnessWorkflowError("advisor_check advisors must be a list")
    if not isinstance(views["advisor_check"]["ranked_candidates"], list):
        raise HarnessWorkflowError("advisor_check ranked_candidates must be a list")
    require_keys(
        views["promotion_preview"],
        [
            "available",
            "mode",
            "source",
            "autonomy_rung",
            "auto_executes",
            "mutates",
            "candidates",
            "full_report_command",
            "warnings",
        ],
    )
    if views["promotion_preview"].get("mode") != "recommend_only":
        raise HarnessWorkflowError("promotion_preview must stay recommend-only")
    if views["promotion_preview"].get("auto_executes") is not False:
        raise HarnessWorkflowError("promotion_preview must not auto-execute")
    if views["promotion_preview"].get("mutates") is not False:
        raise HarnessWorkflowError("promotion_preview must not mutate state")
    if views["promotion_preview"].get("autonomy_rung") != "Recommend":
        raise HarnessWorkflowError("promotion_preview must stay on Recommend rung")
    if not isinstance(views["promotion_preview"]["candidates"], list):
        raise HarnessWorkflowError("promotion_preview candidates must be a list")
    require_keys(
        views["promotion_guidance"],
        ["available", "source", "candidate", "next_step_item", "blocker_item"],
    )
    if not isinstance(views["recent_decisions"], list):
        raise HarnessWorkflowError("operational index recent_decisions must be a list")
    if not isinstance(views["artifacts"], list):
        raise HarnessWorkflowError("operational index artifacts must be a list")


def focus_payload(paths: Paths, slug: str) -> dict[str, Any]:
    focus, error = read_optional_json(paths.focus)
    empty = {
        "available": False,
        "path": str(paths.focus),
        "valid": error == "",
        "mode": "",
        "active_projects": [],
        "active_status": "",
        "active_project": None,
        "parked": [],
        "active_lane": "",
        "warnings": [error] if error else [],
    }
    if focus is None:
        return empty
    parsed = {
        "available": True,
        "path": str(paths.focus),
        "valid": True,
        "mode": str(focus.get("mode") or ""),
        "active_projects": focus_active_projects(focus),
        "active_status": "",
        "active_project": None,
        "parked": focus_parked(focus.get("parked")),
        "active_lane": "",
        "warnings": [],
    }
    warnings = focus_validation_warnings(parsed)
    active_project = active_focus_project(slug, parsed)
    active_status = focus_status(slug, parsed)
    if parsed["mode"] == "active_parked" and active_status == "outside" and not warnings:
        warnings.append(
            f"project '{slug}' is outside active projects; user intent can override, otherwise add it to active_projects or park it"
        )
    parsed["active_status"] = active_status
    parsed["active_project"] = active_project
    parsed["active_lane"] = active_status if active_status == "active" else ""
    parsed["valid"] = len(warnings) == 0 or all("outside active projects" in item for item in warnings)
    parsed["warnings"] = warnings
    return parsed


def focus_project(value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        return {"project": "", "intent": "", "definition_of_done": ""}
    intent = value.get("intent")
    if intent is None:
        intent = value.get("goal")
    return {
        "project": str(value.get("project") or ""),
        "intent": str(intent or ""),
        "definition_of_done": str(value.get("definition_of_done") or ""),
    }


def focus_active_projects(focus: dict[str, Any]) -> list[dict[str, str]]:
    if isinstance(focus.get("active_projects"), list):
        return [focus_project(item) for item in focus["active_projects"]]
    return legacy_focus_projects(focus)


def legacy_focus_projects(focus: dict[str, Any]) -> list[dict[str, str]]:
    projects: list[dict[str, str]] = []
    for lane_name in ("primary", "secondary"):
        lane = focus.get(lane_name)
        if lane is None:
            continue
        project = focus_project(lane)
        if project["project"]:
            projects.append(project)
    return projects


def focus_lane(value: Any) -> dict[str, str] | None:
    if value is None:
        return None
    project = focus_project(value)
    return {
        "project": project["project"],
        "goal": project["intent"],
        "definition_of_done": project["definition_of_done"],
    }


def focus_parked(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if str(item).strip()]


def focus_validation_warnings(focus: dict[str, Any]) -> list[str]:
    warnings: list[str] = []
    if not focus["mode"]:
        warnings.append("focus mode is required")
    elif focus["mode"] not in {"active_parked", "two_lane"}:
        warnings.append(f"unsupported focus mode '{focus['mode']}'")
    elif focus["mode"] == "two_lane":
        warnings.append("two_lane focus format is deprecated; use active_parked with active_projects")
    active_projects = focus.get("active_projects")
    if focus["mode"] == "active_parked" and not active_projects:
        warnings.append("active_parked focus requires at least one active project")
    for index, project in enumerate(active_projects or [], start=1):
        if not project.get("project"):
            warnings.append(f"active project {index} missing project")
    return warnings


def active_focus_project(slug: str, focus: dict[str, Any]) -> dict[str, str] | None:
    for project in focus.get("active_projects", []):
        if normalize(str(project.get("project") or "")) == normalize(slug):
            return project
    return None


def focus_status(slug: str, focus: dict[str, Any]) -> str:
    if active_focus_project(slug, focus):
        return "active"
    if any(normalize(item) == normalize(slug) for item in focus.get("parked", [])):
        return "parked"
    if focus.get("available"):
        return "outside"
    return ""


def hint_open_items(hint: dict[str, Any] | None) -> list[str]:
    if not hint:
        return []
    raw_items = hint.get("open_items", [])
    if not isinstance(raw_items, list):
        return []
    return [str(item) for item in raw_items if str(item).strip()]


def current_blocker(open_items: list[str]) -> str:
    for item in open_items:
        lowered = item.lower()
        if "block" in lowered or "confirm" in lowered or "decide" in lowered:
            return item
    return ""


def recommended_next_command(slug: str, hint: dict[str, Any] | None, git: dict[str, Any]) -> str:
    if not hint:
        return f"$intro {slug}"
    if git.get("dirty"):
        return f"harness-workflow pickup {slug} --fast"
    return str(hint.get("next_step") or f"$intro {slug} --fast")


def scope_warnings(hint: dict[str, Any] | None, git: dict[str, Any], focus: dict[str, Any]) -> list[str]:
    warnings: list[str] = []
    if not hint:
        warnings.append("missing pickup hint; run full intro before edits")
    if git.get("dirty"):
        warnings.append("repo has uncommitted changes; classify ownership before edits")
    if git.get("available") is False:
        warnings.append("project path is not a git repository")
    warnings.extend(str(item) for item in focus.get("warnings", []) if str(item).strip())
    return warnings


def checkpoint_payload(paths: Paths, project: Project, args: argparse.Namespace) -> dict[str, Any]:
    previous = load_pickup(paths, project.slug)
    git = git_snapshot(project.path)
    now = datetime.now(timezone.utc)
    open_items = args.open_item or hint_open_items(previous)
    if not args.summary:
        raise HarnessWorkflowError("checkpoint --fast requires --summary")
    if not args.next_step:
        raise HarnessWorkflowError("checkpoint --fast requires --next-step")
    session_file = session_filename(now, project.slug)
    payload = {
        "schema_version": VERSION,
        "command": "checkpoint",
        "mode": "fast",
        "dry_run": bool(args.dry_run),
        "project": project_block(project),
        "git": git,
        "writes": {
            "pickup_hint": str(pickup_path(paths, project.slug)),
            "session_note": str(paths.sessions_dir / session_file),
        },
        "handoff": {
            "version": 2,
            "date": now.date().isoformat(),
            "project": project.slug,
            "summary": args.summary,
            "open_items": [str(item) for item in open_items],
            "branch": checkpoint_branch_text(git),
            "pr": None,
            "next_step": args.next_step,
            "session_type": "checkpoint",
            "session_peers": [],
            "session_file": session_file,
            "checkpoint_reason": "Fast deterministic checkpoint.",
        },
        "advisor_use": {
            "captured_by_kernel": False,
            "consulted": [],
            "skipped": [],
            "deferred": [],
            "outcome_impact": "record from session context when material",
            "downstream_policy": "no automatic routing or mutation unless separately scoped",
        },
    }
    validate_checkpoint_payload(payload)
    return payload


def project_block(project: Project) -> dict[str, str]:
    return {
        "slug": project.slug,
        "path": str(project.path),
        "initiative": project.initiative,
    }


def checkpoint_branch_text(git: dict[str, Any]) -> str:
    if not git.get("available"):
        return "git unavailable"
    branch = git.get("branch") or "unknown"
    dirty = "dirty" if git.get("dirty") else "clean"
    ahead = git.get("ahead")
    suffix = f", ahead {ahead}" if isinstance(ahead, int) else ""
    return f"{branch}, {dirty}{suffix}"


def session_filename(now: datetime, slug: str) -> str:
    return f"{now.strftime('%Y-%m-%d-%H%M')}-{slug}-fast-checkpoint.md"


def validate_pickup_payload(payload: dict[str, Any]) -> None:
    require_keys(payload, ["schema_version", "command", "mode", "project", "git", "focus", "pickup"])
    if payload["command"] != "pickup" or payload["mode"] != "fast":
        raise HarnessWorkflowError("pickup payload command/mode mismatch")
    require_project(payload["project"])
    require_keys(
        payload["focus"],
        ["available", "path", "valid", "mode", "active_projects", "active_status", "warnings"],
    )
    require_keys(payload["pickup"], ["available", "path", "summary", "next_step", "top_open_items"])
    require_keys(
        payload["advisor_check"],
        ["required", "mode", "auto_executes", "decision_required", "advisors", "ranked_candidates"],
    )
    if payload["advisor_check"].get("auto_executes") is not False:
        raise HarnessWorkflowError("pickup advisor_check must not auto-execute advisors")
    if not isinstance(payload["advisor_check"]["ranked_candidates"], list):
        raise HarnessWorkflowError("pickup advisor_check ranked_candidates must be a list")


def validate_checkpoint_payload(payload: dict[str, Any]) -> None:
    require_keys(payload, ["schema_version", "command", "mode", "project", "git", "writes", "handoff", "advisor_use"])
    if payload["command"] != "checkpoint" or payload["mode"] != "fast":
        raise HarnessWorkflowError("checkpoint payload command/mode mismatch")
    require_project(payload["project"])
    require_keys(payload["writes"], ["pickup_hint", "session_note"])
    handoff = payload["handoff"]
    require_keys(
        handoff,
        ["version", "date", "project", "summary", "open_items", "branch", "next_step", "session_file"],
    )
    if not isinstance(handoff["open_items"], list):
        raise HarnessWorkflowError("handoff.open_items must be a list")
    require_keys(payload["advisor_use"], ["captured_by_kernel", "consulted", "skipped", "deferred", "outcome_impact", "downstream_policy"])
    if payload["advisor_use"].get("captured_by_kernel") is not False:
        raise HarnessWorkflowError("checkpoint advisor_use must be explicit session context, not kernel inference")
    if not str(handoff["summary"]).strip():
        raise HarnessWorkflowError("handoff.summary is required")
    if not str(handoff["next_step"]).strip():
        raise HarnessWorkflowError("handoff.next_step is required")


def require_project(value: Any) -> None:
    if not isinstance(value, dict):
        raise HarnessWorkflowError("project must be an object")
    require_keys(value, ["slug", "path", "initiative"])


def require_keys(value: Any, keys: list[str]) -> None:
    if not isinstance(value, dict):
        raise HarnessWorkflowError("expected object while validating payload")
    missing = [key for key in keys if key not in value]
    if missing:
        raise HarnessWorkflowError(f"payload missing keys: {', '.join(missing)}")


def write_checkpoint(paths: Paths, payload: dict[str, Any]) -> None:
    handoff = payload["handoff"]
    paths.pickup_dir.mkdir(parents=True, exist_ok=True)
    paths.sessions_dir.mkdir(parents=True, exist_ok=True)
    pickup = paths.pickup_dir / f"{handoff['project']}.json"
    session = paths.sessions_dir / str(handoff["session_file"])
    pickup.write_text(json.dumps(handoff, indent=2, sort_keys=False) + "\n")
    session.write_text(render_session_note(payload))


def render_session_note(payload: dict[str, Any]) -> str:
    handoff = payload["handoff"]
    open_items = "\n".join(f"- {item}" for item in handoff["open_items"]) or "- None"
    git = payload["git"]
    return (
        f"# Session: {handoff['date']} - {handoff['project']} fast checkpoint\n\n"
        "## Summary\n"
        f"{handoff['summary']}\n\n"
        "## Current State\n"
        f"- Branch: {handoff['branch']}\n"
        f"- Git root: {git.get('root') or git.get('path') or 'unavailable'}\n\n"
        "## Open Items\n"
        f"{open_items}\n\n"
        "## Next Step\n"
        f"{handoff['next_step']}\n"
    )


def emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, indent=2, sort_keys=False))


def emit_hygiene(payload: dict[str, Any], output_format: str) -> None:
    if output_format == "text":
        print(render_codex_hygiene_text(payload), end="")
        return
    emit(payload)


def emit_operational_index(payload: dict[str, Any], output_format: str) -> None:
    if output_format == "text":
        print(render_operational_index_text(payload), end="")
        return
    emit(payload)


def render_operational_index_text(payload: dict[str, Any]) -> str:
    views = payload["views"]
    now = views["now"]
    blocked = views["blocked"]
    loop = views["loop_health"]
    lines = [
        payload.get("display_name") or "Agent Briefing Index",
        f"Generated: {payload['generated_at']}",
        "Mode: read-only; agent-ingested briefing; no hooks, advisors, runtime control, or state writes",
        f"Command: {payload.get('preferred_command', 'agent-briefing-index')} (legacy: {payload.get('legacy_command', 'operational-index')})",
        f"Project: {payload['project']['slug']} ({payload['project']['path']})",
        "",
        "Now:",
        f"- Active status: {now['active_status'] or 'unknown'}",
        f"- Summary: {now['project']['summary'] or 'None'}",
        f"- Next action: {now['project']['next_action']}",
        f"- Branch: {now['project']['branch'] or 'unknown'}; dirty: {yes_no(now['project']['dirty'])}",
    ]
    lines.extend(promotion_guidance_lines(views.get("promotion_guidance", {})))
    effort_lines = effort_check_lines(views.get("effort_check", {}))
    if effort_lines:
        lines.extend(["", "Effort Check:"])
        lines.extend(effort_lines)
    lines.extend(["", "Advisor Check:"])
    lines.extend(advisor_check_lines(views.get("advisor_check", {})))
    lines.extend(["", "Promotion Preview:"])
    lines.extend(promotion_preview_lines(views.get("promotion_preview", {})))
    lines.extend([
        "",
        "Blocked:",
    ])
    lines.extend(blocked_entry_lines(blocked.get("blockers", []), "blocker"))
    lines.extend(["", "Needs Attention:"])
    lines.extend(blocked_entry_lines(blocked.get("attention", []), "attention"))
    lines.extend(["", "Recent Decisions:"])
    lines.extend(decision_lines(views.get("recent_decisions", [])))
    lines.extend(
        [
            "",
            "Loop Health:",
            f"- Pickup available: {yes_no(loop.get('pickup_available'))}",
            f"- Focus valid: {yes_no(loop.get('focus_valid'))}",
            f"- Git available: {yes_no(loop.get('git_available'))}",
            f"- Git status: {loop.get('git_branch') or 'unknown'}; dirty {yes_no(loop.get('git_dirty'))}; ahead {loop.get('ahead')}",
            f"- Stash count: {loop.get('stash_count')}",
        ]
    )
    warnings = [str(item) for item in loop.get("warnings", []) if str(item).strip()]
    lines.append(f"- Warnings: {'; '.join(warnings) if warnings else 'None'}")
    lines.extend(["", "Artifacts:"])
    lines.extend(artifact_lines(views.get("artifacts", [])))
    return "\n".join(lines) + "\n"


def effort_check_lines(view: dict[str, Any]) -> list[str]:
    if not view or not view.get("available"):
        return []
    flags = [str(item) for item in view.get("escalation_flags", []) if str(item).strip()]
    lines = [
        f"- Suggested effort: {view.get('suggested_effort') or 'unknown'}",
        f"- Reason: {view.get('reason') or 'not specified'}",
        f"- Escalate if: {'; '.join(flags) if flags else 'None'}",
        "- Runtime: advisory only; no effort changed",
        f"- Source: {view.get('source') or 'unknown'}",
    ]
    pattern = str(view.get("last_session_pattern") or "").strip()
    if pattern:
        lines.append(f"- Last session pattern: {pattern}")
    return lines


def advisor_check_lines(view: dict[str, Any]) -> list[str]:
    if not view:
        return ["- Not available"]
    lines = [
        f"- Required: {yes_no(view.get('required'))}; mode: {view.get('mode') or 'unknown'}; auto-executes: {yes_no(view.get('auto_executes'))}",
        f"- Decision: {view.get('decision_required') or 'consult, skip, or defer'}",
        f"- Operating loop: {view.get('operating_loop') or 'unknown'}",
        f"- Record in: {view.get('record_in') or 'Evidence Pack/session receipt when material'}",
        "- Ranked candidates:",
    ]
    candidates = view.get("ranked_candidates") if isinstance(view.get("ranked_candidates"), list) else []
    if not candidates:
        lines.append("  - None")
    for candidate in candidates:
        lines.append(
            f"  - {candidate.get('rank')}. {candidate.get('id')}: {candidate.get('decision')}; "
            f"confidence {candidate.get('confidence')}; reason: {candidate.get('reason')}"
        )
    lines.append("- Manual advisors:")
    advisors = view.get("advisors") if isinstance(view.get("advisors"), list) else []
    if not advisors:
        lines.append("  - None")
    for advisor in advisors:
        lines.append(
            f"  - {advisor.get('id')}: {advisor.get('stage')}; use when {advisor.get('use_when')}; command: {advisor.get('command')}"
        )
    hard_stops = [str(item) for item in view.get("hard_stops", []) if str(item).strip()]
    lines.append(f"- Hard stops: {'; '.join(hard_stops) if hard_stops else 'None'}")
    return lines


def promotion_preview_lines(view: dict[str, Any]) -> list[str]:
    if not view:
        return ["- Not available"]
    lines = [
        (
            f"- Rung: {view.get('autonomy_rung') or 'Recommend'}; "
            f"mode: {view.get('mode') or 'recommend_only'}; "
            f"auto-executes: {yes_no(view.get('auto_executes'))}; "
            f"mutates: {yes_no(view.get('mutates'))}"
        ),
        f"- Source: {view.get('source') or 'promotion_scout'}",
    ]
    if not view.get("available"):
        reason = view.get("unavailable_reason") or "promotion preview unavailable"
        lines.append(f"- Status: unavailable; reason: {reason}")
        command = str(view.get("full_report_command") or "").strip()
        if command:
            lines.append(f"- Full report: {command}")
        return lines

    summary = view.get("summary") if isinstance(view.get("summary"), dict) else {}
    lines.append(
        "- Summary: "
        f"promotion candidates {summary.get('promotion_candidate', 0)}; "
        f"scoped goals {summary.get('needs_scoped_goal', 0)}; "
        f"downgrades {summary.get('downgrade_candidate', 0)}; "
        f"blocked {summary.get('blocked', 0)}"
    )
    command = str(view.get("full_report_command") or "").strip()
    if command:
        lines.append(f"- Full report: {command}")
    warnings = [str(item) for item in view.get("warnings", []) if str(item).strip()]
    lines.append(f"- Warnings: {'; '.join(warnings) if warnings else 'None'}")
    lines.append("- Candidates:")
    candidates = view.get("candidates") if isinstance(view.get("candidates"), list) else []
    if not candidates:
        lines.append("  - None actionable")
    for candidate in candidates:
        lines.append(
            f"  - {candidate.get('feature_id')}: "
            f"{candidate.get('current_state')} -> {candidate.get('recommended_state')}; "
            f"risk {candidate.get('risk_tier')}; "
            f"next rung {candidate.get('next_rung')}; "
            f"approval {candidate.get('approval_class')}"
        )
        rationale = str(candidate.get("rationale") or "").strip()
        if rationale:
            lines.append(f"    Reason: {rationale}")
        blocker = str(candidate.get("blocker") or "").strip()
        if blocker:
            lines.append(f"    Blocker: {blocker}")
    return lines


def promotion_guidance_lines(view: dict[str, Any]) -> list[str]:
    if not view or not view.get("available"):
        return []
    lines = []
    blocker = str(view.get("blocker_item") or "").strip()
    if blocker:
        lines.append(f"- {blocker}")
    return lines


def blocked_entry_lines(entries: list[dict[str, Any]], default_kind: str) -> list[str]:
    if not entries:
        return ["- None"]
    lines = []
    for entry in entries:
        kind = entry.get("kind") or default_kind
        severity = entry.get("severity") or "info"
        summary = entry.get("summary") or ""
        files = entry.get("files")
        suffix = f" ({', '.join(str(item) for item in files)})" if isinstance(files, list) and files else ""
        lines.append(f"- [{severity}] {kind}: {summary}{suffix}")
    return lines


def decision_lines(entries: list[dict[str, Any]]) -> list[str]:
    if not entries:
        return ["- None"]
    lines = []
    for entry in entries:
        label = entry.get("date") or entry.get("status") or entry.get("kind") or "decision"
        summary = entry.get("summary") or Path(str(entry.get("evidence") or "")).name
        evidence = entry.get("evidence") or ""
        lines.append(f"- {label}: {summary} ({display_path(evidence)})")
    return lines


def artifact_lines(entries: list[dict[str, Any]]) -> list[str]:
    if not entries:
        return ["- None"]
    lines = []
    for entry in entries:
        exists = "exists" in entry and entry.get("exists") is False
        missing = "missing " if exists else ""
        title = entry.get("title") or Path(str(entry.get("path") or "")).name
        why = entry.get("why") or entry.get("kind") or "artifact"
        lines.append(f"- {missing}{title}: {why} ({display_path(entry.get('path') or '')})")
    return lines


def render_codex_hygiene_text(payload: dict[str, Any]) -> str:
    policy = payload["policy"]
    processes = payload["processes"]
    cli = payload["codex_cli_state"]
    app = payload["codex_app_state"]
    config = payload["config"]
    sessions = cli["sessions"]
    log_files = cli["log_files"]
    worktrees = cli["worktree_candidates"]
    blockers = [str(item) for item in policy.get("apply_blockers", [])]
    lines = [
        "Codex Hygiene Report",
        f"Generated: {payload['generated_at']}",
        "Mode: read-only; no backups, archives, pruning, rotation, or config edits",
        f"Apply: {'blocked' if blockers else 'disabled'}",
    ]
    if blockers:
        lines.append(f"Apply blockers: {'; '.join(blockers)}")
    lines.extend(
        [
            "",
            "Summary:",
            f"- Codex running: {yes_no(processes.get('codex_running'))} ({processes.get('count', 0)} processes)",
            f"- Codex dir: {format_bytes(cli['codex_dir']['size_bytes'])}",
            f"- Codex log files: {format_bytes(log_files['size_bytes'])} ({log_files['file_count']} files)",
            (
                "- Sessions: "
                f"{format_bytes(sessions['size_bytes'])} "
                f"({sessions['file_count']} files; "
                f"{sessions['archive_candidate_count']} older than "
                f"{policy['archive_older_than_days']}d)"
            ),
            f"- App support: {format_bytes(app['application_support']['size_bytes'])}",
            f"- App cache: {format_bytes(app['cache']['size_bytes'])}",
            f"- Config project blocks: {config['project_blocks']} ({len(config['missing_projects'])} missing paths)",
            f"- Worktree candidates: {len(worktrees)}",
            "",
            "Largest Codex Entries:",
        ]
    )
    lines.extend(entry_lines(cli["codex_dir"].get("top_entries", [])))
    lines.extend(["", "Largest Sessions:"])
    lines.extend(entry_lines(sessions.get("largest_files", [])))
    lines.extend(["", "Oldest Archive Candidates:"])
    lines.extend(entry_lines(sessions.get("oldest_candidates", []), include_age=True))
    lines.extend(["", "Largest Log Files:"])
    lines.extend(entry_lines(log_files.get("largest_files", [])))
    lines.extend(["", "Largest App Cache Entries:"])
    lines.extend(entry_lines(app["cache"].get("top_entries", [])))
    lines.extend(["", "Candidate Classifications:"])
    for label, count in payload["classifications"]["summary"].items():
        lines.append(f"- {label}: {count}")
    lines.extend(["", "Classified Candidates:"])
    lines.extend(classified_entry_lines(payload["classifications"].get("candidates", [])))
    if config.get("missing_projects"):
        lines.extend(["", "Missing Config Project Paths:"])
        lines.extend(f"- {display_path(item)}" for item in config["missing_projects"])
    lines.extend(["", "Required Before Any Future Apply:"])
    lines.extend(f"- {item}" for item in policy.get("required_before_apply", []))
    return "\n".join(lines) + "\n"


def entry_lines(entries: list[dict[str, Any]], include_age: bool = False) -> list[str]:
    if not entries:
        return ["- None"]
    lines = []
    for entry in entries:
        age = f"; age {entry['age_days']}d" if include_age and "age_days" in entry else ""
        lines.append(f"- {format_bytes(entry['size_bytes'])} {display_path(entry['path'])}{age}")
    return lines


def classified_entry_lines(entries: list[dict[str, Any]]) -> list[str]:
    if not entries:
        return ["- None"]
    lines = []
    for entry in entries:
        age = f"; age {entry['age_days']}d" if "age_days" in entry else ""
        lines.append(
            "- "
            f"[{entry['classification']}] "
            f"{entry['kind']} "
            f"{format_bytes(entry['size_bytes'])} "
            f"{display_path(entry['path'])}"
            f"{age} - {entry['classification_reason']}"
        )
    return lines


def format_bytes(value: Any) -> str:
    try:
        size = float(value)
    except (TypeError, ValueError):
        size = 0.0
    units = ["B", "KiB", "MiB", "GiB", "TiB"]
    unit = 0
    while size >= 1024 and unit < len(units) - 1:
        size /= 1024
        unit += 1
    if unit == 0:
        return f"{int(size)} {units[unit]}"
    return f"{size:.1f} {units[unit]}"


def display_path(value: Any) -> str:
    text = str(value)
    home = str(DEFAULT_HOME)
    if text == home:
        return "~"
    if text.startswith(f"{home}/"):
        return f"~/{text[len(home) + 1:]}"
    return text


def yes_no(value: Any) -> str:
    return "yes" if bool(value) else "no"


def run(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if not getattr(args, "fast", False):
        raise HarnessWorkflowError("only --fast mode is implemented in this slice")
    paths = workflow_paths()
    if args.command == "codex-hygiene":
        emit_hygiene(codex_hygiene_payload(paths, args), args.format)
        return 0
    if args.command == "workflow":
        projects = load_projects(paths)
        if args.workflow_action == "start":
            project = resolve_project(args.project, projects)
            payload = workflow_start_payload(paths, project, args)
            if not args.dry_run:
                write_workflow_instance(paths, payload)
            emit_workflow(payload)
            return 0
        if args.workflow_action == "status":
            emit_workflow(workflow_status_payload(paths, args), args.format)
            return 0
        if args.workflow_action == "list":
            emit_workflow(workflow_list_payload(paths, projects, args), args.format)
            return 0
        if args.workflow_action == "checkpoint":
            payload = workflow_checkpoint_payload(paths, args)
            if not args.dry_run:
                write_workflow_instance(paths, payload)
            emit_workflow(payload)
            return 0
        raise HarnessWorkflowError(f"unknown workflow action: {args.workflow_action}")
    projects = load_projects(paths)
    project = resolve_project(args.project, projects)
    if args.command in {"operational-index", "agent-briefing-index"}:
        emit_operational_index(operational_index_payload(paths, project, args, projects), args.format)
        return 0
    if args.command == "pickup":
        emit(pickup_payload(paths, project, args, projects))
        return 0
    if args.command == "checkpoint":
        payload = checkpoint_payload(paths, project, args)
        if not args.dry_run:
            write_checkpoint(paths, payload)
        emit(payload)
        return 0
    raise HarnessWorkflowError(f"unknown command: {args.command}")


def main() -> int:
    try:
        return run()
    except HarnessWorkflowError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
