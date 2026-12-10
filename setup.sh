#!/usr/bin/env bash
# setup.sh — create a juvant-os v2 company repo. Run it from a clean clone of
# juvant-os checked out at an official GitHub release (never a branch or main):
#
#   git clone --branch <release-tag> https://github.com/juvantlabs/juvant-os.git
#
#   bash setup.sh <company-dir> [--company NAME] [--ceo NAME] [--cos NAME]
#                 [--language LANG] [--legal NAME] [--finance NAME] [--ethics NAME]
#                 [--country CODE]   e.g. it: installs framework/countries/it/ if it exists
#                 [--host PROGRAM]   claude-code (default), vibe (Mistral Vibe) or copilot (GitHub Copilot CLI)
#
# Copies the templates (CLAUDE.md, manifesto.md, roles/, .claude/settings.json,
# .gitignore) once, installs the framework into .claude/ through the update
# script, and creates memory/ and state/. On Mistral Vibe it also writes .vibe/,
# AGENTS.md (a link to CLAUDE.md) and the guard in ~/.vibe/hooks.toml; on GitHub Copilot,
# .github/copilot/settings.json and the guard in ~/.copilot/hooks/. Placeholders it isn't given stay as
# {{…}}: the Chief of Staff fills them with the CEO in the first session.
# Refuses on a juvant-os v1 instance, on an existing v2 install, and on any
# template file that already exists. Nothing is committed.
#
#   bash setup.sh --project-repo <repo> --company-dir <company-repo> --project <slug>
#                 [--shared-with "<who>"]
#
# The same as asking the Chief of Staff to link a repository to a project (the
# project-repo skill, which this calls): useful in scripts and migrations.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
FW="$HERE/framework"

if [[ "${1:-}" == "--project-repo" ]]; then
  PR=""; CD=""; SLUG=""; SHARED=""
  while [[ $# -gt 0 ]]; do
    [[ $# -ge 2 ]] || { echo "setup: $1 needs a value" >&2; exit 2; }
    case "$1" in
      --project-repo) PR="$2" ;; --company-dir) CD="$2" ;; --project) SLUG="$2" ;; --shared-with) SHARED="$2" ;;
      *) echo "setup: unknown option $1" >&2; exit 2 ;;
    esac
    shift 2
  done
  [[ -n "$PR" && -n "$CD" && -n "$SLUG" ]] || { echo "setup: --project-repo needs --company-dir and --project" >&2; exit 2; }
  [[ "$SLUG" =~ ^[a-z0-9][a-z0-9-]{0,60}$ ]] || { echo "setup: bad project slug '$SLUG'" >&2; exit 2; }
  [[ -f "$CD/.claude/skills/project-repo/project-repo.sh" ]] || { echo "setup: $CD is not a juvant-os v2 company repo" >&2; exit 1; }
  # One implementation: the company's own project-repo skill (the CoS runs the same one).
  if [[ -n "$SHARED" ]]; then
    exec bash "$CD/.claude/skills/project-repo/project-repo.sh" install "$PR" --project "$SLUG" --shared-with "$SHARED"
  fi
  exec bash "$CD/.claude/skills/project-repo/project-repo.sh" install "$PR" --project "$SLUG"
fi

[[ $# -ge 1 && "$1" != -* ]] || { sed -n '2,22p' "$0" >&2; exit 2; }

# GitHub API, with the token of the environment if there is one (CI runners share a small anonymous quota).
# The token goes only to api.github.com, read from stdin so it never shows in the process list.
github_api() {
  local token="${GH_TOKEN:-${GITHUB_TOKEN:-}}"
  if [[ -n "$token" && "$1" == https://api.github.com/* ]]; then
    curl -fsSL --retry 2 -H @- "$1" <<< "Authorization: Bearer $token" || curl -fsSL --retry 2 "$1"  # a stale token: anonymously
  else
    curl -fsSL --retry 2 "$1"
  fi
}

# Only an official release installs: HEAD must be exactly a release tag of the
# upstream repo (same commit), the framework unmodified, and the release published
# on GitHub. JUVANT_OS_DEV=1 skips this for the framework's own tests.
if [[ "${JUVANT_OS_DEV:-}" != 1 ]]; then
  REPO_URL="${JUVANT_OS_REPO:-https://github.com/juvantlabs/juvant-os.git}"
  refuse() { echo "setup: $*" >&2; echo "setup: clone an official release: git clone --branch <release-tag> $REPO_URL (releases: https://github.com/juvantlabs/juvant-os/releases)" >&2; exit 1; }
  TAG="$(git -C "$HERE" describe --exact-match --tags HEAD 2>/dev/null)" || refuse "this checkout is not at a release tag"
  [[ -z "$(git -C "$HERE" status --porcelain -- framework setup.sh 2>/dev/null)" ]] || refuse "framework/ or setup.sh has local changes"
  HEAD_SHA="$(git -C "$HERE" rev-parse HEAD)"
  UP_SHA="$(git ls-remote --tags "$REPO_URL" "refs/tags/$TAG" "refs/tags/$TAG^{}" 2>/dev/null | awk '{print $1}' | tail -1)"
  [[ -n "$UP_SHA" && "$UP_SHA" == "$HEAD_SHA" ]] || refuse "$TAG here is not the same commit as $TAG upstream"
  SLUG="${JUVANT_OS_RELEASE_SLUG:-$(sed -nE 's#^(https://|git@)github\.com[/:]([^/]+/[^/]+)$#\2#p' <<< "${REPO_URL%.git}")}"
  github_api "${JUVANT_OS_API:-https://api.github.com}/repos/$SLUG/releases/tags/$TAG" 2>/dev/null | python3 -c '
import json, sys
try: r = json.load(sys.stdin)
except Exception: sys.exit(1)
sys.exit(0 if not r.get("draft") and r.get("tag_name") == sys.argv[1] else 1)' "$TAG" || refuse "GitHub doesn't confirm that $TAG is a published release (if GitHub didn't answer, try again)"
fi
TARGET="$1"; shift
declare -a SUBS=(); COUNTRY=""; HOST="claude-code"
while [[ $# -gt 0 ]]; do
  [[ $# -ge 2 ]] || { echo "setup: $1 needs a value" >&2; exit 2; }
  case "$1" in
    --company) SUBS+=("COMPANY=$2") ;;
    --ceo) SUBS+=("CEO_NAME=$2") ;;
    --cos) SUBS+=("COS_NAME=$2") ;;
    --language) SUBS+=("CEO_LANGUAGE=$2") ;;
    --legal) SUBS+=("LEGAL_NAME=$2") ;;
    --finance) SUBS+=("FINANCE_NAME=$2") ;;
    --ethics) SUBS+=("ETHICS_NAME=$2") ;;
    --country) COUNTRY="$2" ;;
    --host) HOST="$2" ;;
    *) echo "setup: unknown option $1" >&2; exit 2 ;;
  esac
  shift 2
done

[[ "$HOST" == claude-code || "$HOST" == vibe || "$HOST" == copilot ]] || { echo "setup: unknown host '$HOST' (claude-code, vibe or copilot)" >&2; exit 2; }
[[ -z "$COUNTRY" || "$COUNTRY" =~ ^[a-z]{2}(-[a-z]+)?$ ]] || { echo "setup: bad country code '$COUNTRY' (use a lowercase ISO code such as it, fr, de)" >&2; exit 2; }
mkdir -p "$TARGET"; TARGET="$(cd "$TARGET" && pwd)"
[[ -d "$TARGET/.juvant" ]] && { echo "setup: $TARGET is a juvant-os v1 instance (.juvant/ exists). Migrate it instead." >&2; exit 1; }
[[ -f "$TARGET/.claude/juvant-os.json" ]] && { echo "setup: juvant-os v2 is already installed in $TARGET. Use the update skill." >&2; exit 1; }

pairs=(
  "templates/CLAUDE.md:CLAUDE.md"
  "templates/manifesto.md:manifesto.md"
  "templates/roles/legal.md:roles/legal.md"
  "templates/roles/finance.md:roles/finance.md"
  "templates/roles/ethics.md:roles/ethics.md"
  "templates/settings.json:.claude/settings.json"
  "templates/gitignore:.gitignore"
)
if [[ "$HOST" == vibe && ( -e "$TARGET/AGENTS.md" || -L "$TARGET/AGENTS.md" ) ]]; then
  echo "setup: $TARGET/AGENTS.md already exists. Move it away first: on Mistral Vibe it becomes a link to CLAUDE.md." >&2; exit 1
fi
for p in "${pairs[@]}"; do
  [[ -e "$TARGET/${p##*:}" ]] && { echo "setup: $TARGET/${p##*:} already exists. Move it away first; setup never overwrites." >&2; exit 1; }
done
for p in "${pairs[@]}"; do
  mkdir -p "$(dirname "$TARGET/${p##*:}")"
  cp "$FW/${p%%:*}" "$TARGET/${p##*:}"
done

# Fill the placeholders we were given (literal replacement, any characters).
if [[ ${#SUBS[@]} -gt 0 ]]; then
  python3 - "$TARGET" "${SUBS[@]}" <<'PY'
import sys, pathlib
root = pathlib.Path(sys.argv[1])
subs = dict(a.split("=", 1) for a in sys.argv[2:])
for rel in ("CLAUDE.md", "manifesto.md", "roles/legal.md", "roles/finance.md", "roles/ethics.md"):
    p = root / rel
    text = p.read_text(encoding="utf-8")
    for k, v in subs.items():
        text = text.replace("{{" + k + "}}", v)
    p.write_text(text, encoding="utf-8")
PY
fi

mkdir -p "$TARGET/memory/decisions" "$TARGET/memory/knowledge" "$TARGET/memory/journal" "$TARGET/state" "$TARGET/docs"
[[ -e "$TARGET/docs/README.md" ]] || printf '# Documents\n\nLong documents of the company: ADRs, policies, standards, evaluations. Decisions in memory/decisions/ link to them.\n' > "$TARGET/docs/README.md"
[[ -e "$TARGET/memory/README.md" ]] || cp "$FW/templates/memory-README.md" "$TARGET/memory/README.md"
[[ -e "$TARGET/memory/map.md" ]] || printf '# Where things live\n\nNever put secrets here.\n\n| What | Where |\n|---|---|\n' > "$TARGET/memory/map.md"
for d in decisions knowledge journal; do [[ -e "$TARGET/memory/$d/.gitkeep" ]] || : > "$TARGET/memory/$d/.gitkeep"; done
[[ -e "$TARGET/state/.gitkeep" ]] || : > "$TARGET/state/.gitkeep"

if [[ -n "$COUNTRY" ]]; then
  JUVANT_OS_SETUP=1 JUVANT_OS_HOST="$HOST" bash "$FW/skills/update/update.sh" --from "$FW" --target "$TARGET" --country "$COUNTRY" | grep -i 'country' || true
else
  JUVANT_OS_SETUP=1 JUVANT_OS_HOST="$HOST" bash "$FW/skills/update/update.sh" --from "$FW" --target "$TARGET" >/dev/null
  echo "setup: no country pack chosen. Skills stay country-neutral; add one later with: bash .claude/skills/update/update.sh --country <code>"
fi

left=$(grep -ho '{{[A-Z_]*}}' "$TARGET/CLAUDE.md" "$TARGET/manifesto.md" "$TARGET"/roles/*.md 2>/dev/null | sort -u | tr '\n' ' ' || true)
echo "setup: juvant-os v2 installed in $TARGET ($(sed -n 's/.*"version": "\(.*\)".*/\1/p' "$TARGET/.claude/juvant-os.json"))."
[[ -n "$left" ]] && echo "setup: placeholders to fill in the first session: $left"
if [[ "$HOST" == vibe ]]; then
  echo "setup: Mistral Vibe: .vibe/ and AGENTS.md written, and the hard limits guard for this company in ${VIBE_HOME:-~/.vibe}/hooks.toml."
  echo "setup: next: cd $TARGET && git init (if new), then start the Chief of Staff: vibe. Trust the folder when Vibe asks: without that it reads neither the instructions nor the skills. Nothing is committed yet."
elif [[ "$HOST" == copilot ]]; then
  echo "setup: GitHub Copilot: .github/copilot/settings.json written, and the hard limits guard for this company in ${COPILOT_HOME:-~/.copilot}/hooks/juvant-os.json."
  echo "setup: next: cd $TARGET && git init (if new), then start the Chief of Staff: copilot. Trust the folder when Copilot asks: without that it reads neither the instructions nor the skills. Nothing is committed yet."
else
  echo "setup: next: cd $TARGET && git init (if new), then start the Chief of Staff with a fixed name so collaborator sessions can reach it: claude --name cos --remote-control. Nothing is committed yet."
fi
