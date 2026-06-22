#!/usr/bin/env bash
# Installer for the full-harness /intro and /outro skills + enforcement engine.
# Installs into ~/.claude (override with CLAUDE_HOME). Idempotent: re-running
# updates the payload and leaves your registry + runtime state untouched.
#
# What it does:
#   1. creates a venv at <claude>/.venv with httpx (the engine's one dependency)
#   2. copies skills/, scripts/, agents/, and the generic state file into <claude>/
#   3. repoints the two script shebangs at that venv so they "just run"
#   4. scaffolds state/project-registry.json from the example (only if absent)
#   5. creates the runtime dirs (pickup-hints, state/pickup-traces, sessions)
#
# It does NOT install Open Brain, Obsidian, qmd, or any daemon — those are the
# optional Tier-B/Tier-C features documented in SETUP.md. The engine runs and
# enforces hint-merge correctness on git + filesystem evidence alone.

set -euo pipefail

[ -n "${BASH_SOURCE[0]:-}" ] || { echo "Error: run this script directly, don't pipe into bash." >&2; exit 1; }
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="$REPO/claude"
DEST="${CLAUDE_HOME:-$HOME/.claude}"

[ -d "$SRC" ] || { echo "Error: payload not found at $SRC — run from the repo root." >&2; exit 1; }
case "$DEST" in /|/skills|/tmp/*) echo "Error: refusing suspicious CLAUDE_HOME: $DEST" >&2; exit 1 ;; esac

echo "Installing full-harness skills into: $DEST"
mkdir -p "$DEST"

# 1. Python venv with the one dependency ----------------------------------------
PYBIN="$(command -v python3 || true)"
[ -n "$PYBIN" ] || { echo "Error: python3 not found on PATH." >&2; exit 1; }
VENV="$DEST/.venv"
if [ ! -x "$VENV/bin/python3" ]; then
  echo "• creating venv at $VENV"
  "$PYBIN" -m venv "$VENV"
fi
echo "• installing dependencies (httpx)"
"$VENV/bin/python3" -m pip install --quiet --upgrade pip >/dev/null
"$VENV/bin/python3" -m pip install --quiet -r "$REPO/requirements.txt"

# 2. Copy payload (skills, scripts, agent, generic state) ------------------------
copy_into() {  # copy_into <subdir>
  local sub="$1"
  mkdir -p "$DEST/$sub"
  cp -R "$SRC/$sub/." "$DEST/$sub/"
  echo "• installed $sub/"
}
copy_into skills/intro
copy_into skills/outro
copy_into scripts
copy_into agents
mkdir -p "$DEST/state"
cp "$SRC/state/model-recommendations.json" "$DEST/state/model-recommendations.json"
echo "• installed state/model-recommendations.json"

# 3. Repoint script shebangs at the venv so they run without activation ----------
VENV_PY="$VENV/bin/python3"
for f in harness-workflow.py pickup-verify.py pickup-render.py; do
  tmp="$(mktemp)"
  { printf '#!%s\n' "$VENV_PY"; tail -n +2 "$DEST/scripts/$f"; } > "$tmp"
  mv "$tmp" "$DEST/scripts/$f"
  chmod +x "$DEST/scripts/$f"
done
echo "• shebangs pointed at $VENV_PY"

# 4. Scaffold the project registry (never overwrite an existing one) -------------
if [ ! -f "$DEST/state/project-registry.json" ]; then
  cp "$SRC/state/project-registry.example.json" "$DEST/state/project-registry.json"
  echo "• scaffolded state/project-registry.json (edit it to add your projects)"
else
  echo "• kept your existing state/project-registry.json"
fi

# 5. Runtime dirs ----------------------------------------------------------------
mkdir -p "$DEST/.pickup-hints" "$DEST/state/pickup-traces" "$DEST/sessions"
echo "• ensured runtime dirs (.pickup-hints, state/pickup-traces, sessions)"

cat <<EOF

Done. Next steps:
  1. Edit your projects into:  $DEST/state/project-registry.json
  2. (Optional) point session notes at ~/.claude/sessions instead of ~/Brain:
        export HARNESS_WORKFLOW_SESSIONS_DIR="$DEST/sessions"
     (add it to your shell profile so it persists)
  3. Restart Claude Code, then try:  /intro <project>   and   /outro <project>

Optional Tier-B features (Open Brain, Obsidian/qmd) and Tier-C (CL observer) are
documented in SETUP.md. Without them the engine still runs and enforces
hint-merge correctness — it just skips those evidence sources.
EOF
