# Setup

This repo ships the **full** `/intro` and `/outro` skills plus their enforcement
engine — the same files the author runs, not a simplified fork. "Working" comes
in three tiers; `setup.sh` gets you **Tier A** (the engine, fully functional) in
one command. Tiers B and C are optional and need infrastructure a git clone
can't provide.

```
Tier A  the engine            ← setup.sh, runs anywhere with python3 + git
Tier B  connected memory      ← you provision: Open Brain (Supabase), Obsidian, qmd
Tier C  ecosystem/daemons     ← macOS-specific: CL observer, loop fleet
```

---

## Tier A — the engine (one command)

```bash
git clone <this-repo> claude-harness-skills
cd claude-harness-skills
./setup.sh
```

This creates a venv (`~/.claude/.venv`) with the engine's single dependency
(`httpx`), copies the skills/scripts/agent into `~/.claude/`, repoints the script
shebangs at the venv, scaffolds `state/project-registry.json`, and makes the
runtime dirs. Install elsewhere with `CLAUDE_HOME=/path ./setup.sh`.

Then:

1. **Add your projects** to `~/.claude/state/project-registry.json` (the skills
   match the project you name against `slug` + `keywords`, and use `path` for
   git). One entry per project; `parent`/`children` are only for monorepos.
2. **Point session notes somewhere you like** (default is `~/Brain/sessions`):
   ```bash
   export HARNESS_WORKFLOW_SESSIONS_DIR="$HOME/.claude/sessions"
   ```
   Add that to your shell profile so it persists. (You do **not** need Obsidian —
   this is just a directory of markdown files.)
3. **Restart Claude Code**, then use `/intro <project>` and `/outro <project>`.

### What Tier A gives you

- Both skills, full logic (not the degraded fork).
- The `--fast` kernel (`harness-workflow.py pickup` / `checkpoint`).
- **The enforcement pipeline** — `pickup-verify.py` + `pickup-render.py`. This is
  the real upgrade: the renderer **refuses to write** a new pickup hint unless
  inherited items pass verification rules R1–R7. The core evidence methods are
  git history + filesystem checks, which need nothing external.

### Tier-A requirements

- `python3` (3.10+) and `git` on PATH.
- `gh` (optional) for the outro's "default to PR" step.
- `ripgrep` (optional) — the verifier prefers `rg` but falls back gracefully.

---

## Tier B — connected memory (optional, you provision)

These make the skills *persist* and *search* memory across sessions. The client
code ships; the services don't. Each is independent — add the ones you want.

### Open Brain (vector/semantic memory)

`pickup-verify.py` queries Open Brain as one evidence source (degrades to "not
available" when absent). To enable:

1. Stand up your own Supabase project and the Open Brain schema + MCP server
   (separate project — not included here).
2. Put its credentials in an `.env` and point the verifier at it:
   ```bash
   export OPEN_BRAIN_ENV="$HOME/path/to/open-brain/.env"
   ```
3. For the skills' `deep_search` / `capture_thought` steps, add the Open Brain
   **MCP server** to your Claude Code config.

Without it: the OB evidence method and the OB capture/search steps simply no-op.

### Obsidian + qmd (vault notes + keyword index)

The skills search a knowledge vault for context, and the verifier can use `qmd`
as an evidence source.

1. Install Obsidian and create a vault.
2. Add the **obsidian MCP** to Claude Code; for vault search add **qmd** and
   build its index over the vault.
3. The `outro-archive` agent writes session summaries to your vault's
   `sessions/` dir — align `HARNESS_WORKFLOW_SESSIONS_DIR` with it if you want
   them in the vault.

Without it: vault-search steps skip and `qmd` evidence returns "not available."

---

## Tier C — ecosystem / daemons (optional, macOS, mostly skippable)

The author's outro also flushes a **CL observer** daemon (`homunculus`) and
coordinates a launchd **loop fleet**. These are macOS-specific background systems
not included here. The outro *detects* them and **skips when they're not
running** — you lose nothing by omitting them. Only pursue Tier C if you want to
build out that observability layer yourself.

---

## Environment variables

All optional — sensible defaults if unset.

| Variable | Default | Purpose |
|---|---|---|
| `CLAUDE_HOME` | `~/.claude` | Install location (setup.sh) |
| `HARNESS_WORKFLOW_HOME` | `~` | Base home for the engine |
| `HARNESS_WORKFLOW_CLAUDE_DIR` | `~/.claude` | Claude config dir |
| `HARNESS_WORKFLOW_STATE_DIR` | `~/.claude/state` | Registry + traces |
| `HARNESS_WORKFLOW_REGISTRY` | `<state>/project-registry.json` | Project registry path |
| `HARNESS_WORKFLOW_SESSIONS_DIR` | `~/Brain/sessions` | Where session notes are written |
| `OPEN_BRAIN_ENV` | `~/Desktop/open-brain/.env` | Open Brain credentials (Tier B) |

---

## Updating

`git pull` in the clone, then re-run `./setup.sh`. It refreshes the payload and
**keeps** your registry and runtime state (hints, traces, sessions).

## Uninstall

Remove the installed files: `rm -rf ~/.claude/skills/{intro,outro}
~/.claude/scripts/{harness-workflow,pickup-verify,pickup-render}.py
~/.claude/scripts/pickup-verify-method-map.json
~/.claude/agents/outro-archive.md ~/.claude/.venv`. Your registry, hints, and
session notes are left alone unless you delete them too.

## Troubleshooting

- **`/intro` or `/outro` not found** — restart Claude Code; confirm files landed
  under `~/.claude/skills/`.
- **`ModuleNotFoundError: httpx`** — the script shebang isn't pointing at the
  venv; re-run `./setup.sh`, or check `head -1 ~/.claude/scripts/pickup-verify.py`.
- **"project not found"** — add it to `~/.claude/state/project-registry.json`
  (match on `slug` or a `keyword`).
- **Renderer refuses to write the hint (exit 3/4/5)** — that's the enforcement
  working. See `~/.claude/skills/outro/RUNTIME-SPEC.md` for what each refusal
  means; fix the inputs rather than bypassing it.
