#!/bin/bash
# Cloud sessions: install kicad-harness from this checkout (with the dev tools) into .venv and
# install its Agent Skill into ~/.claude/skills/kicad-harness, so the session has the skill.
set -euo pipefail

if [ "${CLAUDE_CODE_REMOTE:-}" != "true" ]; then
  exit 0
fi

cd "${CLAUDE_PROJECT_DIR:-.}"

# Install only when this script or pyproject.toml changed since the last good install
hashes=.venv/.session-start.sha256
if ! sha256sum --check --status "$hashes" 2>/dev/null; then
  rm -f "$hashes"
  python3 -m venv .venv
  .venv/bin/pip install --quiet -e '.[dev]'
  sha256sum .claude/hooks/session-start.sh pyproject.toml > "$hashes"
fi

# Every session: the skill from this checkout (rules.md is generated from the catalogue)
.venv/bin/kh agent install claude

if [ -n "${CLAUDE_ENV_FILE:-}" ]; then
  echo "export VIRTUAL_ENV=\"$PWD/.venv\"" >> "$CLAUDE_ENV_FILE"
  echo "export PATH=\"$PWD/.venv/bin:\$PATH\"" >> "$CLAUDE_ENV_FILE"
fi
