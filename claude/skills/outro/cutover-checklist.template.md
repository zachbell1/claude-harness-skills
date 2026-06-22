# Outro Pipeline Cutover Checklist (TEMPLATE)

> **This is the template.** At Phase D cutover time, copy this file to
> `~/.claude/state/pickup-traces/cutover-checklist.md` and fill in the slots.
> The live checklist must be Codex-reviewed before flipping the primary path
> (DESIGN.md:834).

**Cutover date:** {YYYY-MM-DD}
**Pipeline version:** pickup-verify.py @ {commit}, pickup-render.py @ {commit}
**SKILL.md version pre-cutover:** {commit}
**Codex reviewer:** {model + run_id}
**Final sign-off:** {user}

## Phase C Gate Evidence

| Gate condition | Status | Evidence |
|---|---|---|
| 3+ shadow outros, zero divergence on axes C/D/E | ☐ | Trace IDs: {list} |
| Latency ≤3 min on 3 shadow runs | ☐ | Measurements: {list} |
| No `[?:3]+` items skipped escalation | ☐ | All carry `surfaced_to_user` or `deep_verified` |
| This checklist Codex-reviewed | ☐ | Review path: {} |

## Load-Bearing Guarantees Preservation

For each guarantee, fill in: where the new pipeline enforces it, how
preservation is verified, the evidence cite, and a 3-state status. The
3-state status (PRESERVED / DEGRADED / BROKEN) is intentional — it
captures the "weakened but not broken" case where a guarantee is
preserved in spirit but with caveats that need to be documented before
cutover proceeds.

### G1: Verify every inherited item before merge — no bulk drop, no silent overwrite
- **Enforced by:** Three-stage chain. (1) `synthesize_missing_items()` (`pickup-render.py:254-287`) creates placeholder trace entries with `fallback_eligible: true` and `methods_with_data: 0` for any hint item missing from the script trace, so inherited items can never silently disappear. (2) Bounded fall-back gate (`pickup-render.py:438-454`, `BOUNDED_FALLBACK_CAP = 3`) hard-fails the render with rule `bounded_fallback_gate` if more than 3 items need synthesis, preventing bulk-drop scenarios. (3) Decision 2A's script-trace anchor forces synthesized placeholders to classify UNVERIFIABLE only — items with `methods_with_data == 0` cannot reach RESOLVED/STILL_VALID/PROGRESS.
- **Verification method:** Inspect trace artifact from a real outro; for any item with `_engine_synthesized: true`, confirm classifications.json marked it UNVERIFIABLE OR the render refused. Negative test: submit a hint with 4+ missing items, confirm engine refuses with `bounded_fallback_gate` rule failure.
- **Evidence cite:** `pickup-render.py:254-287` (synthesize_missing_items), `pickup-render.py:438-454` (bounded fall-back gate), `pickup-render.py:{line}` (Decision 2A enforcement in enforce_rules)
- **Status:** ☐ PRESERVED ☐ DEGRADED ☐ BROKEN
- **Notes:**

### G2: ≥2 distinct verification methods per item, unconditional
- **Enforced by:** Engine R5 — `effective_methods_run_distinct >= 2` at render time, two-mode (trace-only normal / trace+supplemental fall-back determined by `summary.fallback_eligible`)
- **Verification method:** Engine refuses to render any item with `<2` distinct methods; verified via negative test "R1 single-cite"
- **Evidence cite:** `pickup-render.py:{line}` (R5 enforcement), test fixture path
- **Status:** ☐ PRESERVED ☐ DEGRADED ☐ BROKEN
- **Notes:**

### G3: RESOLVED requires positive evidence
- **Enforced by:** Engine R1 — RESOLVED needs ≥2 cited distinct methods + `has_data: true` + script-trace anchor (Decision 2A). Items with `methods_with_data == 0` can ONLY classify UNVERIFIABLE.
- **Verification method:** Negative test — fixture with anchor-only/no-data attempts a RESOLVED, engine refuses
- **Evidence cite:** `pickup-render.py:{line}` (R1 + Decision 2A enforcement), test fixture path
- **Status:** ☐ PRESERVED ☐ DEGRADED ☐ BROKEN
- **Notes:**

### G4: Open Brain and Obsidian are first-class evidence, not fallbacks
- **Enforced by:** Phase 1 method battery in pickup-verify.py runs `ob-search` (script-trace name in `pickup-verify-method-map.json`'s `ob` namespace) and `obsidian-qmd` (script-trace name in the `obsidian` namespace) as canonical methods, sitting alongside file/grep/git-history methods in the same closed normalization map, NOT flagged as fallback-only. Engine refuses any supplemental entry with a method not in the map.
- **Verification method:** Read pickup-verify-method-map.json; confirm `normalized.ob.script_trace = ["ob-search"]` and `normalized.obsidian.script_trace = ["obsidian-qmd"]` are present. Run a real outro with items referencing OB/vault content; confirm both methods appear in `trace.items[*].evidence[*].normalized_method`.
- **Evidence cite:** `pickup-verify-method-map.json` (normalized.ob, normalized.obsidian), `pickup-verify.py:{line}` (method dispatch for ob-search + obsidian-qmd)
- **Status:** ☐ PRESERVED ☐ DEGRADED ☐ BROKEN
- **Notes:**

### G5: Effort traces visible in audit — `prior_text | tried | evidence | result`
- **Enforced by:** `render_audit_block()` (`pickup-render.py:788-835`) emits per-item lines: `[{tag}{cls}] {prior_text}`, `tried: N methods (M with data)`, `evidence: {cite list or '(none)'}`, conditional `rewrite:` (PROGRESS only), conditional `reason:` (UNVERIFIABLE only), conditional `escalation:` (when status != none). DESIGN.md guarantee 5's `prior_text | tried | evidence | result` framing is rendered as multiple labeled lines per item, not a literal pipe-delimited row. The audit block also unconditionally emits `Trace: {path}`, `Classifications: {path}`, `Supplemental: {path}`, `Merge log: {path}` reference lines at the top (`pickup-render.py:804-807`) — these are always-present by construction, NOT a refuse-on-missing guard. Trace reference cannot be omitted because the renderer always writes it.
- **Verification method:** Inspect rendered audit from a real outro. Confirm: (1) every item shows `tried` + `evidence` lines, (2) PROGRESS items show `rewrite`, (3) UNVERIFIABLE items show `reason`, (4) escalated items show `escalation`, (5) the four reference path lines (`Trace:`, `Classifications:`, `Supplemental:`, `Merge log:`) are present at the top of the briefing.
- **Evidence cite:** `pickup-render.py:788-835` (render_audit_block), sample audit output path
- **Status:** ☐ PRESERVED ☐ DEGRADED ☐ BROKEN
- **Notes:**

### G6: `[?]` carry-count escalation — `[?:3]+` items must be deeply verified or surfaced
- **Enforced by:** Engine R6 — `[?:3]+` items require non-`none` `escalation_status` (`surfaced_to_user` or `deep_verified`); engine refuses to render otherwise
- **Verification method:** Negative test — fixture with `[?:3]` item lacking escalation_status, engine refuses
- **Evidence cite:** `pickup-render.py:{line}` (R6 enforcement), test fixture path
- **Status:** ☐ PRESERVED ☐ DEGRADED ☐ BROKEN
- **Notes:**

### G7: Inherited items get equal-or-greater rigor than new items
- **Enforced by:** Phase B's `build_items_by_id()` unifies inherited (`i*`) and new (`n*`) namespaces; R5 applies uniformly. Step 4 ownership filter applies only to new items at hint-build time, never to inherited items at verification time (SKILL.md "Inherited-item exception").
- **Verification method:** Read `enforce_rules()` — confirm no branch on item ID prefix; confirm SKILL.md prose still excludes inherited items from Step 4 filter
- **Evidence cite:** `pickup-render.py:{line}` (build_items_by_id, enforce_rules), `outro/SKILL.md:{line}` (inherited-item exception)
- **Status:** ☐ PRESERVED ☐ DEGRADED ☐ BROKEN
- **Notes:**

### G8: Dedupe AFTER classification, not before
- **Enforced by:** `apply_merge_flow()` step order (`pickup-render.py:603-690`) — classification step (~621-630) → subsumption step (~634-658) → dedupe step (~660-688). Dedupe records are processed after the `per_item` classification dict is built, so every dedupe loop iteration runs against an already-classified namespace. The dedupe loop enforces four guards: (1) `dedupe_rule_id` must be in the closed enum (`exact_text_match | noun_phrase_overlap | semantic_overlap_model_judged | superseded_by_subsumption`), (2) `kept_item_id` must be present and non-null (anchors the dedupe to a surviving classified item), (3) `kept_item_id` must have a classification record, and (4) every `dropped_item_id` must have a classification record (orphan-drop guard, added in response to Codex round-1 review on commit 2831b17 + tightened in response to round-1 review on commit 65b25c3). All four guards `die()` with rc=4 on violation.
- **Verification method:** Run the negative+positive test driver: `python3 ~/.claude/scripts/test-orphan-drop-guard.py`. Expects three PASS lines: `NEGATIVE_ORPHAN_DROP` (rc=4, error names the unclassified item + "unclassified"), `NEGATIVE_MISSING_KEPT` (rc=4, error names "kept_item_id" + "missing"), and `POSITIVE` (rc=0). Also inspect the merge log v2 from a real outro and confirm `dedupe_decisions[]` entries all reference items present in the classifications array.
- **Evidence cite:** `pickup-render.py:603-690` (apply_merge_flow), `pickup-render.py:660-684` (dedupe loop with rule_id + kept + dropped guards), `~/.claude/scripts/test-orphan-drop-guard.py` (re-runnable negative+positive test, self-contained fixtures)
- **Status:** ☐ PRESERVED ☐ DEGRADED ☐ BROKEN
- **Notes:**

## Cutover Sign-Off

- ☐ All 8 guarantees marked PRESERVED (any DEGRADED requires explicit user acknowledgment in Notes; any BROKEN blocks cutover)
- ☐ Codex final review complete, no P1/P2 findings unresolved
- ☐ DESIGN.md and AGENTS.md updated to reflect cutover (Phase E item, can be folded into Phase D commit)
- ☐ Rollback path documented (re-enable old loop alongside new pipeline if regression detected post-cutover)

**Approved by:** {user signature/timestamp}
