#!/usr/bin/env bash
# setup.sh and the update script: fresh install, refusals, placeholders, and an
# update between two tags of a local framework repo that changes only FILES paths.
set -uo pipefail
export JUVANT_OS_DEV=1  # setup from this working copy, not a release
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PASS=0; FAIL=0
ok() { echo "  ok   $1"; PASS=$((PASS+1)); }
no() { echo "  FAIL $1"; FAIL=$((FAIL+1)); }
check() { if eval "$2"; then ok "$1"; else no "$1"; fi; }
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
export VIBE_HOME="$T/vibe-home"  # the Mistral Vibe guard goes here, never in the real ~/.vibe
export COPILOT_HOME="$T/copilot-home"  # and Copilot's, never in the real ~/.copilot
g() { git -c user.email=t@example.invalid -c user.name=t -c init.defaultBranch=main "$@"; }

echo "== setup"
C="$T/acme"
# shellcheck disable=SC2034  # read inside check()'s eval
out=$(bash "$ROOT/setup.sh" "$C" --company "Acme & Co" --ceo "Ada Rossi" --cos Nora --language Italian 2>&1); rc=$?
check "setup exits 0" "[[ $rc == 0 ]]"
check "CLAUDE.md filled (special characters kept)" "grep -q 'Acme & Co — Chief of Staff' '$C/CLAUDE.md' && grep -q 'You are Nora' '$C/CLAUDE.md'"
check "unfilled placeholders listed" "[[ \"\$out\" == *'{{LEGAL_NAME}}'* ]]"
check "framework in .claude/" "[[ -f '$C/.claude/hooks/juvant_hooks.py' && -f '$C/.claude/agents/legal.md' && -f '$C/.claude/skills/decision/SKILL.md' ]]"
check "settings from the template" "cmp -s '$ROOT/framework/templates/settings.json' '$C/.claude/settings.json'"
check "memory README installed" "[[ -f '$C/memory/README.md' ]] && cmp -s '$ROOT/framework/templates/memory-README.md' '$C/memory/README.md'"
check "memory and state created" "[[ -d '$C/memory/decisions' && -d '$C/memory/journal' && -f '$C/memory/map.md' && -d '$C/state' ]]"
check "version recorded" "grep -q '\"version\"' '$C/.claude/juvant-os.json'"
check "templates not copied into .claude/" "[[ ! -e '$C/.claude/templates' ]]"

echo "== setup refusals"
bash "$ROOT/setup.sh" "$C" >/dev/null 2>&1; check "second setup refused" "[[ $? == 1 ]]"
mkdir -p "$T/v1/.juvant"; bash "$ROOT/setup.sh" "$T/v1" >/dev/null 2>&1; check "v1 instance refused" "[[ $? == 1 && ! -e '$T/v1/CLAUDE.md' ]]"
mkdir -p "$T/mine"; echo "my own" > "$T/mine/CLAUDE.md"; bash "$ROOT/setup.sh" "$T/mine" >/dev/null 2>&1
check "existing CLAUDE.md never overwritten" "[[ \$? == 1 && \$(cat '$T/mine/CLAUDE.md') == 'my own' ]]"

echo "== Mistral Vibe"
V="$T/onvibe"
bash "$ROOT/setup.sh" "$V" --company Acme --host vibe >/dev/null 2>&1; rc=$?
check "setup --host vibe exits 0" "[[ $rc == 0 ]]"
check "host recorded" "grep -q '\"host\": \"vibe\"' '$V/.claude/juvant-os.json'"
check "AGENTS.md is a link to CLAUDE.md" "[[ -L '$V/AGENTS.md' && \$(readlink '$V/AGENTS.md') == CLAUDE.md ]]"
check ".vibe/ written" "grep -q 'vibe-limits' '$V/.vibe/hooks.toml' && grep -q 'skill_paths' '$V/.vibe/config.toml' && [[ -f '$V/.vibe/agents/legal.toml' ]]"
check "the guard knows the company" "grep -qF '$V' '$VIBE_HOME/hooks.toml'"
check "a Claude Code company gets nothing of Vibe" "[[ ! -e '$C/.vibe' && ! -L '$C/AGENTS.md' ]] && grep -q '\"host\": \"claude-code\"' '$C/.claude/juvant-os.json'"
rm "$V/.vibe/hooks.toml"
JUVANT_OS_SETUP=1 bash "$V/.claude/skills/update/update.sh" --from "$ROOT/framework" --target "$V" >/dev/null 2>&1
check "update keeps the host and repairs .vibe/" "grep -q '\"host\": \"vibe\"' '$V/.claude/juvant-os.json' && grep -q 'vibe-limits' '$V/.vibe/hooks.toml'"
mkdir -p "$T/hasagents"; echo "mine" > "$T/hasagents/AGENTS.md"
bash "$ROOT/setup.sh" "$T/hasagents" --host vibe >/dev/null 2>&1
check "existing AGENTS.md: setup refused" "[[ \$? == 1 && \$(cat '$T/hasagents/AGENTS.md') == mine && ! -e '$T/hasagents/CLAUDE.md' ]]"
bash "$ROOT/setup.sh" "$T/badhost" --host emacs >/dev/null 2>&1; check "unknown host refused" "[[ \$? == 2 ]]"

echo "== GitHub Copilot"
P="$T/oncopilot"
bash "$ROOT/setup.sh" "$P" --company Acme --host copilot >/dev/null 2>&1; rc=$?
check "setup --host copilot exits 0" "[[ $rc == 0 ]]"
check "host recorded" "grep -q '\"host\": \"copilot\"' '$P/.claude/juvant-os.json'"
check "Claude Code-only skills off" "grep -q 'start-collaborator' '$P/.github/copilot/settings.json'"
check "the guard knows the company" "grep -qF '$P' '$COPILOT_HOME/hooks/juvant-os.json'"
check "same settings as Claude Code, no AGENTS.md" "cmp -s '$ROOT/framework/templates/settings.json' '$P/.claude/settings.json' && [[ ! -e '$P/AGENTS.md' ]]"
check "a Claude Code company gets nothing of Copilot" "[[ ! -e '$C/.github' ]]"
rm "$COPILOT_HOME/hooks/juvant-os.json"
JUVANT_OS_SETUP=1 bash "$P/.claude/skills/update/update.sh" --from "$ROOT/framework" --target "$P" >/dev/null 2>&1
check "update keeps the host and repairs the guard" "grep -q '\"host\": \"copilot\"' '$P/.claude/juvant-os.json' && grep -qF '$P' '$COPILOT_HOME/hooks/juvant-os.json'"

echo "== country packs"
K="$T/withit"; bash "$ROOT/setup.sh" "$K" --country it >/dev/null 2>&1
check "setup --country it records the country" "grep -q '\"country\": \"it\"' '$K/.claude/juvant-os.json' && grep -q '\"country_pack\": \"framework\"' '$K/.claude/juvant-os.json'"
check "Italian pack installed" "[[ -f '$K/.claude/country/legal.md' && -f '$K/.claude/country/finance.md' && -f '$K/.claude/country/locale.md' ]]"
check "no temporary pack files installed" "! ls '$K/.claude/country/' | grep -q '^_'"
N="$T/withde"; bash "$ROOT/setup.sh" "$N" --country de >/dev/null 2>&1
check "unknown country: recorded, no pack" "grep -q '\"country\": \"de\"' '$N/.claude/juvant-os.json' && grep -q '\"country_pack\": \"none\"' '$N/.claude/juvant-os.json' && [[ ! -d '$N/.claude/country' ]]"
check "no --country: no pack" "[[ ! -d '$C/.claude/country' ]] && grep -q '\"country\": \"\"' '$C/.claude/juvant-os.json'"
bash "$ROOT/setup.sh" "$T/badcc" --country 'it;rm' >/dev/null 2>&1; check "bad country code refused" "[[ \$? != 0 ]]"

echo "== project code repo"
PRJ="$T/helix-code"; mkdir -p "$PRJ"; echo "# Helix" > "$PRJ/README.md"
bash "$ROOT/setup.sh" --project-repo "$PRJ" --company-dir "$C" --project helix >/dev/null 2>&1; rc=$?
check "project repo setup exits 0" "[[ $rc == 0 ]]"
check "hooks and settings installed" "[[ -f '$PRJ/.claude/hooks/juvant_hooks.py' && -f '$PRJ/.claude/settings.json' ]]"
check "company manifesto copied" "cmp -s '$C/manifesto.md' '$PRJ/.claude/company-manifesto.md'"
check "project CLAUDE.md points to the project memory" "grep -q 'memory/projects/helix/' '$PRJ/.claude/CLAUDE.md' && grep -q '@company-manifesto.md' '$PRJ/.claude/CLAUDE.md'"
check "own README untouched" "[[ \$(cat '$PRJ/README.md') == '# Helix' ]]"
SH="$T/helix-pm"; mkdir -p "$SH"
bash "$ROOT/setup.sh" --project-repo "$SH" --company-dir "$C" --project helix --shared-with 'the co-founders "A&B"' >/dev/null 2>&1
check "shared repo recorded (quotes kept as valid JSON)" "python3 -c 'import json,sys; assert json.load(open(sys.argv[1]))[\"shared_with\"] == \"the co-founders \\\"A&B\\\"\"' '$SH/.claude/juvant-os-project.json'"
check "shared repo CLAUDE.md warns the reader is external" "grep -q 'This repository is shared with' '$SH/.claude/CLAUDE.md'"
check "unshared repo has no shared warning" "! grep -q 'shared with' '$PRJ/.claude/CLAUDE.md'"
check "company repo gets docs/" "[[ -f '$C/docs/README.md' ]]"
PRS="$C/.claude/skills/project-repo/project-repo.sh"
bash "$PRS" sharing "$PRJ" "the auditors" >/dev/null
check "sharing on: record and notice" "grep -q '\"shared_with\": \"the auditors\"' '$PRJ/.claude/juvant-os-project.json' && grep -q 'shared with the auditors' '$PRJ/.claude/CLAUDE.md'"
bash "$PRS" sharing "$PRJ" "the auditors and the bank" >/dev/null
check "sharing changed: one notice only" "[[ \$(grep -c 'This repository is shared with' '$PRJ/.claude/CLAUDE.md') == 1 ]] && grep -q 'the auditors and the bank' '$PRJ/.claude/CLAUDE.md'"
bash "$PRS" sharing "$PRJ" "everyone (public repository)" --ours >/dev/null
check "ours: recorded, notice says the CEO confirms merges" "grep -q '\"company_owned\": true' '$PRJ/.claude/juvant-os-project.json' && grep -q 'the CEO confirms every merge' '$PRJ/.claude/CLAUDE.md'"
bash "$PRS" sharing "$PRJ" "the auditors" >/dev/null
check "shared again without --ours: no longer ours" "! grep -q company_owned '$PRJ/.claude/juvant-os-project.json'"
bash "$PRS" sharing "$PRJ" "x" --nope >/dev/null 2>&1; check "unknown sharing option refused" "[[ \$? != 0 ]]"
bash "$PRS" sharing "$PRJ" none >/dev/null
check "sharing off: record empty, notice gone" "grep -q '\"shared_with\": \"\"' '$PRJ/.claude/juvant-os-project.json' && ! grep -q 'This repository is shared with' '$PRJ/.claude/CLAUDE.md'"
check "no local path in the record" "! grep -q company_repo '$PRJ/.claude/juvant-os-project.json' && ! grep -qF '$T' '$PRJ/.claude/juvant-os-project.json'"
PUB="$T/helix-oss"; mkdir -p "$PUB"
bash "$PRS" install "$PUB" --project helix --shared-with "everyone (public repository)" --ours --minimal >/dev/null; rc=$?
check "minimal install exits 0" "[[ $rc == 0 ]]"
# shellcheck disable=SC2034  # read inside check()'s eval
pubfiles=$(cd "$PUB/.claude" && find . -type f | sort | tr '\n' ' ')
check "minimal: only the hard-limit files" "[[ \"\$pubfiles\" == './CLAUDE.md ./hooks/juvant_hooks.py ./hooks/limits.json ./juvant-os-project.json ./juvant-os.json ./settings.json ' ]]"
check "minimal: no manifesto copy or import" "[[ ! -e '$PUB/.claude/company-manifesto.md' ]] && ! grep -q 'manifesto' '$PUB/.claude/CLAUDE.md'"
check "minimal: public notice written" "grep -q 'This repository is shared with everyone (public repository)' '$PUB/.claude/CLAUDE.md' && grep -q 'the CEO confirms every merge' '$PUB/.claude/CLAUDE.md'"
bash "$PRS" sharing "$PUB" "everyone (public repository)" --ours >/dev/null
check "minimal: notice kept when sharing is rewritten" "[[ \$(grep -c 'This repository is shared with' '$PUB/.claude/CLAUDE.md') == 1 ]]"
check "minimal: no local path in the record" "! grep -q company_repo '$PUB/.claude/juvant-os-project.json'"
printf '{"project": "helix", "company_repo": "/home/someone/acme", "shared_with": ""}\n' > "$PUB/.claude/juvant-os-project.json"
bash "$PRS" sharing "$PUB" "everyone (public repository)" --ours >/dev/null
check "an old record loses its local path" "! grep -q company_repo '$PUB/.claude/juvant-os-project.json'"
bash "$PRS" sharing "$T/plain" "x" >/dev/null 2>&1; check "sharing on a repo without setup refused" "[[ \$? != 0 ]]"
bash "$PRS" install "$C" --project x >/dev/null 2>&1; check "install into the company repo itself refused" "[[ \$? != 0 ]]"
bash "$ROOT/setup.sh" --project-repo "$PRJ" --company-dir "$C" --project helix >/dev/null 2>&1; check "second project setup refused" "[[ \$? == 1 ]]"
bash "$ROOT/setup.sh" --project-repo "$T/plain" --company-dir "$T/plain" --project x >/dev/null 2>&1; check "non-company dir refused" "[[ \$? != 0 ]]"
bash "$ROOT/setup.sh" --project-repo "$PRJ" --company-dir "$C" --project 'Bad Slug' >/dev/null 2>&1; check "bad slug refused" "[[ \$? == 2 ]]"

echo "== update between two tags"
# Fake versions (v2.900.x) must never match a real tag: setup.sh records the checkout's own tag.
F="$T/fw.git"; W="$T/fw"
mkdir -p "$W"; cp -R "$ROOT/framework" "$W/framework"
g -C "$W" init -q; g -C "$W" add -A; g -C "$W" commit -qm A; g -C "$W" tag v2.900.0
g clone -q --bare "$W" "$F"
U="$T/co"; bash "$ROOT/setup.sh" "$U" >/dev/null
g -C "$U" init -q; g -C "$U" add -A; g -C "$U" commit -qm setup
echo "custom company line" >> "$U/CLAUDE.md"; echo '{"mine":true}' > "$U/.claude/settings.json"; echo "x" > "$U/roles/legal.md"
g -C "$U" commit -qam "company edits"
# Version B: one hook line changed, decision skill removed, a new skill added, a template changed.
python3 - "$W/framework/hooks/juvant_hooks.py" <<'PY'
import sys; p=sys.argv[1]; s=open(p).read(); open(p,"w").write(s.replace("CONTEXT_CAP = 9500", "CONTEXT_CAP = 9400"))
PY
rm -r "$W/framework/skills/decision"; mkdir -p "$W/framework/skills/brief"; printf -- '---\nname: brief\ndescription: "x"\n---\n' > "$W/framework/skills/brief/SKILL.md"
echo "changed template" >> "$W/framework/templates/CLAUDE.md"
# The new update.sh is longer at the top: the running copy must survive being overwritten.
python3 - "$W/framework/skills/update/update.sh" <<'PY'
import sys; p=sys.argv[1]; s=open(p).read().split("\n", 2); open(p,"w").write("\n".join(s[:2] + ["# padding line %d" % i for i in range(80)] + s[2:]))
PY
# Version B also has a post-install step the installed copy doesn't know: it must still run.
python3 - "$W/framework/skills/update/update.sh" <<'PY'
import sys; p=sys.argv[1]; s=open(p).read()
a = "post_install() {\n"
assert a in s; open(p,"w").write(s.replace(a, a + '  echo "update: post-install step only the new copy has"\n', 1))
PY
sed -i.bak -e 's#^skills/decision/SKILL.md$#skills/brief/SKILL.md#' "$W/framework/FILES"; rm "$W/framework/FILES.bak"
g -C "$W" add -A; g -C "$W" commit -qm B; g -C "$W" tag v2.900.1; g -C "$W" push -q "$F" main --tags 2>/dev/null || g -C "$F" fetch -q "$W" 'refs/tags/*:refs/tags/*'
# Fake GitHub releases API (file://): v2.900.1 is a published release, v2.900.0 is only a tag, v2.900.2 is a draft.
A="$T/api/repos/acme/fw/releases"; mkdir -p "$A/tags"
echo '{"tag_name": "v2.900.1", "draft": false, "prerelease": false}' > "$A/tags/v2.900.1"
echo '{"tag_name": "v2.900.2", "draft": true}' > "$A/tags/v2.900.2"
# A newer pre-release and a v1 release: neither is "the latest" for update.
echo '{"tag_name": "v2.900.3", "draft": false, "prerelease": true}' > "$A/tags/v2.900.3"
echo '{"tag_name": "v1.9.0", "draft": false, "prerelease": false}' > "$A/tags/v1.9.0"
g -C "$W" tag v2.900.3; g -C "$W" tag v1.9.0; g -C "$F" fetch -q "$W" 'refs/tags/*:refs/tags/*'
export JUVANT_OS_API="file://$T/api" JUVANT_OS_RELEASE_SLUG=acme/fw
( cd "$U" && bash .claude/skills/update/update.sh v2.900.0 --repo "$F" >/dev/null 2>&1 ); check "a tag without a release is refused" "[[ $? == 1 ]] && ! grep -q '\"version\": \"v2.900.0\"' '$U/.claude/juvant-os.json'"
( cd "$U" && bash .claude/skills/update/update.sh v2.900.2 --repo "$F" >/dev/null 2>&1 ); check "a draft release is refused" "[[ $? == 1 ]]"
( cd "$U" && bash .claude/skills/update/update.sh --from "$W/framework" >/dev/null 2>&1 ); check "--from outside setup is refused" "[[ $? == 2 ]]"
( cd "$U" && JUVANT_OS_RELEASE_SLUG=acme/none bash .claude/skills/update/update.sh --repo "$F" 2>&1 | grep -q 'no published v2 release' ); check "no releases: nothing to update" "[[ $? == 0 ]]"
( cd "$U" && bash .claude/skills/update/update.sh --repo "$F" > "$T/up1.out" 2>&1 ); rc=$?
check "update with no tag installs the latest stable v2 release" "[[ $rc == 0 ]] && grep -q '\"version\": \"v2.900.1\"' '$U/.claude/juvant-os.json'"
check "post-install steps run in the newly installed copy" "grep -q 'post-install step only the new copy has' '$T/up1.out'"
check "hook updated" "grep -q 'CONTEXT_CAP = 9400' '$U/.claude/hooks/juvant_hooks.py'"
check "removed skill removed" "[[ ! -e '$U/.claude/skills/decision/SKILL.md' ]]"
check "new skill installed" "[[ -f '$U/.claude/skills/brief/SKILL.md' ]]"
check "version is the tag" "grep -q '\"version\": \"v2.900.1\"' '$U/.claude/juvant-os.json'"
changed=$(g -C "$U" status --porcelain | awk '{print $2}' | grep -v -e '^\.claude/hooks/' -e '^\.claude/skills/' -e '^\.claude/juvant-os' || true)
check "update.sh replaced itself cleanly" "grep -q 'padding line 79' '$U/.claude/skills/update/update.sh' && grep -q '\"version\": \"v2.900.1\"' '$U/.claude/juvant-os.json'"
check "only framework paths changed (got: ${changed:-none})" "[[ -z '$changed' ]]"
check "company CLAUDE.md untouched" "grep -q 'custom company line' '$U/CLAUDE.md' && ! grep -q 'changed template' '$U/CLAUDE.md'"
check "company settings untouched" "[[ \$(cat '$U/.claude/settings.json') == '{\"mine\":true}' ]]"
check "role card untouched" "[[ \$(cat '$U/roles/legal.md') == 'x' ]]"
( cd "$U" && bash .claude/skills/update/update.sh --repo "$F" > "$T/up2.out" 2>&1 ); rc=$?
check "latest already installed: nothing to update" "[[ $rc == 0 ]] && grep -q 'already installed' '$T/up2.out'"
check "already installed: post-install steps still run" "grep -q 'post-install step only the new copy has' '$T/up2.out' && grep -q 'register the hard-limits hook at all' '$T/up2.out'"
( cd "$K" && g init -q && JUVANT_OS_SETUP=1 bash .claude/skills/update/update.sh --from "$ROOT/framework" >/dev/null 2>&1 )
check "update keeps the recorded country pack" "grep -q '\"country\": \"it\"' '$K/.claude/juvant-os.json' && [[ -f '$K/.claude/country/legal.md' ]]"
# An instance installed with 2.2.2's matcher: update removes the matcher only, so the hook sees every tool.
python3 - "$K/.claude/settings.json" <<'PY'
import json, sys
s = json.load(open(sys.argv[1]))
s["hooks"]["PreToolUse"][0]["matcher"] = "Bash|Read|Write|Edit|MultiEdit|NotebookEdit|Grep|Glob|Skill|mcp__.*"
json.dump(s, open(sys.argv[1], "w"), indent=2); open(sys.argv[1], "a").write("\n")
PY
out=$(cd "$K" && JUVANT_OS_SETUP=1 bash .claude/skills/update/update.sh --from "$ROOT/framework" 2>&1)
check "update registers the hard-limits hook for every tool" "! grep -q '\"matcher\"' '$K/.claude/settings.json' && grep -q 'now sees every tool (it missed Monitor, other tools)' <<< '$out'"
check "the rest of the company settings is kept" "diff '$K/.claude/settings.json' '$ROOT/framework/templates/settings.json' >/dev/null"
echo '{"known_prefixes": ["mcp__acme-erp__"]}' > "$K/.claude/limits-company.json"
( cd "$K" && JUVANT_OS_SETUP=1 bash .claude/skills/update/update.sh --from "$ROOT/framework" >/dev/null 2>&1 )
check "update leaves the company's limits file alone" "[[ \$(cat '$K/.claude/limits-company.json') == '{\"known_prefixes\": [\"mcp__acme-erp__\"]}' ]]"
# Per-machine hook state committed by an earlier version: update stops tracking it and keeps the file.
mkdir -p "$K/state"; echo '{"s": "cos"}' > "$K/state/session-agents.json"; echo '{}' > "$K/state/activity.jsonl"
g -C "$K" add -f state/session-agents.json state/activity.jsonl
out=$(cd "$K" && JUVANT_OS_SETUP=1 bash .claude/skills/update/update.sh --from "$ROOT/framework" 2>&1)
check "update stops tracking the per-machine session record" "[[ -z \$(g -C '$K' ls-files state/session-agents.json) && -f '$K/state/session-agents.json' ]] && grep -q 'per machine now' <<< '$out'"
check "update keeps the logs tracked" "[[ -n \$(g -C '$K' ls-files state/activity.jsonl) ]]"
# A second machine (a scheduled cloud run) still commits the session record while this one updates:
# the steps update prints must get the pull through, keeping this machine's own record.
R="$T/shared.git"; g init -q --bare "$R"
g -C "$K" add -A .; g -C "$K" add -f state/session-agents.json; g -C "$K" commit -qm "before update"
g -C "$K" remote add origin "$R"; g -C "$K" push -q -u origin HEAD:main
g clone -q "$R" "$T/cloud"; echo '{"cloud": "cos"}' > "$T/cloud/state/session-agents.json"
g -C "$T/cloud" commit -qam "cloud run"; g -C "$T/cloud" push -q origin HEAD:main
echo '{"laptop": "cos"}' > "$K/state/session-agents.json"
out=$(cd "$K" && JUVANT_OS_SETUP=1 bash .claude/skills/update/update.sh --from "$ROOT/framework" 2>&1)
g -C "$K" add -A .claude state 2>/dev/null; g -C "$K" commit -qm "update"
steps=$(sed -nE 's/^ {10}((mv|git) .*)$/\1/p' <<< "$out")
check "update prints the pull steps" "[[ \$(wc -l <<< \"\$steps\" | tr -d ' ') == 5 ]]"
( cd "$K" && export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@example.invalid GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@example.invalid \
  && g config pull.rebase false && while IFS= read -r step; do eval "$step" >/dev/null 2>&1; done <<< "$steps" )
check "the steps get the pull through" "[[ -z \$(g -C '$K' ls-files -u) ]] && g -C '$K' merge-base --is-ancestor \$(g -C '$T/cloud' rev-parse HEAD) HEAD"
check "this machine keeps its own session record, untracked" "grep -q laptop '$K/state/session-agents.json' && [[ -z \$(g -C '$K' ls-files state/session-agents.json) ]]"
check "nothing committed" "[[ \$(g -C '$U' log --oneline | wc -l | tr -d ' ') == 2 ]]"
( cd "$U" && bash .claude/skills/update/update.sh v9.9.9 --repo "$F" >/dev/null 2>&1 ); check "unknown tag fails" "[[ $? != 0 ]]"
mkdir -p "$U/.juvant"; ( cd "$U" && bash .claude/skills/update/update.sh v2.900.1 --repo "$F" >/dev/null 2>&1 ); check "update refuses on a v1 instance" "[[ $? == 1 ]]"

echo "== setup only from an official release"
R="$T/rel"; mkdir -p "$R"; cp -R "$ROOT/framework" "$ROOT/setup.sh" "$R/"
g -C "$R" init -q; g -C "$R" add -A; g -C "$R" commit -qm r0; g -C "$R" tag v2.900.0
echo "# later" >> "$R/framework/README.md"; g -C "$R" commit -qam r1; g -C "$R" tag v2.900.1
echo "# unreleased" >> "$R/framework/README.md"; g -C "$R" commit -qam r2
g clone -q --bare "$R" "$T/rel.git"
rs() { # <checkout-ref> <company-dir> [modify]
  local w="$T/relclone-$2"; g clone -q "$T/rel.git" "$w" && g -C "$w" checkout -q "$1"
  [[ -n "${3:-}" ]] && echo "# local" >> "$w/framework/README.md"
  JUVANT_OS_DEV="" JUVANT_OS_REPO="$T/rel.git" bash "$w/setup.sh" "$T/$2" >/dev/null 2>&1
}
rs v2.900.1 rel-ok; check "setup from a published release works" "[[ \$? == 0 && -f '$T/rel-ok/.claude/hooks/juvant_hooks.py' ]]"
rs main rel-main; check "setup from main is refused" "[[ \$? == 1 && ! -e '$T/rel-main/CLAUDE.md' ]]"
rs v2.900.0 rel-tag; check "setup from a tag without a release is refused" "[[ \$? == 1 && ! -e '$T/rel-tag/CLAUDE.md' ]]"
rs v2.900.1 rel-dirty modify; check "setup with local framework changes is refused" "[[ \$? == 1 && ! -e '$T/rel-dirty/CLAUDE.md' ]]"

echo "test-setup-update: $PASS passed, $FAIL failed"
[[ "$FAIL" == 0 ]]
