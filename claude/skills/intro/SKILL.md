---
name: intro
description: Get introduced to a project — load full context, review recent work, and surface what's next.
disable-model-invocation: true
---

Get introduced to a project — load full context, review recent work, and surface what's next.

## Input

$ARGUMENTS

Parse the arguments:
- **Project name** (required) — the first argument. Match it against known projects in the project registry (`~/.claude/state/project-registry.json`) and any routing manifest or MEMORY.md you keep. Be fuzzy: "web" matches web-app, "api" matches api-service, "cli" matches cli-tool, etc.
- **`--test`** (optional flag) — if present, also run the project's test suite and report status.
- **`--fast`** (optional flag) — if present, use the deterministic fast pickup path below instead of the full context-loading flow.
- **`--verify`** (optional flag) — if present, run Verify Mode (see below) after the standard steps: fresh-probe each pickup-hint item against live state and issue per-item verdicts.

If no project name is provided, stop and ask for one.

## Fast Path (`--fast`)

When `--fast` is present:

1. Resolve the project through the Project Directory Map below first. Pass the matched canonical `{project-slug}` to the kernel, not the raw user text.
2. Run the shared kernel:

   ```bash
   HARNESS_WORKFLOW_HOME="${HARNESS_WORKFLOW_HOME:-$HOME}"
   "$HARNESS_WORKFLOW_HOME/.claude/scripts/harness-workflow.py" pickup {project-slug} --fast
   ```

3. Parse the JSON output. If the command exits non-zero, report the error and stop.
4. If the JSON includes `effort_hint` and `pickup.next_step` is non-empty,
   prepare an Effort Check section from that hint. If there is no visible next
   step, omit Effort Check entirely; do not infer effort from the project slug
   alone.
5. Present only:
   - Project slug and path
   - Branch, dirty state, stash count, and ahead count when available
   - Current active projects, parked items, and active status when `focus.available` is true
   - Pickup summary and next step
   - Effort Check from `effort_hint` when `pickup.next_step` is visible:
     suggested effort, reason, escalation flags, and advisory/no-runtime-mutation
     policy. Omit it when no visible next step exists.
   - Model Advisory (R1), one line inside Effort Check: classify the visible
     next step against `~/.claude/state/model-recommendations.json` and surface
     the recommended tier/model; if the session's saved default model diverges
     from the recommendation, say so. Advisory only — never mutate /model,
     dispatch params, or configs. Omit the line if the table is missing or no
     class fits.
   - Advisor Check from `advisor_check` when present: consult / skip / defer, with relevant manual advisor and command when applicable. Do not run advisor commands automatically.
   - Top three open items
   - Current blocker
   - Recommended next command
   - Scope warnings, including Active/Parked guardrail warnings
   - Sibling-repo dirt flag: if the pickup hint's `branch` field names repos beyond the project path (cross-repo sessions do this), run `git status --porcelain` on each; when one is dirty, add "⚠ session-touched sibling repo {path} has uncommitted changes — verify before acting (full /intro shows detail)"
6. Do **not** run Steps 1-8 below unless the JSON has `scope_warnings` that require full context or the user asks for the full intro. Focus state is advisory: an explicit `$intro <project>` means orient to that project; active/parked warnings should not redirect to a different project.
7. Do **not** edit files. The fast path is still read-only.

## Project Directory Map

Resolve the matched project name to its path using the **project registry** at `~/.claude/state/project-registry.json`. Read the registry, fuzzy-match the user's input against slug names and keywords, and use the matched project's `path` field (expanding `~`).

If the project has a `parent`, also load the parent's path for git operations (since sub-projects share a git repo with their parent).

If no match is found in the registry, stop and ask for the directory path — do NOT fall back to CWD silently.

Use the resolved path for all git operations (Step 6) and test runs (Step 8).

### Sub-Project Hint Aggregation

When loading a **sub-project** (e.g., `web-frontend`):
- Read pickup hints for both the sub-project AND its parent
- Search session summaries matching the sub-project slug AND the parent slug
- Filter Open Brain by `sub_project` for precision, but also check `project` (parent) for pre-SPRS data

When loading a **parent project** (e.g., `web-platform`):
- Read pickup hints for the parent AND all its `children`
- Present child hints grouped by sub-project
- Search session summaries for all slugs in the family

## Steps

### Step 1: Load Project Memory

Read the relevant memory file(s) from MEMORY.md for the matched project. If the project has multiple related memory files (e.g. web-app has web-app.md, web-app-plan.md, web-app-api.md), read the primary one and scan headers of related ones.

### Step 2: Recent Session Summaries

If Step 5's pickup hint has a `session_file` field, read that file directly from `~/Brain/sessions/` first — it's the exact session summary from the last outro. Then search for 1-2 additional recent summaries to understand the arc.

Otherwise, search `~/Brain/sessions/` for session summaries related to this project. Read the 2-3 most recent ones to understand the arc of recent work, not just the last touch.

For cross-cutting sessions, also search for session files containing peer project slugs (e.g., `*-web-frontend-web-platform-*.md`).

### Step 3: Search Open Brain

Run `deep_search` with the project name and key terms to pull any recent captures, decisions, or context that may not be in session summaries.

### Step 4: Search Obsidian Vault

Search `~/Brain/knowledge/graph/` using `search-vault` or `qmd query` for curated notes related to this project. These contain validated decisions and insights — useful for remembering WHY things are the way they are.

### Step 5: Pickup Hint

Check for a per-project pickup hint left by the last `/outro`:

```bash
cat ~/.claude/.pickup-hints/{project-slug}.json 2>/dev/null
```

Where `{project-slug}` is the matched project name lowercased with spaces/special chars replaced by hyphens (e.g., `web-app.json`). If the file exists and is less than 7 days old, extract:
- `next_step`, `open_items`, `branch`, `pr` — core fields (v1+v2)
- `session_type` — `"single"`, `"sequential"`, or `"cross-cutting"` (v2, absent in v1)
- `session_peers` — other projects from the same session (v2, absent in v1)
- `session_file` — exact filename of the Obsidian session summary (v2, feeds Step 2)

These represent the outro's assessment of what to do next. `open_items` may contain `[shared]` prefixed items — these came from a cross-cutting session and apply to all peer projects.

If the file doesn't exist, skip silently — the user may not have outrod this project recently.

### Step 5.5: Hint Staleness Tripwire (always on)

Pickup hints are a cache of conclusions written at outro time; scheduled automation and peer sessions can invalidate them overnight. Before presenting the hint, run a cheap probe — do NOT deep-verify here:

1. Compare the hint's `date` against evidence of relevant activity since:
   - Commits in the project repo newer than the hint date (visible in Step 6's log)
   - For projects with scheduled loops: logs or result artifacts named by (or produced by) the `next_step` with mtimes newer than the hint — e.g., if the next step says "run X and check its output," check whether X already ran on its own schedule
2. If activity postdates the hint, mark affected items in the output with "⚠ activity since hint — verify before acting" instead of presenting them as current.
3. If the tripwire fires on the headline `next_step` itself, recommend `/intro {project} --verify` in the briefing.

### Step 6: Git History

`cd` into the resolved project directory (from the Project Directory Map above) and run:
- `git log --oneline -30` — recent commits (broad window, not scoped to last session)
- `git branch` — list local branches
- `git status` — any uncommitted work
- `gh pr list --state open` — open PRs (if gh is available and repo has a remote)

### Step 7: Open Items Scan

From everything gathered in Steps 1-6, extract:
- Explicit "next steps" or "open items" from session summaries
- TODOs or planned work from memory files
- In-flight branches or PRs that suggest unfinished work
- Any concerns or blockers flagged in prior sessions
- `[shared]` prefixed items from pickup hints — these came from a cross-cutting session and may also appear in peer projects' hints. Note them as shared context, not duplicates.

When merging open items from pickup hints with items from other sources, deduplicate by content (not source). If a peer project's hint references this project, check its open items for additional context.

### Step 7.3: Worth-Exploring Backlog

Query Open Brain for items tagged `WORTH EXPLORING`, `EXPLORE LATER`, or with `thought_type: "idea"` scoped to this project. Use `deep_search` with query: `"worth exploring deferred ideas future improvements {project-name}"`.

For each result:
1. **Deduplicate** against items already in the pickup hint (match by content similarity, not exact text)
2. **Check completion** — search git log and OB for evidence the item was already shipped (if so, mark as `DONE`)
3. **Check gates** — scan the item text for gate phrases (`gated on`, `blocked by`, `waiting for`, `after .* bake`, `when .* reaches`). If found, attempt to verify whether the gate has cleared:
   - For date-based gates: compare against today's date
   - For volume gates (e.g., "at 25K thoughts"): call `thought_stats` or check the relevant metric
   - For dependency gates (e.g., "after Item 2 bake"): search git log or OB for completion evidence
4. **Assign status**: `READY` (no gate or gate cleared), `GATED` (unmet dependency), `DONE` (already shipped), `DEFERRED` (gate is far out or volume-dependent)

Present as a table in the intro output (see Output section). Limit to 8 items max — prioritize by importance, then recency.

### Step 7.5: Planning Artifact Check

Check for structured planning artifacts (see `~/.claude/rules/common/planning-artifacts.md` for the full convention):

1. Read the project registry entry for a `"planning"` field:
   - `"skip"` → project is intentionally unplanned, note in output but don't nudge
   - `"<path>"` → read artifacts from that path
2. If no `"planning"` field, check convention defaults:
   - `{project-path}/docs/planning/` (in-repo primary — look for `INTENT.md`, `PRD.md`, `architecture.md`, `task-breakdown.md`, or `PLAN.md` for lite plans)
   - `~/.claude/plans/{slug}/` (harness fallback — same file check)
3. If artifacts found:
   - Read frontmatter from each (status, updated date)
   - Read `task-breakdown.md` for module completion status
   - Flag as `stale` if `updated` date is >30 days old (INTENT.md is exempt — anchors don't go stale)
   - **Anchor check** (anchor read-side rule — planning-artifacts.md, artifact #0): if `INTENT.md` exists, read it and surface a one-line anchor summary in Plan Status (invariant count + confirmation state + last clarification date). If design artifacts exist but INTENT.md is MISSING, flag: "No INTENT.md anchor — capture intent on next touch (`provenance: reconstructed`)."
   - Feed task statuses into the Open Items section (Step 7)
4. If NO artifacts found AND the project appears non-trivial (3+ modules in memory, >5 commits, or multiple open items):
   - Add a nudge to the output: "No planning artifacts found. Run `/plan {project-name}` to scope this project."

### Step 8 (optional): Run Tests

Only if `--test` flag was passed:
- Detect the test runner (pytest, npm test, cargo test, go test, etc.)
- Run the full suite
- Report pass/fail count and any failures

## Verify Mode (`--verify`)

Re-derive each pickup-hint conclusion against live state. A hint is a cache of conclusions written at outro; verify mode is cache invalidation. Run it after the standard steps, using the context they loaded.

For the `next_step` and each `open_items` entry:

1. **Identify the evidence** that justified the item — what world-state was it written against, and under what conditions does it stay valid?
2. **Fresh-probe those conditions** — measure, don't trust the hint's numbers: scheduler state (launchctl/crontab), recent logs, DB counts, artifact contents and mtimes, git history since the hint date.
3. **Issue a verdict per item**:
   - `STILL_VALID` — evidence unchanged; keep as written
   - `MOOT` — the world already did it or made it unnecessary
   - `STALE` — numbers/state in the item are wrong; restate with fresh values
   - `DROP` — cost/risk now exceeds benefit; retire with rationale
   - `ELEVATE` — fresh evidence makes it more important than its queued position
   - `REORDER` — still valid but sequencing changed; say what moved and why
4. **Process `[?:N]` conviction counters** — for each, either re-affirm (state the fresh evidence) or retire it. Do not let counters increment without a decision.
5. **Persist the verdicts**: present the verdict table (see Output), then — with the user's confirmation — rewrite `~/.claude/.pickup-hints/{project-slug}.json`: apply the verdicts to `next_step`/`open_items`, keep retired items' rationale out of the file (the session transcript and outro own history), and add `"verified_at": "YYYY-MM-DD"`. Only ever rewrite the hint of the project being introduced — never re-render a peer project's hint (hint-merge race).

Verify mode is the single exception to the read-only rule, limited to that one pickup-hint file and gated on user confirmation.

**When to use**: default for projects whose state moves on schedulers between sessions (e.g., proactive-loops); whenever the Step 5.5 tripwire fires on the headline next step; or when the hint is older than ~3 days on an actively-moving project. Skip on static repos with fresh hints — it costs a dozen probes and returns "all valid."

## Output

Present a structured briefing:

```
## Intro: {project name}

### Last Session
- Date: {date of most recent session summary}
- Summary: {2-3 sentences of what was done}

### Recent Activity ({N} commits over {timespan})
- {grouped by theme, not raw commit list — e.g. "Fixed sector cap calculation", "Added watchdog monitoring"}

### Current State
- Branch: {current branch}
- Uncommitted changes: {yes/no, brief description if yes}
- Open PRs: {list or "none"}
- Test status: {only if --test flag, otherwise omit}

### Key Decisions & Context
- {Important decisions from vault notes or Open Brain that inform current direction}

### Pickup Hint (from last /outro)
- Next step: {next_step from pickup hint, or "no hint on file"}
- Open items: {open_items from pickup hint}
- Session type: {session_type — omit if "single" or absent}
- Session peers: {session_peers — omit if empty or absent}
- Shared items: {[shared] prefixed items separated out — omit if none}
- Staleness: {⚠ flags from Step 5.5 with the postdating activity named — omit if clean}
{omit this section entirely if no pickup hint exists for this project}

### Hint Verification (--verify only)
| Item | Verdict | Fresh evidence |
|------|---------|----------------|
| {short item name} | {STILL_VALID / MOOT / STALE / DROP / ELEVATE / REORDER} | {one-line probe result} |
{follow with the proposed hint rewrite and ask for confirmation before persisting}

### Effort Check
- Suggested effort: {effort_hint.next_step_suggested_effort}
- Reason: {effort_hint.reason}
- Escalate if: {effort_hint.escalate_if}
- Model advisory (R1): {task-class of the visible next step → recommended
  tier/model from ~/.claude/state/model-recommendations.json; when the saved
  default model diverges, add "session default {model} diverges — {recommended}
  advised"; omit this line if the table is missing or no class fits}
- Policy: advisory only; do not mutate runtime effort, profile defaults,
  MCP allowlists, hooks, gateways, services, secrets, auth, or trust.
{omit this section if there is no visible next step or no effort_hint}

### Advisor Check
- Decision: {consult / skip / defer}
- Relevant advisor: {Nate Intel / Globalflows / Alea / none}
- Reason: {why this advisor is or is not relevant}
- Command if consulted: {manual command only; do not auto-run}

### Open Items & Next Steps
1. {prioritized list — merge pickup hint open_items with session/memory items, deduplicate, most important/urgent first}
2. ...
3. ...

### Worth Exploring ({N} items)
| Item | Captured | Gate | Status |
|------|----------|------|--------|
| {item description} | {date} | {gate or "None"} | {READY / GATED / DONE / DEFERRED} |
{omit this section if no worth-exploring items found in OB for this project}

### Plan Status
- Artifacts: {found at docs/planning/ | found at ~/.claude/plans/{slug}/ | NONE — run `/plan {project-name}` to scope}
- Status: {draft | active | complete | stale | skip (intentionally unplanned)}
- Intent anchor: {INTENT.md summary — invariant count, confirmation state, last clarification date | MISSING — capture on next touch (provenance: reconstructed) | omit if no planning artifacts at all}
- Last updated: {date from frontmatter, or N/A}
- Modules: {X/Y complete — from task-breakdown.md, or N/A}
{omit this section if project has "planning": "skip" in registry}

### Concerns / Blockers
- {anything flagged in sessions, memory, or git state — or "None" if clear}
```

## Rules

- Do NOT start working on anything — this is a READ-ONLY orientation. Present the briefing and wait for the user to decide what to tackle. Sole exception: Verify Mode may rewrite the introduced project's own pickup-hint file, after user confirmation.
- Keep the briefing scannable. Use bullets, not paragraphs.
- If a step fails (e.g. no git repo, no session summaries), skip it gracefully and note what's missing.
- If the project name doesn't match anything known, list the known projects and ask the user to clarify.
- Run Steps 1-6 in parallel where possible to minimize latency.
- Prioritize open items by recency and importance, not just chronological order.
