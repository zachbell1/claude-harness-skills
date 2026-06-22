# Outro Runtime Spec

Live runtime contract for Step 5.5. Use this file during execution. For design history, see `~/.claude/docs/outro-design.md`.

## Script Contract

### `pickup-verify.py`

Purpose: Phase 1 evidence collector for inherited pickup-hint items.

Invocation:

```bash
~/.claude/scripts/pickup-verify.py \
  --hint {prior-hint.json} \
  --project {project-slug} \
  --repo {absolute-project-path} \
  --out {trace.json}
```

Args:
- `--hint`: required; prior pickup hint JSON
- `--project`: required; project slug
- `--repo`: required; absolute repo path
- `--out`: optional; trace output path; auto-generated if omitted
- `--quiet`: optional; suppress progress logging

Output trace shape:

```json
{
  "version": 1,
  "generated_at": "ISO-8601",
  "hint_path": "abs path",
  "project": "slug",
  "repo": "abs path",
  "items": [
    {
      "item_id": "i0",
      "prior_text": "inherited item text",
      "prior_carry_prefix": null,
      "tokens_extracted": {"paths": [], "symbols": [], "keywords": []},
      "evidence": [
        {
          "method": "path-existence | git-log-keyword | git-log-path | git-show-recent | repo-grep | ob-search | obsidian-qmd | referenced-file-read | repo-state",
          "ran": true,
          "ran_at": "ISO-8601",
          "query": "string",
          "has_data": true,
          "result": {},
          "error": null
        }
      ],
      "summary": {
        "methods_run": 9,
        "methods_with_data": 0,
        "methods_with_no_data": 0,
        "methods_failed": 0,
        "fallback_eligible": false
      }
    }
  ]
}
```

Notes:
- One `items[]` entry per inherited hint item, with `item_id` in `i*` namespace.
- `fallback_eligible: true` means renderer may accept bounded supplemental evidence for that inherited item.

### `pickup-render.py`

Purpose: rules engine, merge flow, audit renderer, and hint writer.

Suggest cites:

```bash
~/.claude/scripts/pickup-render.py --trace {trace.json} --suggest-cites
```

Full render:

```bash
~/.claude/scripts/pickup-render.py \
  --trace {trace.json} \
  --hint {prior-hint.json} \
  --classifications {classifications.json} \
  [--supplemental {supplemental.json}] \
  [--merge-log-out {merge-log.json}] \
  [--audit-out {audit.txt}] \
  [--hint-out {new-hint.json}] \
  [--session-metadata {session-metadata.json}] \
  [--spot-check] \
  [--project {project-slug}]
```

Inputs:
- `--trace`: required
- `--hint`: required unless `--suggest-cites`
- `--classifications`: optional path; defaults to `{prefix}-classifications.json`
- `--supplemental`: optional path; defaults to `{prefix}-supplemental.json` if present
- `--merge-log-out`: optional path; defaults to `{prefix}-merge-log.json`
- `--audit-out`: optional path; defaults to stdout
- `--hint-out`: optional path; writes new pickup hint
- `--session-metadata`: optional JSON with `{"version":1,"summary":"...","next_step":"...","session_file":"...","checkpoint_reason":"..."}`
- `--spot-check`: optional; enables `tool_call_id` spot-check
- `--project`: optional; otherwise inferred from trace
- `--suggest-cites`: optional; prints valid citation indices and exits

Outputs:
- merge log JSON
- human-readable audit block
- new pickup hint JSON if `--hint-out` is set

## R1-R7 Summary

- `R1`: `RESOLVED` needs at least 2 cited entries, 2 distinct normalized methods, `has_data: true` on all cites, and at least 1 cite from `evidence[]`.
- `R2`: `STILL_VALID` has the same evidence requirements as `RESOLVED`.
- `R3`: `PROGRESS` has the same evidence requirements as `RESOLVED`, plus non-empty `new_text` different from `prior_text`, and reasoning that references a cited entry.
- `R4`: `UNVERIFIABLE` requires concrete `why_not_verifiable` text.
- `R5`: every item needs at least 2 distinct effective methods; normal mode counts trace only, fall-back mode counts trace plus supplemental.
- `R6`: inherited `[?:3]` and higher items require `escalation_status` of `surfaced_to_user` or `deep_verified`.
- `R7`: any re-classification (`classification_version > 1`) requires non-empty `override_reason`.
- `R8`: inherited `[?:5]` and higher items require `worth_exploring_decision` of `promote`, `park`, or `kill`. Engine refuses to render without it. This is the decision deadline — unlike R6 (which only requires surfacing), R8 requires resolution.

## Authoring Schema

Author `classifications.json` like this:

```json
{
  "version": 2,
  "classifications": [
    {
      "item_id": "i0",
      "classification": "RESOLVED | STILL_VALID | PROGRESS | UNVERIFIABLE",
      "evidence_cited": ["i0.evidence[0]"],
      "model_reasoning": "free text",
      "action": "carry | carry_with_prefix | carry_with_rewrite | drop",
      "escalation_status": "none | surfaced_to_user | deep_verified",
      "worth_exploring_decision": "null | promote | park | kill",
      "park_revisit_trigger": "null | string (e.g., 'revisit at 25K thoughts')",
      "new_text": null,
      "override_reason": null,
      "why_not_verifiable": null,
      "targeted_checks_run": []
    }
  ],
  "new_items": [
    {
      "item_id": "n0",
      "prior_text": "session-discovered item",
      "prior_carry_prefix": null,
      "tokens_extracted": {"paths": [], "symbols": [], "keywords": []},
      "evidence": [],
      "summary": {
        "methods_run": 0,
        "methods_with_data": 0,
        "methods_with_no_data": 0,
        "methods_failed": 0,
        "fallback_eligible": false
      }
    }
  ],
  "dedupe_decisions": [
    {
      "kept_item_id": "n0",
      "dropped_item_ids": ["n1"],
      "dedupe_rule_id": "exact_text_match | noun_phrase_overlap | semantic_overlap_model_judged | superseded_by_subsumption",
      "rationale_human": "free text"
    }
  ]
}
```

Authoring rules:
- Default path: omit `classification_version` and `superseded_by` — they default to `1` and `null`. Only include them when emitting a re-classification chain.
- Use `new_text` for `PROGRESS` and carry-prefix rewrites.
- Use `why_not_verifiable` for every `UNVERIFIABLE`.
- Use `targeted_checks_run` only when you actually ran follow-up checks.
- Use `new_items[]` only for session-discovered items that passed Step 4 ownership filtering.
- Use `dedupe_decisions[]` only for explicit post-classification dedupe.
- Use `worth_exploring_decision` for `[?:5]+` items (R8). Set to `promote` (rewrite as concrete next-step, drop `[?]` prefix), `park` (move to OB with `parked` tag + `park_revisit_trigger`, drop from hint), or `kill` (drop from hint, capture one-line OB thought explaining why). Null for items below `[?:5]`.
- Use `park_revisit_trigger` only with `worth_exploring_decision: "park"`. Describes what condition would warrant revisiting (e.g., "revisit at 25K thoughts", "revisit after Phase 3 ships").

## Refusal Handling

- Exit `3`: input missing or malformed. Check the trace, hint, classifications, supplemental, and session-metadata paths; fix the file problem first.
- Exit `4`: schema validation failed. Fix JSON shape or enum values; do not retry unchanged input.
- Exit `5`: rules violation. Fix citations, method distinctness, `has_data`, `new_text`, `why_not_verifiable`, or `escalation_status` as indicated. Do not bypass the renderer or hand-author the audit.
