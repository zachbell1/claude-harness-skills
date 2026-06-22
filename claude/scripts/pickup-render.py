#!/usr/bin/env python3
"""pickup-render.py — Phase B rules engine + renderer for outro Step 5.5.

Reads:
  - {prefix}.json                  — Phase A evidence trace (immutable)
  - {prefix}-classifications.json  — model-written classifications (required)
  - {prefix}-supplemental.json     — model-written fall-back/targeted evidence (optional)
  - original pickup hint JSON      — used to synthesize placeholders for items
                                     missing entirely from the trace

Writes:
  - {prefix}-merge-log.json        — schema version 2 audit log (required)
  - audit block                    — stdout or --audit-out
  - new pickup hint JSON           — --hint-out (optional)

Enforces the 7 hard rules (R1–R7) + Decision 2A (script-trace anchor) + the
bounded fall-back gate (≤3 items). Refuses to render on any rule violation.

See ~/.claude/docs/outro-design.md for the full specification.

Usage:
    pickup-render.py --trace <trace.json> --hint <hint.json> \\
                     [--classifications <path>] [--supplemental <path>] \\
                     [--merge-log-out <path>] [--audit-out <path>] \\
                     [--hint-out <path>] [--session-metadata <path>] [--spot-check]

Exit codes:
    0  success — merge log written, audit rendered
    2  bad arguments
    3  input file missing or malformed
    4  schema validation failed
    5  rule violation (R1–R7 or bounded fall-back gate) — refuse to render
    6  output write failed
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

TRACE_SCHEMA_VERSION = 1
CLASSIFICATIONS_SCHEMA_VERSION = 2
SUPPLEMENTAL_SCHEMA_VERSION = 1
MERGE_LOG_SCHEMA_VERSION = 2

METHOD_MAP_PATH = Path.home() / ".claude" / "scripts" / "pickup-verify-method-map.json"

ALLOWED_CLASSIFICATIONS = frozenset({"RESOLVED", "STILL_VALID", "PROGRESS", "UNVERIFIABLE"})
ALLOWED_ACTIONS = frozenset({"carry", "carry_with_prefix", "carry_with_rewrite", "drop"})
ALLOWED_ESCALATIONS = frozenset({"none", "surfaced_to_user", "deep_verified"})
ALLOWED_WORK_MODES = frozenset({"checkpoint", "implementation", "planning", "research", "review"})
ALLOWED_DEDUPE_RULES = frozenset({
    "exact_text_match",
    "noun_phrase_overlap",
    "semantic_overlap_model_judged",
    "superseded_by_subsumption",
})
ALLOWED_SUBSUMPTION_PATTERNS = frozenset({
    "one_new_subsumes_one_inherited",
    "one_new_subsumes_many_inherited",
    "many_new_compete_for_one_inherited",
    "user_confirmation_required",
})
ALLOWED_USER_RESPONSES = frozenset({"accepted", "rejected", "deferred"})

BOUNDED_FALLBACK_CAP = 3
SPOT_CHECK_WARN_THRESHOLD = 3
WHY_NOT_VERIFIABLE_MIN = 20

CITE_RE = re.compile(r"^(?P<iid>[in]\d+)\.(?P<src>evidence|supplemental)\[(?P<idx>\d+)\]$")
CARRY_PREFIX_RE = re.compile(r"^\[\?(?::(?P<n>\d+))?\]")
# Matches a carry-count annotation parenthetical anywhere in the body
# (full form "(now at [?:N], was [?:N])" or bare "(was [?:N])"). The
# match is deliberately NOT anchored to end-of-string because real
# hints author these mid-sentence — e.g. "... — STALE ESCALATION
# (now at [?:5], was [?:4]). continuation text ...". Anchoring to
# end would leave the mid-sentence annotation in place while also
# appending the canonical suffix, producing two annotations per item.
# The `[?:N]` bracket syntax is specific to the outro carry-count
# convention and does not appear in organic prose, so false positives
# on user-authored content are implausible.
# Test locks: test-f4-parenthetical-normalization.py i6/i7 exercise
# mid-sentence forms with content on both sides.
CARRY_PARENTHETICAL_RE = re.compile(r"\s*\((?:now at \[\?:\d+\], )?was \[\?:\d+\]\)")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def now_iso() -> str:
    return dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def die(msg: str, code: int) -> None:
    sys.stderr.write(f"pickup-render: {msg}\n")
    sys.exit(code)


def read_json(path: Path, kind: str) -> dict[str, Any]:
    if not path.exists():
        die(f"{kind} file not found: {path}", 3)
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as e:
        die(f"failed to read {kind} file {path}: {e}", 3)
    return {}  # unreachable


# ---------------------------------------------------------------------------
# Method-map loading and normalization
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class MethodMap:
    forward: dict[str, dict[str, list[str]]]  # normalized → {script_trace, supplemental}
    reverse: dict[str, str]                   # raw method name → normalized name

    def normalize(self, raw_method: str) -> str | None:
        return self.reverse.get(raw_method)


def load_method_map(path: Path = METHOD_MAP_PATH) -> MethodMap:
    data = read_json(path, "method-map")
    forward = data.get("normalized", {})
    if not isinstance(forward, dict):
        die(f"method-map missing 'normalized' dict: {path}", 3)
    reverse: dict[str, str] = {}
    for norm_name, groups in forward.items():
        for bucket in ("script_trace", "supplemental"):
            for raw in groups.get(bucket, []):
                if raw in reverse and reverse[raw] != norm_name:
                    die(f"method-map collision: {raw} maps to both {reverse[raw]} and {norm_name}", 3)
                reverse[raw] = norm_name
    return MethodMap(forward=forward, reverse=reverse)


# ---------------------------------------------------------------------------
# Schema validation
# ---------------------------------------------------------------------------


def validate_trace(trace: dict[str, Any]) -> None:
    if trace.get("version") != TRACE_SCHEMA_VERSION:
        die(f"trace schema version mismatch (expected {TRACE_SCHEMA_VERSION}, got {trace.get('version')})", 4)
    if not isinstance(trace.get("items"), list):
        die("trace missing 'items' list", 4)
    for idx, item in enumerate(trace["items"]):
        if not isinstance(item, dict):
            die(f"trace.items[{idx}] is not an object", 4)
        for field_name in ("item_id", "prior_text", "evidence", "summary"):
            if field_name not in item:
                die(f"trace.items[{idx}] missing field: {field_name}", 4)
        summary = item["summary"]
        if "fallback_eligible" not in summary:
            die(f"trace.items[{idx}].summary missing fallback_eligible (revision-4 schema)", 4)
        if not isinstance(item["evidence"], list):
            die(f"trace.items[{idx}].evidence is not a list", 4)


def validate_supplemental(supplemental: dict[str, Any] | None, method_map: MethodMap) -> None:
    if supplemental is None:
        return
    if supplemental.get("version") != SUPPLEMENTAL_SCHEMA_VERSION:
        die(f"supplemental schema version mismatch (expected {SUPPLEMENTAL_SCHEMA_VERSION})", 4)
    entries = supplemental.get("model_supplied_evidence", [])
    if not isinstance(entries, list):
        die("supplemental.model_supplied_evidence is not a list", 4)
    for i, entry in enumerate(entries):
        for required in ("item_id", "method", "normalized_method", "ran_at", "raw", "has_data", "result", "tool_used", "tool_call_id"):
            if required not in entry:
                die(f"supplemental[{i}] missing field: {required}", 4)
        if entry["raw"] is not True:
            die(f"supplemental[{i}] has raw != true — model-authored summaries forbidden", 4)
        raw_norm = method_map.normalize(entry["method"])
        if raw_norm is None:
            die(f"supplemental[{i}] method '{entry['method']}' not in method-map", 4)
        if entry["normalized_method"] != raw_norm:
            die(
                f"supplemental[{i}] normalized_method mismatch: "
                f"method '{entry['method']}' maps to '{raw_norm}', got '{entry['normalized_method']}'",
                4,
            )


def validate_classifications(
    classifications: dict[str, Any],
    items_by_id: dict[str, dict[str, Any]],
) -> None:
    if classifications.get("version") != CLASSIFICATIONS_SCHEMA_VERSION:
        die(
            f"classifications schema version mismatch "
            f"(expected {CLASSIFICATIONS_SCHEMA_VERSION}, got {classifications.get('version')})",
            4,
        )
    records = classifications.get("classifications", [])
    if not isinstance(records, list):
        die("classifications.classifications is not a list", 4)

    # Collect records per item_id, verify version contiguity + exactly one active
    per_item: dict[str, list[dict[str, Any]]] = {}
    for i, rec in enumerate(records):
        # Default normal-path boilerplate so authors can omit on first classification
        rec.setdefault("classification_version", 1)
        rec.setdefault("superseded_by", None)
        for required in (
            "item_id",
            "classification",
            "evidence_cited",
            "model_reasoning",
            "action",
            "escalation_status",
        ):
            if required not in rec:
                die(f"classifications[{i}] missing field: {required}", 4)
        if rec["classification"] not in ALLOWED_CLASSIFICATIONS:
            die(f"classifications[{i}] invalid classification: {rec['classification']}", 4)
        if rec["action"] not in ALLOWED_ACTIONS:
            die(f"classifications[{i}] invalid action: {rec['action']}", 4)
        if rec["escalation_status"] not in ALLOWED_ESCALATIONS:
            die(f"classifications[{i}] invalid escalation_status: {rec['escalation_status']}", 4)
        per_item.setdefault(rec["item_id"], []).append(rec)

    for item_id, recs in per_item.items():
        if item_id not in items_by_id:
            die(
                f"classifications for {item_id} has no corresponding item "
                "(not in trace.items and not in classifications.new_items)",
                4,
            )
        recs.sort(key=lambda r: r["classification_version"])
        versions = [r["classification_version"] for r in recs]
        if versions != list(range(1, len(versions) + 1)):
            die(f"classifications for {item_id} have non-contiguous versions: {versions}", 4)
        actives = [r for r in recs if r["superseded_by"] is None]
        if len(actives) != 1:
            die(
                f"classifications for {item_id} must have exactly one record with superseded_by=null; "
                f"got {len(actives)}",
                4,
            )
        for earlier in recs[:-1]:
            if earlier["superseded_by"] != earlier["classification_version"] + 1:
                die(
                    f"classifications for {item_id} version {earlier['classification_version']} "
                    f"superseded_by must chain to next version",
                    4,
                )


def validate_session_metadata(data: Any) -> None:
    if not isinstance(data, dict):
        die(f"session-metadata must be a JSON object, got {type(data).__name__}", 4)
    if data.get("version") != 1:
        die(f"session-metadata schema version mismatch (expected 1, got {data.get('version')})", 4)
    for field_name in ("summary", "next_step", "session_file", "checkpoint_reason"):
        value = data.get(field_name)
        if not isinstance(value, str) or not value:
            die(f"session-metadata invalid field: {field_name}", 4)
    if "session_type" in data:
        value = data["session_type"]
        if value not in ("single", "sequential", "cross-cutting", "checkpoint"):
            die("session-metadata invalid field: session_type", 4)
    if "project" in data and (not isinstance(data["project"], str) or not data["project"]):
        die("session-metadata invalid field: project", 4)
    if "session_peers" in data:
        peers = data["session_peers"]
        if not isinstance(peers, list) or not all(isinstance(peer, str) and peer for peer in peers):
            die("session-metadata invalid field: session_peers", 4)
    if "work_mode" in data and data["work_mode"] not in ALLOWED_WORK_MODES:
        die("session-metadata invalid field: work_mode", 4)
    if data.get("session_type") == "cross-cutting":
        audit = data.get("projection_audit")
        if not isinstance(audit, list) or not audit:
            die("cross-cutting session-metadata requires projection_audit", 4)
        for idx, entry in enumerate(audit):
            if not isinstance(entry, dict):
                die(f"projection_audit[{idx}] must be an object", 4)
            item = entry.get("item")
            if not isinstance(item, str) or not item:
                die(f"projection_audit[{idx}] invalid item", 4)
            targets = entry.get("hint_targets")
            if not isinstance(targets, list) or not all(isinstance(target, str) and target for target in targets):
                die(f"projection_audit[{idx}] invalid hint_targets", 4)


# ---------------------------------------------------------------------------
# Fall-back synthesis for missing items
# ---------------------------------------------------------------------------


def synthesize_missing_items(
    trace: dict[str, Any],
    hint_items: list[str],
) -> list[str]:
    """For each item in the hint that is missing from trace.items, append a
    placeholder trace entry with fallback_eligible=true. Returns list of
    synthesized item_ids (engine-set flag).

    The placeholder matches the Phase-A trace shape so downstream validators
    and rule evaluators do not need a missing-vs-present code path.
    """
    existing: set[str] = {item["item_id"] for item in trace["items"]}
    expected: list[str] = [f"i{i}" for i in range(len(hint_items))]
    synthesized: list[str] = []
    for idx, item_id in enumerate(expected):
        if item_id in existing:
            continue
        trace["items"].append({
            "item_id": item_id,
            "prior_text": hint_items[idx],
            "prior_carry_prefix": None,
            "tokens_extracted": {"paths": [], "symbols": [], "keywords": []},
            "evidence": [],
            "summary": {
                "methods_run": 0,
                "methods_with_data": 0,
                "methods_with_no_data": 0,
                "methods_failed": 0,
                "fallback_eligible": True,
            },
            "_engine_synthesized": True,
        })
        synthesized.append(item_id)
    return synthesized


# ---------------------------------------------------------------------------
# Normalized-method counting (R5 two-mode)
# ---------------------------------------------------------------------------


def trace_methods_distinct(trace_item: dict[str, Any], method_map: MethodMap) -> set[str]:
    names: set[str] = set()
    for entry in trace_item["evidence"]:
        if not entry.get("ran"):
            continue
        norm = method_map.normalize(entry["method"])
        if norm is not None:
            names.add(norm)
    return names


def best_citation_pools(trace_item: dict[str, Any], method_map: MethodMap) -> tuple[dict[str, str], dict[str, str]]:
    """Return best citations keyed by normalized method.

    The first dict prefers has_data=True entries for normal classifications.
    The second dict accepts any ran entry for UNVERIFIABLE-style citations.
    """
    item_id = trace_item.get("item_id", "?")
    data_best: dict[str, str] = {}
    any_best: dict[str, str] = {}
    for idx, entry in enumerate(trace_item.get("evidence", [])):
        if not entry.get("ran"):
            continue
        raw = entry.get("method", "")
        norm = method_map.normalize(raw) or "unknown"
        cite = f"{item_id}.evidence[{idx}]"
        if norm not in any_best:
            any_best[norm] = cite
        if entry.get("has_data") is True and norm not in data_best:
            data_best[norm] = cite
    return data_best, any_best


def suggest_cites(trace: dict[str, Any], method_map: MethodMap) -> str:
    """Ready-to-paste citation suggestions for classifications.json.

    For each item, outputs two pre-built evidence_cited arrays:
    one for RESOLVED/STILL_VALID/PROGRESS (has_data entries only,
    >=2 distinct normalized methods) and one for UNVERIFIABLE (any
    ran entries, >=2 distinct normalized methods). The author picks
    the array matching their intended classification and pastes it.
    """
    PREVIEW_CHARS = 80
    lines: list[str] = []
    items = trace.get("items", [])
    if not items:
        return "(trace has zero items — nothing to suggest)\n"

    for item in items:
        item_id = item.get("item_id", "?")
        prior_text = (item.get("prior_text") or "").replace("\n", " ")
        preview = prior_text[:PREVIEW_CHARS]
        if len(prior_text) > PREVIEW_CHARS:
            preview += "..."
        lines.append(f'{item_id}: "{preview}"')

        # Build per-normalized-method best citations.
        # For RESOLVED/STILL_VALID/PROGRESS: pick one has_data=True entry per method.
        # For UNVERIFIABLE: pick one ran entry per method (has_data not required).
        data_best, any_best = best_citation_pools(item, method_map)

        if not any_best:
            lines.append("  (no ran evidence entries)")
        else:
            # Pick >=2 distinct methods for each pool
            data_cites = list(data_best.values())
            data_methods = list(data_best.keys())
            any_cites = list(any_best.values())
            any_methods = list(any_best.keys())

            if len(data_cites) >= 2:
                formatted = ", ".join(f'"{c}"' for c in data_cites[:4])
                lines.append(f"  RESOLVED/STILL_VALID/PROGRESS: [{formatted}] ({', '.join(data_methods[:4])})")
            else:
                lines.append(f"  RESOLVED/STILL_VALID/PROGRESS: insufficient ({len(data_cites)} method with data)")

            if len(any_cites) >= 2:
                formatted = ", ".join(f'"{c}"' for c in any_cites[:4])
                lines.append(f"  UNVERIFIABLE: [{formatted}] ({', '.join(any_methods[:4])})")
            else:
                lines.append(f"  UNVERIFIABLE: insufficient ({len(any_cites)} method ran)")

            # Flag fallback-eligible items where supplemental may provide additional methods
            fallback = item.get("summary", {}).get("fallback_eligible", False)
            if fallback:
                lines.append("  (fallback_eligible: supplemental evidence may provide additional methods)")
        lines.append("")

    return "\n".join(lines) + "\n"


def build_scaffold(trace: dict[str, Any], method_map: MethodMap) -> dict[str, Any]:
    classifications: list[dict[str, Any]] = []
    for item in trace.get("items", []):
        data_best, any_best = best_citation_pools(item, method_map)
        evidence_cited = list(data_best.values())[:4]
        if not evidence_cited:
            evidence_cited = list(any_best.values())[:4]
        classifications.append({
            "item_id": item.get("item_id", "?"),
            "classification": "TODO",
            "evidence_cited": evidence_cited,
            "model_reasoning": "TODO",
            "action": "TODO",
            "escalation_status": "none",
        })

    return {
        "version": CLASSIFICATIONS_SCHEMA_VERSION,
        "classifications": classifications,
        "new_items": [],
        "dedupe_decisions": [],
    }


def supplemental_methods_distinct(
    supplemental_entries: list[dict[str, Any]],
    item_id: str,
) -> set[str]:
    return {e["normalized_method"] for e in supplemental_entries if e["item_id"] == item_id}


def effective_methods_distinct(
    trace_item: dict[str, Any],
    supplemental_entries: list[dict[str, Any]],
    method_map: MethodMap,
) -> set[str]:
    fallback = bool(trace_item["summary"].get("fallback_eligible"))
    trace_set = trace_methods_distinct(trace_item, method_map)
    if not fallback:
        return trace_set
    return trace_set | supplemental_methods_distinct(supplemental_entries, trace_item["item_id"])


def script_trace_anchor_satisfiable(trace_item: dict[str, Any]) -> bool:
    if not trace_item["evidence"]:
        return False
    return any(e.get("has_data") is True for e in trace_item["evidence"])


def build_items_by_id(
    trace: dict[str, Any],
    classifications: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    """Return unified id → item dict combining trace.items (inherited i*) and
    classifications.new_items (session-local n*). New items carry the same
    shape as trace items (item_id, prior_text, evidence[], summary) so
    downstream cite resolution, rule enforcement, and rendering can treat
    them uniformly.

    Raises on i*/n* namespace collision (same id appearing in both).
    """
    items: dict[str, dict[str, Any]] = {it["item_id"]: it for it in trace["items"]}
    for new_item in classifications.get("new_items", []):
        iid = new_item.get("item_id")
        if not iid:
            die("classifications.new_items entry missing item_id", 4)
        if iid in items:
            die(f"classifications.new_items id collision with trace: {iid}", 4)
        if not iid.startswith("n"):
            die(f"classifications.new_items id must start with 'n': {iid}", 4)
        # Stamp a default summary if the model didn't supply one
        summary = new_item.get("summary") or {
            "methods_run": len(new_item.get("evidence", [])),
            "methods_with_data": sum(1 for e in new_item.get("evidence", []) if e.get("has_data")),
            "methods_with_no_data": sum(1 for e in new_item.get("evidence", []) if not e.get("has_data")),
            "methods_failed": 0,
            "fallback_eligible": False,
        }
        items[iid] = {
            "item_id": iid,
            "prior_text": new_item.get("prior_text", ""),
            "prior_carry_prefix": new_item.get("prior_carry_prefix"),
            "tokens_extracted": new_item.get("tokens_extracted", {"paths": [], "symbols": [], "keywords": []}),
            "evidence": new_item.get("evidence", []),
            "summary": summary,
            "_is_new_item": True,
        }
    return items


# ---------------------------------------------------------------------------
# Cite resolution + distinctness
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ResolvedCite:
    source: str       # "evidence" or "supplemental"
    item_id: str
    index: int
    normalized_method: str
    has_data: bool


def resolve_cite(
    cite: str,
    items_by_id: dict[str, dict[str, Any]],
    supplemental_entries: list[dict[str, Any]],
    method_map: MethodMap,
) -> ResolvedCite:
    """Resolve a cite string against the unified items dict. Citations can
    reference either inherited trace items (`i{X}.evidence[Y]`) or
    classifications-supplied new items (`n{X}.evidence[Y]`). Supplemental
    citations remain scoped to inherited items per Decision 1A.
    """
    m = CITE_RE.match(cite)
    if not m:
        raise ValueError(f"malformed cite: {cite!r}")
    iid, src, idx_str = m.group("iid"), m.group("src"), int(m.group("idx"))
    if src == "evidence":
        item = items_by_id.get(iid)
        if item is None:
            raise ValueError(f"cite {cite} references unknown item {iid}")
        if idx_str >= len(item["evidence"]):
            raise ValueError(f"cite {cite} index out of range")
        entry = item["evidence"][idx_str]
        norm = method_map.normalize(entry["method"]) or "unknown"
        return ResolvedCite("evidence", iid, idx_str, norm, bool(entry.get("has_data")))
    # supplemental[] — filter to item's entries by item_id, then index
    item_supps = [e for e in supplemental_entries if e["item_id"] == iid]
    if idx_str >= len(item_supps):
        raise ValueError(f"cite {cite} index out of range in supplemental for {iid}")
    entry = item_supps[idx_str]
    return ResolvedCite("supplemental", iid, idx_str, entry["normalized_method"], bool(entry.get("has_data")))


# ---------------------------------------------------------------------------
# Rules engine — R1–R7
# ---------------------------------------------------------------------------


@dataclass
class RuleFailure:
    item_id: str
    rule: str
    message: str


def enforce_rules(
    items_by_id: dict[str, dict[str, Any]],
    classifications_records: list[dict[str, Any]],
    supplemental_entries: list[dict[str, Any]],
    method_map: MethodMap,
) -> list[RuleFailure]:
    failures: list[RuleFailure] = []

    # Bounded fall-back gate (≤3 items). Inherited items only — new items are
    # session-local and never enter fall-back mode. Evaluated BEFORE R5.
    fallback_items = [
        it for it in items_by_id.values()
        if not it.get("_is_new_item") and it["summary"].get("fallback_eligible")
    ]
    if len(fallback_items) > BOUNDED_FALLBACK_CAP:
        ids = ", ".join(sorted(it["item_id"] for it in fallback_items))
        failures.append(RuleFailure(
            item_id="*",
            rule="bounded_fallback_gate",
            message=(
                f"{len(fallback_items)} items have fallback_eligible=true; cap is "
                f"{BOUNDED_FALLBACK_CAP}. Re-run pickup-verify.py after diagnosing. Items: {ids}"
            ),
        ))
        return failures  # hard fail before per-item evaluation

    # Active classification per item_id (highest classification_version with superseded_by=null)
    per_item_records: dict[str, list[dict[str, Any]]] = {}
    for rec in classifications_records:
        per_item_records.setdefault(rec["item_id"], []).append(rec)

    for item_id, item in items_by_id.items():
        recs = per_item_records.get(item_id)
        if not recs:
            failures.append(RuleFailure(item_id, "schema", "no classification record for item"))
            continue
        active = next((r for r in recs if r["superseded_by"] is None), None)
        if active is None:
            failures.append(RuleFailure(item_id, "schema", "no active classification record (superseded_by=null)"))
            continue
        cls = active["classification"]
        fallback = bool(item["summary"].get("fallback_eligible"))
        anchor_ok = script_trace_anchor_satisfiable(item)

        # R5 — methods_run floor, two-mode. New items are exempt: they have
        # no prior history to verify against. Fall-back mode is inherited-only.
        is_new = bool(item.get("_is_new_item"))
        if not is_new:
            effective = effective_methods_distinct(item, supplemental_entries, method_map)
            if len(effective) < 2:
                mode = "fall-back" if fallback else "normal"
                failures.append(RuleFailure(
                    item_id,
                    "R5",
                    f"effective_methods_run_distinct={len(effective)} (<2) in {mode} mode; got {sorted(effective)}",
                ))

        # Decision 2A — anchor-impossible → UNVERIFIABLE-only. New items are
        # exempt: they enter as UNVERIFIABLE by convention, no anchor needed.
        if not is_new and not anchor_ok and cls != "UNVERIFIABLE":
            failures.append(RuleFailure(
                item_id,
                "Decision2A",
                f"evidence anchor impossible (no evidence[] entry with has_data=true) "
                f"but classification is {cls}; only UNVERIFIABLE is reachable",
            ))

        # Resolve all cites once against the unified items dict
        resolved: list[ResolvedCite] = []
        cite_errors: list[str] = []
        for cite in active.get("evidence_cited", []):
            try:
                resolved.append(resolve_cite(cite, items_by_id, supplemental_entries, method_map))
            except ValueError as e:
                cite_errors.append(str(e))
        for err in cite_errors:
            failures.append(RuleFailure(item_id, "schema", err))

        # R1 / R2 / R3 — corroborated evidence with evidence[] anchor
        # New items are exempt — they have no prior evidence to corroborate.
        if not is_new and cls in {"RESOLVED", "STILL_VALID", "PROGRESS"}:
            rule_name = {"RESOLVED": "R1", "STILL_VALID": "R2", "PROGRESS": "R3"}[cls]
            if len(resolved) < 2:
                failures.append(RuleFailure(
                    item_id, rule_name,
                    f"{cls} requires >=2 evidence_cited entries, got {len(resolved)}",
                ))
            distinct_norms = {c.normalized_method for c in resolved}
            if len(distinct_norms) < 2:
                failures.append(RuleFailure(
                    item_id, rule_name,
                    f"{cls} requires >=2 distinct normalized methods, got {sorted(distinct_norms)}",
                ))
            if not all(c.has_data for c in resolved):
                failures.append(RuleFailure(
                    item_id, rule_name,
                    f"{cls} requires has_data=true on every cited entry",
                ))
            if not any(c.source == "evidence" for c in resolved):
                failures.append(RuleFailure(
                    item_id, rule_name,
                    f"{cls} requires >=1 cite from evidence[] (not supplemental) — "
                    "supplemental-only corroboration forbidden",
                ))

        # R3 — PROGRESS rewrite + reasoning must reference partial-progress cite
        if cls == "PROGRESS":
            new_text = active.get("new_text")
            prior_text = item.get("prior_text")
            if not new_text or new_text == prior_text:
                failures.append(RuleFailure(
                    item_id, "R3",
                    "PROGRESS requires new_text non-null and distinct from prior_text",
                ))
            reasoning = active.get("model_reasoning") or ""
            cited_refs = active.get("evidence_cited", [])
            if not any(ref in reasoning for ref in cited_refs):
                failures.append(RuleFailure(
                    item_id, "R3",
                    "PROGRESS model_reasoning must reference at least one cited evidence entry by index",
                ))

        # R4 — UNVERIFIABLE needs concrete reason
        if cls == "UNVERIFIABLE":
            why = active.get("why_not_verifiable") or ""
            if len(why) < WHY_NOT_VERIFIABLE_MIN:
                failures.append(RuleFailure(
                    item_id, "R4",
                    f"UNVERIFIABLE requires why_not_verifiable >={WHY_NOT_VERIFIABLE_MIN} chars, got {len(why)}",
                ))

        # R6 — [?:3]+ escalation
        prior_prefix = item.get("prior_carry_prefix") or ""
        if not prior_prefix:
            m = CARRY_PREFIX_RE.match(item.get("prior_text") or "")
            if m:
                prior_prefix = m.group(0)
        m = CARRY_PREFIX_RE.match(prior_prefix)
        if m and m.group("n") and int(m.group("n")) >= 3:
            if active["escalation_status"] == "none":
                failures.append(RuleFailure(
                    item_id, "R6",
                    f"[?:{m.group('n')}] item requires escalation_status in "
                    "{surfaced_to_user, deep_verified}, got 'none'",
                ))

        # R7 — semantic role drift: PROGRESS rewrite field and subsumption
        # override_reason must be populated by the model (we can only check presence)
        if active["classification_version"] > 1:
            if not active.get("override_reason"):
                failures.append(RuleFailure(
                    item_id, "R7",
                    "re-classification (classification_version>1) requires override_reason",
                ))

    return failures


# ---------------------------------------------------------------------------
# Merge flow — subsumption + dedupe + ordering
# ---------------------------------------------------------------------------


@dataclass
class MergeDecisions:
    classification_decisions: list[dict[str, Any]] = field(default_factory=list)
    subsumption_decisions: list[dict[str, Any]] = field(default_factory=list)
    dedupe_decisions: list[dict[str, Any]] = field(default_factory=list)
    ordering_decision: dict[str, Any] = field(default_factory=dict)


def active_record(recs: list[dict[str, Any]]) -> dict[str, Any]:
    return next(r for r in recs if r["superseded_by"] is None)


def default_order_tier(
    item: dict[str, Any],
    active: dict[str, Any],
) -> int:
    """Return the default-tiered ordering rank for one merged item.

    Tier order is: NEXT-PRIORITY, visible carry-count [?:N>=3], plain new
    items, STILL_VALID, PROGRESS, UNVERIFIABLE. RESOLVED items are filtered
    earlier and fall through to the lowest rank here if encountered.

    NEXT-PRIORITY detection strips any embedded carry prefix from prior_text
    first, so items carried forward as '[?:N] [NEXT-PRIORITY] …' still land
    in tier 0. Tier 1 mirrors R6 enforcement: `prior_carry_prefix` is
    authoritative when present, otherwise we fall back to matching
    prior_text for the embedded '[?:N]' pattern.
    """
    new_text = active.get("new_text")
    if isinstance(new_text, str) and new_text.startswith("[NEXT-PRIORITY]"):
        return 0
    prior_text = item.get("prior_text", "")
    stripped_prior = CARRY_PREFIX_RE.sub("", prior_text).lstrip()
    if stripped_prior.startswith("[NEXT-PRIORITY]"):
        return 0

    prior_prefix = item.get("prior_carry_prefix") or ""
    if not prior_prefix:
        embedded = CARRY_PREFIX_RE.match(prior_text)
        if embedded:
            prior_prefix = embedded.group(0)
    tier1_match = CARRY_PREFIX_RE.match(prior_prefix)
    if tier1_match and tier1_match.group("n") and int(tier1_match.group("n")) >= 3:
        return 1

    if item.get("_is_new_item"):
        return 2
    classification = active.get("classification")
    if classification == "STILL_VALID":
        return 3
    if classification == "PROGRESS":
        return 4
    if classification == "UNVERIFIABLE":
        return 5
    return 99


def apply_merge_flow(
    items_by_id: dict[str, dict[str, Any]],
    classifications: dict[str, Any],
    explicit_dedupe: list[dict[str, Any]],
) -> tuple[list[str], MergeDecisions]:
    """Apply Phase 3 merge flow: drop RESOLVED, carry/rewrite, subsumption (via
    version-2+ records), dedupe, order. Returns (final_order, decisions).
    """
    records = classifications["classifications"]
    per_item: dict[str, list[dict[str, Any]]] = {}
    for rec in records:
        per_item.setdefault(rec["item_id"], []).append(rec)
    for recs in per_item.values():
        recs.sort(key=lambda r: r["classification_version"])

    decisions = MergeDecisions()

    # Classification step — record the active classification for every item
    for item_id, recs in per_item.items():
        active = active_record(recs)
        decisions.classification_decisions.append({
            "step": "classification",
            "item_id": item_id,
            "classification_version": active["classification_version"],
            "classification": active["classification"],
            "evidence_cited": active.get("evidence_cited", []),
            "rationale_ref": f"classifications.classifications[{records.index(active)}].model_reasoning",
        })

    # Subsumption step — any item with classification_version>1 whose override_reason
    # matches "subsumed by new item {X}" is a subsumption record
    for item_id, recs in per_item.items():
        if len(recs) < 2:
            continue
        active = active_record(recs)
        if active["classification_version"] == 1:
            continue
        override = active.get("override_reason") or ""
        m = re.match(r"subsumed by new item (?P<new>[in]\d+)", override)
        new_id = m.group("new") if m else None
        prior_classifications = [r["classification"] for r in recs if r["classification_version"] < active["classification_version"]]
        decisions.subsumption_decisions.append({
            "step": "subsumption",
            "subsumption_pattern": "one_new_subsumes_one_inherited",
            "inherited_item_ids": [item_id],
            "new_item_id": new_id,
            "competing_new_candidates": [],
            "tie_break_basis": None,
            "inherited_prior_classifications": prior_classifications,
            "decision": "subsumed",
            "re_classification": active["classification"],
            "evidence_cited": active.get("evidence_cited", []),
            "user_confirmation_required": False,
            "user_response": None,
            "user_response_at": None,
        })

    # Dedupe step — accept caller-provided explicit dedupe records, validate
    # enum AND orphan-drop guard (G8 closure: every kept_item_id and every
    # dropped_item_id must already be classified, so dedupe cannot silently
    # drop an item that was never classified). Per_item is built from
    # classifications.classifications above, so per_item.keys() is exactly the
    # set of classified item_ids — the namespace dedupe is allowed to act on.
    # kept_item_id is REQUIRED on every dedupe record (anchors the dedupe to a
    # surviving classified item); null/missing kept_item_id is rejected.
    for i, d in enumerate(explicit_dedupe):
        if d.get("dedupe_rule_id") not in ALLOWED_DEDUPE_RULES:
            die(f"classifications.dedupe_decisions[{i}] invalid dedupe_rule_id: {d.get('dedupe_rule_id')}", 4)
        kept = d.get("kept_item_id")
        if not kept:
            die(f"classifications.dedupe_decisions[{i}] missing required kept_item_id", 4)
        if kept not in per_item:
            die(f"classifications.dedupe_decisions[{i}] kept_item_id '{kept}' has no classification record", 4)
        for dropped in d.get("dropped_item_ids", []):
            if dropped not in per_item:
                die(f"classifications.dedupe_decisions[{i}] dropped_item_ids contains unclassified item '{dropped}'", 4)
        decisions.dedupe_decisions.append({
            "step": "dedupe",
            "kept_item_id": d.get("kept_item_id"),
            "dropped_item_ids": d.get("dropped_item_ids", []),
            "dedupe_rule_id": d["dedupe_rule_id"],
            "rationale_human": d.get("rationale_human", ""),
        })

    # Ordering step — use caller-supplied priority_scores when present,
    # else deterministic: STILL_VALID → PROGRESS → UNVERIFIABLE, original trace order within each
    priority_scores: dict[str, float] = classifications.get("priority_scores", {})
    dropped_by_dedupe = {i for d in decisions.dedupe_decisions for i in d["dropped_item_ids"]}
    final_candidates: list[str] = []
    for item_id, recs in per_item.items():
        if item_id in dropped_by_dedupe:
            continue
        active = active_record(recs)
        if active["classification"] == "RESOLVED" and active["action"] == "drop":
            continue
        final_candidates.append(item_id)

    if priority_scores:
        final_order = sorted(
            final_candidates,
            key=lambda iid: (-priority_scores.get(iid, 0.0), iid),
        )
        ordering_basis = "model_priority_score"
    else:
        item_positions = {iid: idx for idx, iid in enumerate(items_by_id)}
        final_order = sorted(
            final_candidates,
            key=lambda iid: (
                default_order_tier(items_by_id[iid], active_record(per_item[iid])),
                item_positions.get(iid, 9999),
            ),
        )
        ordering_basis = "default_tiered"

    decisions.ordering_decision = {
        "step": "ordering",
        "final_order": final_order,
        "ordering_basis": ordering_basis,
        "priority_scores": priority_scores,
    }
    return final_order, decisions


# ---------------------------------------------------------------------------
# Spot-check (fail-open tool_call_id audit)
# ---------------------------------------------------------------------------


def resolve_session_log_path() -> Path | None:
    session_id = os.environ.get("CLAUDE_SESSION_ID")
    project_dir = os.environ.get("CLAUDE_PROJECT_DIR") or str(Path.cwd())
    # Convention: ~/.claude/projects/{cwd-slug}/{session-id}.jsonl
    slug = project_dir.replace("/", "-")
    if not session_id:
        return None
    candidate = Path.home() / ".claude" / "projects" / slug / f"{session_id}.jsonl"
    return candidate if candidate.exists() else None


def run_spot_check(
    supplemental_entries: list[dict[str, Any]],
) -> dict[str, Any]:
    session_log = resolve_session_log_path()
    result: dict[str, Any] = {
        "session_log_path": str(session_log) if session_log else None,
        "entries_checked": 0,
        "failures": 0,
        "failure_mode": "warning",
    }
    if session_log is None or not supplemental_entries:
        return result

    # Build a set of tool_use_id → content from the session log. JSONL, one msg per line.
    id_to_content: dict[str, str] = {}
    try:
        with session_log.open() as fh:
            for raw in fh:
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                content = (msg.get("message") or {}).get("content") or []
                if not isinstance(content, list):
                    continue
                for block in content:
                    tid = block.get("tool_use_id") or block.get("id")
                    if tid:
                        # Prefer tool_result content if this is a tool_result block
                        body = block.get("content")
                        if body is not None:
                            id_to_content[tid] = body if isinstance(body, str) else json.dumps(body)
    except OSError:
        return result

    for entry in supplemental_entries:
        tid = entry.get("tool_call_id")
        if not tid:
            continue
        result["entries_checked"] += 1
        if tid not in id_to_content:
            result["failures"] += 1
            continue
        # Byte-exact comparison when possible
        expected = entry.get("result")
        expected_str = expected if isinstance(expected, str) else json.dumps(expected)
        if id_to_content[tid] != expected_str:
            result["failures"] += 1
    return result


# ---------------------------------------------------------------------------
# Renderer — audit block + new hint
# ---------------------------------------------------------------------------


def render_audit_block(
    items_by_id: dict[str, dict[str, Any]],
    classifications: dict[str, Any],
    supplemental: dict[str, Any] | None,
    final_order: list[str],
    paths: dict[str, str],
    spot_check: dict[str, Any],
) -> str:
    per_item: dict[str, list[dict[str, Any]]] = {}
    for rec in classifications["classifications"]:
        per_item.setdefault(rec["item_id"], []).append(rec)
    for recs in per_item.values():
        recs.sort(key=lambda r: r["classification_version"])

    lines: list[str] = []
    lines.append("### Pickup Hint Merge")
    lines.append(f"Trace:           {paths.get('trace', '')}")
    lines.append(f"Classifications: {paths.get('classifications', '')}")
    lines.append(f"Supplemental:    {paths.get('supplemental', '(none)')}")
    lines.append(f"Merge log:       {paths.get('merge_log', '')}")
    lines.append("")
    if spot_check["failures"] >= SPOT_CHECK_WARN_THRESHOLD:
        lines.append(
            f"WARNING: supplemental integrity — {spot_check['failures']} tool_call_id spot-check "
            f"failures (threshold={SPOT_CHECK_WARN_THRESHOLD}). Inspect the merge log."
        )
        lines.append("")

    for position, item_id in enumerate(final_order, start=1):
        item = items_by_id[item_id]
        active = active_record(per_item[item_id])
        cls = active["classification"]
        prior_text = item.get("prior_text", "")
        methods_run = item["summary"].get("methods_run", 0)
        methods_with_data = item["summary"].get("methods_with_data", 0)
        cited = active.get("evidence_cited", [])
        tag_prefix = "NEW " if item.get("_is_new_item") else ""
        lines.append(f"{position}. [{tag_prefix}{cls}] {prior_text}")
        lines.append(f"   tried:    {methods_run} methods ({methods_with_data} with data)")
        lines.append(f"   evidence: {', '.join(cited) if cited else '(none)'}")
        if cls == "PROGRESS" and active.get("new_text"):
            lines.append(f"   rewrite:  {active['new_text']}")
        if cls == "UNVERIFIABLE" and active.get("why_not_verifiable"):
            lines.append(f"   reason:   {active['why_not_verifiable']}")
        if active.get("escalation_status") != "none":
            lines.append(f"   escalation: {active['escalation_status']}")
        lines.append("")
    return "\n".join(lines)


def build_new_hint(
    source_hint: dict[str, Any],
    items_by_id: dict[str, dict[str, Any]],
    classifications: dict[str, Any],
    final_order: list[str],
    session_metadata: dict[str, Any] | None,
) -> dict[str, Any]:
    per_item: dict[str, list[dict[str, Any]]] = {}
    for rec in classifications["classifications"]:
        per_item.setdefault(rec["item_id"], []).append(rec)
    for recs in per_item.values():
        recs.sort(key=lambda r: r["classification_version"])

    open_items: list[str] = []
    for item_id in final_order:
        item = items_by_id.get(item_id)
        if item is None:
            continue
        active = active_record(per_item[item_id])
        cls = active["classification"]
        prior_text = item.get("prior_text", "")
        if cls == "PROGRESS" and active.get("new_text"):
            open_items.append(active["new_text"])
        elif cls == "UNVERIFIABLE":
            m = CARRY_PREFIX_RE.match(prior_text)
            prior_n = int(m.group("n")) if (m and m.group("n")) else (1 if m else 0)
            new_n = prior_n + 1
            stripped = CARRY_PREFIX_RE.sub("", prior_text).lstrip()
            stripped = CARRY_PARENTHETICAL_RE.sub("", stripped)
            if prior_n:
                stripped = f"{stripped} (now at [?:{new_n}], was [?:{prior_n}])"
                open_items.append(f"[?:{new_n}] {stripped}")
            else:
                open_items.append(f"[?] {stripped}")
        else:
            open_items.append(prior_text)

    new_hint = dict(source_hint)
    if session_metadata is None:
        sys.stderr.write(
            "pickup-render: no --session-metadata provided; "
            "summary/next_step/session_file/checkpoint_reason inherited from prior hint "
            "(shadow-mode only)\n"
        )
    else:
        for field_name in ("summary", "next_step", "session_file", "checkpoint_reason"):
            new_hint[field_name] = session_metadata[field_name]
        for field_name in ("project", "session_type", "session_peers"):
            if field_name in session_metadata:
                new_hint[field_name] = session_metadata[field_name]
        if "work_mode" in session_metadata:
            new_hint["work_mode"] = session_metadata["work_mode"]
        else:
            new_hint.pop("work_mode", None)
    new_hint["open_items"] = open_items
    new_hint["date"] = dt.date.today().isoformat()
    return new_hint


def enforce_projection_audit(new_hint: dict[str, Any], session_metadata: dict[str, Any] | None) -> None:
    if not session_metadata or session_metadata.get("session_type") != "cross-cutting":
        return
    project = str(session_metadata.get("project") or new_hint.get("project") or "")
    open_items = new_hint.get("open_items") or []
    open_text = "\n".join(str(item) for item in open_items)
    for idx, entry in enumerate(session_metadata.get("projection_audit") or []):
        item = str(entry.get("item") or "")
        targets = [str(target) for target in entry.get("hint_targets") or []]
        if project in targets and item not in open_text:
            die(
                "projection audit failed: "
                f"project {project!r} is targeted by projection_audit[{idx}] but item is absent from open_items",
                4,
            )


# ---------------------------------------------------------------------------
# Merge-log writer
# ---------------------------------------------------------------------------


def write_merge_log(
    merge_log_path: Path,
    trace_path: Path,
    classifications_path: Path,
    supplemental_path: Path | None,
    hint_path: Path,
    hint: dict[str, Any],
    decisions: MergeDecisions,
    spot_check: dict[str, Any],
    project_slug: str,
) -> None:
    session_id = os.environ.get("CLAUDE_SESSION_ID", f"pid-{os.getpid()}")[:8] or f"pid-{os.getpid()}"
    all_decisions: list[dict[str, Any]] = []
    all_decisions.extend(decisions.classification_decisions)
    all_decisions.extend(decisions.subsumption_decisions)
    all_decisions.extend(decisions.dedupe_decisions)
    if decisions.ordering_decision:
        all_decisions.append(decisions.ordering_decision)

    merge_log = {
        "version": MERGE_LOG_SCHEMA_VERSION,
        "generated_at": now_iso(),
        "input_hint_path": str(hint_path),
        "input_hint_version": hint.get("version", 1),
        "session_id": session_id,
        "project_slug": project_slug,
        "trace_path": str(trace_path),
        "classifications_path": str(classifications_path),
        "supplemental_path": str(supplemental_path) if supplemental_path else None,
        "decisions": all_decisions,
        "spot_check": spot_check,
    }
    try:
        merge_log_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = merge_log_path.with_suffix(merge_log_path.suffix + ".tmp")
        tmp.write_text(json.dumps(merge_log, indent=2))
        tmp.replace(merge_log_path)
    except OSError as e:
        die(f"failed to write merge log {merge_log_path}: {e}", 6)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def derive_prefix(trace_path: Path) -> Path:
    return trace_path.with_suffix("")


def main() -> int:
    parser = argparse.ArgumentParser(description="Phase B rules engine + renderer for outro Step 5.5")
    parser.add_argument("--trace", required=True, help="path to Phase A trace JSON")
    parser.add_argument("--hint", default=None, help="path to original pickup hint JSON (required unless --suggest-cites)")
    parser.add_argument("--classifications", default=None, help="default: {prefix}-classifications.json")
    parser.add_argument("--supplemental", default=None, help="default: {prefix}-supplemental.json (optional)")
    parser.add_argument("--merge-log-out", default=None, help="default: {prefix}-merge-log.json")
    parser.add_argument("--audit-out", default=None, help="default: stdout")
    parser.add_argument("--hint-out", default=None, help="if set, write new pickup hint JSON to this path")
    parser.add_argument(
        "--session-metadata",
        default=None,
        help="path to session-metadata.json with {version, summary, next_step, session_file, checkpoint_reason}; "
             "if omitted, those fields are inherited from the prior hint with a stderr warning",
    )
    parser.add_argument("--spot-check", action="store_true", help="enable tool_call_id spot-check")
    parser.add_argument("--project", default=None, help="project slug (default: inferred from trace)")
    parser.add_argument(
        "--suggest-cites",
        action="store_true",
        help="print ready-to-paste evidence_cited arrays per classification type. "
             "Exits after printing; no hint/classifications required.",
    )
    parser.add_argument(
        "--scaffold",
        action="store_true",
        help="print a complete classifications.json scaffold with prefilled evidence_cited arrays. "
             "Exits after printing; no hint/classifications required.",
    )
    args = parser.parse_args()

    trace_path = Path(args.trace).expanduser().resolve()

    # --suggest-cites short-circuits the render flow: load trace + method
    # map only, print the citation suggestion block, exit.
    if args.suggest_cites:
        method_map = load_method_map()
        trace = read_json(trace_path, "trace")
        validate_trace(trace)
        sys.stdout.write(suggest_cites(trace, method_map))
        return 0

    # --scaffold short-circuits the render flow: load trace + method
    # map only, print a complete classifications.json skeleton, exit.
    if args.scaffold:
        method_map = load_method_map()
        trace = read_json(trace_path, "trace")
        validate_trace(trace)
        sys.stdout.write(json.dumps(build_scaffold(trace, method_map), indent=2))
        sys.stdout.write("\n")
        return 0

    if not args.hint:
        die("--hint is required unless --suggest-cites or --scaffold is set", 2)
    hint_path = Path(args.hint).expanduser().resolve()
    prefix = derive_prefix(trace_path)
    classifications_path = Path(args.classifications).expanduser().resolve() if args.classifications \
        else prefix.parent / f"{prefix.name}-classifications.json"
    supplemental_path = Path(args.supplemental).expanduser().resolve() if args.supplemental \
        else prefix.parent / f"{prefix.name}-supplemental.json"
    merge_log_path = Path(args.merge_log_out).expanduser().resolve() if args.merge_log_out \
        else prefix.parent / f"{prefix.name}-merge-log.json"
    session_metadata_path = (
        Path(args.session_metadata).expanduser().resolve()
        if args.session_metadata else None
    )

    method_map = load_method_map()
    trace = read_json(trace_path, "trace")
    hint = read_json(hint_path, "hint")
    classifications = read_json(classifications_path, "classifications")
    supplemental: dict[str, Any] | None = None
    if supplemental_path.exists():
        supplemental = read_json(supplemental_path, "supplemental")
    session_metadata: dict[str, Any] | None = None
    if session_metadata_path is not None:
        session_metadata = read_json(session_metadata_path, "session-metadata")

    # Schema validation
    validate_trace(trace)
    validate_supplemental(supplemental, method_map)
    if session_metadata is not None:
        validate_session_metadata(session_metadata)

    # Synthesize missing items from the hint (fall-back mode)
    hint_items = hint.get("open_items") or []
    synthesized = synthesize_missing_items(trace, list(hint_items))
    if synthesized:
        sys.stderr.write(
            f"pickup-render: synthesized {len(synthesized)} placeholder trace entries for missing items: "
            f"{synthesized}\n"
        )

    # Build the unified items dict (inherited i* + session-local n*)
    items_by_id = build_items_by_id(trace, classifications)
    validate_classifications(classifications, items_by_id)

    supplemental_entries = supplemental["model_supplied_evidence"] if supplemental else []

    # Rules engine
    failures = enforce_rules(
        items_by_id,
        classifications["classifications"],
        supplemental_entries,
        method_map,
    )
    if failures:
        sys.stderr.write(f"pickup-render: {len(failures)} rule violation(s) — refusing to render:\n")
        for f in failures:
            sys.stderr.write(f"  [{f.rule}] {f.item_id}: {f.message}\n")
        return 5

    # Merge flow
    explicit_dedupe = classifications.get("dedupe_decisions", [])
    final_order, decisions = apply_merge_flow(items_by_id, classifications, explicit_dedupe)

    # Spot-check (fail-open)
    spot_check = run_spot_check(supplemental_entries) if args.spot_check else {
        "session_log_path": None,
        "entries_checked": 0,
        "failures": 0,
        "failure_mode": "warning",
    }

    # Merge log
    project_slug = args.project or trace.get("project") or "unknown"
    write_merge_log(
        merge_log_path,
        trace_path,
        classifications_path,
        supplemental_path if supplemental is not None else None,
        hint_path,
        hint,
        decisions,
        spot_check,
        project_slug,
    )

    # Audit block
    audit_block = render_audit_block(
        items_by_id,
        classifications,
        supplemental,
        final_order,
        paths={
            "trace": str(trace_path),
            "classifications": str(classifications_path),
            "supplemental": str(supplemental_path) if supplemental is not None else "(none)",
            "merge_log": str(merge_log_path),
        },
        spot_check=spot_check,
    )
    if args.audit_out:
        try:
            Path(args.audit_out).expanduser().write_text(audit_block)
        except OSError as e:
            die(f"failed to write audit block: {e}", 6)
    else:
        sys.stdout.write(audit_block)
        sys.stdout.write("\n")

    # Optional: new pickup hint
    if args.hint_out:
        new_hint = build_new_hint(
            hint,
            items_by_id,
            classifications,
            final_order,
            session_metadata,
        )
        enforce_projection_audit(new_hint, session_metadata)
        try:
            Path(args.hint_out).expanduser().write_text(json.dumps(new_hint, indent=2))
        except OSError as e:
            die(f"failed to write new hint: {e}", 6)

    return 0


if __name__ == "__main__":
    sys.exit(main())
