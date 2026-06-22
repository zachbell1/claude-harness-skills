---
name: outro
description: Session: {descriptive title}
disable-model-invocation: true
---

End-of-session command — commit work, persist memory, flush CL observer, surface open items, and leave pickup hints for the next session. Supports single-project and multi-project sessions.

## Input

$ARGUMENTS

Parse the arguments:
- **Project name(s)** (required, but inferable) — one or more project slugs separated by spaces. Fuzzy match each against the Project Directory Map (e.g., "web" matches web-app, "api" matches api-service).
  - **0 projects provided**: Infer from session context using this cascade (stop at first match):

    1. **Intro check** — Scan conversation history for `/intro {project}` calls this session. Each intro names a project explicitly — this is the strongest signal. Only count matches that map to a slug in the project registry (`~/.claude/state/project-registry.json`).
    2. **CWD check** — Resolve CWD against the project registry using longest-prefix match (sub-project paths match before parent paths). **Skip this step if CWD is `~/.claude`** — it's the default Claude Code working directory and too generic to infer `ai-harnesses`.
    3. **Dirty repo scan** — Run `git -C {path} status --porcelain 2>/dev/null` for each top-level project path in the registry (all in parallel). Any repo with uncommitted changes was likely worked on this session.
    4. **Task scan** — Check tasks created this session for project-specific keywords (from the registry keyword lists). Only count matches that map to a slug in the registry.

    **Resolution:**
    - Collect ALL matches across all 4 steps (don't stop at first step with a match — later steps add signal, not redundancy). Deduplicate.
    - If exactly 1 project identified → use it automatically (`session_type = "single"`).
    - If 2+ projects identified → list them and ask the user to confirm which to outro (and session type if 2+).
    - If 0 projects identified → ask the user to specify.
  - **1 project**: `session_type = "single"` — existing single-project flow.
  - **2+ projects**: Ask the user for session type:
    - **sequential** — "I worked on each project independently" (separate summaries, separate hints)
    - **cross-cutting** — "The work spans these projects together" (shared summary, shared open items, per-project git + hints)
- **`--skip-git`** (optional flag) — skip git stage/commit/PR steps.
- **`--skip-memory`** (optional flag) — skip memory persistence steps.
- **`--fast`** (optional flag) — use the deterministic fast checkpoint path below instead of the full outro flow.

## Fast Path (`--fast`)

When `--fast` is present, use the shared kernel instead of the full Phase A / Phase B process.

### Requirements

- Resolve exactly one project. If project inference is ambiguous, ask for the slug.
- Build an explicit one-line `summary` from this session's actual work.
- Build an explicit `next_step` from the current resume point.
- Carry forward only clear open items from this session or the current pickup hint.
- Include Advisor Use in the briefing for non-trivial sessions: use `advisor_use` from the checkpoint JSON when present, then add session-context details for consulted, skipped, deferred, and whether advisor context changed the outcome.
- Include Effort Use in the briefing for non-trivial sessions. Summarize the
  session effort pattern, notable turn-level overrides, actual source
  (`inherited`, `user-directed`, `explicit lane`, or `unknown`), hindsight, and
  tuning note. If exact turn-level effort is not introspectable, say that
  directly instead of inventing telemetry.

### Command

Run the shared kernel by absolute path:

```bash
HARNESS_WORKFLOW_HOME="${HARNESS_WORKFLOW_HOME:-$HOME}"
"$HARNESS_WORKFLOW_HOME/.claude/scripts/harness-workflow.py" checkpoint {project-slug} --fast \
  --summary "{summary}" \
  --next-step "{next_step}" \
  --open-item "{item 1}" \
  --open-item "{item 2}"
```

Use `--dry-run` first if the summary, next step, or open items are uncertain. If the dry run is valid and the user intended a real fast outro, rerun without `--dry-run`.

### Output

Parse the JSON output and report:

- Pickup hint path
- Session note path
- Branch/dirty/ahead state
- Summary
- Advisor Use from `advisor_use` plus session context when material
- Effort Use from session context: session pattern, notable turn-level
  overrides, actual source, hindsight, tuning note, and exact-runtime caveat
- Open items
- Next step

Do not run the full pickup-verify / pickup-render merge pipeline on the fast path. If inherited open items need verification, if there are unrelated dirty files, or if the session is cross-cutting, stop and use the full outro flow.

## Project Directory Map

Resolve each matched project name to its path using the **project registry** at `~/.claude/state/project-registry.json`. Read the registry, match the project slug, and use the `path` field (expanding `~`).

If the project has a `parent`, use the parent's path for git operations (sub-projects share a git repo with their parent). Write pickup hints using the **resolved sub-project slug**, not the parent.

If no match is found in the registry, stop and ask for the directory path — do NOT fall back to CWD silently.

Use the resolved path for all git operations (Step 1a, Step 2).

### Sub-Project Pickup Hints

When writing pickup hints for a sub-project:
- Write to `~/.claude/.pickup-hints/{sub-project-slug}.json` (e.g., `web-frontend.json`)
- Use the resolved sub-project slug in the `project` field of the hint
- Include `parent` field with the parent slug for aggregation by `/intro`
- For sessions spanning multiple sub-projects under the same parent, write separate hints per sub-project touched

## Steps

Run independent work in parallel where there are no dependencies. The handoff path is synchronous; archival work can run after the briefing is shown or in background once Step 5.5 has the data it needs.

### Phase A: Handoff (synchronous)

Run this phase first. It is the trust-critical path that blocks the final pickup hint and the core outro briefing.

### Step 1: Gather Session State (parallel across all projects)

Launch all of these simultaneously — for multi-project sessions, run 1a for EACH project in parallel:

1a. **Git status** (per project) — In each resolved project directory:
  - `git status`
  - `git diff --stat` (staged + unstaged)
  - `git branch --show-current`
  - `git worktree list` (check for orphaned worktrees)
  - `git stash list` (any forgotten stashes)

1a-sweep. **Cross-repo sweep (session-touched repos)** — Enumerate repos this session TOUCHED beyond the resolved project repo(s): scan the conversation for Edit/Write/commit activity under other registry repo paths (e.g., a proactive-loops session editing `~/.claude` skills). Run the same git checks on each. A repo qualifies only if THIS session edited or committed in it — do NOT sweep all registry repos.

1b. **Task inventory** — List all tasks from this session. Note which are completed vs in-progress vs pending.

1c. **CL Observer state** — Check if observer daemon is running:
  - `cat ~/.claude/homunculus/.observer.pid 2>/dev/null && ps -p $(cat ~/.claude/homunculus/.observer.pid) -o pid= 2>/dev/null`
  - `wc -l < ~/.claude/homunculus/observations.jsonl 2>/dev/null` (pending observations count)

1d. **Autopilot check** — `test -f ~/.claude/.autopilot-remote && echo "ACTIVE" || echo "INACTIVE"`

1e. **Skill drafts snapshot** — `ls -1t ~/.claude/skill-drafts/ 2>/dev/null | head -10` (capture before any CL flush, to diff during Phase B)

### Step 2: Git Cleanup (skip if --skip-git)

For each project (run in parallel for multi-project sessions):

If there are uncommitted changes:
1. Show the user a summary of what changed (files modified, lines added/removed)
2. Stage relevant files (exclude `.env`, credentials, secrets)
3. Commit with a descriptive message following conventional commits format
4. **If on a feature branch**: Default to creating a PR (per standing feedback — never ask merge vs PR, just default to PR). Push with `-u` and `gh pr create`.
5. **If on main/master**: Just commit, do not push unless the user explicitly asks.

For session-touched non-project repos found by the 1a-sweep: commit only dirt THIS session created (same staging rules and exclusions); leave peer-session or environmental dirt alone and report it under Environmental State.

If there are orphaned worktrees (worktrees whose branches have been merged or deleted):
- List them and ask if the user wants to clean them up

### Step 4: Open Items Report

Build the open-items set from the task inventory plus this session's actual work. This feeds the pickup hint, so keep it evidence-based and cheap — do NOT do expensive cross-repo or cross-memory archaeology here.

Compile:
1. **Incomplete tasks** — tasks from this session still in-progress or pending
2. **Session blockers** — issues that blocked this session's work and still need resolution
3. **Explicit follow-ups** — test plans or next actions you committed to during this session
4. **Concerns raised** — any `DONE_WITH_CONCERNS` status from agents dispatched this session
5. **Time-sensitive items** — only if this session's work surfaced the deadline, freeze, expiring flag, or countdown directly
6. **Advisor Use** — for non-trivial sessions, record which manual advisors were consulted, skipped, or deferred; include claims used, evidence anchors, and whether the advisor changed the outcome. Do not treat advisor output as downstream execution permission.

**Ownership filter (REQUIRED — apply before writing any NEW item to `open_items` or the pickup hint):**

**Scope:** This filter applies ONLY to NEW candidate items discovered from this session's work. It does NOT apply to items already present in a prior pickup hint. Inherited items from prior hints are backlog, not environmental noise — they are governed by Step 5.5's verify-then-merge rules and get equal-or-greater rigor than new items.

A NEW item qualifies as an open item ONLY if at least one is true:
- It's a task I started but didn't finish this session
- It's a test plan or follow-up I explicitly committed to this session
- It's a blocker I hit that needs resolution before my work can continue
- It's a `DONE_WITH_CONCERNS` from an agent I dispatched this session

A NEW item does NOT qualify if any is true:
- It pre-existed the session and I didn't touch it
- Another session or the user explicitly owns it
- It's environmental state I merely observed during gather (stale PIDs, dead daemons, unrelated dirty files)
- It's a stale artifact from a prior session's flow

**Inherited-item exception (REQUIRED):** The disqualifiers above are about NEW items only. "It pre-existed and I didn't touch it" is NEVER a valid reason to drop an item that is already in a prior pickup hint. Prior-hint items must be classified via Step 5.5 on their own merits.

**Disqualified NEW items** go in a separate "Environmental State" section of the outro briefing ONLY — NEVER in the pickup hint file.

For **cross-cutting** sessions, additionally classify each qualified item as:
- **Per-project** — belongs to a specific project
- **Shared** — applies to all projects in the session (prefix with `[shared]` in hints)

### Step 4.75: Effort Use Summary

For non-trivial sessions, build a compact Effort Use summary for the outro
briefing and session summary. This is hindsight/context, not runtime control.

Fields:

- `session_pattern`: observed or intended pattern, such as "medium
  implementation with high scrutiny during review"
- `turn_level_overrides`: user-directed or task-driven changes, or "none"
- `actual_source`: `inherited`, `user-directed`, `explicit lane`, or `unknown`
- `hindsight`: `appropriate`, `too low`, `too high`, `mixed`, or `unknown`
- `tuning_note`: one actionable note for future sessions, or "none"

If the runtime cannot introspect exact turn-level effort, write:

```text
Actual source: inherited session effort; exact turn-level effort not introspectable
```

Do not put a full per-turn effort history into the pickup hint. The pickup
`effort_hint` remains compact next-step context for `$intro`; detailed Effort
Use belongs in the outro briefing, receipt, or session note.

### Step 4.8: Intent Adherence

For each project whose planning dir contains `INTENT.md` (registry `planning` path or `~/.claude/plans/{slug}/`), read the anchor's invariants and emit a one-line adherence note: `on-intent` | `drifting: <how>` | `intent-unclear: <why>`. Drifting and unclear require the reason; use `intent-unclear` when the anchor is missing context, reconstructed, or contradicted rather than forcing a binary call. Include the line in the outro briefing and in the session summary content passed to outro-archive. Skip silently for projects without an anchor.

### Step 5.5: Merge + Verify Prior Pickup Hint (REQUIRED before Step 6)

This is the accuracy gate for the next session's intro. The pickup hint is a rolling backlog, not a session summary: verify inherited items, merge this session's qualified new items, and leave behind a hint the next session can trust.

For each project getting a new hint, read the existing hint file if one exists:

```bash
cat ~/.claude/.pickup-hints/{project-slug}.json 2>/dev/null
```

**Intro-verify interplay**: an inherited hint may carry `"verified_at": "YYYY-MM-DD"` and items prefixed `RETIRED` — both written by `/intro --verify` (a mid-cycle verdict pass over the hint). Treat `verified_at` as the hint's effective freshness date when newer than `date`. `RETIRED`-prefixed items are tombstones recording already-made drop decisions: classify them `RESOLVED` (evidence: the tombstone's own cited rationale) and drop them — do not re-verify or re-queue the underlying work.

Verification mechanics are implemented in `~/.claude/scripts/pickup-verify.py` and `~/.claude/scripts/pickup-render.py`. **The scripts are the trust boundary** — the renderer refuses to write if R1-R7 do not pass. Use `~/.claude/skills/outro/RUNTIME-SPEC.md` for the live contract and `~/.claude/docs/outro-design.md` only for design history. The 8 load-bearing guarantees remain documented in `~/.claude/skills/outro/cutover-checklist.template.md`.

**Pipeline** (invoke by absolute path; `~/.claude/scripts/` is not on `$PATH`):

1. **Verify.** Run `~/.claude/scripts/pickup-verify.py --hint {prior} --project {slug} --repo {path} --out {trace}`.
2. **Scaffold + fill classifications.** Generate a skeleton with pre-filled citations instead of authoring `classifications.json` from scratch. The scaffold contains `TODO` placeholders that must be filled before the renderer will accept it:

   ```bash
   ~/.claude/scripts/pickup-render.py --trace {trace} --scaffold > {scaffold}
   cp {scaffold} {classifications}
   ```

   Then fill the `TODO` placeholders in `{classifications}`:
   - Set `classification` to `RESOLVED`, `STILL_VALID`, `PROGRESS`, or `UNVERIFIABLE`
   - Write `model_reasoning`
   - Set `action` to `carry`, `carry_with_prefix`, `carry_with_rewrite`, or `drop`

   The scaffold already pre-fills `evidence_cited` with the best available citations per item, preferring `has_data` evidence and falling back to any ran evidence when needed. Add `new_text` for `PROGRESS` / rewrite items, add `why_not_verifiable` for `UNVERIFIABLE` items, add session-discovered items to `new_items[]`, and add `dedupe_decisions[]` only for explicit post-classification dedupes. Use `~/.claude/skills/outro/RUNTIME-SPEC.md` for the full schema. Omit `classification_version` and `superseded_by` on the normal path — they default to `1` and `null`. Only include them when emitting a re-classification chain.
3. **Supplemental (exceptional only).** Write `supplemental.json` ONLY when an inherited item has `fallback_eligible: true` AND trace evidence alone cannot meet R5's 2-method minimum. This is a rescue path, not a default step — skip entirely on the normal path.
4. **Render.** Run `~/.claude/scripts/pickup-render.py --trace {trace} --hint {prior} --classifications {classifications} [--supplemental {supplemental}] --session-metadata {session-metadata} --hint-out {hint-out} --merge-log-out {merge-log} --audit-out {audit}`.
5. **Refusal handling.** Follow `RUNTIME-SPEC.md` for renderer exits `3`, `4`, and `5`. Fix the inputs or classifications; do NOT bypass the renderer's rules.
6. **Copy audit verbatim.** The renderer's audit block is authoritative. Copy it into the outro output's "Pickup Hint Merge" section unchanged.

If `pickup-verify.py` crashes before producing a usable trace, stop, report the crash in the outro briefing, and carry the failure forward as an open item. Do NOT hand-wave a new pickup hint from memory.

### Step 6: Next Session Pickup Hints

Write one pickup hint file per project to `~/.claude/.pickup-hints/{project-slug}.json`:

```bash
mkdir -p ~/.claude/.pickup-hints
```

#### Single Session

```json
{
  "version": 2,
  "date": "YYYY-MM-DD",
  "project": "{project name}",
  "summary": "{one-line summary of what was worked on}",
  "open_items": [
    "{most important open item}",
    "{second most important}"
  ],
  "branch": "{current branch name}",
  "pr": "{PR URL if one was created, null otherwise}",
  "next_step": "{the single most important thing to do next session}",
  "session_type": "single",
  "session_peers": [],
  "session_file": "{filename of the Obsidian session summary}"
}
```

#### Sequential Session

One hint per project, each with its own `open_items` and `next_step`:

```json
{
  "version": 2,
  "date": "YYYY-MM-DD",
  "project": "{project name}",
  "summary": "{one-line summary of what was done on THIS project}",
  "open_items": ["{project-specific items}"],
  "branch": "{current branch}",
  "pr": null,
  "next_step": "{next step for THIS project}",
  "session_type": "sequential",
  "session_peers": ["{other project slugs in this session}"],
  "session_file": "{this project's session summary filename}"
}
```

#### Cross-Cutting Session

One hint per project. All share the same `session_file`. Shared open items get `[shared]` prefix:

```json
{
  "version": 2,
  "date": "YYYY-MM-DD",
  "project": "{project name}",
  "summary": "{one-line summary of the shared work}",
  "open_items": [
    "[shared] {item that applies to all peer projects}",
    "{item specific to this project}"
  ],
  "branch": "{current branch}",
  "pr": null,
  "next_step": "{next step for THIS project}",
  "session_type": "cross-cutting",
  "session_peers": ["{other project slugs}"],
  "session_file": "{shared session summary filename}"
}
```

**Schema v2 fields** (additive — v1 readers ignore unknown fields):

| Field | Type | Description |
|-------|------|-------------|
| `version` | `number` | Always `2`. Absent in v1 hints (treated as 1). |
| `session_type` | `"single" \| "sequential" \| "cross-cutting"` | How this hint was generated. |
| `session_peers` | `string[]` | Other projects that were part of the same session. Empty for single. |
| `session_file` | `string` | Filename of the Obsidian session summary (enables direct lookup by intro). |

**Important**: Shared open items (applicable to all peer projects) are merged into `open_items` with a `[shared]` prefix — NOT in a separate field. This ensures v1 readers (session-start.js without v2 support) still display them.

The `{project-slug}` is the project name lowercased with spaces/special chars replaced by hyphens (e.g., `web-app.json`, `web-frontend.json`). Each project's hint persists as a **rolling backlog across sessions** — the next outro merges new work into the existing hint per Step 5.5, it does NOT blindly overwrite.

These files are read at session start to provide per-project continuity.

### Step 7: Cleanup

1. **Remove autopilot flag** if active: `rm -f ~/.claude/.autopilot-remote`
2. **Report running loops** — Check for any `/loop` instances still active. Don't stop them automatically (they may be intentional watchers), but inform the user.
3. **Report background agents** — If any agents are still running, list them.

Show the handoff briefing after Phase A completes. It must include the Session Settlement (when anything is unsettled), Git, Open Items, Pickup Hint Merge, Environmental State, Cleanup, and Next Session Pickup sections. Phase B can keep running afterward and update the Memory / CL Observer sections once the archival work finishes.

### Phase B: Archive (background)

This phase is delegated to the named background agent `outro-archive`. Spawn it as soon as Step 5.5 has produced the data it needs; do NOT wait for it before showing the handoff briefing.

Dispatch payload:
- `project_slugs[]`
- `session_type`
- `session_summary`
- `effort_use` with session pattern, turn-level overrides, actual source,
  hindsight, tuning note, and exact-runtime caveat when applicable
- `intent_adherence[]` (per-project adherence notes from Step 4.8, when anchors exist)
- `key_decisions[]`
- `open_items[]` or per-project open items
- `branch_state`
- `skill_drafts_before` (from Step 1e)
- `observer_state` (from Step 1c)
- `skip_memory`
- `created_or_modified_agents_or_skills[]`

The `outro-archive` agent owns:
- `CL Observer Flush (Step 3)`
- `Open Brain capture (Step 5a)`
- `MEMORY.md updates (Step 5b)`
- `Obsidian session summary (Step 5c)`
- `Session pruning (Step 5d)`
- `Manifest drift check (Step 5e)`

Show the Phase A briefing immediately after Steps 6-7 complete. If the background agent has not returned yet, leave the Memory and CL Observer sections in placeholder form and let the archive agent fill them when it reports back.

## Output

Present a structured outro briefing. For multi-project sessions, show per-project sections:

### Single-Project Output

```
## Session Outro

### Session Settlement
- {unsettled items from THIS session, each with an explicit settle-now-or-carry call: unaddressed >=P2 review findings (Codex rounds, code/python/security-reviewer), still-running background agents, in-flight commits or unpushed PR branches. Surface only — no blocking gate; findings <= P3 are settled enough to carry. Omit this section entirely if nothing is unsettled.}

### Git
- Committed: {commit hash + message, or "no changes" or "skipped"}
- PR: {PR URL, or "n/a"}
- Worktrees: {clean, or list orphaned}

### Memory (from background agent)
- Open Brain: {captured / skipped / pending}
- Session log: {file path written, or "pending"}
- MEMORY.md: {updated / no changes / pending}
- Manifest: {in sync / WARNING: drift detected / pending}

### CL Observer (from background agent)
- Observations flushed: {N, "skipped", or "pending"}
- New skill drafts: {list, "none", or "pending"}
- Patterns: {brief summary, "no new patterns", or "pending"}

### Open Items ({N} total)
1. {most important}
2. ...

### Advisor Use
- Consulted: {advisor + question + material claims, or "none"}
- Skipped: {advisor + reason, or "none"}
- Deferred: {advisor + reason, or "none"}
- Outcome impact: {changed plan / confirmed direction / no effect / not applicable}
- Downstream policy: {no automatic routing or mutation unless separately scoped}

### Effort Use
- Session pattern: {observed/intended pattern, or "unknown"}
- Turn-level overrides: {notable overrides, or "none"}
- Actual source: {inherited / user-directed / explicit lane / unknown; include exact-runtime caveat when not introspectable}
- Hindsight: {appropriate / too low / too high / mixed / unknown}
- Tuning note: {one future adjustment, or "none"}

### Intent Adherence (only for projects with an INTENT.md anchor)
- {project}: {on-intent | drifting: <how> | intent-unclear: <why>}

### Pickup Hint Merge (REQUIRED if prior hint existed)
Verification audit for items inherited from the previous hint. Every line MUST show both **outcome** and **effort**. A naked label is insufficient — effort traces are how we catch silent bails.

**Required fields per item** (no exceptions, no single-check shortcut):
- `prior_text` — the item text as it appeared in the previous hint (with its existing prefix if any)
- `tried` — **>=2 distinct verification methods** for every classification (RESOLVED, PROGRESS, STILL VALID, UNVERIFIABLE). The only exception: UNVERIFIABLE may substitute one method with a concrete abstractness reason (e.g., "inherently cross-session watch"), but it still requires at least one concrete attempt.
- `evidence` — positive evidence for RESOLVED/PROGRESS/STILL VALID, or "none conclusive" for UNVERIFIABLE
- `result` — the text written into the new hint, or `dropped`

- **RESOLVED:** `{prior_text}` | tried: {method1; method2} | evidence: {commit / file / OB thought / note — positive proof it was addressed} | result: dropped
- **PROGRESS:** `{prior_text}` | tried: {method1; method2} | evidence: {positive proof of partial progress} | result: `{new updated text}`
- **STILL VALID:** `{prior_text}` | tried: {method1; method2} | evidence: {proof still open — e.g., file still exists AND grep confirms line still broken} | result: carried
- **UNVERIFIABLE [?]:** `{prior_text}` | tried: {method1; method2 — or method1 + "inherently abstract: {reason}"} | evidence: none conclusive | why_not_verifiable: {concrete reason — "watch over N runs", "inherently cross-session", etc. — vague framing forbidden} | result: `[?] {text}` (first classification) OR `[?:N] {text}` (incremented carry count)

Do not omit `tried`, `evidence`, or `result`. If a field is not applicable, write `n/a` with a reason. **Stale `[?]` escalation:** if any inherited item has a `[?:3]` or higher prefix in the prior hint, flag it explicitly as `STALE [?]` and show what deeper verification was attempted this outro, OR surface it to the user in the briefing for an explicit keep/drop decision.

**Worth-exploring decision deadline (`[?:5]+`):** Items at `[?:5]` or higher have survived 5+ sessions without resolution. These MUST be resolved — surfacing alone is no longer sufficient. Present the item to the user with three options:
- **Promote** — rewrite as a concrete next-step (drops `[?]` prefix, becomes a real open item with actionable scope)
- **Park** — move to Open Brain with tag `parked` and a revisit trigger (e.g., "revisit at 25K thoughts"). Drop from pickup hint. Capture via `capture_thought` with `trust_tier: "shared"`.
- **Kill** — drop from pickup hint. Capture a one-line OB thought explaining why it was killed (prevents future re-discovery of the same idea).

Set `worth_exploring_decision` in `classifications.json` per `RUNTIME-SPEC.md` R8.

**Gate-check on inherited items:** During verification of inherited items, check for gate phrases in the item text: `gated on`, `blocked by`, `waiting for`, `after .* bake`, `when .* reaches`. If a gate phrase is detected:
1. Attempt to verify whether the gate has cleared (check git log for the gated work, OB for resolution captures, file existence, or metric values)
2. If cleared: classify as `PROGRESS` and rewrite the item to remove the gate language, noting it as "ready now"
3. If still blocked: classify as `STILL_VALID` and carry with the gate intact

Omit this section entirely only if no prior hint existed.

### Environmental State (observed, not owned by this session)
- {stale PIDs, dead daemons, unrelated dirty files, items handled elsewhere — or omit this section if nothing observed}

### Cleanup
- Autopilot: {was active, now removed / was inactive}
- Running loops: {list or "none"}

### Next Session Pickup
> {the "next_step" value — what to start with next time}
```

### Multi-Project Output

Same structure as single-project, with these differences:

- **Git**: one sub-heading per project (commit + PR), then shared worktree status
- **Open Items**: group by `Shared ({N})` then per-project `{project} ({N})`
- **Pickup Hint Merge**: one block per project that had a prior hint (same audit format as single-project)
- **Next Session Pickup**: one line per project (`> {project}: {next_step}`)
- **Memory, CL Observer, Environmental State, Cleanup**: unchanged (shared across projects)

## Rules

- **The outro is an accuracy-first handoff document, not a closure ritual.** Its single job is to leave behind a pickup hint the next session can trust without re-litigating. If there is tension between speed and accuracy anywhere in this skill, accuracy wins.
- **Do NOT start unrelated new implementation work.** Step 5.5 verification is required handoff work, not scope creep — it IS the work.
- **Default to PR** for feature branches — never ask merge vs PR.
- **Never commit `.env` or credential files** even if they show in git status.
- **Be concise everywhere except pickup-hint verification.** The merge audit must be complete enough to show `tried`, `evidence`, and `result` for each inherited item. Shallow verification is a silent trust failure — treat it as a bug, not a shortcut.
- **Always write pickup hints** even if `--skip-memory` is passed.
- **If git operations fail** (no repo, merge conflicts, etc.), skip gracefully and note in output.
- **If CL observer is not running**, skip the flush and note it.
- **Prune sessions quietly** — just report count deleted, don't list each file.
- **Capture to Open Brain BEFORE writing the session summary** — the thought capture informs the summary, not the other way around.
- **Parallel git operations** — For multi-project sessions, run git status/commit for each project in parallel. Never serialize what can run concurrently.
- **Always ask for session type** when 2+ projects — never auto-classify as sequential vs cross-cutting.
- **Spawn `outro-archive` in background once Step 5.5 is complete** and pass the required structured payload; the user-facing briefing must not block on Phase B.
