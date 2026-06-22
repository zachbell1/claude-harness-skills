# claude-harness-skills — full `/intro` & `/outro` with enforcement

The **complete** session-continuity skills for Claude Code — the same `/intro`
and `/outro` the author runs, including the verification engine that makes the
handoff *trustworthy*, not just convenient.

If you want the dependency-free, install-in-30-seconds version, use the
[portable fork](https://github.com/zachbell1/claude-session-skills) instead. This
repo is the full thing: more capable, more setup.

## The two skills

- **`/intro <project>`** — read-only orientation: loads git history, recent
  session notes, the last session's pickup hint, planning artifacts, and (if you
  enable Tier B) vector/vault memory. Briefs you and stops.
- **`/outro <project>`** — handoff: commits (defaults to a PR on feature
  branches), then **verifies and merges** a rolling pickup hint for next time and
  writes a session note.

## What makes this the "full" version

The headline difference from the portable fork is **enforcement**. The outro's
hint-merge runs through `pickup-verify.py` + `pickup-render.py`, and the renderer
**refuses to write** a new hint unless every inherited item passes verification
rules (R1–R7) — at least two independent evidence methods per carried item, real
proof for "resolved," and so on. The fork keeps the same *discipline* in prose;
this repo *guarantees* it in code.

Also included that the fork drops: the `--fast` JSON kernel, a project registry
for fuzzy project resolution, the `outro-archive` background agent, multi-project
sessions, and hooks for optional vector/vault memory.

## Install

```bash
git clone https://github.com/<you>/claude-harness-skills
cd claude-harness-skills
./setup.sh          # Tier A: the engine, fully working
```

Then add your projects to `~/.claude/state/project-registry.json` and restart
Claude Code. Full instructions — including the optional **Tier B** (Open Brain,
Obsidian, qmd) and **Tier C** (daemons) — are in **[SETUP.md](SETUP.md)**.

## Three tiers of "working"

| Tier | What | How |
|---|---|---|
| **A** | The skills + the enforcement engine | `./setup.sh` — runs on python3 + git alone |
| **B** | Connected memory (vector search, vault notes) | You provision Open Brain / Obsidian / qmd |
| **C** | Ecosystem daemons (CL observer, loop fleet) | macOS-specific; outro skips them when absent |

The engine **degrades gracefully**: without Tier B/C it still runs and still
enforces hint-merge correctness on git + filesystem evidence — it just skips the
external evidence sources rather than failing.

## What's on disk after install

| Path | Purpose |
|---|---|
| `~/.claude/skills/{intro,outro}/` | the skills |
| `~/.claude/scripts/{harness-workflow,pickup-verify,pickup-render}.py` | the engine |
| `~/.claude/agents/outro-archive.md` | background archival agent |
| `~/.claude/state/project-registry.json` | your projects (you edit this) |
| `~/.claude/.pickup-hints/{slug}.json` | the rolling per-project hint |
| `~/.claude/.venv/` | the engine's Python venv (httpx) |

## License

MIT — see [LICENSE](LICENSE).
