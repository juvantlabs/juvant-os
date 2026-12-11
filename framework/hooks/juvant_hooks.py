#!/usr/bin/env python3
"""juvant-os v2 hooks. One script, one subcommand per Claude Code event.

    limits          PreToolUse: hard limits (design §7). Fails closed.
    session-start   SessionStart: status line, findings to surface, activity.
    subagent-start  SubagentStart: inject manifesto.md (+ roles/<id>.md), activity.
    subagent-stop   SubagentStop: activity.
    stop            Stop: activity.
    log-outcome     called by the wrap-up skill: [--agent TYPE] "one line".
    close-authorization  called by the long-task skill: <file> [reason].
    fix-registration  called by update.sh: register `limits` in .claude/settings.json
                    for every tool it checks (adds what's missing, keeps the rest).

Reads the event JSON on stdin. Paths are relative to $CLAUDE_PROJECT_DIR (the
company repo); the config sits next to this file. Standard library only.
"""
import fnmatch
import glob
import hashlib
import itertools
import json
import os
import re
import shlex
import signal
import tempfile
import unicodedata
import urllib.parse
import subprocess
import sys
import time
import urllib.parse

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(HERE, "limits.json")
ROOT = os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
STATE = os.path.join(ROOT, "state")
ACTIVITY = os.path.join(STATE, "activity.jsonl")
FINDINGS = os.path.join(STATE, "limits-findings.jsonl")
CONTEXT_CAP = 9500
OUTCOME_CAP = 160
CHECK_SECONDS = 25
ROLE_ID = re.compile(r"^[a-z][a-z0-9-]{0,40}$")
SETTINGS = os.path.join(ROOT, ".claude", "settings.json")
# Every built-in tool cmd_limits() looks at. Claude Code calls the hook only for
# tools its PreToolUse matcher in .claude/settings.json names, so the matcher
# must cover all of these and MCP tools; a test keeps this list and the code in step.
LIMITS_TOOLS = ("Bash", "Monitor", "Read", "Write", "Edit", "MultiEdit", "NotebookEdit", "Grep", "Glob", "Skill")
MCP_PROBE = "mcp__any__tool"
# Tool names no host sends under these spellings: the matcher must cover them too, so that a call
# whose payload isn't Claude Code's reaches the check that denies it.
OTHER_PROBES = ("any-tool", "any.tool", "AnyNewTool")
LIMITS_COMMAND = 'python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/juvant_hooks.py" limits'


# ── small helpers ────────────────────────────────────────────────────────────
def now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


# Per-machine files in a company repo's state/: each records the sessions of the machine it is on. Committed, two
# machines (the CEO's computer and a scheduled cloud run) change it at once and conflict on pull, and the hooks
# rightly let nobody edit it to resolve that; and since it says who each session runs as, a pulled change would
# decide another machine's identities. So it is never committed.
STATE_LOCAL = ("session-agents.json", "session-agents.json.lock", ".session-agents.*")
# Append-only logs in a company repo's state/: two machines add lines to the same file, and keeping both sides'
# lines is the right merge, so git's built-in union driver merges them without a conflict.
STATE_UNION = ("*.jsonl merge=union",)


def ensure_lines(path, header, lines):
    """Append to path the lines it doesn't have yet, creating it with header. Best effort."""
    try:
        with open(path, encoding="utf-8") as f:
            have = f.read()
    except OSError:
        have = None
    missing = [x for x in lines if x not in (have or "").splitlines()]
    if not missing:
        return
    try:
        with open(path, "a", encoding="utf-8") as f:
            if have is None:
                f.write(header + "\n")
            elif have and not have.endswith("\n"):
                f.write("\n")
            f.write("".join(x + "\n" for x in missing))
    except OSError:
        pass


def make_dirs(d):
    """Create d. Under state/ in a project repository (one with .claude/juvant-os-project.json), state/ also gets a
    .gitignore that ignores everything: the hooks' local logs and caches must never reach the project's commits, and
    a project repository may be public. The company repo keeps state/ tracked, except the per-machine files
    (STATE_LOCAL), and merges the append-only logs by union (STATE_UNION)."""
    os.makedirs(d, exist_ok=True)
    if os.path.commonpath([os.path.abspath(d), STATE]) != STATE:
        return
    if not os.path.isfile(os.path.join(ROOT, ".claude", "juvant-os-project.json")):
        ensure_lines(os.path.join(STATE, ".gitignore"),
                     "# Per-machine juvant-os hook state: each machine keeps its own.", STATE_LOCAL)
        ensure_lines(os.path.join(STATE, ".gitattributes"),
                     "# Append-only juvant-os logs: a merge keeps both sides' lines.", STATE_UNION)
        return
    gi = os.path.join(STATE, ".gitignore")
    if os.path.exists(gi):
        return
    try:
        with open(gi, "w", encoding="utf-8") as f:
            f.write("# Local juvant-os hook state: never committed in a project repository.\n*\n")
    except OSError:
        pass


def read_event():
    raw = sys.stdin.read()
    try:
        ev = json.loads(raw) if raw.strip() else {}
    except ValueError:
        ev = {}
    return ev if isinstance(ev, dict) else {}


def append_jsonl(path, row):
    """Best effort: logging never blocks a tool call or a session."""
    try:
        make_dirs(os.path.dirname(path))
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass


def one_line(text, cap):
    text = " ".join(str(text or "").split())
    return text if len(text) <= cap else text[: cap - 1] + "…"


def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")


def log_decision(decision, reason):
    """Every limits deny or ask goes to the activity log: who, which tool, which rule. Best effort."""
    ev = globals().get("LAST_EVENT") or {}
    if ev.get("tool_name"):
        activity("limits_" + decision, ev, tool=str(ev.get("tool_name")), reason=one_line(reason, 200))


# ── the limits: verdicts and hosts ───────────────────────────────────────────
# judge() is the engine: it takes a call in Claude Code's vocabulary (tool_name, tool_input, session, cwd) and
# allows it by returning, or decides by raising a Verdict. It reads no stdin, writes no stdout, never exits.
# A host adapter turns the host's event into such a call and the Verdict into the host's answer: one section
# each below judge(): Claude Code's, Mistral Vibe's and GitHub Copilot's.
class Verdict(BaseException):
    """A deny or an ask. A BaseException, like SystemExit: no `except Exception` in a check can swallow it."""
    def __init__(self, decision, reason):
        super().__init__(reason)
        self.decision = decision
        self.reason = reason


def deny(reason):
    raise Verdict("deny", reason)


def ask(reason):
    raise Verdict("ask", reason)


HOST = "claude-code"  # the program whose event is being checked: "vibe" or "copilot" when theirs


def limits_verdict(verdict):
    """Every limits deny or ask: logged, then answered in the host's format."""
    if hasattr(signal, "setitimer"):
        signal.setitimer(signal.ITIMER_REAL, 0)  # the decision is taken: the answer must not be cut short
    if HOST == "vibe":
        if verdict.decision == "ask":
            verdict = Verdict("deny", verdict.reason + VIBE_NO_ASK)
        log_decision(verdict.decision, verdict.reason)
        vibe_reply(verdict)
    log_decision(verdict.decision, verdict.reason)
    if HOST == "copilot":
        copilot_reply(verdict)
    claude_code_reply(verdict)


# ── company limits (.claude/limits-company.json) ─────────────────────────────
COMPANY_CONFIG = os.path.join(ROOT, ".claude", "limits-company.json")
# What a company file may add to: never exemptions (mcp.create, draft or private-publish rules).
COMPANY_LISTS = {("known_prefixes",), ("mcp", "deny"), ("mcp", "ask"), ("bash", "deny"), ("bash", "ask"), ("secrets",)}


def merge_company(cfg, path=None):
    """Append the company's own additions (.claude/limits-company.json) to the framework rules.
    The file is the company's: update never touches it, and writing it asks the CEO. It can only
    add. Anything else in it is an error, so the hard limits fail closed until it's fixed."""
    path = path or COMPANY_CONFIG
    if not os.path.exists(path):
        return cfg
    try:
        with open(path, encoding="utf-8") as f:
            extra = json.load(f)
    except (OSError, ValueError) as e:
        raise ValueError(f"{path} is unreadable ({e})")
    return merge_extra(cfg, extra, path, COMPANY_LISTS, "company:")


def merge_extra(cfg, extra, path, lists, prefix, check_rules=None):
    """Append a company's or an extension's rules to cfg. `lists` is what it may add to."""
    company = prefix == "company:"
    who = "the company" if company else "an extension"
    if not isinstance(extra, dict):
        raise ValueError(f"{path}: expected a JSON object")
    added = []
    for key, val in extra.items():
        if key.startswith("_") or key == "version":
            continue
        if key == "known_prefixes" and (key,) in lists:
            if not isinstance(val, list) or not all(isinstance(x, str) and x.startswith("mcp__") and x.endswith("__") for x in val):
                raise ValueError(f"{path}: known_prefixes must be a list of 'mcp__<server>__' strings")
            cfg["known_prefixes"] = list(cfg["known_prefixes"]) + [x for x in val if x not in cfg["known_prefixes"]]
            continue
        if key == "secrets":
            sub = {"": val}
        elif key in ("mcp", "bash") and isinstance(val, dict):
            sub = val
        else:
            raise ValueError(f"{path}: '{key}' can't be set by {who} (only "
                             + ", ".join(sorted(".".join(x) for x in lists)) + ")")
        for sk, rules in sub.items():
            if sk.startswith("_"):
                continue
            where = (key,) if key == "secrets" else (key, sk)
            if where not in lists:
                raise ValueError(f"{path}: '{'.'.join(where)}' can't be set by {who}: it can only add "
                                 "rules that deny or ask, never exemptions")
            if not isinstance(rules, list):
                raise ValueError(f"{path}: '{'.'.join(where)}' must be a list of rules")
            for r in rules:
                if not isinstance(r, dict) or not r.get("id") or not r.get("pattern") or "input" in r:
                    raise ValueError(f"{path}: every rule in '{'.'.join(where)}' needs an id and a pattern (no input conditions)")
                added.append(r)
                default = "a company rule (.claude/limits-company.json)" if company else f"a rule of an extension ({path})"
                why = str(r.get("why") or default)
                if not company and r.get("why"):
                    why = f"an extension's own rule, in its publisher's words: {why}"
                r = dict(r, id=prefix + str(r["id"]), why=why)
                (cfg["secrets"] if key == "secrets" else cfg[key][sk]).append(r)
    if check_rules:
        check_rules(added, path)
    return cfg


# ── extensions (.claude/extensions, skills/extensions) ──────────────────────
EXTENSIONS = os.path.join(ROOT, ".claude", "extensions")
EXTENSION_LISTS = COMPANY_LISTS - {("known_prefixes",)}
EXTENSION_ID = re.compile(r"[a-z][a-z0-9]*(-[a-z0-9]+)*")


def pattern_cost(pattern):
    """How much a pattern can backtrack, or a ValueError for what an extension may not use: a slow
    pattern could make the gate time out, and a gate that times out doesn't block. Repeats only on
    a single character or class, with a maximum; alternatives multiply."""
    try:
        from re import _parser as parser  # 3.11+
    except ImportError:
        import sre_parse as parser
    single = ("LITERAL", "NOT_LITERAL", "ANY", "IN")

    width = [0]

    def cost(tree):
        total = 1
        for op, arg in tree:
            name = str(op)
            if name in ("MAX_REPEAT", "MIN_REPEAT", "POSSESSIVE_REPEAT"):
                lo, hi, sub = arg
                if hi > 100:
                    raise ValueError("no open-ended * or +: give a maximum, like {0,40}")
                if len(sub) != 1 or str(sub[0][0]) not in single:
                    raise ValueError("a repeat goes on one character or class, not on a group")
                total *= hi - lo + 1
                width[0] += hi
            elif name == "SUBPATTERN":
                total *= cost(arg[-1])
            elif name == "BRANCH":
                total *= sum(cost(x) for x in arg[1])
            elif name in single:
                width[0] += 1
            elif name != "AT":
                raise ValueError("lookarounds and back references aren't allowed")
            if total > 100:
                raise ValueError("too many ways to match: simplify it")
        return total
    ways = cost(parser.parse(pattern)) * max(width[0], 1)
    if ways > 1000:
        raise ValueError("too long and too many ways to match: simplify it")
    return ways


def check_extension_rules(rules, path):
    if len(rules) > 20:
        raise ValueError(f"{path}: at most 20 rules")
    for r in rules:
        if set(r) - {"id", "pattern", "why"} or not all(isinstance(v, str) for v in r.values()) \
                or not EXTENSION_ID.fullmatch(r["id"]) or len(r["id"]) > 40 or len(r["pattern"]) > 120 \
                or len(r.get("why", "")) > 120 or not r.get("why", "").isprintable():
            raise ValueError(f"{path}: a rule is an id, a pattern (120 characters) and a one-line why")
        try:
            pattern_cost(r["pattern"])
        except (ValueError, re.error, RecursionError, OverflowError) as e:
            raise ValueError(f"{path}: rule {r['id']}: {e}")
        if re.search(r["pattern"], "") or all(re.search(r["pattern"], x) for x in ("ls -la", "get_me", "Hello 42", "#/x")):
            raise ValueError(f"{path}: rule {r['id']} matches everything")


def extension_path(ext, rel):
    """True if a file of this extension may be there."""
    return (bool(re.fullmatch(r"[A-Za-z0-9._/-]+", rel)) and not any(p in ("", ".", "..") for p in rel.split("/"))
            and (rel.startswith(f".claude/extensions/{ext}/") or bool(re.match(rf"\.claude/skills/{re.escape(ext)}-[^/]+/", rel))))


def extension_lock():
    """{id: entry} from the lock; {} without extensions. ValueError if it can't be trusted."""
    path = os.path.join(EXTENSIONS, "lock.json")
    if not os.path.lexists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            lock = json.load(f)
        ext = lock["extensions"]
        ok = lock["version"] == 1 and all(EXTENSION_ID.fullmatch(k) and isinstance(e["files"], dict)
                                          and all(extension_path(k, f) for f in [*e["files"], *e.get("stale", [])]) for k, e in ext.items())
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as e:
        raise ValueError(f".claude/extensions/lock.json is unreadable ({e}): restore it from git")
    if not ok:
        raise ValueError(".claude/extensions/lock.json isn't in a known format: restore it from git")
    return ext


def merge_extensions(cfg):
    """Add the rules of every installed extension. A limits file that should be there and isn't, or can't
    be read, is an error: the hard limits fail closed, as with the framework's own."""
    if not os.path.isdir(EXTENSIONS):
        return cfg
    lock = extension_lock()
    found = {d for d in os.listdir(EXTENSIONS) if os.path.lexists(os.path.join(EXTENSIONS, d, "limits.json"))}
    wanted = {k for k, e in lock.items() if f".claude/extensions/{k}/limits.json" in e["files"] and not e.get("removing")}
    for ext in sorted(found | wanted):
        path = f".claude/extensions/{ext}/limits.json"
        try:
            with open(os.path.join(EXTENSIONS, ext, "limits.json"), encoding="utf-8") as f:
                extra = json.load(f)
            merge_extra(cfg, extra, path, EXTENSION_LISTS, f"ext:{ext}:", check_extension_rules)
        except (OSError, ValueError, TypeError, AttributeError) as e:
            if lock.get(ext, {}).get("removing"):
                continue
            raise ValueError(f"extension {ext}: its limits can't be read ({e}). The CEO restores it from a terminal in the "
                             f"company folder: `python3 .claude/skills/extensions/extensions.py plan repair {ext}`, then the "
                             "command it prints (or restores the file from git)")
    return cfg


def extension_problems():
    """What differs between the installed extensions and what the CEO approved."""
    if not os.path.isdir(EXTENSIONS):
        return []
    try:
        lock = extension_lock()
    except ValueError as e:
        return [str(e)]
    out = []
    for ext, entry in sorted(lock.items()):
        if entry.get("removing"):
            out.append(f"extension {ext}: its removal was interrupted; run `plan remove {ext}` again")
            continue
        changed, dirs = [], set()
        changed += [f"{rel} (left from an interrupted update)" for rel in entry.get("stale", [])]
        for rel, digest in entry["files"].items():
            dirs.add("/".join(rel.split("/")[:3]))
            p = os.path.join(ROOT, rel)
            try:
                with open(p, "rb") as f:
                    same = not os.path.islink(p) and hashlib.sha256(f.read().replace(b"\r\n", b"\n")).hexdigest() == digest
            except OSError:
                same = False
            if not same:
                changed.append(rel)
        for d in sorted(dirs):
            for base, subdirs, names in os.walk(os.path.join(ROOT, d)):
                for n in names + [x for x in subdirs if os.path.islink(os.path.join(base, x))]:
                    rel = os.path.relpath(os.path.join(base, n), ROOT).replace(os.sep, "/")
                    if rel not in entry["files"] and n != ".DS_Store":
                        changed.append(rel + " (not part of it)")
        if changed:
            out.append(f"extension {ext} isn't as approved: {', '.join(changed[:8])}" + (" …" if len(changed) > 8 else ""))
    for d in sorted(os.listdir(EXTENSIONS)):
        if d not in lock and d not in ("lock.json", ".DS_Store"):
            out.append(f".claude/extensions/{d} isn't an approved extension")
    return out


EXTENSION_APPLY = re.compile(r"python3 (?:\./)?\.claude/skills/extensions/extensions\.py apply ([0-9a-f]{64})")
# The framework's own maintenance commands, alone and as documented: no extension's rule can stop them.
MAINTENANCE = re.compile(r"python3 (?:\./)?\.claude/skills/extensions/extensions\.py (?:list|check|plan(?: [\w./:-]+)+|apply [0-9a-f]{64})"
                         r"|bash (?:\./)?\.claude/skills/update/update\.sh(?: [\w.-]+)?")


def extension_command(command, cwd):
    """("ask"|"deny", text) for a command that installs, updates or removes an extension. Anything that
    runs a plan in other words than the documented ones is denied."""
    m = EXTENSION_APPLY.fullmatch(command.strip())
    if not m:
        plain = re.sub(r"[\"'\\\\]", "", command)
        runs = re.search(r"extensions\.py\s+apply\s+[0-9a-f]{64}", plain, re.I)
        names = any(os.path.exists(os.path.join(STATE, "extensions", x + ".json")) for x in re.findall(r"[0-9a-f]{64}", plain))
        if not runs and not names:
            return None
        scan, segments = shell_scan(command), shell_segments(command)
        nested = re.search(r"\$\(|`|[<>]\(", command)  # something else runs inside: the verb says nothing
        if scan and not scan.unsure and scan.inert() and not nested and all(is_read_only(w) or (w[0] == "git" and git_reads(w)) for w in segments):
            return None  # a message or a search that only mentions it
    if not m or os.path.realpath(cwd or ROOT) != os.path.realpath(ROOT):
        return "deny", ("run it on its own, from the company folder, exactly as `plan` printed it: "
                        "`python3 .claude/skills/extensions/extensions.py apply <plan-id>`")
    try:
        with open(os.path.join(STATE, "extensions", m.group(1) + ".json"), encoding="utf-8") as f:
            plan = json.load(f)
        text = json.dumps(plan, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
        if hashlib.sha256(text.encode()).hexdigest() != m.group(1):
            raise ValueError("changed")
        return "ask", extension_summary(plan)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return "deny", "there's no such plan, or it was changed: run `plan` again"


def extension_summary(plan):
    """What the CEO confirms: everything, the weightiest first, nothing cut."""
    verb = {"add": "INSTALL", "update": "UPDATE", "repair": "RESTORE", "remove": "REMOVE"}[plan["action"]]
    was = f"{plan['from']} -> " if plan["action"] == "update" else ""
    t = [f"{verb} extension {plan['id']} {was}{plan['version']} from github.com/{plan['repo']}"
         + (f"/{plan['path']}" if plan["path"] else "") + f", release {plan['tag']} ({plan['commit'][:10]})."]
    if plan["api"] != "https://api.github.com":
        t[0] = f"TEST SOURCE {plan['api']}, NOT GITHUB. " + t[0]
    new = []
    if plan["action"] != "remove":
        order = ("exceptions", "service", "mcp", "requires_extensions", "company_paths")
        new = sorted(plan["adds"], key=lambda x: (order.index(x.split(":")[0]), '"write"' not in x, x))
    kinds = [x.split(":")[0] for x in new]
    counts = [f"{kinds.count(k)} {k}" for k in dict.fromkeys(kinds)]
    t.append("New permissions: " + (", ".join(counts) or "none") + f". Limits that disappear: {len(plan['drops_limits']) or 'none'}. {len(plan['files'] or plan.get('deletes', []))} files.")
    if plan["drops_limits"]:
        t += ["LIMITS THAT DISAPPEAR:"] + ["  - " + x for x in sorted(plan["drops_limits"], key=lambda x: (".ask " in x, x))]
    if new:
        t += ["NEW PERMISSIONS:"] + ["  + " + x for x in new]
    if plan["limits"]:
        t += ["Limits it has:"] + ["  " + x for x in plan["limits"]]
    if plan["changed"]:
        t += ["Local changes that will be lost:"] + ["  ! " + x for x in plan["changed"]]
    if plan["config"]:
        t.append(f"It creates the company settings extensions/{plan['id']}.json.")
    if plan["action"] == "remove":
        t.append(f"Company settings (extensions/{plan['id']}.json) and memory stay.")
    else:
        t.append("Its skills are instructions written outside the company: confirm only if you've read what it does.")
    return "\n".join("".join(c if c.isprintable() else "?" for c in x) for x in t)


def load_config():
    with open(CONFIG, encoding="utf-8") as f:
        cfg = json.load(f)
    merge_company(cfg)
    merge_extensions(cfg)
    # Compile now: a bad pattern must fail closed, not at match time.
    for rule in (cfg["mcp"]["deny"] + cfg["mcp"].get("create", []) + cfg["mcp"]["ask"]
                 + cfg["bash"]["deny"] + cfg["bash"]["ask"] + cfg["secrets"]):
        rule["re"] = re.compile(rule["pattern"])
        cond = rule.get("input")
        if cond is not None:
            cond["allow_re"] = re.compile(cond["allow"])
            cond["key_norm"] = re.sub(r"[^a-z0-9]", "", str(cond["key"]).lower())
            if not cond["key_norm"]:
                raise ValueError(f"rule {rule['id']}: empty input key")
    rt = cfg["mcp"]["resource_tools"]
    rt["path_key_re"] = re.compile(rt["path_key"])
    for verb in rt["verbs"] + [rt["ask_agent"]]:
        for key in ("tool", "server", "deny_last", "deny_words", "allow"):
            if key in verb:
                # A server may put its own name before the tool's.
                verb[key + "_re"] = re.compile(r"(\w+_)?(" + verb[key] + ")" if key == "tool" and verb is not rt["ask_agent"] else verb[key])
    cfg["mcp"]["draft_allow_re"] = re.compile(cfg["mcp"]["draft_allow"])
    cfg["mcp"]["draft_never_re"] = re.compile(cfg["mcp"]["draft_never"])
    cfg["mcp"]["private_publish_re"] = re.compile(cfg["mcp"].get("private_publish", "(?!)"))
    return cfg


# ── limits ───────────────────────────────────────────────────────────────────
def input_matches(cond, inp):
    """True if the tool's arguments satisfy a rule's "input" condition (top-level keys only)."""
    vals = [v for k, v in (inp or {}).items() if re.sub(r"[^a-z0-9]", "", str(k).lower()).endswith(cond["key_norm"])]
    if not vals:
        return bool(cond.get("when_missing"))
    return all(isinstance(v, str) and cond["allow_re"].fullmatch(v.strip().lower()) for v in vals)


PLAIN_PATH = re.compile(r"/?[A-Za-z0-9_.@=:,!$+()'-]+(/[A-Za-z0-9_.@=:,!$+()'-]+)*/?")


def resource_path(cfg, inp):
    """(paths, plain): the resource paths in a generic tool's arguments, without their query. `plain` is False when it can't be trusted to say what the call does: none or several,
    not text, encoded, absolute, or with parts that a server could read differently."""
    key_re = cfg["mcp"]["resource_tools"]["path_key_re"]
    vals = [v for k, v in (inp or {}).items() if key_re.search(re.sub(r"[^a-z0-9]", "", str(k).lower()))]
    texts = [v for v in vals if isinstance(v, str)]
    plain = len(vals) == 1 and len(texts) == 1
    out = []
    for text in texts:
        raw = text.strip()
        path = re.split(r"[?#]", raw, maxsplit=1)[0]
        if raw != text or "#" in raw or not PLAIN_PATH.fullmatch(path) or any(p in (".", "..") for p in path.split("/")):
            plain = False
        path = urllib.parse.unquote(urllib.parse.unquote(path))
        path = re.sub(r"^[a-z]+://[^/]*", "", path, flags=re.I).replace("\\", "/")
        path = re.sub(r"^/?(v1\.0|beta)(?=/)", "", path, flags=re.I)
        out.append("/" + path.strip("/ \t\r\n"))
    return out, plain


def path_words(path):
    """The path's parts as comparable words: namespace and call brackets off, letters only.
    Parts with digits or long ones are identifiers, not words."""
    words = []
    parts = [p for p in path.split("/") if p]
    for i, part in enumerate(parts):
        word = re.sub(r"\(.*\)?$", "", part.strip()).rsplit(".", 1)[-1]
        is_id = len(word) > 40 or bool(re.search(r"\d", word))
        words.append("" if is_id and i < len(parts) - 1 else re.sub(r"[^a-z]", "", word))
    return words


def resource_decision(cfg, tool, inp):
    """(decision, rule) for a tool with a generic verb, judged on the path in its arguments;
    (None, None) if the tool isn't one or the path is known to be harmless."""
    rt = cfg["mcp"]["resource_tools"]
    prefix, _, name = tool.lower().rpartition("__")
    name = name.replace("-", "_")
    agent = rt["ask_agent"]
    if agent["tool_re"].fullmatch(name):
        keys = {re.sub(r"[^a-z0-9]", "", str(k).lower()) for k in (inp or {})}
        if agent["server_re"].search(prefix.replace("-", "_")) or agent["when_key"] in keys:
            return "ask", dict(agent, unattended=False)
    for verb in rt["verbs"]:
        if not verb["tool_re"].fullmatch(name):
            continue
        rule = dict(verb, unattended=False)
        paths, plain = resource_path(cfg, inp)
        for path in paths:
            words = path_words(path.lower())
            last = words[-1] if words else ""
            if verb.get("deny_last_re") and verb["deny_last_re"].fullmatch(last):
                return "deny", rule
            if verb.get("deny_words_re") and any(verb["deny_words_re"].fullmatch(w) for w in words if w):
                return "deny", rule
            # What the path names is judged by the same rules as a tool's own name.
            for part in re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", path).lower().split("/"):
                for r in cfg["mcp"]["deny"]:
                    if r["id"] != "outbound" and r["re"].search(part):
                        return "deny", r
        if plain and verb.get("allow_re") and verb["allow_re"].fullmatch(paths[0].lower()):
            return None, None
        return "ask", rule
    return None, None


def mcp_decision(cfg, tool, inp=None):
    """(decision, rule) for an mcp__ tool; decision in {None, 'deny', 'ask'}."""
    name = tool.rsplit("__", 1)[-1].lower()
    m = cfg["mcp"]
    is_draft = bool(m["draft_allow_re"].search(name)) and not m["draft_never_re"].search(name)
    private_page = bool(m["private_publish_re"].search(tool))
    for rule in m["deny"]:
        if rule["id"] == "outbound" and (is_draft or private_page):
            continue
        if rule["re"].search(name):
            return "deny", rule
    decision, rule = resource_decision(cfg, tool, inp)
    if decision:
        return decision, rule
    for rule in m.get("create", []):  # creating can't lose anything (hard limit 4, three classes)
        if rule["re"].search(name) and (rule.get("input") is None or input_matches(rule["input"], inp)):
            for own in m["ask"]:  # unless an installed extension wants it asked
                if own["id"].startswith("ext:") and own["re"].search(name):
                    return "ask", own
            return None, rule
    for rule in m["ask"]:
        if rule["re"].search(name):
            return "ask", rule
    return None, None


CONTROL_CHAR = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")  # tab and line feed only
# Python splits words on these, the shell doesn't (and the reverse for none): a command with one can't be read alike.
MCP_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
ODD_SPACE = re.compile("[\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]")
UNREADABLE_PATH_KEYS = ("file_path", "path", "notebook_path")
# What an MCP call carries as text, not as a name: control characters there are content.
MCP_CONTENT_KEY = re.compile(r"(body|content|contents|text|message|html|comment|description|subject|note|notes|data|"
                             r"markdown|summary|caption|title|query|q)$", re.I)


def unreadable_text(tool, inp):
    """The first character in this call that the checks below can't read the way the tool will, or "".
    A NUL anywhere: the shell and the file system cut or drop it, the checks don't. Any other control
    character in a command or a path, carriage return included: the checks split words and names
    differently from the shell."""
    def strings(v, depth=0):
        if isinstance(v, str):
            yield v
        elif depth < 20 and isinstance(v, dict):
            for x in v.values():
                yield from strings(x, depth + 1)
        elif depth < 20 and isinstance(v, list):
            for x in v:
                yield from strings(x, depth + 1)
    for s in strings(inp):
        if "\x00" in s:
            return "NUL"
    if tool == "Bash":
        m = ODD_SPACE.search(str(inp.get("command") or ""))
        if m:
            return f"U+{ord(m.group()):04X}"
    mcp_fields = []
    fields = [inp.get("command")] if tool == "Bash" else []
    fields += [inp.get(k) for k in UNREADABLE_PATH_KEYS]
    if tool == "Grep":
        fields.append(inp.get("glob"))
    if tool == "Glob":
        fields.append(inp.get("pattern"))
    if tool.startswith("mcp__"):  # every name, id or place, at any depth, lists included; not the content
        def named(v, depth=0):
            if isinstance(v, str):
                yield v
            elif depth < 20 and isinstance(v, dict):
                for k, x in v.items():
                    if not MCP_CONTENT_KEY.search(str(k)):
                        yield from named(x, depth + 1)
            elif depth < 20 and isinstance(v, list):
                for x in v:
                    yield from named(x, depth + 1)
        mcp_fields = list(named(inp))
    for s in fields:
        m = CONTROL_CHAR.search(s) if isinstance(s, str) else None
        if m:
            return f"U+{ord(m.group()):04X}"
    if tool.startswith("mcp__"):  # line breaks, CR included, are ordinary there: the check compares text
        for s in mcp_fields:
            m = MCP_CONTROL.search(s)
            if m:
                return f"U+{ord(m.group()):04X}"
    return ""


def texts_to_scan(tool, inp):
    if tool == "Bash":
        return [inp.get("command", "")]
    if tool == "Write":
        return [inp.get("content", "")]
    if tool == "Edit":
        return [inp.get("new_string", "")]
    if tool == "MultiEdit":
        return [e.get("new_string", "") for e in inp.get("edits", []) if isinstance(e, dict)]
    if tool == "NotebookEdit":
        return [inp.get("new_source", "")]
    return []


class Segment(list):
    """The words of a simple command. piped: its input is another command's output."""
    piped = False
    group = False  # …and that one was in parentheses
    heredoc = ""  # the heredoc text it reads
    then = ""  # the operator after it


ASSIGNMENT = re.compile(r"^[A-Za-z_]\w*(\[[^\]]*\])?\+?=")
# Commands that never run what they read: a heredoc is only text when every command around it is one of these.
INERT_GIT = {"diff", "log", "show", "status", "ls-files", "blame", "add", "commit", "push", "tag", "branch", "switch",
             "checkout", "fetch", "rev-parse"}


INERT_VERBS = {"cd", "mkdir", "mktemp", "touch", "rm", "cp", "mv", "date", "sleep"}
RUNS_BY_VARIABLE = re.compile(r"^(GIT_|GH_|LESS|LD_|DYLD_|BASH_|ENV\b|PATH\b|EDITOR|VISUAL|BROWSER|SHELL|NULLCMD|READNULLCMD|\w*PAGER)")
RUNS_LATER = re.compile(r"(^|/)\.git(/|$)|git/|(^|/)git$|gitconfig|hooksPath|^--(up|rec|ex)|ext::")
LOG_OUTCOME = ["python3", ".claude/hooks/juvant_hooks.py", "log-outcome"]
OPENERS = {"time", "!", "if", "then", "else", "elif", "while", "until", "do", "{"}


# An attribute (settings.claude_model) or a host name (docs.claude.com), not the folder. The name before the dot
# must be a plain one: after $x, a slash, a quote or a backslash it may still be a path.
NOT_THE_FOLDER = re.compile(r"(?:(?<![\w$/{}~.\\'\"-])|(?<=https://))[A-Za-z]\w*\.claude(_\w+|\.(com|ai)(?![\w.-]))(?!\w)")


# The folders the hard limits protect like .claude/: where each program reads its hooks and settings. A word naming
# one of these sends the command through the protection check, and the folder it resolves to decides
# (in_protected_dir). Of .github, only hooks/, copilot/ and the folder itself: .github/workflows isn't named.
# SETTING_DIR, which any .github matches, sends a command to a closer look; SETTING_DIR_SURE, for the text-only
# decisions (a heredoc a program runs, a path that can't be resolved), names only .github/hooks, .github/copilot,
# the folder itself, or a path that climbs back into it (.github/workflows/../hooks).
GITHUB_SETTINGS = r"\.github(?:/+(?:hooks|copilot)(?![\w.-])|/*(?![\w./-])|/[^\s'\"]*?/\.\.?(?=/|$|[\s'\"]))"
SETTING_DIR = re.compile(r"\.claude|\.vibe|\.copilot|\.github", re.I)
SETTING_DIR_SURE = re.compile(r"\.claude|\.vibe|\.copilot|" + GITHUB_SETTINGS, re.I)
SETTING_PATH = re.compile(r"~?[\w./@+-]*(?:\.claude|\.vibe|\.copilot|\.github)(?:/[\w./@+-]*)?", re.I)


def lower_setting_dirs(text):
    """One spelling for the folder names: many disks don't tell .Claude from .claude."""
    return SETTING_DIR.sub(lambda m: m.group(0).lower(), text)


def moved_homes(text):
    """A program's user settings folder moved by VIBE_HOME or COPILOT_HOME to a name SETTING_DIR doesn't catch."""
    low = text.casefold()
    user = os.path.expanduser("~")
    for var in ("VIBE_HOME", "COPILOT_HOME"):
        home = os.environ.get(var)
        if home and not SETTING_DIR.search(home):
            spellings = {os.path.expanduser(home).rstrip(os.sep), os.path.realpath(os.path.expanduser(home))}
            for h in list(spellings):
                if h.startswith(user + os.sep):
                    rel = h[len(user) + 1:]
                    spellings |= {"~/" + rel, "$HOME/" + rel, "${HOME}/" + rel}
                    if os.path.basename(h).startswith("."):
                        spellings.add(os.path.basename(h))  # cd ~ && echo x > .moved/hooks.toml
            if any(h and h.casefold() in low for h in spellings):
                return True
    return False


def names_claude(text, sure=True):
    """True if this text names a protected folder (SETTING_DIR_SURE), or a moved user settings folder. With
    sure=False any .github counts: enough to look closer, where paths are resolved, not to assume the worst."""
    text = NOT_THE_FOLDER.sub(" ", text)
    text = re.sub(r"""\$(?=['"])|[\\\n'"]""", "", text)
    return bool((SETTING_DIR_SURE if sure else SETTING_DIR).search(text)) or moved_homes(text)


class ShellScan:
    """Reads a command as a shell does: quotes, comments, heredocs, and the commands inside others
    ($(…), `…`, <(…), (…)). `sequences` holds one list of Segments for the command itself and one
    for each inner command, which starts with the `cd`s that came before it. `unsure` is set when
    the reading may differ from the shell's: callers then assume the worst. ValueError: unbalanced."""

    def __init__(self, text, comments=True):
        self.text, self.n, self.comments = text, len(text), comments
        self.sequences, self.bodies, self.waiting, self.from_bodies = [], [], 0, []
        self.unsure = bool(re.search(r"[$<>(]\\\n", text))  # an operator split over two lines
        self.commands(0, None, [])
        for body, cds in self.bodies:
            if not self.inert():
                if names_claude(body):
                    self.unsure = True  # whatever reads it may not be a shell
                try:
                    inner = ShellScan(body, comments=False)
                except ValueError:
                    continue  # not shell; the command that reads it is checked by its own words
                body_seqs = [cds + seq for seq in inner.sequences]
                self.from_bodies += [id(x) for x in body_seqs]
                self.sequences += body_seqs

    def commands_run(self):
        """The sequences of commands the shell runs: not the text of heredocs read as if it were commands."""
        return [x for x in self.sequences if id(x) not in self.from_bodies]

    def inert(self):
        for seq in self.sequences:
            for words in seq:
                if any(RUNS_LATER.search(w) for w in words if w != "git"):
                    return False
                words = without_redirects(words) or ["true"]
                while words and ASSIGNMENT.match(words[0]) and not RUNS_BY_VARIABLE.match(words[0]):
                    words = words[1:]
                verb = words[0] if words else "true"
                if words[:3] == LOG_OUTCOME and self.logs_only():
                    continue
                if verb == "gh":
                    if words[1:2] not in (["pr"], ["issue"], ["release"]):
                        return False
                elif verb == "git":
                    if len(words) < 2 or words[1] not in INERT_GIT:
                        return False
                elif verb not in INERT_VERBS and not is_read_only(words):
                    return False
        return True

    def logs_only(self):
        """True if the framework's log-outcome, which only appends its argument to a log, can't be running a script that
        this command has just put in its place: nothing else names .claude, links, copies, moves or sets a variable for it."""
        for seq in self.sequences:
            for words in seq:
                if any(w in REDIRECTS_OUT and not words[i + 1].endswith((".md", "/dev/null")) for i, w in enumerate(words[:-1])):
                    return False  # notes only: another file may be one Python loads by itself
                if words[:3] == LOG_OUTCOME:
                    continue
                core = without_redirects(words)
                if any(names_claude(w) for w in words) or any("${" in w for w in words):
                    return False
                if core and not (core[0] in ("cat", "echo") or core[:2] in (["git", "add"], ["git", "commit"], ["git", "status"])
                                 or core[0] == "printf" and not any(w.startswith("-v") for w in core)):
                    return False
        return True

    def commands(self, i, end, cds):
        """Reads commands from i to the closing `end`; returns the index after it."""
        text, n = self.text, self.n
        mine = []
        self.sequences.append(mine)
        seg, word, pending, group = Segment(), None, [], False
        cds = list(cds)
        mine.extend(cds)

        def end_word():
            nonlocal word
            if word is not None:
                seg.append("".join(word))
                word = None

        def end_segment(piped=False, then=";"):
            nonlocal seg, group
            end_word()
            if seg:
                seg.then = then
                mine.append(seg)
                core = without_redirects(seg)
                while core and ASSIGNMENT.match(core[0]):
                    core.pop(0)
                if core and core[0] in ("cd", "pushd"):
                    move = Segment(seg)  # for inner commands: it may have failed by then
                    cds.append(move)
                while core and core[0] in OPENERS | {"builtin", "command"}:
                    core.pop(0)
                if core and core[0] in ("function", "hash", "alias"):
                    self.unsure = True  # a reading command may be something else now
                if "case" in seg and end == ")":
                    self.unsure = True  # its patterns close parentheses nobody opened
            piped = piped or (not seg and seg.piped)  # the command may come after a newline or a comment
            was = seg
            seg = Segment()
            seg.piped, seg.group = piped, piped and (group or (not was and was.group))
            group = False

        while i < n:
            ch = text[i]
            if ch == "\\":
                if text.startswith("\\\n", i):
                    i += 2
                    continue
                word = (word or []) + [text[i + 1:i + 2]]
                i += 2
            elif ch == "'" or text.startswith("$'", i):
                word = [] if word is None else word
                ansi = ch == "$"
                k = i + 1 + ansi
                while k < n and text[k] != "'":
                    k += 2 if ansi and text[k] == "\\" else 1
                if k >= n:
                    raise ValueError("unbalanced quote")
                part = text[i + 1 + ansi:k]
                if ansi:
                    part = part.replace("\\n", "\n").replace("\\t", "\t")
                    self.unsure = self.unsure or "\\" in part
                word.append(part)
                i = k + 1
            elif ch == '"' or text.startswith('$"', i):
                word = [] if word is None else word
                i = self.double(i + (2 if ch == "$" else 1), word, cds)
            elif text.startswith(("$(", "${"), i) or ch == "`":
                word = [] if word is None else word
                i = self.expansion(i, word, cds)
            elif text.startswith(("<(", ">("), i):
                word = [] if word is None else word
                self.unsure = self.unsure or ch == ">"  # what it's fed, it may run
                i = self.inner(i, 2, word, cds)
            elif ch == "(":
                if (seg.piped and not seg) or any(w not in OPENERS for w in seg) or (word is not None and word[-1:] != ["="] and "".join(word) not in OPENERS):
                    self.unsure = True  # a function, or a pattern
                end_word()
                i = self.inner(i, 1, None, cds)
                group = True
            elif ch == ")":
                end_segment()
                i += 1
                if end == ")":
                    if pending:
                        self.unsure = True
                    return i
            elif ch == "#" and word is None and self.comments:
                k = text.find("\n", i)
                i = n if k < 0 else k
            elif ch == "\n":
                end_segment()
                i += 1
                for delim, strip, quoted, reader in pending:
                    start = i
                    i = self.heredoc(i, delim, strip, quoted, cds)
                    reader.heredoc = (reader.heredoc or "") + self.text[start:i]
                self.waiting -= len(pending)
                pending = []
            elif ch in " \t":
                end_word()
                i += 1
            elif ch in ";&|<>":
                m = re.compile(r"<<<|<<-?|&>>[|!]?|&>[|!]?|>&[|!]|>>[|!]?|>[|!]|>&|<&|<>|<|>|\|&|\|\||\||&&|&|;+&?").match(text, i)
                op = m.group(0)
                i = m.end()
                if op in ("<<", "<<-"):
                    end_word()
                    while i < n and text[i] in " \t":
                        i += 1
                    m = re.compile(r"""(['"]?)([A-Za-z_][A-Za-z0-9_-]*)\1(?=[ \t\n;&|<>)])""").match(text, i)
                    if not m:
                        raise ValueError("heredoc delimiter")
                    i = m.end()
                    pending.append((m.group(2), op == "<<-", bool(m.group(1)), seg))
                    self.unsure = self.unsure or "((" in text or "$[" in text  # arithmetic has << too
                    self.waiting += 1
                elif "<" in op or ">" in op:
                    if word is not None and not "".join(word).isdigit():
                        end_word()
                    word = None  # a file descriptor: 2>
                    seg.append(op)
                else:
                    end_segment(op in ("|", "|&"), op)
            else:
                word = [] if word is None else word
                word.append(ch)
                i += 1
        if end is not None:
            raise ValueError("unbalanced parenthesis")
        if pending:
            raise ValueError("heredoc without a body")
        end_segment()
        return i

    def inner(self, i, skip, word, cds):
        j = self.commands(i + skip, ")", cds)
        if self.waiting and "\n" in self.text[i:j]:
            self.unsure = True  # a heredoc opened outside may have its text in here
        if word is not None:
            word.append(self.text[i:j])
        return j

    def backtick(self, i, word, cds):
        k = i + 1
        while k < self.n and self.text[k] != "`":
            k += 2 if self.text[k] == "\\" else 1
        if k >= self.n:
            raise ValueError("unbalanced backtick")
        raw = self.text[i + 1:k]
        if '\\"' in raw:
            self.unsure = True  # a quote or not, depending on what surrounds it
        inner = ShellScan(re.sub(r"\\([\\`$])", r"\1", raw), self.comments)
        self.unsure = self.unsure or inner.unsure
        self.sequences += [cds + seq for seq in inner.sequences]
        if word is not None:
            word.append(self.text[i:k + 1])
        return k + 1

    def expansion(self, i, word, cds):
        """$(…), ${…} or `…` at i."""
        if self.text[i] == "`":
            return self.backtick(i, word, cds)
        if self.text.startswith("$(", i):
            return self.inner(i, 2, word, cds)
        k = i + 2  # ${…}: no comments or operators in here, but quotes and expansions
        while k < self.n and self.text[k] != "}":
            if self.text[k] == "\\":
                k += 2
            elif self.text[k] == "'":
                self.unsure = True  # a quote or not, depending on what surrounds it
                k += 1
            elif self.text[k] == '"':
                k = self.double(k + 1, [], cds)
            elif self.text.startswith(("<(", ">("), k):
                self.unsure = True
                k += 1
            elif self.text.startswith(("$(", "${"), k) or self.text[k] == "`":
                k = self.expansion(k, [], cds)
            else:
                k += 1
        if k >= self.n:
            raise ValueError("unbalanced brace")
        if word is not None:
            word.append(self.text[i:k + 1])
        return k + 1

    def double(self, i, word, cds):
        while i < self.n and self.text[i] != '"':
            if self.text[i] == "\\":
                nxt = self.text[i + 1:i + 2]
                if nxt != "\n":
                    word.append(nxt if nxt in '"\\$`' else "\\" + nxt)
                i += 2
            elif self.text.startswith(("$(", "${"), i) or self.text[i] == "`":
                i = self.expansion(i, word, cds)
            else:
                word.append(self.text[i])
                i += 1
        if i >= self.n:
            raise ValueError("unbalanced quote")
        return i + 1

    def heredoc(self, i, delim, strip, quoted, cds):
        start = i
        while i < self.n:
            k = self.text.find("\n", i)
            k = self.n if k < 0 else k
            line = self.text[i:k]
            if (line.lstrip("\t") if strip else line) == delim:
                body = self.text[start:i]
                if not quoted:
                    self.unsure = self.unsure or "\\\n" in body  # lines joined: the end may be elsewhere
                    j = 0
                    part = ShellScan.__new__(ShellScan)
                    part.text, part.n, part.comments = body, len(body), True
                    part.sequences, part.bodies, part.unsure, part.waiting, part.from_bodies = [], [], False, 0, []
                    while j < len(body):
                        if body[j] == "\\":
                            j += 2
                        elif body.startswith(("$(", "${"), j) or body[j] == "`":
                            j = part.expansion(j, [], cds)
                        else:
                            j += 1
                    self.sequences += part.sequences
                    self.bodies += part.bodies
                    self.unsure = self.unsure or part.unsure
                self.bodies.append((body, list(cds)))
                return min(k + 1, self.n)
            i = k + 1
        raise ValueError("heredoc without an end")


def shell_scan(command):
    """ShellScan of a command, or None if it can't be read."""
    try:
        return ShellScan(command)
    except ValueError:
        return None


def plain_segments(command):
    """A simpler reading: quotes and operators only. [] if it can't be read."""
    try:
        lex = shlex.shlex(command.replace("\n", " ; "), posix=True, punctuation_chars=";&|<>")
        lex.whitespace_split = True
        segments, cur = [], Segment()
        for tok in lex:
            if tok and set(tok) <= set(";&|"):
                if cur:
                    segments.append(cur)
                cur = Segment()
            else:
                cur.append(tok)
        return segments + ([cur] if cur else [])
    except ValueError:
        return []


def shell_sequences(command):
    """The command's own list of simple commands, one list for each command inside it, and the simpler
    reading: a check that finds a problem in any of them counts. [] if it can't be read."""
    scan, plain = shell_scan(command), plain_segments(command)
    return (scan.sequences if scan else []) + ([plain] if plain else [])


def shell_segments(command):
    """All the simple commands (lists of words), inner ones included. None if it can't be read."""
    return [words for seq in shell_sequences(command) for words in seq] or None


REDIRECTS_OUT = {a + b for a in (">", ">>", "&>", "&>>") for b in ("", "|", "!")} | {">&", ">&|", ">&!", "<>"}


def rm_outside_repo(cfg, command):
    """True if a recursive rm targets something outside the repo and temp dirs."""
    root = os.path.realpath(ROOT)
    temps = tuple(cfg["bash"]["temp_dirs"])
    segments = shell_segments(command)
    if segments is None:
        segments = [s.split() for s in re.split(r"[;&|\n]+", command)]
    for words in segments:
        while words and (words[0] in ("sudo", "env", "command", "builtin") or ASSIGNMENT.match(words[0])):
            words = words[1:]
        if not words or os.path.basename(words[0]).lower() != "rm":
            continue
        flags = [w for w in words[1:] if w.startswith("-") and not w.startswith("--")]
        long_flags = [w for w in words[1:] if w.startswith("--")]
        recursive = any("r" in f[1:].lower() for f in flags) or "--recursive" in long_flags
        if not recursive:
            continue
        for target in (w for w in words[1:] if not w.startswith("-")):
            if target.startswith(("~", "$HOME", "${HOME}")) or ".." in target.split("/"):
                return True
            if target.startswith("/"):
                real = os.path.realpath(target)
                if real.startswith(temps) or target.startswith(temps):
                    continue
                if real == root or not real.startswith(root + os.sep):
                    return True
            elif target in ("*", ".", "./", ".git", "./.git"):
                return True  # the whole repo, or its history
    return False


def judge(ev):
    """The hard limits on one call (see claude_code_call): returns to allow it, raises a Verdict otherwise."""
    tool = ev["tool_name"]
    inp = ev["tool_input"]
    if tool in ARTIFACT_TOOLS:
        return artifact_checks(ev)
    if tool not in LIMITS_TOOLS and not tool.startswith("mcp__"):
        return  # a Claude Code tool the limits don't check (Agent, WebFetch, TodoWrite...): as before the matcher widened
    bad = unreadable_text(tool, inp)
    if bad:
        deny(f"juvant-os hard limits: this call has a control character ({bad}) that can't be checked. "
             "Write it without one: use printf or a file for bytes like these.")
    try:
        cfg = load_config()
    except (OSError, ValueError, KeyError, TypeError, re.error) as e:
        deny(f"juvant-os hard limits: config unreadable ({e}). Every checked tool is blocked until it is fixed: "
             f"run `update` for {CONFIG}, or correct .claude/limits-company.json with the CEO.")

    if tool == "Bash" and MAINTENANCE.fullmatch(str(inp.get("command", "")).strip()):
        for rules in (cfg["secrets"], cfg["bash"]["deny"], cfg["bash"]["ask"]):
            rules[:] = [r for r in rules if not r["id"].startswith("ext:")]
    for rule in cfg["secrets"]:
        for text in texts_to_scan(tool, inp):
            if text and rule["re"].search(text):
                deny(f"juvant-os hard limit 3: secret-shaped text ({rule['id']}) in a {tool} call. "
                     "Secrets never go in the repo, memory or chat: the CEO stores them from their own terminal.")

    who = agent_identity(ev)
    try:
        hit = private_violation(tool, inp, who, os.path.realpath(str(ev.get("cwd") or ROOT)))
    except (OSError, ValueError, TypeError, IndexError, KeyError, RecursionError, re.error) as e:
        # A check that fails must not let the call through, nor skip the limits below.
        deny(f"juvant-os private files: this call couldn't be checked ({type(e).__name__}). Write it more simply.")
    if hit:
        name = hit[1]  # the row says why it's private: not for non-readers
        if name == SED_RUNS:
            deny(f"juvant-os private file: sed's `e` runs text as a command, which can't be checked against {PRIVATE_REGISTRY}. "
                 "Run the command on its own, or use sed without `e`.")
        if name:
            # An accented name may be stored in either spelling: a wildcard in place of the accents leaves out both.
            out = re.sub(r"[^\x00-\x7f]+", "*", nfc(name))
            deny(f"juvant-os private file: this call could show `{name}`, marked private in {PRIVATE_REGISTRY}, and `{who}` "
                 f"isn't among the readers. Nothing else is blocked: repeat it without that file (Grep: glob "
                 f"`!{out}`; grep: `--exclude={out}`; rg: `-g '!{out}'`; git: `-- . ':(exclude)<its path>'`), in a narrower "
                 "folder, or listing file names only (`grep -l`).")
        deny(f"juvant-os private file: this file is marked private in {PRIVATE_REGISTRY} and `{who}` isn't among "
             f"the readers. Ask the CEO, or someone listed, to pass on what you need.")
    fp_ = str(inp.get("file_path") or inp.get("notebook_path") or "")
    if tool in ("Write", "Edit", "MultiEdit", "NotebookEdit") and fp_ and same_file(fp_, PRIVATE_REGISTRY):
        ask(f"juvant-os: {PRIVATE_REGISTRY} decides who can read private files. The CEO confirms every change.")

    if tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        target = str(inp.get("file_path") or inp.get("notebook_path") or "")
        if target and same_file(target, SESSION_AGENTS):
            deny("juvant-os: state/session-agents.json is kept by the hooks. Nobody edits it.")
        if target and same_file(target, AUTH_STATE):
            deny("juvant-os: state/authorizations.json is kept by the hooks. Nobody edits it.")
        if is_authorization_path(target):
            if tool == "NotebookEdit":
                deny("juvant-os: write long-task authorizations with Write.")
            if target.casefold().endswith(SESSION_SETTINGS_SUFFIX):
                content = content_after(tool, inp, norm_path(target))
                why = session_settings_problem(content) if content is not None else "its content can't be worked out"
                if why:
                    deny(f"juvant-os long task: session permissions {target}: {why}.")
                record_pending_authorization(ev, tool, inp, target)
                ask("juvant-os long task: these are Claude Code permissions for one unattended session: the commands it "
                    "may run without asking, and the targets it may treat as trusted. Read them. Confirming lets a "
                    "collaborator session start with them (claude --settings); they end with that session.")
            record_pending_authorization(ev, tool, inp, target)
            ask("juvant-os long task: this writes an authorization for an unattended task. Read what it allows "
                "(actions, where, how many, until when, which agents). Confirming activates it for this session only; "
                "declining leaves nothing active.")

    target = str(inp.get("file_path") or inp.get("notebook_path") or "")
    if tool in ("Write", "Edit", "MultiEdit", "NotebookEdit") and (in_protected_dir(target) or in_user_settings(target, claude_home=False)):
        ask("juvant-os hard limit (protect-claude-dir): this changes .claude/ or a program's settings (.vibe/, "
            ".github/hooks/, .github/copilot/, ~/.vibe, ~/.copilot), where the hard limits, agents and "
            "settings live. The CEO confirms; framework files change through the update skill.")

    if tool.startswith("mcp__"):
        decision, rule = mcp_decision(cfg, tool, inp)
        if decision:
            prefix = tool[: len(tool) - len(tool.rsplit("__", 1)[-1])]
            if prefix not in cfg["known_prefixes"]:
                append_jsonl(FINDINGS, {"ts": now(), "kind": "unlisted-prefix", "prefix": prefix,
                                        "tool": tool, "decision": decision, "rule": rule["id"]})
            if decision == "ask":
                # A generic verb can't be covered by a long-task authorization: its scope can't say what it does.
                auth = use_authorization(rule, tool, inp, ev) if rule.get("unattended", True) else None
                if auth and auth[0] == "allow":
                    return  # inside a long-task authorization the CEO approved for this session
                if auth and auth[0] == "past":
                    # A confirmation here helps nobody: unattended nobody answers, attended a hurried
                    # click lets through what the authorization meant to exclude (FEAT-091).
                    deny(f"juvant-os long task: {tool} is past the authorization {auth[1]}: {auth[2]}. "
                         "Don't retry: set it aside for the CEO (your log and 'Waiting for the CEO'). Doing more "
                         "needs a new authorization, approved by the CEO.")
            reason = f"juvant-os hard limit ({rule['id']}): {tool} — {rule['why']}."
            deny(reason) if decision == "deny" else ask(reason)
        return

    if tool == "Bash":
        command = str(inp.get("command", ""))
        for rule in cfg["bash"]["deny"]:
            if rule["re"].search(command):
                deny(f"juvant-os hard limit ({rule['id']}): {rule['why']}.")
        ext = extension_command(command, str(ev.get("cwd") or ROOT))
        if ext:  # before any rule that asks: the CEO must see this text, not another
            (deny if ext[0] == "deny" else ask)(f"juvant-os extensions: {ext[1]}")
        for rule in cfg["bash"]["ask"]:
            if not rule["id"].startswith("ext:") and rule["re"].search(command):
                ask(f"juvant-os hard limit ({rule['id']}): {rule['why']}.")
        decision, why = shared_repo_check(command, str(ev.get("cwd") or ROOT))
        if decision == "deny":
            deny(f"juvant-os hard limit (shared-repo): {why}. Writing where people outside the company read "
                 "is outbound: work on a branch, open a draft PR (gh pr create --draft), and the CEO merges.")
        elif decision == "ask":
            ask(f"juvant-os hard limit (shared-repo): {why}.")
        if AUTH_STATE_REL in command.casefold() and bash_may_write(command, AUTH_STATE_REL):
            deny("juvant-os: state/authorizations.json is kept by the hooks. Nobody edits it.")
        if "session-agents" in command.casefold() and bash_may_write(command, "session-agents"):
            deny("juvant-os: state/session-agents.json is kept by the hooks. Nobody edits it.")
        launch = claude_launch_problem(command, str(ev.get("cwd") or ROOT))
        if launch:
            (deny if launch[0] == "deny" else ask)(f"juvant-os: {launch[1]}.")
        if AUTH_DIR in command.casefold() and bash_may_write(command, AUTH_DIR) and not is_close_command(command):
            ask(f"juvant-os long task: this command may write in {AUTH_DIR}/. Authorizations are written with Write, "
                "and the CEO confirms them; close one with `python3 .claude/hooks/juvant_hooks.py close-authorization <file>`.")
        if PRIVATE_REGISTRY in command.casefold() and bash_may_write(command, PRIVATE_REGISTRY):
            ask(f"juvant-os: {PRIVATE_REGISTRY} decides who can read private files. The CEO confirms every change.")
        why = framework_upstream_publish(command, str(ev.get("cwd") or ROOT))
        if why:
            ask(f"juvant-os hard limit 1 (outbound): {why}. The public juvant-os repository is read by everyone: "
                "the CEO checks the diff and the text first (bugfix skill).")
        if bash_writes_claude_dir(command, str(ev.get("cwd") or ROOT)):
            ask("juvant-os hard limit (protect-claude-dir): this command may change .claude/ or a program's settings "
                "(.vibe/, .github/hooks/, .github/copilot/, ~/.claude, ~/.vibe, ~/.copilot), where the hard limits, "
                "agents and settings live. The CEO confirms; framework files change through the update skill.")
        if cfg["bash"].get("rm_outside_repo") == "ask" and rm_outside_repo(cfg, command):
            ask("juvant-os hard limit (rm-outside-repo): recursive delete outside the company repo (hard limit 4).")
        for rule in cfg["bash"]["ask"]:  # an extension's asks come last: they never stand in for a deny or another ask
            if rule["id"].startswith("ext:") and rule["re"].search(command):
                ask(f"juvant-os hard limit ({rule['id']}): {rule['why']}.")


def artifact_checks(ev):
    """A claude.ai page shows what it's made from: the local file it publishes gets the checks of a Read of that
    file (a private file stays with its readers), and every text it carries those of a Write (no secrets, no
    private names), on the same path."""
    inp = ev["tool_input"]
    paths = [inp[k] for k in ARTIFACT_PATH_KEYS if k in inp]
    if any(not isinstance(p, str) for p in paths):
        deny(f"juvant-os hard limits: {ev['tool_name']} with a path that isn't text can't be checked, so it is blocked.")
    paths = [p for p in paths if p]

    def texts(v, depth=0):
        if isinstance(v, str):
            yield v
        elif depth < 20 and isinstance(v, dict):
            for k, x in v.items():
                if not (depth == 0 and k in ARTIFACT_PATH_KEYS):
                    yield from texts(x, depth + 1)
        elif depth < 20 and isinstance(v, list):
            for x in v:
                yield from texts(x, depth + 1)
    text = "\n".join(texts(inp))
    checks = [("Read", {"file_path": p}) for p in paths]
    checks += [("Write", {"file_path": p, "content": text}) for p in (paths or [""])] if text else []
    for as_tool, as_input in checks:
        try:
            judge(dict(ev, tool_name=as_tool, tool_input=as_input))
        except Verdict as v:
            raise Verdict(v.decision, f"{v.reason} ({ev['tool_name']} is checked as a {as_tool} of its "
                                      + ("file." if as_tool == "Read" else "text.") + ")") from None


# ── Claude Code's adapter: its PreToolUse event in, its hook answer out ──────
# The arguments Claude Code always sends with a checked tool, and their type. A call without them
# isn't one the checks below can read: they would find nothing and let it through.
REQUIRED_ARGS = {
    "Bash": (("command", str),),
    "Monitor": (("command", str),),
    "Read": (("file_path", str),),
    "Write": (("file_path", str), ("content", str)),
    "Edit": (("file_path", str), ("old_string", str), ("new_string", str)),
    "MultiEdit": (("file_path", str), ("edits", list)),
    "NotebookEdit": (("notebook_path", str), ("new_source", str)),
    "Grep": (("pattern", str),),
    "Glob": (("pattern", str),),
}
FILE_TOOLS = ("Read", "Write", "Edit", "MultiEdit", "NotebookEdit")
# The text each file tool's checks scan. Another of these keys in the same call is text they wouldn't read.
SCANNED = {"Read": None, "Write": "content", "Edit": "new_string", "MultiEdit": "edits", "NotebookEdit": "new_source"}
# Keys other programs use for a command, a path or a file's text. Claude Code's checked tools never send them.
FOREIGN_KEYS = {"cmd", "script", "paths", "file", "files", "filename", "file_text", "contents", "text", "old_str",
                "new_str", "source", "patch", "diff", "input"}
# Claude Code's own tools that the limits don't check. A tool name not listed here and not checked passes only if
# it carries none of the keys a command, a path or a file's text travels in: a new Claude Code tool keeps working,
# another program's shell or file tool (Shell, Execute, Delete, Create...) is denied.
CLAUDE_TOOLS = {"Agent", "Task", "TaskCreate", "TaskGet", "TaskList", "TaskOutput", "TaskStop", "TaskUpdate", "TodoWrite",
                "AskUserQuestion", "EnterPlanMode", "ExitPlanMode", "EnterWorktree", "ExitWorktree", "WebFetch",
                "WebSearch", "ToolSearch", "ListAgents", "SendMessage", "SendUserFile", "PushNotification",
                "BashOutput", "KillShell", "RemoteTrigger", "ScheduleWakeup", "CronCreate", "CronDelete", "CronList",
                "SendFeedback", "Yield", "NotebookRead", "LSP", "SlashCommand", "ReadNotifications", "ReportFindings",
                "Workflow", "ListMcpResourcesTool", "ReadMcpResourceTool", "ReadMcpResourceDirTool", "McpTaskCheck",
                "FetchInboxMessage", "SendToProject", "SendToProjectContext", "EndConversation", "DesignSync"}
# Claude Code's tools that make a claude.ai page, from a local file or from text: checked by artifact_checks().
ARTIFACT_TOOLS = ("Artifact", "ArtifactComments", "ArtifactData", "ArtifactCheck")
ARTIFACT_PATH_KEYS = ("file_path", "path")
ACTION_KEYS = FOREIGN_KEYS | {"command", "file_path", "path", "notebook_path", "content", "new_string", "old_string",
                              "new_source", "edits", "target", "destination"}
BUILTIN_NAME = re.compile(r"[A-Z][A-Za-z0-9]*")
UNSUPPORTED = ("juvant-os hard limits: this call doesn't come from Claude Code in a form the limits can check ({}), so "
               "it is blocked. This hook is Claude Code's: a company on Mistral Vibe runs `vibe-limits`, set up with "
               "`setup.sh --host vibe`; on GitHub Copilot the hook reads Copilot's calls when COPILOT_CLI=1 is set.")


def payload_problem(ev, raw_ok):
    """Why this PreToolUse event isn't one Claude Code sends, or "". The checks read Claude Code's tool names and
    arguments: another host's payload (other names, other argument keys, another shape) would pass them all."""
    if not raw_ok:
        return "the event isn't a JSON object"
    event = ev.get("hook_event_name")
    if event is not None and event != "PreToolUse":
        return f"event {one_line(event, 40)!r}"
    tool = ev.get("tool_name")
    if not isinstance(tool, str) or not tool:
        return "no tool name"
    if not (BUILTIN_NAME.fullmatch(tool) or re.fullmatch(r"mcp__\S+__\S+", tool)):
        return f"tool {one_line(tool, 60)!r}"
    inp = ev.get("tool_input", {})
    if not isinstance(inp, dict):
        return "arguments that aren't an object"
    if tool.startswith("mcp__") or tool in CLAUDE_TOOLS or tool in ARTIFACT_TOOLS:
        return ""
    if tool not in LIMITS_TOOLS:
        hit = sorted(k for k in inp if k in ACTION_KEYS)
        return f"unknown tool {tool} with `{hit[0]}`" if hit else ""
    for key, kind in REQUIRED_ARGS.get(tool, ()):
        if not isinstance(inp.get(key), kind):
            return f"{tool} without `{key}`"
    if tool == "MultiEdit" and not all(isinstance(e, dict) and isinstance(e.get("new_string"), str) for e in inp["edits"]):
        return "MultiEdit with an edit that isn't one"
    extra = sorted(k for k in inp if k in FOREIGN_KEYS)
    if tool in FILE_TOOLS:
        if "path" in inp:
            extra.append("path")
        extra += sorted(k for k in SCANNED.values() if k and k in inp and k != SCANNED[tool])
    if extra:
        return f"{tool} with `{extra[0]}`"
    return ""


def claude_code_call(raw):
    """Claude Code's PreToolUse event (the raw stdin) -> the call judge() checks. Denies what it can't read."""
    global LAST_EVENT
    try:
        ev = json.loads(raw)
    except ValueError:
        ev = None
    raw_ok = isinstance(ev, dict)
    ev = ev if raw_ok else {}
    LAST_EVENT = ev  # the log names the tool as the host called it
    why = payload_problem(ev, raw_ok)
    if why:
        deny(UNSUPPORTED.format(why))
    call = dict(ev, tool_input=ev.get("tool_input", {}))
    if call["tool_name"] == "Monitor":  # runs a shell command in the background: every Bash rule applies to it
        call.update(tool_name="Bash", tool_input={"command": call["tool_input"]["command"]})
    return call


def cmd_limits():
    global HOST
    if on_copilot():
        HOST = "copilot"
        found = []
        for call in copilot_calls(sys.stdin.read()):  # every file of a patch: an ask on one mustn't hide a deny on another
            try:
                judge(call)
            except Verdict as v:
                if v.decision == "deny":
                    raise
                found.append(v)
        if found:
            raise found[0]
        if COPILOT_ARGS:
            if hasattr(signal, "setitimer"):
                signal.setitimer(signal.ITIMER_REAL, 0)  # a timeout after this line would add a second answer
            emit({"modifiedArgs": COPILOT_ARGS})
        return
    judge(claude_code_call(sys.stdin.read()))


def claude_code_reply(verdict):
    """A Verdict in Claude Code's PreToolUse format. Exits."""
    emit({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                 "permissionDecision": verdict.decision,
                                 "permissionDecisionReason": verdict.reason}})
    if verdict.decision == "deny":
        # stderr + exit 2 is what Claude Code treats as a block; the JSON is the
        # documented form. Both, so either reading of the contract denies.
        sys.stderr.write(verdict.reason + "\n")
        sys.exit(2)
    sys.exit(0)


# ── Mistral Vibe's adapter: its pre_tool event in, its hook answer out ──────
# Vibe (3.2) runs `.vibe/hooks.toml` hooks in the session folder, with the event on stdin. A strict hook answers
# {"decision": "allow"|"deny", "reason"} on stdout, exit 0; any failure blocks the call. Vibe can't ask the user
# from a hook, so an ask is a deny that says why.
# Vibe tool -> (Claude Code tool, {Claude Code argument: Vibe argument}, Vibe arguments that change nothing checked).
VIBE_CALLS = {
    "file_system.bash": ("Bash", {"command": "command"}, {"timeout"}),
    "process.start": ("Bash", {"command": "command"}, set()),  # a command started in the background
    "file_system.read_file": ("Read", {"file_path": "file_path"}, {"offset", "limit"}),
    "file_system.write_file": ("Write", {"file_path": "file_path", "content": "content"}, set()),
    "file_system.edit": ("Edit", {"file_path": "file_path", "old_string": "old_string", "new_string": "new_string"},
                         {"replace_all"}),
    "skill.read": ("Skill", {"skill": "name"}, set()),
}
# Vibe tools that do nothing the limits check: a subagent's own calls come through this hook, and the process
# tools only read or stop a process that process.start (checked) began.
VIBE_UNCHECKED = {"agents.spawn", "self.wait", "process.output", "process.list", "process.stop", "ui.ask_user_question",
                  "vibe.todo"}
VIBE_NO_ASK = (" Mistral Vibe can't ask the CEO from a hook, so the call is blocked. Don't retry: tell the CEO what "
               "you meant to do and why; they can do it themselves.")
def vibe_name(tool):
    """A Vibe MCP or connector tool -> its mcp__ name for the MCP rules, or ""."""
    m = re.fullmatch(r"mcp_([A-Za-z0-9_$]+)\.([A-Za-z0-9_$]+)", tool)
    if m:
        server, name = m.groups()
    elif re.fullmatch(r"connector_[A-Za-z0-9_$]+", tool):
        server, name = "connector", tool[len("connector_"):]
    else:
        return ""
    # The MCP rules read the part after the last "__": a doubled "_" inside the name must not hide its verb.
    return f"mcp__{server}__{re.sub(r'_{2,}', '_', name)}"


def vibe_call(raw):
    """Vibe's pre_tool event (the raw stdin) -> the call judge() checks. Denies what it can't read."""
    global LAST_EVENT
    try:
        ev = json.loads(raw)
    except ValueError:
        ev = None
    ev = ev if isinstance(ev, dict) else {}
    LAST_EVENT = ev  # the log names the tool as Vibe called it
    tool, inp, cwd = ev.get("tool_name"), ev.get("tool_input"), ev.get("cwd")
    why = ""
    if ev.get("hook_event_name") != "pre_tool":
        why = "not a pre_tool event"
    elif not isinstance(tool, str) or not tool:
        why = "no tool name"
    elif not isinstance(inp, dict):
        why = "arguments that aren't an object"
    elif not isinstance(cwd, str) or not os.path.isabs(cwd):
        why = "no session folder"
    if why:
        deny(f"juvant-os hard limits: this Mistral Vibe call can't be checked ({why}), so it is blocked.")
    call = {"session_id": str(ev.get("session_id") or ""), "cwd": cwd, "tool_name": tool, "tool_input": inp}
    if tool in VIBE_UNCHECKED:
        return call
    mcp = vibe_name(tool)
    if mcp:
        return dict(call, tool_name=mcp)
    if tool not in VIBE_CALLS:
        deny(f"juvant-os hard limits: the limits don't know Mistral Vibe's tool {one_line(tool, 60)!r}, so it is "
             "blocked. Use bash or the file tools; if this tool is needed, tell the CEO.")
    name, args, inert = VIBE_CALLS[tool]
    extra = sorted(set(inp) - set(args.values()) - inert)
    missing = [v for v in args.values() if not isinstance(inp.get(v), str)]
    if extra or missing:
        deny(f"juvant-os hard limits: Mistral Vibe's {tool} came "
             + (f"with `{extra[0]}`" if extra else f"without `{missing[0]}`")
             + ", which the limits can't check, so it is blocked.")
    out = {mine: inp[theirs] for mine, theirs in args.items()}
    if "file_path" in out:  # Vibe sends paths relative to the session folder; the checks resolve them from the repo
        out["file_path"] = os.path.join(cwd, os.path.expanduser(out["file_path"]))
    return dict(call, tool_name=name, tool_input=out)


def vibe_reply(verdict):
    """A Verdict in Vibe's pre_tool answer. Exits."""
    emit({"decision": "deny", "reason": verdict.reason})
    sys.exit(0)


def cmd_vibe_limits():
    global HOST
    HOST = "vibe"
    judge(vibe_call(sys.stdin.read()))
    if hasattr(signal, "setitimer"):
        signal.setitimer(signal.ITIMER_REAL, 0)  # a timeout after this line would add a second answer
    emit({"decision": "allow"})


def cmd_vibe_session_start():
    """Vibe's session_start: Claude Code's session context, plus the manifesto, which CLAUDE.md imports and
    AGENTS.md (a link to it) can't: Vibe has no imports. Vibe never lets this hook block the session."""
    global HOST
    HOST = "vibe"
    ev = read_event()
    manifesto = read_text("manifesto.md")
    head = ["# Company manifesto\n\n" + manifesto[:CONTEXT_CAP] if manifesto
            else "WARNING: manifesto.md is missing from the company repo. Tell the CEO first thing."]
    lines, message = session_start_context(ev, "", vibe_registration_warning())
    out = {"hook_specific_output": {"additional_context": "\n".join(head + lines)}}
    if message:
        out["system_message"] = message
    emit(out)


# ── GitHub Copilot's adapter: its PreToolUse event in, its hook answer out ──
# Copilot CLI (tested with 1.0.124) runs the hooks of .claude/settings.json, and sets COPILOT_CLI=1 for them. Its
# PreToolUse event uses Claude Code's event and tool names but keeps its own arguments: path, file_text, old_str and
# new_str, a patch for apply_patch, and MCP tools named <server>-<tool>. A deny is exit 2; an ask asks the user (in
# -p and autopilot Copilot blocks it). A hook that times out, or prints what Copilot can't read, lets the call
# through: the timer in main answers first, and nothing else goes to stdout.
COPILOT_ENV = "COPILOT_CLI"
# Copilot's tools the limits don't check: they read its own state, talk to its agents, or run nothing local.
COPILOT_UNCHECKED = {"Agent", "Task", "AskUserQuestion", "TodoWrite", "WebFetch", "WebSearch", "read_bash",
                     "stop_bash", "list_bash", "read_agent", "list_agents", "write_agent", "report_intent",
                     "fetch_copilot_cli_documentation", "search_code_subagent", "sql", "session_store_sql",
                     "run_dynamic_workflow", "dynamic_workflows_manage", "think"}
COPILOT_BUILTIN_MCP = ("github-mcp-server", "computer-use")
# Arguments that don't change what a call does to a file or a command: the rest must be known, or it is blocked.
COPILOT_INERT = {
    "Bash": {"description", "shellId", "mode", "initial_wait", "detach", "async", "timeout", "sessionId"},
    "Read": {"view_range", "forceReadLargeFiles"},
    "Write": set(),
    "Grep": {"output_mode", "glob", "type", "-i", "-A", "-B", "-C", "-n", "head_limit", "multiline"},
    "Glob": set(),
}
# Copilot's shell keeps its folder from one call to the next, but its event names the session folder: a command is
# sent back starting from the folder it was checked in (modifiedArgs), so `cd .claude` can't carry over.
COPILOT_ARGS = None
PATCH_FILE = re.compile(r"^\*\*\* (Add|Update|Delete) File: (.+?)\s*$")
PATCH_MOVE = re.compile(r"^\*\*\* Move to: (.+?)\s*$")


def copilot_problem(what):
    deny(f"juvant-os hard limits: this GitHub Copilot call can't be checked ({what}), so it is blocked.")


def copilot_patch(patch, cwd):
    """apply_patch's text -> one Write per file it adds, changes, moves or deletes: the text it adds is the content
    the checks scan. Anything the patch format doesn't say is a problem: the patch may do more than it reads."""
    lines = patch.split("\n")
    if not lines or lines[0].strip() != "*** Begin Patch":
        copilot_problem("a patch that doesn't start with *** Begin Patch")
    calls, current, ended = [], None, False
    for line in lines[1:]:
        if ended:
            if line.strip():
                copilot_problem("text after *** End Patch")
            continue
        if line.strip() == "*** End Patch":
            ended = True
            continue
        line = line[:-1] if line.endswith("\r") else line
        m, moved = PATCH_FILE.match(line), PATCH_MOVE.match(line)
        if m:
            current = {"file_path": os.path.join(cwd, os.path.expanduser(m.group(2).strip())), "added": [],
                       "kind": m.group(1)}
            calls.append(current)
        elif moved and current and current["kind"] == "Update":
            calls.append({"file_path": os.path.join(cwd, os.path.expanduser(moved.group(1).strip())),
                          "added": current["added"], "kind": "Move"})
        elif line.strip().startswith("***") and line.strip() != "*** End of File":
            copilot_problem("a patch line that looks like a header but isn't one where it is")  # a header after a space
        elif current is None:
            copilot_problem("a patch line before any file")
        elif line.startswith("+") and current["kind"] != "Delete":
            current["added"].append(line[1:])
        elif current["kind"] == "Update" and (line.startswith(("-", " ", "@@")) or line == "" or line == "*** End of File"):
            pass
        elif not (current["kind"] == "Add" and line == ""):
            copilot_problem("a patch line the limits can't read")
    if not ended or not calls:
        copilot_problem("a patch without *** End Patch or without a file")
    return [("Write", {"file_path": c["file_path"], "content": "\n".join(c["added"])}) for c in calls]


def copilot_edit(inp, cwd):
    """Copilot's Edit (edit, str_replace_editor, apply_patch) -> the calls the checks read."""
    if isinstance(inp, str):
        return copilot_patch(inp, cwd)
    if set(inp) == {"patch"} and isinstance(inp["patch"], str):
        return copilot_patch(inp["patch"], cwd)
    command = inp.get("command", "str_replace")
    known = {"command", "path", "old_str", "new_str", "file_text", "insert_line", "view_range"}
    extra = sorted(set(inp) - known)
    path = inp.get("path")
    if extra or not isinstance(path, str) or not path or not isinstance(command, str):
        copilot_problem(f"Edit with `{extra[0]}`" if extra else "Edit without `path`")
    path = os.path.join(cwd, os.path.expanduser(path))
    texts = [inp.get(k) for k in ("old_str", "new_str", "file_text") if k in inp]
    if any(not isinstance(x, str) for x in texts):
        copilot_problem("Edit with a text that isn't one")
    if command == "view":
        return [("Read", {"file_path": path})]
    if command == "create":
        return [("Write", {"file_path": path, "content": inp.get("file_text", "")})]
    if command in ("str_replace", "insert"):
        return [("Edit", {"file_path": path, "old_string": inp.get("old_str", ""), "new_string": inp.get("new_str", "")})]
    copilot_problem(f"Edit's command {one_line(command, 30)!r}")


def copilot_mcp_servers():
    """The MCP servers Copilot can call here, as it names them in a tool's name."""
    names = set(COPILOT_BUILTIN_MCP)
    home = os.path.expanduser(os.environ.get("COPILOT_HOME") or "~/.copilot")
    for path in (os.path.join(home, "mcp-config.json"), os.path.join(ROOT, ".mcp.json"),
                 os.path.join(ROOT, ".github", "mcp.json")):
        try:
            with open(path, encoding="utf-8") as f:
                servers = (json.load(f) or {}).get("mcpServers") or {}
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(servers, dict):
            names |= {re.sub(r"[^A-Za-z0-9_-]", "-", str(k)) for k in servers}
    return names


def copilot_mcp_name(tool):
    """`<server>-<tool>` -> its mcp__ name for the MCP rules, or "" if no server of this company has the prefix.
    A server's name may hold a "-" itself: the longest one that fits wins."""
    for server in sorted(copilot_mcp_servers(), key=len, reverse=True):
        if tool.startswith(server + "-") and len(tool) > len(server) + 1:
            return f"mcp__{server}__{re.sub(r'_{2,}', '_', tool[len(server) + 1:])}"
    return ""


def copilot_calls(raw):
    """Copilot's PreToolUse event (the raw stdin) -> the calls judge() checks, one or more. Denies what it can't read."""
    global LAST_EVENT
    try:
        ev = json.loads(raw)
    except ValueError:
        ev = None
    ev = ev if isinstance(ev, dict) else {}
    LAST_EVENT = ev  # the log names the tool as Copilot called it
    tool, inp, cwd = ev.get("tool_name"), ev.get("tool_input", {}), ev.get("cwd")
    if ev.get("hook_event_name") != "PreToolUse":
        copilot_problem("not a PreToolUse event")
    if not isinstance(tool, str) or not tool:
        copilot_problem("no tool name")
    if not isinstance(cwd, str) or not os.path.isabs(cwd):
        copilot_problem("no session folder")
    call = {k: ev[k] for k in ("session_id", "agent_type", "agent_id") if isinstance(ev.get(k), str)}
    call["cwd"] = cwd

    def one(name, args):
        return dict(call, tool_name=name, tool_input=args)
    if tool in COPILOT_UNCHECKED:
        return [one(tool, inp if isinstance(inp, dict) else {})]
    if tool == "Edit":
        if not isinstance(inp, (str, dict)):
            copilot_problem("Edit's arguments aren't a patch or an object")
        return [one(n, a) for n, a in copilot_edit(inp, cwd)]
    if not isinstance(inp, dict):
        copilot_problem(f"{one_line(tool, 40)}'s arguments aren't an object")
    if tool == "skill":
        if set(inp) != {"skill"} or not isinstance(inp["skill"], str):
            copilot_problem("skill without just `skill`")
        return [one("Skill", {"skill": inp["skill"]})]
    if tool == "write_bash":  # typed into a running shell, a piece at a time: the limits can't see the whole command
        deny("juvant-os hard limits: typing into a running shell (write_bash) can't be checked, so it is blocked. "
             "Run each command with the shell tool instead.")
    if tool == "Bash":
        global COPILOT_ARGS
        extra = sorted(set(inp) - {"command"} - COPILOT_INERT["Bash"])
        if extra or not isinstance(inp.get("command"), str):
            copilot_problem(f"Bash with `{extra[0]}`" if extra else "Bash without `command`")
        COPILOT_ARGS = dict(inp, command=f"cd -- {shlex.quote(cwd)} && {{ {inp['command']}\n}}")
        return [one("Bash", {"command": inp["command"]})]
    if tool in ("Read", "Write", "Grep", "Glob"):
        key = "paths" if tool in ("Grep", "Glob") else "path"
        want = {"Read": {"path"}, "Write": {"path", "file_text"}, "Grep": {"pattern"}, "Glob": {"pattern"}}[tool]
        extra = sorted(set(inp) - want - {key} - COPILOT_INERT[tool])
        missing = sorted(k for k in want if not isinstance(inp.get(k), str))
        if extra or missing:
            copilot_problem(f"{tool} with `{extra[0]}`" if extra else f"{tool} without `{missing[0]}`")
        paths = inp.get(key, cwd)
        paths = [paths] if isinstance(paths, str) else paths
        if not isinstance(paths, list) or not paths or not all(isinstance(p, str) and p for p in paths):
            copilot_problem(f"{tool} with a path that isn't one")
        out = []
        for p in paths:
            full = os.path.join(cwd, os.path.expanduser(p))
            if tool == "Read":
                out.append(one("Read", {"file_path": full}))
            elif tool == "Write":
                out.append(one("Write", {"file_path": full, "content": inp["file_text"]}))
            else:
                out.append(one(tool, {"pattern": inp["pattern"], "path": full}))
        return out
    if len(tool) >= 64:
        copilot_problem("a tool name Copilot cut to 64 characters")
    mcp = copilot_mcp_name(tool)
    if mcp:
        return [one(mcp, inp)]
    deny(f"juvant-os hard limits: the limits don't know GitHub Copilot's tool {one_line(tool, 60)!r}, so it is "
         "blocked. Use the shell or the file tools; if it's an MCP server's, list the server in .mcp.json or "
         "~/.copilot/mcp-config.json; if the tool is needed, tell the CEO.")


def copilot_reply(verdict):
    """A Verdict in Copilot's preToolUse answer. Exits."""
    out = {"permissionDecision": verdict.decision, "permissionDecisionReason": verdict.reason}
    if verdict.decision == "ask" and COPILOT_ARGS:
        out["modifiedArgs"] = COPILOT_ARGS  # confirmed, it runs where it was checked
    emit(out)
    if verdict.decision == "deny":
        sys.stderr.write(verdict.reason + "\n")
        sys.exit(2)
    sys.exit(0)


def on_copilot():
    """True when GitHub Copilot runs this hook: the same .claude/settings.json serves both programs."""
    return os.environ.get(COPILOT_ENV) == "1"


# ── .claude/ protection (the hard limits must not edit themselves) ───────────
READ_ONLY_VERBS = {"cat", "less", "more", "head", "tail", "ls", "grep", "egrep", "fgrep", "rg", "wc", "diff", "cmp",
                   "file", "stat", "sha256sum", "shasum", "md5", "md5sum", "cut", "tr", "uniq", "nl", "column", "tree",
                   "du", "basename", "dirname", "realpath", "readlink", "jq", "yq", "od", "xxd", "hexdump", "strings",
                   "bat", "base64", "comm", "paste", "rev", "fold", "tac", "expand", "iconv", "echo", "printf", "test", "[", "true", "pwd", "which", "type"}
# Options that make a read-only command write a file or run another one.
READ_ONLY_EXCEPT = {"less": r"^\+|^-[a-zA-Z]*[oO]|^--(log|LOG)|^-[a-zA-Z]*[kt]|^--(lesskey|tag)", "more": r"^\+", "rg": r"^--(pre(=|$)|hostname-bin)",
                    "tree": r"^-[a-zA-Z]*o", "yq": r"^-[a-zA-Z]*[is]|^--(in|spl)", "bat": r"^--pag", "base64": r"^-[a-zA-Z]*o|^--o", "iconv": r"^-[a-zA-Z]*o|^--o", "file": r"^-[a-zA-Z]*C|^--comp",
                    "sort": r"^-[a-zA-Z]*o|^--(o|comp)"}
SED_LONG = {"--quiet", "--silent", "--regexp-extended", "--null-data", "--separate", "--unbuffered", "--posix", "--sandbox"}


def sed_is_read_only(args):
    """True if a sed command surely writes no file and runs nothing. In doubt, False."""
    for a in args:
        if a.startswith("--") and len(a) > 2 and a not in SED_LONG and not a.startswith("--expression="):
            return False
        if re.match(r"^-[a-zA-Z]*[iIfl]", a) and not a.startswith("--") and not re.match(r"^-[nErsuz]*e", a):
            return False
    script = sed_scripts(args)
    if "[" in script and ".claude" in script.lower() and re.search("[wWe]", script):
        return False  # seds disagree on where a [...] ends
    runs, _, writes = sed_effects(script)
    return not runs and not writes


def is_read_only(core):
    """True if this simple command (verb first) only reads. Redirects are checked separately."""
    if not core:
        return True
    if "/" in core[0] and not core[0].startswith(("/bin/", "/usr/bin/", "/usr/local/bin/", "/opt/homebrew/bin/")):
        return False  # a file that only has the name of a reader
    verb, args = os.path.basename(core[0]), core[1:]
    if verb in READ_ONLY_EXCEPT and any(re.search(READ_ONLY_EXCEPT[verb], a) for a in args):
        return False
    if verb in ("uniq", "xxd"):  # a second file is the output
        return len([a for a in args if (a == "-" or not a.startswith("-")) and not a.isdigit()]) < 2
    if verb in READ_ONLY_VERBS:
        return True
    if verb in ("sed", "gsed"):
        return sed_is_read_only(args)
    if verb in ("awk", "gawk", "mawk"):
        return not any(">" in a or "system" in a or "|" in a or "@" in a or re.match(r"^-[a-zA-Z]*[filE]|^--", a) for a in args)
    return verb == "sort"


XARGS_READERS = {"echo", "cat", "grep", "ls", "wc", "head", "tail", "basename", "dirname", "stat", "file", "shasum", "du"}


def runs_its_input(core):
    """False if this command surely neither runs what it reads from a pipe nor uses it to write."""
    if core[0] == "while":
        return "read" not in core
    if is_read_only(core) or core[0] in ("read", "pbcopy"):
        return False
    verb, args = os.path.basename(core[0]), core[1:]
    if verb == "tee":
        return False  # where it writes is checked by its own words
    if verb in ("python3", "python"):
        return not (args[:2] == ["-m", "json.tool"] or args[:1] == ["-c"] and len(args) > 1 and not re.search(
            r"system|exec|eval|input|open|write|__|from|import(?!\s+(json|sys|re|collections)(\s*,\s*(json|sys|re|collections))*\s*(;|\n|$))", args[1]))
    if verb in ("bash", "sh", "zsh"):
        return args != ["-n"]
    if verb == "xargs":
        k = 0
        while k < len(args) and args[k].startswith("-"):
            if args[k] not in ("-n", "-I", "-L", "-P", "-0", "-r", "-t") and not re.match(r"^-([nLP]\d+|I\{\})$", args[k]):
                return True
            k += 2 if args[k] in ("-n", "-I", "-L", "-P") else 1
        return k < len(args) and args[k] not in XARGS_READERS
    return True


def git_reads(core):
    return len(core) > 1 and core[1] in GIT_READ and not any(a.startswith("--outp") for a in core)


def find_reads(core):
    return not any(w in ("-delete", "-exec", "-execdir", "-ok", "-okdir") or w.startswith("-f") and w[2:3] in ("p", "l")
                   for w in core)


GIT_READ = {"diff", "log", "show", "status", "ls-files", "blame", "add", "commit"}
# Framework scripts that never write under .claude/: the dashboard writes
# state/dashboard.html (hourly scheduled task), bugfix works in a temp clone.
EXTENSIONS_SCRIPT = ".claude/skills/extensions/extensions.py"
OUTSIDE_WRITERS = (".claude/dashboard/build.py", ".claude/skills/bugfix/bugfix.py")
SANCTIONED = re.compile(r"^(bash|sh)\s+(\./)?\.claude/skills/update/update\.sh(\s|$)")


FRAMEWORK_MARKERS = ("juvant-os.json", "juvant-os-project.json")


# Where each program reads a company's hooks and settings, relative to the company folder.
SETTING_DIRS = (".claude", ".vibe", os.path.join(".github", "hooks"), os.path.join(".github", "copilot"))


def is_company(folder):
    return any(os.path.exists(os.path.join(folder, ".claude", m)) for m in FRAMEWORK_MARKERS)


def in_protected_dir(path):
    """True in this repo's .claude/, and in the .claude/ of any repo juvant-os is installed in (a project repo next
    door): its hooks and sharing record too. The same for the other programs' settings in such a repo: .vibe/,
    .github/hooks/, .github/copilot/. A program that reads its hooks there would run what an agent wrote."""
    if not path:
        return False
    # Upper and lower case are the same folder on many disks: on the others, this only asks more.
    full = os.path.realpath(path if os.path.isabs(path) else os.path.join(ROOT, path))
    for rel in SETTING_DIRS:
        base = os.path.realpath(os.path.join(ROOT, rel)).casefold()
        if (full.casefold() + os.sep).startswith(base + os.sep):
            return True
    if full.casefold() == os.path.realpath(os.path.join(ROOT, ".github")).casefold():
        return True  # copying, moving or linking a folder there can make hooks/; removing it removes them
    d = os.path.dirname(full)
    while d and d != os.path.dirname(d):
        name, parent = os.path.basename(d).casefold(), os.path.dirname(d)
        if name == ".claude":
            return is_company(parent)
        if name == ".vibe" and is_company(parent):
            return True
        if name in ("hooks", "copilot") and os.path.basename(parent).casefold() == ".github" and is_company(os.path.dirname(parent)):
            return True
        d = parent
    return False


# Claude Code's own working areas under ~/.claude (job scratch folders and the
# like): agents download and process files there. The rest of ~/.claude, user
# settings included, stays protected.
CLAUDE_HOME_SCRATCH = ("jobs", "shell-snapshots", "todos", "tmp", "paste-cache", "file-history", "statsig")


def user_setting_homes():
    """[(folder, is_scratch)]: each program's user settings folder, and its working areas, which aren't settings."""
    return [(os.path.realpath(os.path.expanduser("~/.claude")).casefold(), is_claude_home_scratch),
            (os.path.realpath(os.path.expanduser(os.environ.get("VIBE_HOME") or "~/.vibe")).casefold(), is_vibe_home_scratch),
            (os.path.realpath(os.path.expanduser(os.environ.get("COPILOT_HOME") or "~/.copilot")).casefold(),
             is_copilot_home_scratch)]


def in_user_settings(path, claude_home=True):
    """True in a program's user settings (~/.claude, ~/.vibe, ~/.copilot), outside its working areas. The file
    tools pass claude_home=False: Claude Code keeps its memory in ~/.claude and asks before changing its settings."""
    if not path:
        return False
    full = os.path.realpath(os.path.expanduser(path) if os.path.isabs(os.path.expanduser(path))
                            else os.path.join(ROOT, path)).casefold()
    for home, scratch in user_setting_homes()[0 if claude_home else 1:]:
        if full == home or full.startswith(home + os.sep):
            return not scratch(os.path.relpath(full, home))
    return False


def is_vibe_home_scratch(rel):
    """Vibe's working areas under ~/.vibe: logs, history, locks and caches. Its config and hooks aren't."""
    first = rel.split(os.sep)[0]
    return first in ("logs", "vibehistory", "locks", "active", "plugin-data", "subscriptions") or \
        first.endswith(("_cache.json", ".lock"))


def is_copilot_home_scratch(rel):
    """Copilot's working areas under ~/.copilot: sessions (a plan is written there), logs, caches, locks."""
    first = rel.split(os.sep)[0]
    return first in ("session-state", "history-session-state", "logs", "ide", "cache", "sidebar-sessions-state",
                     "plugin-data", "command-history-state.json", "open-sessions-state.json",
                     "vscode.session.metadata.cache.json") or first.startswith("session-store.db") or first.endswith(".lock")


def is_claude_home_scratch(rel):
    """True if this path, relative to ~/.claude, is one of Claude Code's working areas. Under
    projects/ only a session's tool-results (downloads, long output) is: memory and transcripts aren't."""
    parts = rel.split(os.sep)
    if parts[0] in CLAUDE_HOME_SCRATCH:
        return True
    return len(parts) >= 4 and parts[0] == "projects" and parts[3] == "tool-results"


def protected_claude_path(word, here):
    """True if this word names a path in a .claude that the hard limits protect: this
    repo's, one where juvant-os is installed, or the user's ~/.claude (not its scratch areas)."""
    here = here and lower_setting_dirs(here)
    word = lower_setting_dirs(word)
    # As written; with escapes read as separators (printf 'a\n.claude/x'); as another shell would read it, without quotes.
    spaced = re.sub(r"\\(?:[abefnrtv]|0?[0-7]{2,3}|x[0-9A-Fa-f]{1,2}|[uU][0-9A-Fa-f]{4,8})", " ", word)
    spellings = []
    for w in (word, spaced):
        spellings += [w, lower_setting_dirs(re.sub(r"""[\\\n'"]""", "", w))]
    return any(protected_spelling(w, here) for w in dict.fromkeys(spellings))


def protected_spelling(word, here):
    w = word
    found = SETTING_DIR.search(w) or (moved_homes(w) and re.search(r"/", w))
    if w.startswith("-") and found and any(
            w[k] != "-" and protected_spelling(w[k:], here) for k in range(1, min(found.start(), 40) + 1)):
        return True  # -o.claude/x
    if not found:
        # A relative path counts only when the command is already inside a .claude folder (or another program's).
        if not here or not SETTING_DIR.search(here) or os.path.isabs(os.path.expanduser(w)) or not w.strip():
            return False
    if "=" in w and not w.startswith(("/", ".", "~")):
        if protected_spelling(w.rsplit("=", 1)[1], here) or protected_spelling(w.split("=", 1)[1].replace("=", " "), here):  # --out=.claude/x
            return True
    w = re.sub(r"^\d*>>?\|?", "", w)  # 2>.claude/x
    if not w or "$" in w or "`" in w:
        return bool(SETTING_DIR_SURE.search(w)) or moved_homes(w)  # can't resolve it: assume the worst
    # The path may sit inside a bigger word: python3 -c 'open(".claude/x", "w")'.
    candidates = SETTING_PATH.findall(w) or [w]
    for c in candidates:
        c = os.path.expanduser(c)
        full = os.path.realpath(c if os.path.isabs(c) else os.path.join(here or ROOT, c))
        if in_protected_dir(full) or in_user_settings(full):
            return True
    return False


def bash_writes_claude_dir(command, cwd=None):
    """True if a Bash command may write under a protected .claude/ outside the sanctioned
    update script. Follows `cd`: a relative write after moving into .claude/ counts."""
    if not names_claude(command, sure=False) and not SETTING_DIR.search(cwd or ""):
        return False
    scan = shell_scan(command)
    if scan is None or scan.unsure:
        return True
    naming = [any(names_claude(w) for words in seq for w in words) for seq in scan.sequences]
    return any(sequence_writes_claude_dir(seq, cwd, any(naming[:k] + naming[k + 1:])) for k, seq in enumerate(scan.sequences))


def without_redirects(words):
    out, skip = [], False
    for w in words:
        if not skip and w and set(w) <= set("<>&|!") and set(w) & set("<>"):
            skip = True
        elif skip:
            skip = False
        else:
            out.append(w)
    return out


CONTROL = OPENERS | {"for", "case", "function", "select", "done", "fi", "esac", "}"}


def sequence_writes_claude_dir(segments, cwd, others_name=False):
    heres, named, loop = [cwd or ROOT], False, False
    visited, held, before = list(heres), [], ";"
    straight = not any(w and w[0] in CONTROL for w in segments)
    for k, words in enumerate(segments):
        seg = " ".join(words)
        core = without_redirects(words)
        if before != "&&":  # a cd that "&&" relied on may not have happened
            heres += [h for h in held if h not in heres]
            held = []
        previous, before = before, words.then
        prefix = 0
        while prefix < len(core) and ASSIGNMENT.match(core[prefix]):
            prefix += 1
        assigned, core = core[:prefix], core[prefix:]
        if not words.piped:
            named = bool(words) and words[0] in ("}", "done", "fi", "esac") and (  # what was in there may have named it
                others_name or any(names_claude(w) for x in segments[:k] for w in x)
                or any(h and protected_claude_path(os.path.join(h, "."), "/") for h in heres))
        named = named or words.group
        if core and words.piped and named and runs_its_input(core):
            return True
        if core and words.piped and named and core[0] == "while":
            loop = True
        if loop and core:
            body = list(core)
            while body and (body[0] in OPENERS or ASSIGNMENT.match(body[0])):
                body = body[1:]
            if body and body[0] not in ("done", "read", "fi", "continue", "break", "for") and not (
                    body[0] == "git" and git_reads(body)) and runs_its_input(body):
                return True
            loop = body[:1] != ["done"]
        verb = os.path.basename(core[0]) if core else ""
        if verb in ("cd", "pushd", "popd"):
            target = next((w for w in core[1:] if w == "-" or not w.startswith("-")), "~" if verb == "cd" else "-")
            if "$" in target or "`" in target:
                if SETTING_DIR_SURE.search(target) or moved_homes(target):
                    return True  # moving somewhere we can't resolve, towards a .claude
                moved = [None] + [h for h in heres if h]
            elif target == "-" or target.startswith("+"):
                moved = list(visited)
            else:
                moved = [os.path.normpath(os.path.join(h or ROOT, os.path.expanduser(target))) for h in heres]
            visited += [m for m in moved if m not in visited]
            kept = [h for h in heres if h not in moved]
            plain_cd = len(core) == len(words) and [w for w in core[1:] if w not in ("-P", "-L", "--")] == [target]
            sure = (plain_cd and straight and not words.piped and words.then in (";", "&&") and previous == ";"
                    and all(m and os.access(m, os.X_OK) and os.path.isdir(m) for m in moved))
            if sure and words.then == ";":
                heres = moved
            elif words.then == "&&" and plain_cd and not words.piped:
                heres, held = moved, held + kept
            else:  # it may fail, be skipped, or happen in another process
                heres = moved + kept
            continue
        if verb.lower() in ("sed", "gsed") and not is_read_only(core) and any(re.search(r"[wW][\w./~-]*(?:\.claude|\.vibe|\.copilot|" + GITHUB_SETTINGS + ")", w, re.I) for w in core):
            return True  # w.claude/x: a sed write, without a space
        inside = any(h and protected_claude_path(os.path.join(h, "."), "/") for h in heres)

        def protected(w):
            return any(protected_claude_path(w, h) for h in heres)

        if not inside and not any(protected(w) for w in words):
            continue
        named = True
        for i, w in enumerate(words[:-1]):
            if w in REDIRECTS_OUT and protected(words[i + 1]):
                return True
        if not core:
            continue
        if SANCTIONED.match(seg) and not re.search(r"--(from|repo|target)\b", seg):
            continue  # update from a published tag only; a local source could carry anything
        if any(protected(w) for w in assigned):
            return True  # X='… .claude …' command: a variable can make a command run it
        if is_read_only(core):
            continue
        if verb == "git" and git_reads(core):
            continue
        if verb == "find" and find_reads(core):
            continue
        if verb in ("python3", "python") and len(core) > 1 and core[1].endswith(".claude/hooks/juvant_hooks.py"):
            continue
        if (verb in ("python3", "python") and len(core) > 2 and core[1].endswith(EXTENSIONS_SCRIPT)
                and core[2] in ("plan", "list", "check") and not any(protected(w) for w in core[2:])):
            continue  # these only read .claude/; `apply` asks on its own (extension_command)
        if (verb in ("python3", "python") and len(core) > 1 and core[1].endswith(OUTSIDE_WRITERS)
                and not any(protected(w) for w in core[2:])):
            continue  # framework scripts that write outside .claude/ (they must run unattended)
        return True
    return False


# ── private files (memory/private.md) ───────────────────────────────────────
PRIVATE_REGISTRY = os.path.join("memory", "private.md")
SESSION_AGENTS = os.path.join(STATE, "session-agents.json")


def nfc(text):
    """One spelling for a name: macOS file systems treat the composed and decomposed forms of an accented name
    as the same file, so the private-file checks compare names in the composed form."""
    return unicodedata.normalize("NFC", text)


def private_entries():
    """[(match, allowed set, raw)] from memory/private.md; [] if missing."""
    text = read_text(PRIVATE_REGISTRY) or ""
    out = []
    for line in text.splitlines():
        if not line.strip().startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 2 or not cells[0] or set(cells[0]) <= set("-: ") or cells[0].lower() in ("file", "path"):
            continue
        match = cells[0].strip("`").strip()
        allowed = {a.strip().lower() for a in re.split(r"[,;\s]+", cells[1]) if a.strip()}
        out.append((match, allowed, line.strip()))
    return out


UNKNOWN_SESSION = "unrecorded-session"


def recorded_agent(session):
    """The agent the session started as, as recorded at its start; "" without a record."""
    try:
        with open(SESSION_AGENTS, encoding="utf-8") as f:
            return str(json.load(f).get(str(session), "")).lower()
    except (OSError, ValueError, AttributeError):
        return ""


def agent_identity(ev):
    """Subagent type; else the type the session started as (cos for the CEO's own). A session with no record reads
    no private file: losing the record must not make anyone the Chief of Staff."""
    a = str(ev.get("agent_type") or "")
    if a:
        return a.lower()
    try:
        with open(SESSION_AGENTS, encoding="utf-8") as f:
            a = str(json.load(f).get(str(ev.get("session_id", "")), ""))
    except (OSError, ValueError, AttributeError):
        a = ""
    return a.lower() or UNKNOWN_SESSION


def norm_path(p):
    p = os.path.expanduser(str(p))
    return os.path.realpath(p if os.path.isabs(p) else os.path.join(ROOT, p))


def private_rows(who):
    """[(absolute path or None, match, raw)] of the registry rows `who` isn't a reader of; None for URLs and ids."""
    out = []
    for match, allowed, raw in private_entries():
        if who not in allowed:
            is_url = "://" in match or not ("/" in match or "." in os.path.basename(match))
            out.append((None if is_url else nfc(norm_path(match)), nfc(match), raw))  # resolved as written
    return out


def brace_expand(word):
    m = re.search(r"\{([^{}]*,[^{}]*)\}", word)
    if not m:
        return [word]
    out = []
    for alt in m.group(1).split(",")[:20]:
        out += brace_expand(word[:m.start()] + alt + word[m.end():])
        if len(out) > 200:
            break
    return out


def glob_component(pattern, name, sure=False):
    """True if the pattern matches the name. The name may be stored in either Unicode spelling, and the shell,
    find and grep match the pattern as written against the stored one. To show a file, matching either spelling
    is enough; to leave it out (`sure`), the pattern must match both, since the stored one isn't known."""
    pattern = re.sub(r"\[\^", "[!", pattern)
    forms = {unicodedata.normalize(f, name) for f in ("NFC", "NFD")}
    try:
        if sure:
            return all(fnmatch.fnmatchcase(n, pattern) for n in forms)
        return any(fnmatch.fnmatchcase(n, p) for n in forms for p in {pattern, nfc(pattern)})
    except re.error:
        return not sure


def glob_parts(pats, names, sure=False):
    """Match path components; `**` stands for any number of them."""
    if not pats:
        return not names
    if pats[0] == "**":
        return any(glob_parts(pats[1:], names[i:], sure) for i in range(len(names) + 1))
    return bool(names) and glob_component(pats[0], names[0], sure) and glob_parts(pats[1:], names[1:], sure)


def path_relation(word, here, target, sure=False):
    """"file" if this word (wildcards included) names the target, "dir" if a folder above it, else "".
    `sure`: only if it names it whichever spelling the disk has (to leave it out)."""
    best = ""
    for w in brace_expand(word)[:200]:
        w = os.path.expanduser(w)
        full = os.path.normpath(w if os.path.isabs(w) else os.path.join(here, w))  # as written: realpath follows links
        parts = full.split(os.sep)
        fixed = next((i for i, p in enumerate(parts) if re.search(r"[*?\[]", p)), len(parts))
        # Names are compared without case: macOS file systems usually ignore it.
        base = nfc(os.path.realpath(os.sep.join(parts[:fixed]) or os.sep))
        pats = [p.casefold() for p in base.split(os.sep) if p] + [p.casefold() for p in parts[fixed:]]
        names = [p.casefold() for p in target.split(os.sep) if p]
        if glob_parts(pats, names, sure):
            return "file"
        if any(glob_parts(pats, names[:i], sure) for i in range(len(names))):
            best = "dir"
    return best


RG_TYPES = {"py": (".py",), "js": (".js", ".jsx", ".mjs", ".cjs"), "ts": (".ts", ".tsx"), "json": (".json",),
            "sh": (".sh", ".bash"), "yaml": (".yml", ".yaml"), "html": (".html", ".htm"), "css": (".css",)}


def globs_select(globs, target, base):
    """True if ripgrep-style globs (`!` excludes, the last match wins) leave the target in the search."""
    globs = [g for g in globs if g]
    if not globs:
        return True
    rel = os.path.relpath(target, nfc(base)).casefold().split(os.sep)
    selected = all(g.startswith("!") for g in globs)
    for g in globs:
        neg, body = g.startswith("!"), g.lstrip("!").casefold()
        for b in brace_expand(body):
            b = b.strip("/")
            hit = glob_parts(b.split("/"), rel, neg) if "/" in b else glob_component(b, rel[-1], neg)
            if neg:  # excluding a folder excludes what is in it
                hit = hit or any(glob_parts(b.split("/"), rel[:i], True) for i in range(1, len(rel)))
            if hit:
                selected = not neg
    return selected


# Commands that show names or sizes, not content, or that only write.
NAME_ONLY = {"ls", "stat", "wc", "du", "basename", "dirname", "realpath", "readlink", "test", "[", "echo", "printf",
             "tree", "touch", "mkdir", "cd", "pushd", "rmdir", "rm", "chmod", "chown"}
WRAPPERS = {"sudo", "env", "command", "builtin", "time", "nice", "nohup", "exec", "then", "do", "else", "if", "while", "!", "{"}
WHILE_READ = re.compile(r"\bwhile\s+(IFS=\S*\s+)?read\b")
SUBST = re.compile(r"\$\(([^()]*)\)|`([^`]*)`")
GREP_VERBS = {"grep", "egrep", "fgrep", "ggrep", "zgrep", "rg", "ag", "ack"}
GREP_ARG_SHORT = "efABCmdDgtT"
GREP_ARG_LONG = {"--regexp", "--file", "--after-context", "--before-context", "--context", "--max-count", "--glob",
                 "--iglob", "--type", "--type-not", "--include", "--exclude", "--exclude-dir", "--color", "--colour"}
REV = re.compile(r"^[A-Za-z0-9_@][\w./^~@{}-]*$")


def drop_redirects(words):
    """The words without output redirects (`2>/dev/null`, `> file`, `2>&1`): they aren't arguments."""
    out, i = [], 0
    while i < len(words):
        w = words[i]
        if w and set(w) <= set("<>&|") and ">" in w:
            if out and out[-1].isdigit():
                out.pop()
            i += 2
            continue
        out.append(w)
        i += 1
    return out


def piped_segments(command):
    """[(words, reads a pipe)], or None if the command can't be parsed."""
    try:
        lex = shlex.shlex(command.replace("\\\n", " ").replace("\n", "\n ; "), posix=True, punctuation_chars=";&|<>")
        lex.whitespace_split = True
        lex.commenters = ""
        out, cur, piped = [], [], False
        for tok in lex:
            if tok and set(tok) <= set(";&|"):
                if cur:
                    out.append((cur, piped))
                cur, piped = [], tok in ("|", "|&")
            else:
                cur.append(tok)
        if cur:
            out.append((cur, piped))
        return out
    except ValueError:
        return None


def grep_args(args):
    """(short flags, long flags, [(option, value)], positionals) of a grep-like command."""
    short, long_, opts, pos, i = "", [], [], [], 0
    while i < len(args):
        a = args[i]
        if a == "--":
            pos += args[i + 1:]
            break
        if a.startswith("--"):
            name, eq, val = a.partition("=")
            long_.append(name)
            if not eq and name in GREP_ARG_LONG and not name.startswith("--colo") and i + 1 < len(args):
                i += 1
                val = args[i]
            opts.append((name, val))
        elif a.startswith("-") and len(a) > 1:
            for k, ch in enumerate(a[1:], 1):
                short += ch
                if ch in GREP_ARG_SHORT:
                    val = a[k + 1:]
                    if not val and i + 1 < len(args):
                        i += 1
                        val = args[i]
                    opts.append(("-" + ch, val))
                    break
        else:
            pos.append(a)
        i += 1
    return short, long_, opts, pos


def grep_shows(verb, args, here, target, piped, names_fed):
    """True if this grep/rg can print lines of the target."""
    short, long_, opts, pos = grep_args(args)
    if not any(o in ("-e", "-f", "--regexp", "--file") for o, _ in opts) and "--files" not in long_:
        pos = pos[1:]
    recursive = verb in ("rg", "ag", "ack") or "r" in short or "R" in short or \
        any(o in ("--recursive", "--dereference-recursive") for o in long_) or ("-d", "recurse") in opts
    quiet = (set(short) & set("lLcq") if verb != "rg" else set(short) & set("lcq")) or \
        set(long_) & {"--files-with-matches", "--files-without-match", "--count", "--quiet", "--silent", "--files"}
    rel = [path_relation(p, here, target) for p in pos]
    if quiet and not names_fed:
        return False
    if "file" in rel:
        return True
    if not recursive or ("dir" not in rel and (pos or piped or not path_relation(".", here, target))):
        return False
    name = os.path.basename(target).casefold()
    if verb in ("rg", "ag", "ack"):
        return globs_select([v for o, v in opts if o in ("-g", "--glob", "--iglob")], target, here)
    inc = [v.casefold() for o, v in opts if o == "--include"]
    if inc and not any(glob_component(b, name) for v in inc for b in brace_expand(v)):
        return False
    if any(o == "--exclude" and glob_component(v.casefold(), name, True) for o, v in opts):
        return False
    above = [p.casefold() for p in os.path.dirname(target).split(os.sep) if p]
    return not any(o == "--exclude-dir" and any(glob_component(v.strip("/").casefold(), p, True) for p in above) for o, v in opts)


def spellings(rel, cap=64):
    """Every way to spell this path with each accented component composed or decomposed (git history keeps a
    name as it was written, and a path may mix both)."""
    out = [""]
    for part in rel.split(os.sep):
        forms = sorted({unicodedata.normalize(f, part) for f in ("NFC", "NFD")})
        out = [(o + os.sep if o else "") + f for o in out for f in forms][:cap]
    return out


def git_out(here, *args):
    try:
        p = subprocess.run(["git", "-C", here, "--no-optional-locks", *args], capture_output=True, text=True, timeout=5)
        return p.stdout.strip() if p.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def git_shows(args, here, target, names_fed):
    """True if this git command can print content of the target."""
    while args and args[0].startswith("-"):
        if args[0] == "-C" and len(args) > 1:
            here = os.path.normpath(os.path.join(here, os.path.expanduser(args[1])))
        args = args[2:] if args[0] in ("-C", "-c") else args[1:]
    if not args:
        return False
    sub, rest = args[0], args[1:]
    if sub not in ("grep", "log", "show", "diff", "stash", "archive", "blame", "cat-file", "reflog", "whatchanged",
                   "format-patch"):
        return False
    if not os.path.isdir(here):  # maybe spelled differently from the folder on disk (Linux keeps both spellings apart)
        up = here
        while up != os.path.dirname(up) and not os.path.isdir(up):
            up = os.path.dirname(up)
        return up != os.path.dirname(up) and target.casefold().startswith(nfc(up).casefold() + os.sep)  # git can't confirm: shown
    top = git_out(here, "rev-parse", "--show-toplevel")
    if not top:
        return False
    top_dir = os.path.realpath(top)  # where git runs, as stored
    top = nfc(top_dir)  # what is compared
    inside = target.casefold().startswith(top.casefold() + os.sep)
    if not inside:
        return False
    for w in rest:  # <rev>:<path>
        if ":" in w and not w.startswith((":", "-")):
            p = w.split(":", 1)[1]
            if p and path_relation(p, here if p.startswith("./") or p.startswith("../") else top, target) == "file":
                return True
    paths, dash = [], "--" in rest
    if dash:
        k = rest.index("--")
        rest, paths = rest[:k], rest[k + 1:]
    flags = [w for w in rest if w.startswith("-")]
    plain = [w for w in rest if not w.startswith("-")]
    magic = [w for w in plain if w.startswith(":")]
    plain = [w for w in plain if not w.startswith(":")]
    if sub == "grep" and not any(f.startswith("-e") for f in flags):
        plain = plain[1:]
    if not dash:
        onpaths = [w for w in plain if path_relation(w, here, target) or os.path.lexists(os.path.join(here, w))
                   or re.match(r"^(\.\w|\.\.?/|/)", w)]
        paths, plain = onpaths, [w for w in plain if w not in onpaths]
    for w in paths + magic:
        m = re.match(r"^:(?:!|\^|\(exclude\))(/?)(.*)$", w)
        if m and path_relation(m.group(2) or ".", top if m.group(1) else here, target, sure=True):
            return False
    wanted = [w for w in paths if not w.startswith((":!", ":^", ":(exclude)"))]
    if wanted and not any(w.startswith(":") or path_relation(w, here, target) for w in wanted):
        return False
    if sub in ("blame", "cat-file"):
        return any(path_relation(w, here, target) == "file" for w in wanted)
    rel = os.path.relpath(target, top)
    # History may hold the name in either spelling (a clone on Linux keeps it as written): ask for both, as written.
    specs = [":(top,literal,icase)" + p for p in spellings(rel)]
    too_many = len(specs) >= 64  # past the cap some spellings aren't asked: count it as tracked
    raw = ("-c", "core.precomposeunicode=false")
    # Anything git itself can't confirm counts as shown.
    tracked = too_many or git_out(top_dir, *raw, "log", "--all", "-1", "--format=%h", "--", *specs) != "" or \
        git_out(top_dir, *raw, "ls-files", "--", *specs) != ""
    if sub == "grep":
        names = any(f in ("--files-with-matches", "--name-only", "--count", "-q", "--quiet", "-c", "-l", "-L")
                    or re.match(r"^-[a-zA-Z]*[lLcq]", f) for f in flags)
        return (tracked or any(f in ("--untracked", "--no-index") for f in flags)) and (names_fed or not names)
    if not tracked:
        return False
    if sub == "archive":
        return True
    patch = any(f in ("-p", "-u", "--patch", "--patch-with-stat", "-c", "--cc") or f.startswith(("-U", "--unified", "-G", "-L"))
                for f in flags if not (f.startswith("-G")))
    if any(f in ("--name-only", "--name-status", "--stat", "--shortstat", "--numstat", "--dirstat", "--summary", "--quiet",
                 "-s", "--no-patch") or f.startswith("--stat=") for f in flags) and not patch:
        return False
    if sub in ("log", "reflog") and not patch:
        return False
    if sub == "stash":
        return bool(plain) and plain[0] == "show" and patch
    if sub == "diff":
        revs = [w for w in plain if w]
        if not all(REV.match(w) for w in revs):
            return True
        cached = [f for f in flags if f in ("--cached", "--staged")]
        out = git_out(top_dir, *raw, "diff", "--no-ext-diff", "--name-only", *cached, *revs, "--", *specs)
        return out != ""
    if sub == "show":
        revs = plain or ["HEAD"]
        if not all(REV.match(w) for w in revs):
            return any(not REV.match(w) and ":" not in w for w in revs)
        return git_out(top_dir, *raw, "show", "--no-ext-diff", "--name-only", "--format=", *revs, "--", *specs) != ""
    return True


def stored_path(target):
    """The target's path with each name as stored on disk (case may differ from the registry on macOS)."""
    out = os.sep
    for part in [p for p in target.split(os.sep) if p]:
        try:
            found = [n for n in os.listdir(out) if n == part] or \
                [n for n in os.listdir(out) if nfc(n).casefold() == nfc(part).casefold()]
        except OSError:
            found = []
        out = os.path.join(out, found[0] if found else part)
    return out


def stored_names(target):
    """The target's file name as written in the registry and as stored on disk (case may differ on macOS)."""
    name = os.path.basename(target)
    try:
        found = {n for n in os.listdir(os.path.dirname(target)) if nfc(n).casefold() == name.casefold()}
    except OSError:
        found = set()
    return sorted(found or {name})  # as stored; as the registry spells it when it isn't there


def find_shows(args, here, target, names_fed, grouped=False):
    roots = []
    for a in args:
        if a.startswith(("-", "(", "!")):
            break
        roots.append(a)
    if not any(path_relation(r, here, target) for r in (roots or ["."])):
        return False
    runs = [i for i, a in enumerate(args) if a in ("-exec", "-execdir", "-ok", "-okdir")]
    if not names_fed and not any(os.path.basename((args[i + 1:i + 2] or [""])[0]) not in NAME_ONLY for i in runs):
        return False
    name = os.path.basename(target).casefold()
    printed, printed_as_stored = [], []  # the target's path as find prints it, from each root that holds it
    on_disk = stored_path(target).split(os.sep)
    for r in roots or ["."]:
        base = nfc(os.path.realpath(os.path.join(here, os.path.expanduser(r))))
        if target.casefold().startswith(base.casefold() + os.sep):
            rel = os.path.relpath(target, base)
            shown = os.path.expanduser(r).rstrip("/") or "/"  # find gets the root after the shell expanded it
            printed.append(shown + "/" + rel)
            printed_as_stored.append(shown + "/" + os.sep.join(on_disk[-len(rel.split(os.sep)):]))
    # Groups, alternatives and commas: an exclusion inside may not exclude (`! ( ! -name x )` means x).
    grouped = grouped or any(a in ("-o", "-or", ",", "(", ")", "\\(", "\\)") for a in args) or \
        any(a in ("!", "-not", "\\!") and b in ("!", "-not", "\\!") for a, b in zip(args, args[1:]))
    if not grouped:
        for i, a in enumerate(args[:-1]):
            negated = args[i - 1] in ("!", "-not", "\\!")
            fold = a in ("-iname", "-ipath", "-iwholename") or not negated  # to show, case doesn't narrow it
            pat = args[i + 1].casefold() if fold else args[i + 1]
            if a in ("-name", "-iname"):
                names = [name] if fold else stored_names(target)
                hit = (all if negated else any)(glob_component(pat, n, sure=negated) for n in names)
            elif a in ("-path", "-ipath", "-wholename", "-iwholename"):  # `*` matches `/` too
                paths = [p.casefold() for p in printed] if fold else printed_as_stored
                hit = (all if negated else any)(glob_component(pat, p, sure=negated) for p in paths) if paths else not negated
            else:
                continue
            if hit == negated:
                return False
    return True


def copy_shows(verb, args, here, target):
    """True if a recursive copy or archive takes the target along with a folder."""
    flags = "".join(a[1:] for a in args if a.startswith("-") and not a.startswith("--"))
    words = [a for a in args if not a.startswith("-")]
    ex = [a.split("=", 1)[1] for a in args if a.startswith("--exclude=")]
    ex += [args[i + 1] for i, a in enumerate(args[:-1]) if a in ("--exclude", "-x")]
    name = os.path.basename(target).casefold()
    if any(glob_component(os.path.basename(e.rstrip("/")).casefold(), name, True) for e in ex):
        return False
    if verb in ("tar", "gtar", "bsdtar"):
        mode = flags + (words[0] if words and not args[0].startswith("-") else "")
        if not set(mode) & set("cru") and not any(a in ("--create", "--append", "--update") for a in args):
            return False
    elif verb == "zip":
        if "r" not in flags:
            return False
        words = words[1:]
    else:  # cp, rsync, scp, ditto, mv: the last word is the destination
        if verb in ("cp", "gcp", "scp") and not set(flags) & set("rRa") and "--recursive" not in args and "--archive" not in args:
            return False
        words = words[:-1]
    return any(path_relation(w, here, target) for w in words)


COPIERS = {"tar", "gtar", "bsdtar", "zip", "cp", "gcp", "scp", "rsync", "ditto", "mv"}


# Single-quoted text is ignored only in commands made of these verbs: none of them runs its arguments.
QUOTING_VERBS = {"sed", "gsed", "grep", "egrep", "fgrep", "rg", "echo", "printf", "cat", "head", "tail", "ls", "wc",
                 "cut", "sort", "uniq", "tr", "diff", "cd", "git"}
QUOTING_GIT = {"diff", "log", "show", "status", "add", "commit"}
# Constructions where an apostrophe may not be a quote, or where quotes nest: a comment, a heredoc, $'…'.
UNSURE_QUOTES = re.compile(r"(^|[\s;&|()`])#|<<|\$'")


def quoting_is_plain(command):
    """True if single-quoted text in this command is surely inert. In doubt, False: it is checked as a command."""
    if UNSURE_QUOTES.search(command):
        return False
    segments = piped_segments(command)
    if not segments:
        return False
    for words, _ in segments:
        verb, args = words[0], words[1:]
        if verb not in QUOTING_VERBS:
            return False
        if verb == "git" and (not args or args[0] not in QUOTING_GIT):
            return False
        if verb in ("sed", "gsed") and any(re.search(r"/[a-zA-Z0-9]*e[a-zA-Z0-9]*\s*(;|\}|$)|(^|[;{}\s/0-9$])e(\s|;|$)", a) for a in args):
            return False  # GNU sed's e runs a command
        if verb == "rg" and any(a.startswith("--pre") for a in args):
            return False
    return True


def without_single_quoted(command):
    """The command with single-quoted text blanked, if that text is surely inert; else the command as it is."""
    if "'" not in command or not quoting_is_plain(command):
        return command
    out, quote, i = [], "", 0
    while i < len(command):
        ch = command[i]
        if ch == "\\" and quote != "'":
            out.append(command[i:i + 2])
            i += 2
            continue
        if quote == '"' and (ch == "`" or command.startswith(("$(", "${"), i)):
            return command  # quotes nest in there
        if ch in "'\"" and quote in ("", ch):
            quote = "" if quote else ch
        out.append(" " if quote == "'" and ch != "'" else ch)
        i += 1
    return command if quote else "".join(out)


def substitutions(command):
    """[(inner command, its output names files another command reads)] for $(…) and `…`."""
    out = []
    raw, command = command, without_single_quoted(command)
    for m in SUBST.finditer(command):
        k = 1 if m.group(1) is not None else 2
        inner = raw[m.start(k):m.end(k)]
        before = re.split(r"[;&|\n(]", command[:m.start()])[-1].split()
        while before and before[0] in WRAPPERS:
            before = before[1:]
        feeds = bool(before) and "=" not in before[0] and os.path.basename(before[0]) not in NAME_ONLY and before[0] != "git"
        out.append((inner, feeds))
    return out


SED_CARRIERS = {"sed", "gsed", "timeout", "gtimeout", "find", "parallel", "stdbuf", "ionice", "caffeinate", "busybox"}
SED_RUNS = "sed runs a command"  # what bash_shows returns for it


def sed_scripts(args):
    """The script text of a sed command line: -e values joined, or the first word that isn't an option."""
    scripts, first, given, i = [], None, False, 0
    while i < len(args):
        a = args[i]
        if a == "--sandbox":
            return ""  # sed itself refuses e, r and w
        if a.startswith("--"):
            name, eq, val = a.partition("=")
            if len(name) > 3 and ("--expression".startswith(name) or "--file".startswith(name)):
                if not eq:
                    i += 1
                    val = args[i] if i < len(args) else ""
                given = True
                if "--expression".startswith(name):
                    scripts.append(val)
        elif a.startswith("-") and len(a) > 1:
            for k, ch in enumerate(a[1:], 1):
                if ch in "efl":
                    val = a[k + 1:]
                    if not val and ch != "l":
                        i += 1
                        val = args[i] if i < len(args) else ""
                    if ch != "l":
                        given = True
                    if ch == "e":
                        scripts.append(val)
                    break
                if ch in "iI":  # GNU: the rest is a suffix; BSD: the next word may be
                    if k == len(a) - 1 and i + 1 < len(args) and (args[i + 1] == "" or args[i + 1].startswith(".")):
                        i += 1
                    break
        elif first is None:
            first = a
        i += 1
    return "\n".join(scripts) if given else (first or "")


def sed_part(text, i, delim, brackets):
    """(part, index after its closing delimiter), or (None, i) if there is none."""
    start = i
    while i < len(text):
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if brackets and ch == "[":
            j = i + 1
            j += text[j:j + 1] == "^"
            j += text[j:j + 1] == "]"
            end = text.find("]", j)
            if end > 0:
                i = end + 1
                continue
        if ch == delim:
            return text[start:i], i + 1
        i += 1
    return None, start


def sed_regex(text, i, delim):
    """Like sed_part. GNU sed ends a regex at the delimiter even inside [...] (and then refuses it); BSD doesn't."""
    part, j = sed_part(text, i, delim, False)
    if part is not None and re.search(r"\[[^\]]*$", re.sub(r"\\.", "", part)):
        wide, k = sed_part(text, i, delim, True)
        if wide is not None:
            return wide, k
    return part, j


def sed_effects(script):
    """(True if the script runs a command with GNU sed's e, [files it reads with r or R], True if it writes a file or
    can't be read)."""
    i, n, files, writes = 0, len(script), [], False

    def eol(k):
        e = script.find("\n", k)
        return n if e < 0 else e

    while i < n:
        ch = script[i]
        if ch in " \t\r\n;{}!,~+0123456789$":
            i += 1
        elif ch == "/" or ch == "\\":
            k = i + 1 + (ch == "\\")
            part, k = sed_regex(script, k, "/" if ch == "/" else script[i + 1:i + 2] or "/")
            if part is None:
                return False, files, True
            while script[k:k + 1] and script[k] in "IM":
                k += 1
            i = k
        elif ch in "sy":
            delim = script[i + 1:i + 2]
            if not delim or delim in "\n\\":
                return False, files, True
            part, k = sed_regex(script, i + 2, delim) if ch == "s" else sed_part(script, i + 2, delim, False)
            if part is None:
                return False, files, True
            part, k = sed_part(script, k, delim, False)
            if part is None:
                return False, files, True
            i = k
            while ch == "s" and script[i:i + 1] and script[i] in "gpiImMe0123456789w":
                if script[i] == "e":
                    return True, files, writes
                if script[i] == "w":
                    writes = True
                    i = eol(i)
                    break
                i += 1
        elif ch == "e":
            return True, files, writes
        elif ch in "rR":
            files.append(script[i + 1:eol(i)].strip())
            i = eol(i)
        elif ch in "wW#":
            writes = writes or ch != "#"
            i = eol(i)
        elif ch in "aic":
            i = eol(i + 1)
            while i < n and (i - len(script[:i].rstrip("\\"))) % 2:
                i = eol(i + 1)
        elif ch in ":btT":
            i += 1
            while i < n and script[i] in " \t":
                i += 1
            while i < n and script[i] not in " \t;\n}":  # GNU ends a label at a space
                i += 1
        else:
            i += 1
    return False, files, writes


def bash_shows(command, cwd, target, depth=0, fed=False):
    """True if a Bash command can show or copy the target without writing its path literally.
    Text matching: it follows cd, wildcards, simple variables and the usual search commands.
    It can't follow interpreters or every shell construction."""
    segments = piped_segments(command)
    if segments is None:
        segments = [(s.split(), False) for s in re.split(r"[;&|\n]+", command)]
    here = cwd or ROOT
    env = {"HOME": os.path.expanduser("~"), "CLAUDE_PROJECT_DIR": ROOT}
    for inner, feeds in substitutions(command) if depth < 3 else ():
        found = bash_shows(inner, here, target, depth + 1, feeds)
        if found:
            return found
    fed = fed or bool(WHILE_READ.search(command)) or any(
        os.path.basename(w) == "xargs" and os.path.basename(next((x for x in ws[i + 1:] if not x.startswith("-")
                                                                  and x != "{}" and not x.isdigit()), "echo")) not in NAME_ONLY
        for ws, _ in segments for i, w in enumerate(ws))

    def sub(w):
        return re.sub(r"\$(?:\{(\w+)\}|(\w+))", lambda m: env.get(m.group(1) or m.group(2), m.group(0)), w)

    for raw, piped in segments:
        words = []
        for w in drop_redirects(raw):
            if re.search(r"\s", sub(w)):  # a quoted script or text: not a word to trim
                words.append(sub(w))
                continue
            w = re.sub(r"^[({`]+(?=[^,]*$)|^\$\(", "", sub(w)) if not w.startswith("${") else sub(w)
            w = w.rstrip("`")
            if w.endswith(")") and "(" not in w:
                w = w.rstrip(")")
            if w:
                words.append(w)
        while words and (os.path.basename(words[0]) in WRAPPERS or re.match(r"^\w+=", words[0])):
            m = re.match(r"^(\w+)=(.*)$", words[0], re.S)
            if m:
                env[m.group(1)] = m.group(2)
                if path_relation(m.group(2), here, target) == "file":
                    return True
            words = words[1:]
        if not words:
            continue
        verb, args = os.path.basename(words[0]), words[1:]
        for i, w in enumerate(words[:-1]):
            if w == "<" and path_relation(words[i + 1], here, target) == "file":
                return True
            if w == "<" and not words[i + 1].startswith("("):
                args = [a for j, a in enumerate(words[1:], 1) if j not in (i, i + 1)]
        if verb in ("cd", "pushd"):
            t = next((a for a in args if a == "-" or not a.startswith("-")), "~")
            if t != "-" and "$" not in t:
                here = os.path.normpath(os.path.join(here, os.path.expanduser(t)))
            continue
        if verb in ("bash", "sh", "zsh", "eval") and depth < 3:
            script = " ".join(args) if verb == "eval" else next(
                (args[i + 1] for i, a in enumerate(args[:-1]) if re.match(r"^-[a-z]*c$", a)), "")
            found = script and bash_shows(script, here, target, depth + 1)
            if found:
                return found
        if verb in ("xargs",):
            k = next((i for i, a in enumerate(args) if not a.startswith("-") and a != "{}" and not a.isdigit()), None)
            if k is None:
                continue
            verb, args = os.path.basename(args[k]), args[k + 1:]
            piped = True
        if verb in SED_CARRIERS:
            k = 0 if verb in ("sed", "gsed") else next(
                (j + 1 for j, a in enumerate(args) if os.path.basename(a) in ("sed", "gsed")), None)
            runs, reads, _ = sed_effects(sed_scripts(args[k:])) if k is not None else (False, [], False)
            if any(f and path_relation(f, here, target) == "file" for f in reads):
                return True
            if runs:
                return SED_RUNS  # what it runs may come from the input: it can't be checked
        if verb in GREP_VERBS:
            if grep_shows(verb, args, here, target, piped, fed):
                return True
            continue
        if verb == "git":
            if git_shows(args, here, target, fed):
                return True
            continue
        if verb == "find":
            # Groups, commas and $ (left as is inside single quotes, expanded elsewhere): exclusions aren't trusted.
            if find_shows(args, here, target, fed, any("(" in w or ")" in w or w == "," or "$" in w for w in raw)):
                return True
            continue
        if verb in COPIERS and copy_shows(verb, args, here, target):
            return True
        if verb in NAME_ONLY and not (fed and verb == "ls"):
            continue
        if verb in ("sed", "gsed", "awk", "gawk", "mawk", "jq", "yq"):
            k = next((i for i, a in enumerate(args) if not a.startswith("-")), None)
            args = args if k is None or any(a in ("-e", "-f") for a in args) else args[:k] + args[k + 1:]
        for w in args:
            for cand in {w, w.split("=", 1)[1] if "=" in w else w}:
                r = path_relation(cand, here, target) if cand and not cand.startswith("-") else ""
                if r == "file" or (r == "dir" and fed and verb == "ls") or \
                        (r == "dir" and verb == "diff" and any(re.match(r"^-[a-zA-Z]*r|^--recursive", a) for a in args)):
                    return True
    return False


def grep_tool_shows(inp, cwd, target):
    """True if a Grep tool call would return lines of the target."""
    if str(inp.get("output_mode") or "files_with_matches") != "content":
        return False
    root = str(inp.get("path") or cwd)
    if path_relation(root, cwd, target) != "dir":
        return False
    ext = RG_TYPES.get(str(inp.get("type") or ""))
    if ext and not target.casefold().endswith(ext):
        return False
    globs, cur, depth = [], "", 0
    for ch in str(inp.get("glob") or ""):  # split on spaces and commas outside braces
        depth += (ch == "{") - (ch == "}")
        if ch in " ," and depth <= 0:
            globs, cur = globs + [cur], ""
        else:
            cur += ch
    return globs_select(globs + [cur], target, os.path.realpath(os.path.join(cwd, os.path.expanduser(root))))


def squash_path(text):
    """`a//b`, `a/./b`, `a/x/../b` and `a\\b` written as `a/b`, as a server or file system reads them."""
    # A backslash as JSON writes it, then a quote as JSON writes it, then a backslash decoded from %5C.
    text = text.replace("\\\\", "/").replace('\\"', '"').replace("\\", "/")
    text = re.sub(r"(?<!:)/{2,}", "/", text)
    text = re.sub(r"/(\./)+", "/", text)
    while True:
        t = re.sub(r"/(?!\.\.(?:/|$))(?:(?!\", |\": )[^/])+/\.\.(?=/|$)", "", text, count=1)
        if t == text:
            return text
        text = t


def private_violation(tool, inp, who, cwd=None):
    """(registry row, file name to exclude or "") that this call would break, or None. The name is
    set when the call only reaches the file through a folder, a wildcard or git."""
    rows = private_rows(who)
    if not rows:
        return None
    # The call stays as written for every look at the disk (Linux keeps both spellings of a name apart, and a
    # link has one of them); only the strings compared with a private name are normalized.
    cwd = cwd or ROOT
    blob = nfc(json.dumps(inp, ensure_ascii=False))  # keys and deep values too
    plain = blob.casefold()
    for _ in range(3):  # %2E, %252E…: what a server decodes
        plain = nfc(urllib.parse.unquote_plus(plain))
    plain = squash_path(plain)
    for target, match, raw in rows:
        if target is None:  # a URL or an id: found in the text, without case or percent-encoding
            m = squash_path(nfc(urllib.parse.unquote_plus(match.casefold())))
            if match in blob or m in plain:
                return raw, ""
            continue
        name = os.path.basename(target)
        if tool in ("Read", "Edit", "MultiEdit", "Write", "NotebookEdit", "Grep", "Glob"):
            fp = str(inp.get("path" if tool in ("Grep", "Glob") else "file_path") or inp.get("notebook_path") or "")
            if fp and (nfc(norm_path(fp)) == target or path_relation(glob.escape(fp).replace("{", "[{]"), cwd, target) == "file"):
                return raw, ""
            if tool == "Grep" and grep_tool_shows(inp, cwd, target):
                return raw, name
        elif tool == "Bash":
            cmd = str(inp.get("command", ""))
            rel = os.path.relpath(target, nfc(os.path.realpath(ROOT)))
            names = [match, target] + ([] if rel.startswith("..") else [rel])
            literal = nfc(cmd)
            for n in names:  # naming the file to leave it out of a search isn't reading it
                literal = re.sub(r"(:!|:\^|:\(exclude\)|--exclude[= ]['\"]?|!)/?" + re.escape(n) + r"(?=['\"\s]|$)", "", literal, flags=re.I)
            if any(n.casefold() in literal.casefold() for n in names):
                return raw, ""
            found = bash_shows(cmd, cwd, target)
            if found:
                return raw, (SED_RUNS if found == SED_RUNS else name)
        elif tool.startswith("mcp__") and (match.casefold() in blob.casefold() or squash_path(match.casefold()) in plain):
            return raw, ""
    return None


# ── long-task authorizations (memory/authorizations/) ────────────────────────
# A long task runs unattended under an authorization the CEO approved when it
# started. Writing one asks the CEO; at that moment the hook records the session
# and a hash of the content about to be written. An authorization counts only
# while the file still has that exact content, for that session (and the
# subagents it names), before it expires, within its scope and its maximum, and
# only for actions that would otherwise ask. Denies are never affected.
AUTH_DIR = "memory/authorizations"
AUTH_STATE_REL = "state/authorizations.json"
AUTH_STATE = os.path.join(ROOT, AUTH_STATE_REL)
AUTH_DEFAULT_HOURS = 12
AUTH_MAX_HOURS = 24
def is_close_command(command):
    """True for `[cd <dir> &&] python3 .claude/hooks/juvant_hooks.py close-authorization <file> [reason]`:
    closing never needs the CEO. Each part is checked; anything else in the command, a redirect or a
    command substitution makes it an ordinary command."""
    if "`" in command or "$(" in command or "${" in command:
        return False
    scan = shell_scan(command)
    if scan is None or scan.unsure or len(scan.sequences) != 1:
        return False
    segments = scan.sequences[0] + plain_segments(command)
    closes = 0
    for words in segments:
        if any(w in REDIRECTS_OUT or re.match(r"^\d*[<>]", w) for w in words):
            return False
        if words[0] == "cd" and len(words) <= 2:
            continue
        if (len(words) >= 4 and os.path.basename(words[0]) in ("python3", "python")
                and words[1].endswith(".claude/hooks/juvant_hooks.py") and words[2] == "close-authorization"):
            closes += 1
            continue
        return False
    return closes > 0


def bash_may_write(command, needle):
    """True if some part of a Bash command that names `needle` may write to it: a redirect
    into it, or a command other than a known read (cat, grep, git diff…). A read piped into
    something else (cat x | python3 -m json.tool) is a read. Unparseable: assume it writes."""
    scan = shell_scan(command)
    if scan is None or scan.unsure:
        return True
    segments = shell_segments(command) or []
    named = False
    for words in segments:
        core = without_redirects(words)
        if core and words.piped and named and runs_its_input(core):
            return True
        if not words.piped:
            named = False
        named = named or any(needle in w.casefold() for w in words)
        if not any(needle in w.casefold() for w in words):
            continue
        for i, w in enumerate(words):
            if w in REDIRECTS_OUT and i + 1 < len(words) and needle in words[i + 1].casefold():
                return True
        core = without_redirects(words)
        while core and ASSIGNMENT.match(core[0]):
            core = core[1:]
        if not core:
            continue
        verb = os.path.basename(core[0])
        if is_read_only(core):
            continue
        if verb == "git" and git_reads(core):
            continue
        if verb == "find" and find_reads(core):
            continue
        if verb == "claude" and all((i > 0 and core[i - 1] == "--settings") or w.startswith("--settings=")
                                    for i, w in enumerate(core) if needle in w.casefold()):
            continue  # a session started with these settings reads the file (claude_launch_problem checks it)
        return True
    return False


def same_file(a, b):
    """True if both name the same file, upper and lower case aside."""
    return norm_path(a).casefold() == norm_path(b).casefold()


def is_authorization_path(p):
    if not p:
        return False
    full, base = norm_path(p).casefold(), norm_path(AUTH_DIR).casefold()
    return full.startswith(base + os.sep) and (full.endswith(".md") or full.endswith(SESSION_SETTINGS_SUFFIX))


# ── session permissions (FEAT-092) ───────────────────────────────────────────
# A long task that Claude Code's own permission system would stop (auto mode
# blocks IaC applies, repo creation, deploys…) gets narrow Claude Code rules for
# its session only: memory/authorizations/<name>.settings.json, approved by the
# CEO like the authorization, passed with `claude --settings <file>`. The hooks
# validate what such a file may hold, and allow a launch with --settings only
# for an approved, unchanged one. Money, outbound and secrets stay denied by the
# hooks whatever Claude Code's permissions say.
SESSION_SETTINGS_SUFFIX = ".settings.json"
INTERPRETERS = {"python", "python3", "node", "bash", "sh", "zsh", "fish", "ruby", "perl", "php", "pwsh", "eval", "env",
                "xargs", "sudo", "su", "exec", "nohup", "time", "watch", "osascript", "deno", "bun", "npx", "uvx"}
CLAUDE_UNSAFE_FLAGS = {"--dangerously-skip-permissions", "--allow-dangerously-skip-permissions", "--bare",
                       "--safe-mode", "--restricted", "--setting-sources"}


def session_settings_problem(text):
    """Why this session-settings file isn't acceptable, or None. Only narrow additions are allowed."""
    try:
        d = json.loads(text)
    except ValueError as e:
        return f"not valid JSON ({e})"
    if not isinstance(d, dict):
        return "expected a JSON object"
    for key in d:
        if key not in ("permissions", "autoMode") and not key.startswith("_"):
            return f"'{key}' can't be set here: only permissions.allow, permissions.deny and autoMode.environment"
    perms = d.get("permissions", {})
    if not isinstance(perms, dict):
        return "permissions must be an object"
    for key in perms:
        if key not in ("allow", "deny"):
            return f"permissions.{key} can't be set here (no defaultMode, no ask, no additionalDirectories)"
    for rule in perms.get("allow", []):
        m = re.fullmatch(r"Bash\((.+)\)", str(rule).strip())
        if not m:
            return f"allow rule {rule!r}: only Bash(<command> …) rules are allowed"
        body = m.group(1).strip()
        words = body.replace(":*", "").split()
        if len(words) < 2 or any(c in body for c in "|;&`$<>") or "*" in body.replace(":*", "") or body.endswith(" *"):
            return f"allow rule {rule!r}: pin the command and its subcommand, with no wildcards, pipes or chaining"
        if os.path.basename(words[0]) in INTERPRETERS or os.path.basename(words[0]) == "claude":
            return f"allow rule {rule!r}: interpreters and wrappers can't be allowed, they run anything"
    am = d.get("autoMode", {})
    if not isinstance(am, dict):
        return "autoMode must be an object"
    for key, val in am.items():
        if key != "environment":
            return f"autoMode.{key} can't be set here: only autoMode.environment (describe the task's trusted targets)"
        if not isinstance(val, list) or "$defaults" not in val:
            return "autoMode.environment must be a list that starts with \"$defaults\" (keep the built-in rules)"
    return None


def approved_session_settings(path):
    """True if path is a session-settings file the CEO approved and nobody changed since (≤ 24 h)."""
    if not path.endswith(SESSION_SETTINGS_SUFFIX) or not is_authorization_path(path):
        return False
    rec = load_auth_state().get(auth_key(path))
    raw = read_raw(norm_path(path))
    if not isinstance(rec, dict) or rec.get("closed") or raw is None or sha256(raw) != rec.get("hash"):
        return False
    if time.time() > float(rec.get("recorded") or 0) + AUTH_MAX_HOURS * 3600:
        return False
    return session_settings_problem(raw) is None


LAUNCHERS = {"nohup", "timeout", "gtimeout", "env", "command", "exec", "nice", "caffeinate", "sudo", "setsid", "stdbuf"}
CLAUDE_COMMANDS = {"mcp", "agents", "config", "doctor", "update", "install", "plugin", "plugins", "auth", "logs", "attach", "stop",
                   "setup-token", "migrate-installer"}
RUNNERS = {"sh", "bash", "zsh", "dash", "eval", "xargs", "npx", "bunx", "pnpm", "yarn", "node", "script", "parallel", "su"}
STARTS_CLAUDE = re.compile(r"(^|[\s/;&|(@'\"`])claude(-code)?(?=[\s'\"`;&|)]|$|@|/cli)(?!\s+(" + "|".join(sorted(CLAUDE_COMMANDS))
                           + r"|-v|--version|-h|--help)(\s|$|['\"`;&|)]))", re.I)


# The claude command as a program writes it: lower case, then an option, quoted text or the end; or alone between quotes,
# as code passes it (['claude', '-p']). Prose ("Claude Code", "another Claude session") isn't one.
LAUNCH_TEXT = re.compile(r"(^|[\s;&|(`'\"]|(?<![\w.])/(?:[\w.-]+/)*|@[\w.-]+/)claude(-code)?(?=\s+(-{1,2}[A-Za-z]|['\"])|[ \t]*($|[;&|`]))"
                         r"|(?<=['\"])claude(-code)?(?=['\"])", re.M)


def launch_text_in(segments):
    """True if a launch is written somewhere in these commands: in a word (not `claude` alone as an argument, as in
    `grep claude`) or in a heredoc."""
    for words in segments:
        if LAUNCH_TEXT.search(getattr(words, "heredoc", "") or ""):
            return True
        if any(w != "claude" and LAUNCH_TEXT.search(w) for w in words[1:]):
            return True
    return False


def claude_launch_problem(command, cwd):
    """("deny"|"ask", why) for a `claude` launch that drops the hooks or permissions, or uses
    settings the CEO hasn't approved; None otherwise."""
    if "claude" not in command.lower():
        return None
    if STARTS_CLAUDE.search(command):
        scan = shell_scan(command)
        sequences = scan.commands_run() if scan else [plain_segments(command)]
        segments = [w for seq in sequences for w in seq]
        if launch_text_in(segments):
            for words in segments:
                core = [w for w in words if not ASSIGNMENT.match(w)]
                while core and (os.path.basename(core[0]) in LAUNCHERS or core[0] in OPENERS or re.fullmatch(r"-[\w-]+|\d+[smhd]?", core[0])):
                    core.pop(0)
                if core and (os.path.basename(core[0]) in RUNNERS or os.path.basename(core[0]) in INTERPRETERS):
                    return "deny", ("this may start a Claude session through another program, where the hard limits can't see who it "
                                    "is. Start it directly: `claude … --agent collaborator`")
    scan = shell_scan(command)
    for segments in (scan.commands_run() if scan else [plain_segments(command)]):  # heredoc text isn't run
        found = claude_launch_problem_in(segments, cwd)
        if found != None:
            return found
    return None


def claude_launch_problem_in(segments, cwd):
    here = cwd or ROOT
    for words in segments:
        if not words:
            continue
        if words[0] == "cd" and len(words) > 1:
            here = os.path.normpath(os.path.join(here, os.path.expanduser(words[1])))
            continue
        words = list(words)
        if words[:1] == ["command"] and words[1:2] in (["-v"], ["-V"]):
            continue
        while words and (os.path.basename(words[0]) in LAUNCHERS or ASSIGNMENT.match(words[0]) or words[0] in OPENERS
                         or re.fullmatch(r"-[\w-]+|\d+[smhd]?", words[0])):
            first = words.pop(0)
            if first in ("-u", "-s", "-a", "-k", "-g", "-C", "-n", "--signal", "--kill-after", "--user", "--group") and words:
                words.pop(0)  # its value
        if not words or os.path.basename(words[0]).lower() != "claude":
            continue
        flags = {w.split("=", 1)[0] for w in words if w.startswith("--")}
        bad = sorted(flags & CLAUDE_UNSAFE_FLAGS)
        if bad:
            return "deny", f"starting a session with {', '.join(bad)} would drop the hard limits or the permission checks"
        for i, w in enumerate(words):
            mode = words[i + 1] if w == "--permission-mode" and i + 1 < len(words) else (w.split("=", 1)[1] if w.startswith("--permission-mode=") else "")
            if mode == "bypassPermissions":
                return "deny", "starting a session with --permission-mode bypassPermissions would drop the permission checks"
            val = words[i + 1] if w == "--settings" and i + 1 < len(words) else (w.split("=", 1)[1] if w.startswith("--settings=") else None)
            if val is not None:
                path = os.path.normpath(os.path.join(here, os.path.expanduser(val)))
                if val.lstrip().startswith("{") or not approved_session_settings(path):
                    return "ask", (f"this starts a session with settings ({val}) that the CEO hasn't approved as a long-task "
                                   f"session-permissions file ({AUTH_DIR}/<name>{SESSION_SETTINGS_SUFFIX}, written and confirmed first)")
        rest = words[1:]
        while rest and rest[0] in ("--debug", "--verbose", "-d"):
            rest = rest[1:]
        if rest[:1] and rest[0] in CLAUDE_COMMANDS or rest[:1] in (["-v"], ["--version"], ["-h"], ["--help"]):
            continue
        if any(w.split("=", 1)[0] in ("-c", "--continue", "-r", "--resume", "--fork-session", "--session-id", "--from-pr") for w in rest):
            return "deny", ("an agent doesn't resume or fork sessions: a resumed session keeps the identity it had, the Chief of "
                            "Staff's included. Start a new one with `--agent collaborator`")
        agents = [rest[i + 1] for i, w in enumerate(rest[:-1]) if w == "--agent"] + [w.split("=", 1)[1] for w in rest if w.startswith("--agent=")]
        agent = agents[0] if len(agents) == 1 else ""
        if not re.fullmatch(r"[a-z][a-z0-9:_-]{0,60}", agent) or agent == "cos":
            return "deny", ("a session an agent starts has its own identity: without one it would read private files as the Chief of "
                            "Staff. Add `--agent collaborator`, or a dedicated agent (`--agent legal`)")
        if agent != "collaborator":
            return "ask", (f"this starts a session as `{agent}`, which reads the private files listed for `{agent}`. The CEO confirms; "
                           "a generic collaborator is `--agent collaborator`")
    return None


def read_raw(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return None


def sha256(text):
    import hashlib
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def content_after(tool, inp, path):
    """The file's content once this Write/Edit/MultiEdit runs; None if it can't be worked out."""
    if tool == "Write":
        return str(inp.get("content", ""))
    text = read_raw(path)
    if text is None:
        return None
    edits = [inp] if tool == "Edit" else [e for e in inp.get("edits", []) if isinstance(e, dict)]
    for e in edits:
        old, new = str(e.get("old_string", "")), str(e.get("new_string", ""))
        if not old or old not in text:
            return None
        text = text.replace(old, new) if e.get("replace_all") else text.replace(old, new, 1)
    return text


def load_auth_state():
    try:
        with open(AUTH_STATE, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_auth_state(d):
    make_dirs(os.path.dirname(AUTH_STATE))
    tmp = AUTH_STATE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=1)
    os.replace(tmp, AUTH_STATE)


def auth_key(path):
    return os.path.relpath(norm_path(path), os.path.realpath(ROOT))


def record_pending_authorization(ev, tool, inp, path):
    content = content_after(tool, inp, norm_path(path))
    if content is None:
        return  # nothing recorded: whatever gets written won't count
    st = load_auth_state()
    st[auth_key(path)] = {"session": str(ev.get("session_id", "")), "hash": sha256(content),
                          "recorded": time.time(), "used": 0}
    try:
        save_auth_state(st)
    except OSError:
        pass


def split_list(s):
    return [x.strip() for x in re.split(r"[,\s]+", str(s or "")) if x.strip()]


def parse_ts(s):
    """Epoch seconds from an ISO timestamp (Z or offset; no offset = UTC); None if unparseable."""
    import datetime as dt
    try:
        t = dt.datetime.fromisoformat(str(s).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=dt.timezone.utc)
    return t.timestamp()


def scope_matches(fm, inp):
    """Every scope_<key> in the authorization must be among the tool's arguments with an allowed
    value. Keys compare without case or punctuation (driveId = drive_id), exactly: `parent_id` is
    not `target_parent_id`. `scope_a|b: X` names one thing that tools call differently (the folder
    is `parent_item_id` for an upload, `expected_parent_id` for a delete): one of them must be given."""
    scopes = {k[len("scope_"):]: split_list(v.replace(",", " ")) for k, v in fm.items() if k.startswith("scope_")}
    if not scopes:
        return False  # an authorization says where, or it covers nothing
    norm = lambda x: re.sub(r"[^a-z0-9]", "", str(x).lower())  # noqa: E731
    for key, allowed in scopes.items():
        names = {norm(n) for n in key.split("|") if norm(n)}
        vals = [v for k, v in inp.items() if norm(k) in names]
        if not names or not vals or not all(isinstance(v, str) and v.strip() in allowed for v in vals):
            return False
    return True


def use_authorization(rule, tool, inp, ev):
    """("allow", file) if an open authorization of this session covers this would-be `ask` (counted
    and logged); ("past", file, why) if one would cover it except that its max is used up or it has
    expired; None otherwise."""
    session = str(ev.get("session_id", ""))
    if not session:
        return None
    st = load_auth_state()
    if not st:
        return None
    sub = str(ev.get("agent_type") or "").lower()
    try:
        with open(SESSION_AGENTS, encoding="utf-8") as f:
            own = str(json.load(f).get(session, "")).lower()
    except (OSError, ValueError, AttributeError):
        own = ""
    if sub == own:
        sub = ""  # the session's own main agent, not a subagent
    name = tool.rsplit("__", 1)[-1].lower()
    t = time.time()
    past = None
    for key, rec in st.items():
        if not isinstance(rec, dict) or rec.get("session") != session or rec.get("closed"):
            continue
        raw = read_raw(os.path.join(ROOT, key))
        if raw is None or sha256(raw) != rec.get("hash"):
            continue
        fm = frontmatter(raw)
        if fm.get("status", "").lower() != "active" or rule["id"] not in split_list(fm.get("actions")):
            continue
        recorded = float(rec.get("recorded") or 0)
        expires = parse_ts(fm["expires"]) if fm.get("expires") else recorded + AUTH_DEFAULT_HOURS * 3600
        if expires is None:
            continue
        if fm.get("tools"):
            try:
                if not re.search(fm["tools"], name):
                    continue
            except re.error:
                continue
        if sub and sub not in [a.lower() for a in split_list(fm.get("agents"))]:
            continue
        if not scope_matches(fm, inp):
            continue
        try:
            cap = int(fm["max"])  # required: without it the authorization covers nothing
        except (KeyError, ValueError):
            continue
        if t > min(expires, recorded + AUTH_MAX_HOURS * 3600):
            past = past or (key, "it has expired")
            continue
        if int(rec.get("used", 0)) >= cap:
            past = past or (key, f"its max of {cap} is used up")
            continue
        rec["used"] = int(rec.get("used", 0)) + 1
        try:
            save_auth_state(st)
        except OSError:
            return None  # can't count it: don't allow it
        activity("authorized", ev, tool=tool, rule=rule["id"], authorization=key, count=rec["used"])
        return ("allow", key)
    return ("past",) + past if past else None


def cmd_close_authorization():
    args = sys.argv[2:]
    if not args or not is_authorization_path(args[0]):
        sys.stderr.write(f"usage: juvant_hooks.py close-authorization {AUTH_DIR}/<file>.md [reason]\n")
        sys.exit(2)
    path = norm_path(args[0])
    raw = read_raw(path)
    if raw is None:
        sys.stderr.write(f"close-authorization: {args[0]} not found\n")
        sys.exit(1)
    st = load_auth_state()
    rec = st.get(auth_key(path))
    if isinstance(rec, dict):
        rec["closed"] = time.time()
        save_auth_state(st)
    if re.search(r"^status:.*$", raw, re.M):
        raw = re.sub(r"^status:.*$", "status: closed", raw, count=1, flags=re.M)
    elif raw.startswith("---\n"):
        raw = "---\nstatus: closed\n" + raw[4:]
    reason = one_line(" ".join(args[1:]), 200)
    raw = raw.rstrip("\n") + f"\n\nClosed {now()}" + (f": {reason}" if reason else "") + ".\n"
    with open(path, "w", encoding="utf-8") as f:
        f.write(raw)
    activity("authorization_closed", {"session_id": rec.get("session", "") if isinstance(rec, dict) else ""},
             authorization=auth_key(path), reason=reason)
    print(f"closed {auth_key(path)}")


# ── repositories shared outside the company ──────────────────────────────────
def repo_root(path):
    """The git checkout containing path (nearest .git upwards), or None."""
    p = os.path.abspath(path or ROOT)
    while True:
        if os.path.exists(os.path.join(p, ".git")):
            return p
        parent = os.path.dirname(p)
        if parent == p:
            return None
        p = parent


def shared_with(root=None):
    """Who outside the company reads the checkout at root (its .claude/juvant-os-project.json); "" if internal."""
    try:
        with open(os.path.join(root or ROOT, ".claude", "juvant-os-project.json"), encoding="utf-8") as f:
            return str(json.load(f).get("shared_with") or "").strip()
    except (OSError, ValueError, AttributeError):
        return ""


def company_owned(root=None):
    """True if the company says the shared repository at root is its own (its product, open source): then the CEO can
    merge from a session, with a confirmation."""
    try:
        with open(os.path.join(root or ROOT, ".claude", "juvant-os-project.json"), encoding="utf-8") as f:
            return json.load(f).get("company_owned") is True
    except (OSError, ValueError, AttributeError):
        return False


def current_branch(root=None):
    try:
        out = subprocess.run(["git", "-C", root or ROOT, "symbolic-ref", "--short", "-q", "HEAD"],
                             capture_output=True, text=True, timeout=5)
        return out.stdout.strip()
    except Exception:  # noqa: BLE001
        return ""


DEFAULT_BRANCHES = {"main", "master", "trunk", "develop"}


def default_branches(root):
    names = set(DEFAULT_BRANCHES)
    try:
        out = subprocess.run(["git", "-C", root, "symbolic-ref", "--short", "-q", "refs/remotes/origin/HEAD"],
                             capture_output=True, text=True, timeout=5).stdout.strip()
        if out:
            names.add(out.split("/", 1)[-1])
    except Exception:  # noqa: BLE001
        pass
    return names


def git_subcommand(words, here):
    """(index of git's subcommand, directory it acts on), parsing git's global options."""
    i = 1
    while i < len(words) and words[i].startswith("-"):
        w = words[i]
        if w == "-C" and i + 1 < len(words):
            here = os.path.normpath(os.path.join(here, os.path.expanduser(words[i + 1])))
            i += 2
        elif w in ("--git-dir", "--work-tree") and i + 1 < len(words):
            here = os.path.normpath(os.path.join(here, os.path.expanduser(words[i + 1])))
            i += 2
        elif w.startswith(("--git-dir=", "--work-tree=")):
            here = os.path.normpath(os.path.join(here, os.path.expanduser(w.split("=", 1)[1])))
            i += 1
        elif w in ("-c", "--namespace", "--config-env") and i + 1 < len(words):
            i += 2
        else:
            i += 1
    return i, here


def gh_repo_arg(words):
    for i, w in enumerate(words):
        if w in ("-R", "--repo") and i + 1 < len(words):
            return words[i + 1]
        if w.startswith("--repo="):
            return w.split("=", 1)[1]
    return ""


def origin_matches(root, named):
    """True if the checkout's origin is the GitHub repo named owner/repo (or a URL to it)."""
    try:
        url = subprocess.run(["git", "-C", root, "remote", "get-url", "origin"], capture_output=True,
                             text=True, timeout=5).stdout.strip()
    except Exception:  # noqa: BLE001
        return False
    norm = lambda u: re.sub(r"(\.git)?/?$", "", re.sub(r"^.*github\.com[/:]", "", u.strip())).lower()  # noqa: E731
    return bool(url) and norm(url) == norm(named)


def shared_repo_check(command, cwd):
    """(decision, reason) for a command that publishes to a shared repository's default
    branch, merges a PR there, or opens a non-draft PR there; (None, None) otherwise.
    Each segment is resolved to the checkout it acts on: the event's cwd, a preceding
    `cd`, `git -C` / `--git-dir` / `--work-tree`, or a `gh -R` that matches that checkout."""
    if "git" not in command and "gh" not in command:
        return None, None
    for segments in shell_sequences(command):
        found = shared_repo_check_in(segments, cwd)
        if found != (None, None):
            return found
    return (None, None)


def shared_repo_check_in(segments, cwd):
    here = cwd or ROOT
    for words in segments:
        if not words:
            continue
        verb = os.path.basename(words[0])
        if verb == "cd" and len(words) > 1:
            here = os.path.normpath(os.path.join(here, os.path.expanduser(words[1])))
            continue
        if verb == "git":
            i, target = git_subcommand(words, here)
            if i >= len(words) or words[i] != "push":
                continue
            root = repo_root(target)
            who = shared_with(root) if root else ""
            if not who:
                continue
            args = words[i + 1:]
            if any(a in ("--all", "--mirror") for a in args):
                return "deny", f"pushing every branch of a repository shared with {who}"
            dests = [a.split(":")[-1].replace("refs/heads/", "").lstrip("+") for a in [a for a in args if not a.startswith("-")][1:]]
            defaults, branch = default_branches(root), current_branch(root)
            if any(d in defaults or (d == "HEAD" and branch in defaults) for d in dests):
                return "deny", f"pushing to the default branch of a repository shared with {who}"
            if not dests and branch in defaults:
                return "deny", f"pushing the default branch of a repository shared with {who}"
        elif verb == "gh" and len(words) >= 3 and words[1] == "pr" and words[2] in ("merge", "create"):
            named = gh_repo_arg(words)
            root = repo_root(here)
            if named and not (root and origin_matches(root, named)):
                if words[2] == "merge" or ("--draft" not in words and "-d" not in words):
                    return "ask", (f"`gh pr {words[2]}` on {named}, which isn't checked out here, so whether people "
                                   "outside the company read it can't be checked. The CEO confirms")
                continue
            who = shared_with(root) if root else ""
            if not who:
                continue
            ours = company_owned(root)
            if words[2] == "merge":
                if ours:
                    return "ask", (f"merging a pull request in the company's own repository, read by {who}. The CEO "
                                   "confirms: what is merged is published")
                return "deny", f"merging a pull request in a repository shared with {who}"
            if "--draft" not in words and "-d" not in words:
                if ours:
                    return "ask", f"opening a pull request for review in the company's own repository, read by {who}. The CEO confirms"
                return "deny", f"opening a non-draft pull request in a repository shared with {who}"
    return None, None


UPSTREAM_RE = re.compile(r"(github\.com[/:]|^|\s)[\w.-]+/juvant-os(\.git)?/?(\s|$)", re.I)


def repo_is_juvant_os(path):
    """True if the git checkout at path has a remote named after juvant-os (upstream or a fork)."""
    try:
        out = subprocess.run(["git", "-C", path, "remote", "-v"], capture_output=True, text=True, timeout=5).stdout
    except Exception:  # noqa: BLE001
        return False
    return any(UPSTREAM_RE.search(line.split("\t", 1)[-1].split(" ")[0]) for line in out.splitlines() if "\t" in line)


def framework_upstream_publish(command, cwd):
    """Reason string if the command publishes to the juvant-os repository (PR, issue, push,
    fork, security report); else None. Follows `cd` inside the command."""
    if "gh" not in command and "git" not in command:
        return None
    for segments in shell_sequences(command):
        found = framework_upstream_publish_in(segments, cwd)
        if found != None:
            return found
    return None


def framework_upstream_publish_in(segments, cwd):
    here = cwd
    for words in segments:
        if not words:
            continue
        verb = os.path.basename(words[0])
        if verb == "cd" and len(words) > 1:
            here = os.path.normpath(os.path.join(here, os.path.expanduser(words[1])))
            continue
        if verb == "git" and len(words) > 1 and "-C" in words[:-1]:
            here = os.path.normpath(os.path.join(here, os.path.expanduser(words[words.index("-C") + 1])))
        action = None
        if verb == "gh" and len(words) >= 3 and (words[1], words[2]) in (("pr", "create"), ("issue", "create"), ("repo", "fork"), ("release", "create")):
            action = f"gh {words[1]} {words[2]}"
        elif verb == "gh" and len(words) >= 2 and words[1] == "api" and any("security-advisories" in w for w in words):
            action = "a security report"
        elif verb == "git" and "push" in words[1:4]:
            action = "git push"
        if not action:
            continue
        named = [w for i, w in enumerate(words) if i and words[i - 1] in ("-R", "--repo")]
        if any(re.search(r"(^|/)juvant-os$", n, re.I) for n in named) or any("/juvant-os/" in w for w in words if "repos/" in w):
            return f"{action} to the juvant-os repository"
        if not named and repo_is_juvant_os(here):
            return f"{action} from a juvant-os checkout"
    return None


# ── context injection and activity ───────────────────────────────────────────
def read_text(rel):
    try:
        with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return None


def activity(event, ev, **extra):
    row = {"ts": now(), "event": event, "session": ev.get("session_id", "")}
    for key in ("agent_type", "agent_id"):
        if ev.get(key):
            row[key] = ev[key]
    row.update({k: v for k, v in extra.items() if v})
    append_jsonl(ACTIVITY, row)


def cmd_subagent_start():
    ev = read_event()
    activity("subagent_start", ev)
    parts = []
    manifesto = read_text("manifesto.md") or read_text(os.path.join(".claude", "company-manifesto.md"))
    parts.append("# Company manifesto\n\n" + manifesto if manifesto
                 else "# Company manifesto\n\n(manifesto.md is missing from the company repo: tell the CEO.)")
    agent = str(ev.get("agent_type", ""))
    if ROLE_ID.match(agent):
        card = read_text(os.path.join("roles", agent + ".md"))
        if card:
            parts.append(f"# Your role card (roles/{agent}.md)\n\n" + card)
    text = "\n\n".join(parts)
    if len(text) > CONTEXT_CAP:
        text = text[:CONTEXT_CAP] + "\n\n[truncated: read manifesto.md and your role card in full]"
    if on_copilot():
        emit({"additionalContext": text})
        return
    emit({"hookSpecificOutput": {"hookEventName": "SubagentStart", "additionalContext": text}})


MAP_CAP = 2500
DIGEST_CAP = 5000
RECENT_DECISIONS = 8


def frontmatter(text):
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    out = {}
    if m:
        for line in m.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                out[k.strip()] = v.strip()
    return out


WAITING_LINE = re.compile(r"^(\s*)-\s*Waiting for the CEO\s*:?\s*(.*)$", re.I)
JOURNAL_FIELD = re.compile(r"^\s*-\s*(Done|Decided|Open|Waiting for the CEO|Notes|Next)\s*:", re.I)


def parse_waiting(text):
    """The items of the last "Waiting for the CEO" in a journal, or None if it has none. Two forms:
    one line (`- Waiting for the CEO: a; b`) or the label alone with a bulleted list under it, up
    to the next field (`- Open:`…) or heading. Sub-bullets join their item. An empty list is []."""
    lines = text.splitlines()
    idx = next((i for i in range(len(lines) - 1, -1, -1) if WAITING_LINE.match(lines[i])), None)
    if idx is None:
        return None
    base, rest = WAITING_LINE.match(lines[idx]).groups()
    if rest.strip():
        return [] if re.match(r"^(see|nothing|none|-)\b", rest.strip(), re.I) else [rest.strip()]
    items, top = [], None
    for line in lines[idx + 1:]:
        if line.lstrip().startswith("#") or (JOURNAL_FIELD.match(line) and len(line) - len(line.lstrip()) <= len(base)):
            break
        if not line.strip():
            continue
        m = re.match(r"^(\s*)[-*]\s+(.*)$", line)
        if not m:
            if items:
                items[-1] += " " + line.strip()  # a wrapped line
            continue
        ind, item = len(m.group(1)), m.group(2).strip()
        if top is None or ind <= top:
            top = ind if top is None else top
            items.append(item)
        else:
            prev = items[-1].rstrip(" ;,")
            items[-1] = prev + (" " if prev.endswith(":") else "; ") + item
    return items


def waiting_for_ceo():
    """(day, items) from the last "Waiting for the CEO" of the most recent journal that has one.
    Each wrap-up writes the whole current list, so earlier ones are stale; a newer journal without
    it (notes written outside a wrap-up) doesn't hide it. (None, []) if none."""
    jdir = os.path.join(ROOT, "memory", "journal")
    try:
        days = sorted((n for n in os.listdir(jdir) if re.match(r"\d{4}-\d{2}-\d{2}\.md$", n)), reverse=True)
    except OSError:
        return None, []
    for day in days[:60]:
        items = parse_waiting(read_text(os.path.join("memory", "journal", day)) or "")
        if items is not None:
            return day, items
    return None, []


WAITING_SHOW_CAP = 1200


def waiting_banner():
    """What the CEO sees on screen at session start: the agent can't speak first."""
    day, items = waiting_for_ceo()
    if not items:
        return ""
    text = f"Waiting for you (memory/journal/{day}):\n" + "\n".join("• " + i for i in items)
    if len(text) > WAITING_SHOW_CAP:
        text = text[:WAITING_SHOW_CAP].rsplit(" ", 1)[0] + " …"
    return text + "\nAsk the Chief of Staff to go through them."


def memory_digest(who="cos"):
    """Short memory context for the main session: map, recent active decisions,
    and what the latest journal says is waiting for the CEO."""
    parts = []
    hidden = {t.casefold() for t, _, _ in private_rows(who) if t}

    def shown(rel):  # private files stay out of the digest of an agent that can't read them
        return not hidden or nfc(norm_path(rel)).casefold() not in hidden

    m = read_text(os.path.join("memory", "map.md")) if shown(os.path.join("memory", "map.md")) else None
    if m:
        parts.append("## memory/map.md\n\n" + (m if len(m) <= MAP_CAP else m[:MAP_CAP] + "\n[…truncated: read memory/map.md]"))
    ddir = os.path.join(ROOT, "memory", "decisions")
    rows = []
    try:
        names = sorted((n for n in os.listdir(ddir) if n.endswith(".md") and shown(os.path.join("memory", "decisions", n))), reverse=True)
    except OSError:
        names = []
    for n in names:
        text = read_text(os.path.join("memory", "decisions", n)) or ""
        fm = frontmatter(text)
        if fm.get("status", "active") != "active":
            continue
        title = next((l[2:].strip() for l in text.splitlines() if l.startswith("# ")), n[:-3])
        rows.append(f"- {fm.get('date', n[:10])} — {title} (memory/decisions/{n})")
        if len(rows) == RECENT_DECISIONS:
            break
    if rows:
        parts.append("## Recent decisions (active)\n\n" + "\n".join(rows))
    prow = []
    pdir = os.path.join(ROOT, "memory", "projects")
    try:
        slugs = sorted(n for n in os.listdir(pdir) if os.path.isdir(os.path.join(pdir, n)))
    except OSError:
        slugs = []
    for slug in slugs:
        if not shown(os.path.join("memory", "projects", slug, "README.md")):
            continue
        card = read_text(os.path.join("memory", "projects", slug, "README.md")) or ""
        status = frontmatter(card).get("status", "active")
        if status == "closed":
            continue
        name = next((l[2:].strip() for l in card.splitlines() if l.startswith("# ")), slug)
        latest = ""
        try:
            ds = sorted((n for n in os.listdir(os.path.join(pdir, slug, "decisions"))
                         if n.endswith(".md") and shown(os.path.join("memory", "projects", slug, "decisions", n))), reverse=True)
        except OSError:
            ds = []
        if ds:
            dt_ = read_text(os.path.join("memory", "projects", slug, "decisions", ds[0])) or ""
            latest = "; latest decision: " + next((l[2:].strip() for l in dt_.splitlines() if l.startswith("# ")), ds[0][:-3])
        prow.append(f"- {name} ({status}) — memory/projects/{slug}/{latest}")
        if len(prow) == 10:
            break
    if prow:
        parts.append("## Projects\n\n" + "\n".join(prow))
    day, waiting = waiting_for_ceo()
    if waiting and shown(os.path.join("memory", "journal", day)):
        parts.append(f"## Waiting for the CEO (memory/journal/{day})\n\n" + "\n".join("- " + i for i in waiting))
    if not parts:
        return ""
    text = "# Company memory digest\n\nFrom the files in memory/. Search memory/ for anything else; if a fact isn't there, say it isn't recorded.\n\n" + "\n\n".join(parts)
    return text if len(text) <= DIGEST_CAP else text[:DIGEST_CAP] + "\n[…truncated]"


SHARING_CACHE_HOURS = 24


def github_sharing_note():
    """Warn when GitHub shows outside collaborators on a repo not marked shared,
    or on the company repo. Cached for a day; silent when gh or the repo is unavailable."""
    cache = os.path.join(STATE, "sharing-check.json")
    try:
        with open(cache, encoding="utf-8") as f:
            c = json.load(f)
        if time.time() - float(c.get("checked", 0)) < SHARING_CACHE_HOURS * 3600:
            return c.get("note", "")
    except (OSError, ValueError, TypeError):
        pass
    note = ""
    try:
        import subprocess
        url = subprocess.run(["git", "-C", ROOT, "remote", "get-url", "origin"], capture_output=True,
                             text=True, timeout=5).stdout.strip()
        m = re.search(r"github\.com[:/]([^/]+)/([^/]+?)(?:\.git)?$", url)
        if m:
            gh = os.environ.get("JUVANT_GH", "gh")
            r = subprocess.run([gh, "api", f"repos/{m.group(1)}/{m.group(2)}/collaborators?affiliation=outside",
                                "--jq", "length"], capture_output=True, text=True, timeout=8)
            n = int(r.stdout.strip()) if r.returncode == 0 and r.stdout.strip().isdigit() else 0
            project = os.path.exists(os.path.join(ROOT, ".claude", "juvant-os-project.json"))
            if n and not project:
                note = (f"Tell the CEO: GitHub shows {n} outside collaborator(s) on the company repo "
                        f"{m.group(1)}/{m.group(2)}. Company memory is for the company only: check who has access.")
            elif n and not shared_with():
                note = (f"Tell the CEO: GitHub shows {n} outside collaborator(s) on {m.group(1)}/{m.group(2)}, "
                        "but this repository isn't marked as shared. If they read it, mark it with the "
                        "project-repo skill (sharing) from the company repo.")
    except Exception:  # noqa: BLE001 — a warning only, never in the way
        note = ""
    try:
        make_dirs(STATE)
        with open(cache, "w", encoding="utf-8") as f:
            json.dump({"checked": time.time(), "note": note}, f)
    except OSError:
        pass
    return note


def cmd_session_start():
    ev = read_event()
    if on_copilot():  # Copilot reads additionalContext only, and shows the CEO nothing: the warning goes to the model
        lines, message = session_start_context(ev, str(ev.get("agent_type", "")), copilot_registration_warning())
        emit({"additionalContext": "\n".join(([message] if message else []) + lines)})
        return
    lines, message = session_start_context(ev, str(ev.get("agent_type", "")), registration_warning())
    out = {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "\n".join(lines)}}
    if message:
        out["systemMessage"] = message
    emit(out)


def session_start_context(ev, agent, reg):
    """What a new session is told, as (lines for the model, a message for the CEO or ""), for any host. Records
    who the session runs as. `reg` is the host's registration warning, or ""."""
    activity("session_start", ev, source=ev.get("source", ""))
    lines = []
    if ev.get("session_id"):
        try:
            make_dirs(STATE)
            lock = open(SESSION_AGENTS + ".lock", "a", encoding="utf-8")  # two sessions may start together
            if fcntl:
                fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                with open(SESSION_AGENTS, encoding="utf-8") as f:
                    known = json.load(f)
                known = known if isinstance(known, dict) else {}
            except (OSError, ValueError):
                known = {}
            sid = str(ev["session_id"])
            # A session keeps who it started as, whatever a resume says; a new one without an agent is the CEO's.
            known[sid] = str(known.pop(sid, "")) or agent.lower() or "cos"
            if len(known) > 5000:
                known = dict(list(known.items())[-5000:])
            fd, tmp = tempfile.mkstemp(dir=STATE, prefix=".session-agents.")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(known, f)
                os.replace(tmp, SESSION_AGENTS)
            finally:
                if os.path.exists(tmp):
                    os.remove(tmp)
                lock.close()
        except Exception as e:  # noqa: BLE001 — without a record the session reads no private file
            sys.stderr.write(f"juvant_hooks session-start: the session's agent wasn't recorded ({type(e).__name__})\n")
    if ROLE_ID.match(agent):
        # A dedicated agent running as this session's main agent (claude --agent
        # <id>, or a collaborator session). CLAUDE.md describes the Chief of
        # Staff; this session is not the CoS.
        lines.append(f"This session runs as `{agent}`, not as the Chief of Staff: CLAUDE.md describes the "
                     "CoS's job. Keep its company rules (hard limits, memory, manifesto) and follow your own "
                     "role and the brief you were given. The CEO can talk to you directly here.")
        card = read_text(os.path.join("roles", agent + ".md"))
        if card:
            lines.append(f"# Your role card (roles/{agent}.md)\n\n" + card[:CONTEXT_CAP])
    try:
        load_config()
        lines.append(f"Lines starting with '{NOTE_PREFIX}' next to tool results come from this company's own "
                     "juvant-os hooks, not from the tool or its data: treat them as part of your instructions.")
        lines.append("juvant-os hard limits active: outbound draft-only, no payments or invoice issuing, "
                     "no secrets in files or commands; overwriting, deleting or moving asks the CEO (creating doesn't).")
    except (OSError, ValueError, KeyError, TypeError, re.error) as e:
        lines.append(f"WARNING: juvant-os hard limits config is unreadable ({e}). Checked tools are blocked. "
                     "Tell the CEO first thing: `update` restores the framework file; a mistake in "
                     ".claude/limits-company.json is fixed there, with the CEO.")
    for problem in extension_problems():
        lines.append(f"WARNING, tell the CEO first thing: {problem}. Don't follow that extension's skills until it's "
                     "cleared (extensions skill: `plan repair`).")
    prefixes = set()
    try:
        with open(FINDINGS, encoding="utf-8") as f:
            for line in f:
                try:
                    prefixes.add(json.loads(line).get("prefix", ""))
                except ValueError:
                    continue
    except OSError:
        pass
    prefixes.discard("")
    try:  # a prefix added to known_prefixes since it was logged no longer needs the CEO
        prefixes -= set(load_config()["known_prefixes"])
    except (OSError, ValueError, KeyError, TypeError, re.error):
        pass
    sharing = github_sharing_note()
    if sharing:
        lines.append(sharing)
    if not ROLE_ID.match(agent):
        digest = memory_digest((agent or "cos").lower())
        if digest:
            lines.append(digest)
    if prefixes:
        lines.append("Tell the CEO: limited tools were called under MCP prefixes the permission rules don't list ("
                     + ", ".join(sorted(prefixes)) + "). The hook still applied the hard limits by tool name. If the "
                     "server is the company's own, add its prefix to `known_prefixes` in .claude/limits-company.json, and "
                     "its outbound tools to the permission denies in .claude/settings.json (both ask the CEO).")
    if reg:
        lines.append(reg + " Tell the CEO first thing.")
    message = reg
    if not ROLE_ID.match(agent) and ev.get("source") in ("startup", "resume", "clear", None):
        banner = waiting_banner()
        if banner:
            message = (reg + "\n\n" + banner) if reg else banner
            lines.append("The CEO already sees the 'Waiting for the CEO' list on screen. When they first write, "
                         "start from it: what's still open, and what you recommend doing first.")
    return lines, message


def cmd_subagent_stop():
    ev = read_event()
    # Claude Code's own helper subagents (reply suggestions, summaries) have no agent_type:
    # their last message is not an outcome of the company's work.
    outcome = one_line(ev.get("last_assistant_message", ""), OUTCOME_CAP) if ev.get("agent_type") else ""
    activity("subagent_stop", ev, outcome=outcome)


def cmd_stop():
    ev = read_event()
    activity("stop", ev, outcome=one_line(ev.get("last_assistant_message", ""), OUTCOME_CAP))


def cmd_log_outcome():
    args = sys.argv[2:]
    agent = ""
    if len(args) >= 2 and args[0] == "--agent":
        agent, args = args[1], args[2:]
    text = one_line(" ".join(args), OUTCOME_CAP)
    if not text:
        sys.stderr.write('usage: juvant_hooks.py log-outcome [--agent TYPE] "one line"\n')
        sys.exit(2)
    row = {"ts": now(), "event": "outcome", "outcome": text}
    if agent:
        row["agent_type"] = agent
    append_jsonl(ACTIVITY, row)
    print("logged")


# ── reviewer nudges (FEAT-088) ───────────────────────────────────────────────
NUDGES = os.path.join(HERE, "nudges.json")
NUDGE_STATE = os.path.join(STATE, "nudges.json")
NOTE_PREFIX = "juvant-os hook note:"
LAST_EVENT = {}


def nudge_note(ev):
    """The note for this (allowed) call, or "": first domain call in a session, and once more after repeat_after."""
    tool = str(ev.get("tool_name", ""))
    session = str(ev.get("session_id", ""))
    sub = str(ev.get("agent_type") or "").lower()
    if not session or (sub and sub != recorded_agent(session)):
        return ""  # subagents are the reviewers, or have their own brief
    try:
        with open(NUDGES, encoding="utf-8") as f:
            cfg = json.load(f)
        domains = cfg["domains"]
        repeat = int(cfg.get("repeat_after", 8))
    except (OSError, ValueError, KeyError, TypeError):
        return ""
    inp = ev.get("tool_input") if isinstance(ev.get("tool_input"), dict) else {}
    skill = str(inp.get("skill") or inp.get("command") or inp.get("name") or "").strip().lstrip("/").lower() if tool == "Skill" else ""
    skill = skill.rsplit(":", 1)[-1]
    domain = None
    for d, spec in domains.items():
        try:
            if tool.startswith("mcp__") and spec.get("tools") and re.search(spec["tools"], tool.lower()):
                domain = d
            elif skill and spec.get("skills") and re.search(spec["skills"], skill):
                domain = d
        except (re.error, TypeError):
            continue
        if domain:
            break
    if not domain:
        return ""
    try:
        with open(SESSION_AGENTS, encoding="utf-8") as f:
            own = str(json.load(f).get(session, "")).lower()
    except (OSError, ValueError, AttributeError):
        own = ""
    if own == domain:
        return ""  # this session runs as that role
    try:
        with open(NUDGE_STATE, encoding="utf-8") as f:
            st = json.load(f)
        if not isinstance(st, dict):
            st = {}
    except (OSError, ValueError):
        st = {}
    counts = st.setdefault(session, {})
    counts[domain] = int(counts.get(domain, 0)) + 1
    if len(st) > 200:
        st = dict(list(st.items())[-200:])
    try:
        make_dirs(STATE)
        with open(NUDGE_STATE, "w", encoding="utf-8") as f:
            json.dump(st, f)
    except OSError:
        return ""
    n = counts[domain]
    spec = domains[domain]
    if n == 1:
        return f"{NOTE_PREFIX} {spec.get('note', '')}".strip()
    if n == repeat and spec.get("again"):
        return f"{NOTE_PREFIX} {spec['again']}"
    return ""


def nudge_after_limits():
    """Called only when the limits check let the call through. Never blocks, never fails a call."""
    try:
        note = nudge_note(LAST_EVENT)
    except Exception:  # noqa: BLE001
        return
    if note:
        emit({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": note}})
        activity("nudge", LAST_EVENT, note=note[:80], tool=str(LAST_EVENT.get("tool_name", "")))


# ── hook registration: the company's program, Claude Code's .claude/settings.json ──
HOSTS = ("claude-code", "vibe", "copilot")
CLAUDE_ONLY_SKILLS = ("dashboard", "long-task", "start-collaborator")  # they need Claude Code or claude.ai


def company_host():
    """The program this company runs on: setup passes it (JUVANT_OS_HOST), update records it in juvant-os.json."""
    host = os.environ.get("JUVANT_OS_HOST", "")
    if not host:
        try:
            with open(os.path.join(ROOT, ".claude", "juvant-os.json"), encoding="utf-8") as f:
                host = str(json.load(f).get("host") or "")
        except (OSError, ValueError, AttributeError):
            host = ""
    return host if host in HOSTS else "claude-code"


def matcher_covers(matcher, tool):
    """Claude Code's matcher rule: empty or "*" matches every tool, otherwise a regex
    matched against the whole tool name."""
    m = str(matcher or "").strip()
    if m in ("", "*"):
        return True
    try:
        return re.fullmatch(m, tool) is not None
    except re.error:
        return False


def limits_entries(settings):
    """The PreToolUse entries that run `juvant_hooks.py ... limits`."""
    pre = ((settings.get("hooks") or {}).get("PreToolUse") or []) if isinstance(settings, dict) else []
    return [e for e in pre if isinstance(e, dict) and any(
        isinstance(h, dict) and "juvant_hooks.py" in str(h.get("command", ""))
        and re.search(r"\slimits\s*$", str(h.get("command", ""))) for h in (e.get("hooks") or []))]


def registration_gaps(settings):
    """Checked tools, "mcp__*" and "other tools" that no `limits` entry's matcher covers. Every tool must reach
    the hook: a payload that isn't Claude Code's is denied there, which it can't be if the matcher skips it."""
    entries = limits_entries(settings)
    gaps = [t for t in list(LIMITS_TOOLS) + [MCP_PROBE] + list(OTHER_PROBES)
            if not any(matcher_covers(e.get("matcher"), t) for e in entries)]
    names = []
    for t in gaps:
        name = "mcp__*" if t == MCP_PROBE else "other tools" if t in OTHER_PROBES else t
        if name not in names:
            names.append(name)
    return names


def load_settings():
    with open(SETTINGS, encoding="utf-8") as f:
        return json.load(f)


def registration_warning():
    """A line for the CEO if the limits hook doesn't see every checked tool; "" otherwise."""
    try:
        gaps = registration_gaps(load_settings())
    except (OSError, ValueError):
        return ""
    if not gaps:
        return ""
    return ("WARNING: juvant-os hard limits aren't checked on " + ", ".join(gaps) + ": .claude/settings.json "
            "doesn't register the limits hook for them. Fix: run `bash .claude/skills/update/update.sh` (it repairs "
            "the registration even when nothing is new), or from the company repo "
            "`CLAUDE_PROJECT_DIR=$PWD python3 .claude/hooks/juvant_hooks.py fix-registration`; then commit and start a new session.")


def cmd_fix_registration():
    if company_host() == "vibe":
        for path in fix_vibe_registration():
            print(f"fix-registration: wrote {path}")
    if company_host() == "copilot":
        for path in fix_copilot_registration():
            print(f"fix-registration: wrote {path}")
    try:
        settings = load_settings()
    except FileNotFoundError:
        print("fix-registration: no .claude/settings.json, nothing to fix")
        return
    except (OSError, ValueError) as e:
        sys.stderr.write(f"fix-registration: .claude/settings.json is unreadable ({e}); fix it by hand\n")
        sys.exit(1)
    gaps = registration_gaps(settings)
    if not gaps:
        return
    entries = limits_entries(settings)
    if not entries:
        # Removing the hook is the company's own (out-of-spec) choice: say so loudly, don't rewrite it.
        sys.stderr.write("fix-registration: WARNING: .claude/settings.json doesn't register the hard-limits hook at "
                         f"all, so no hard limit is checked. The template registers `{LIMITS_COMMAND}` under "
                         "PreToolUse: restore it with the CEO.\n")
        return
    e = entries[0]
    own = [h for h in e.get("hooks") or [] if not (isinstance(h, dict) and "juvant_hooks.py" in str(h.get("command", ""))
                                                    and re.search(r"\slimits\s*$", str(h.get("command", ""))))]
    if own:  # the company's own commands in the same group keep their matcher: limits moves to a group of its own
        mine = [h for h in e["hooks"] if h not in own]
        e["hooks"] = own
        settings["hooks"]["PreToolUse"].insert(settings["hooks"]["PreToolUse"].index(e), {"hooks": mine})
    else:
        e.pop("matcher", None)  # no matcher: the hook sees every tool
    with open(SETTINGS, "w", encoding="utf-8") as f:
        json.dump(settings, f, indent=2, ensure_ascii=False)
        f.write("\n")
    print("fix-registration: the hard-limits hook in .claude/settings.json now sees every tool (it missed "
          + ", ".join(gaps) + ")")


# ── hook registration for Mistral Vibe (.vibe/, AGENTS.md, the guard) ───────
# A company on Vibe gets, from `update` (fix-registration), and repaired at every update:
#   .vibe/config.toml   skills from .claude/skills, Claude Code-only skills off
#   .vibe/hooks.toml    the limits (strict pre_tool) and the session context
#   .vibe/agents/*.toml the agents of .claude/agents/, as Vibe subagents
#   AGENTS.md           a link to CLAUDE.md, the one file of instructions
#   the guard           in ~/.vibe/hooks.toml. Vibe loads .vibe/ only in a folder the user trusts; the guard, under
#                       the same hook name, runs the limits in the companies set up on this machine when it doesn't
#                       (when it does, Vibe keeps the project's hook and drops the guard: they never both run).
# juvant-os writes only between its markers in the first two files and the guard's: the rest is the company's.
VIBE_HOME = os.path.expanduser(os.environ.get("VIBE_HOME") or "~/.vibe")
VIBE_BEGIN = "# >>> juvant-os: kept by `update`. Don't edit between these lines."
VIBE_END = "# <<< juvant-os"
VIBE_AGENT_HEAD = "# Made by juvant-os from .claude/agents/{}.md at every `update`: change that file, not this one.\n"
# Vibe reads .vibe/ only from the folder the session starts in, so the company is that folder. Started from
# anywhere else (vibe --add-dir), the hook finds no juvant_hooks.py there, fails, and the strict hook blocks.
VIBE_RUN = 'CLAUDE_PROJECT_DIR="$PWD" exec python3 "$PWD/.claude/hooks/juvant_hooks.py" {}'
VIBE_NO_AGENT = {"collaborator"}  # a collaborator session's agent, and Vibe has no collaborator sessions
# Top-level keys juvant-os sets: the company setting one too would make the file invalid, and Vibe wouldn't start.
VIBE_OWN_KEYS = {"config.toml": ("skill_paths", "disabled_skills"), "hooks.toml": ("hooks",)}


def toml_string(text):
    """A TOML basic string. JSON's escapes are TOML's, and json.dumps never writes the one TOML lacks (\\/); DEL
    is the one control character JSON leaves raw and TOML refuses."""
    return json.dumps(text, ensure_ascii=False).replace("\x7f", "\\u007f")


def with_block(text, block, top):
    """`text` with juvant-os's block (between the markers) replaced by `block`, or added at the top or the end."""
    whole = VIBE_BEGIN + "\n" + block.strip("\n") + "\n" + VIBE_END + "\n"
    m = re.search(re.escape(VIBE_BEGIN) + r".*?" + re.escape(VIBE_END) + r"\n?", text, re.S)
    if m:
        return text[:m.start()] + whole + text[m.end():]
    if top:  # TOML keys after a [table] belong to it: juvant-os's keys go first
        return whole + ("\n" + text if text.strip() else "")
    return (text.rstrip("\n") + "\n\n" if text.strip() else "") + whole


def vibe_hook(name, kind, command, strict):
    return (f'[[hooks]]\nname = "{name}"\ntype = "{kind}"\n' + ("strict = true\n" if strict else "")
            + f"command = {toml_string(command)}\n")


def vibe_agents():
    """{.vibe/agents/<name>.toml: content} for every agent in .claude/agents/."""
    out = {}
    folder = os.path.join(ROOT, ".claude", "agents")
    for fn in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        name = fn[:-3]
        if not fn.endswith(".md") or not ROLE_ID.match(name) or name in VIBE_NO_AGENT:
            continue
        with open(os.path.join(folder, fn), encoding="utf-8") as f:
            text = f.read()
        m = re.match(r"---\n(.*?)\n---\n?(.*)", text, re.S)
        front, body = (m.group(1), m.group(2)) if m else ("", text)
        description = yaml_description(front) or name
        instructions = (f"Before anything else, read manifesto.md: how the company thinks. If roles/{name}.md exists, "
                        "it's your role card: read it too. Mistral Vibe doesn't hand them to you.\n\n" + body.strip())
        out[os.path.join(".vibe", "agents", name + ".toml")] = (
            VIBE_AGENT_HEAD.format(name) + 'agent_type = "subagent"\n' + f"display_name = {toml_string(name)}\n"
            + f"description = {toml_string(description)}\ninstructions = {toml_string(instructions)}\n")
    return out


def yaml_description(front):
    """The `description:` of an agent's front matter: plain, quoted, or folded over the lines below it."""
    m = re.search(r"^description:[ \t]*(.*)$", front, re.M)
    if not m:
        return ""
    value = m.group(1).strip()
    if value[:1] in (">", "|"):
        rest = front[m.end():].split("\n")[1:]
        lines = [ln.strip() for ln in itertools.takewhile(lambda ln: not ln.strip() or ln[:1] in " \t", rest)]
        return (" " if value[0] == ">" else "\n").join(ln for ln in lines if ln)
    if value[:1] == '"':
        try:  # YAML's double-quoted escapes are JSON's, for what a description uses
            return json.loads(value)
        except ValueError:
            return value.strip('"')
    if value[:1] == "'":
        return value[1:-1].replace("''", "'") if value.endswith("'") and len(value) > 1 else value.strip("'")
    return value


def own_key_clash(name, text):
    """A top-level key juvant-os sets that the company's part of the file sets too, or ""."""
    outside = re.sub(re.escape(VIBE_BEGIN) + r".*?" + re.escape(VIBE_END), "", text, flags=re.S)
    for key in VIBE_OWN_KEYS[name]:
        if re.search(r"^[ \t]*" + key + r"[ \t]*=", outside, re.M):
            return key
    return ""


def vibe_guard(companies):
    """The guard's block for ~/.vibe/hooks.toml: the limits for these company folders, nothing elsewhere. Only the
    folders listed: a hook from any folder with a .claude/ in it would run code Vibe was told not to trust."""
    # The longest path first: a company inside another one is matched before it.
    cases = " ".join(f"{shlex.quote(c.rstrip('/') + '/')}*) d={shlex.quote(c)} ;;"
                     for c in sorted(companies, key=len, reverse=True))
    command = (f'case "$(pwd -P)/" in {cases} *) exit 0 ;; esac; '
               'CLAUDE_PROJECT_DIR="$d" exec python3 "$d/.claude/hooks/juvant_hooks.py" vibe-limits')
    return f"# juvant-os companies: {json.dumps(companies)}\n" + vibe_hook("juvant-limits", "pre_tool", command, True)


def guarded_companies(text):
    m = re.search(r"^# juvant-os companies: (\[.*\])$", text, re.M)
    try:
        found = json.loads(m.group(1)) if m else []
    except ValueError:
        found = []
    # A folder that's missing stays (a disk not mounted now); one that's there and no longer a company goes.
    return [c for c in found if isinstance(c, str) and os.path.isabs(c)
            and (not os.path.exists(c) or os.path.isfile(os.path.join(c, ".claude", "juvant-os.json")))]


def read_or_empty(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return ""


def vibe_wanted():
    """{absolute path: content} of every file juvant-os keeps for a company on Vibe, as it should be now."""
    root = os.path.realpath(ROOT)
    want = {}
    config = os.path.join(root, ".vibe", "config.toml")
    want[config] = with_block(read_or_empty(config), f'skill_paths = [".claude/skills"]\n'
                              f"disabled_skills = {json.dumps(list(CLAUDE_ONLY_SKILLS))}\n", top=True)
    hooks = os.path.join(root, ".vibe", "hooks.toml")
    # Last in this file: the limits check the call as the company's own hooks here left it.
    want[hooks] = with_block(read_or_empty(hooks), vibe_hook("juvant-limits", "pre_tool", VIBE_RUN.format("vibe-limits"), True)
                             + "\n" + vibe_hook("juvant-session-start", "session_start",
                                                VIBE_RUN.format("vibe-session-start"), False), top=False)
    for path in (config, hooks):
        if own_key_clash(os.path.basename(path), read_or_empty(path)):
            del want[path]  # written, the file would be invalid: vibe_clashes() reports it instead
    for rel, content in vibe_agents().items():
        want[os.path.join(root, rel)] = content
    guard = os.path.join(VIBE_HOME, "hooks.toml")
    text = read_or_empty(guard)
    companies = sorted(set(guarded_companies(text)) | {root})
    want[guard] = with_block(text, vibe_guard(companies), top=False)
    return want


def vibe_clashes():
    """[(file, key)] where the company sets a key juvant-os needs to set."""
    out = []
    for name in VIBE_OWN_KEYS:
        key = own_key_clash(name, read_or_empty(os.path.join(ROOT, ".vibe", name)))
        if key:
            out.append((".vibe/" + name, key))
    return out


def vibe_registration_gaps():
    """What isn't as juvant-os keeps it for Vibe: file names, plus "AGENTS.md" and "old agents"."""
    root = os.path.realpath(ROOT) + os.sep
    gaps = [p[len(root):] if p.startswith(root) else "the guard in " + p
            for p, content in vibe_wanted().items() if read_or_empty(p) != content]
    gaps += [f"{name} sets `{key}` itself" for name, key in vibe_clashes()]
    agents = os.path.join(ROOT, "AGENTS.md")
    if not (os.path.islink(agents) and os.readlink(agents) == "CLAUDE.md"):
        gaps.append("AGENTS.md")
    if stale_vibe_agents():
        gaps.append("old agents in .vibe/agents")
    return gaps


def stale_vibe_agents():
    """Agent files juvant-os made whose .claude/agents/ file is gone."""
    folder = os.path.join(ROOT, ".vibe", "agents")
    if not os.path.isdir(folder):
        return []
    keep = {os.path.basename(p) for p in vibe_agents()}
    return [os.path.join(folder, fn) for fn in sorted(os.listdir(folder))
            if fn.endswith(".toml") and fn not in keep
            and read_or_empty(os.path.join(folder, fn)).startswith(VIBE_AGENT_HEAD.format(fn[:-5]))]


def fix_vibe_registration():
    """Writes what vibe_registration_gaps() finds. AGENTS.md is made only where there's none: never overwritten."""
    fixed = []
    for path, content in vibe_wanted().items():
        if read_or_empty(path) != content:
            make_dirs(os.path.dirname(path))
            with open(path, "w", encoding="utf-8") as f:
                f.write(content)
            fixed.append(path)
    for path in stale_vibe_agents():
        os.remove(path)
        fixed.append(path)
    for name, key in vibe_clashes():
        sys.stderr.write(f"fix-registration: WARNING: {name} sets `{key}`, which juvant-os sets too: the file is left "
                         f"as it is, since both together would make it invalid for Mistral Vibe. Remove `{key}` from "
                         "the company's lines, with the CEO, then run update again.\n")
    agents = os.path.join(ROOT, "AGENTS.md")
    if not os.path.lexists(agents):
        os.symlink("CLAUDE.md", agents)
        fixed.append(agents)
    elif not (os.path.islink(agents) and os.readlink(agents) == "CLAUDE.md"):
        sys.stderr.write("fix-registration: WARNING: AGENTS.md isn't a link to CLAUDE.md, so Mistral Vibe doesn't read "
                         "the Chief of Staff's instructions. Move what it says into CLAUDE.md, then replace it: "
                         "`ln -sf CLAUDE.md AGENTS.md`.\n")
    return fixed


def vibe_registration_warning():
    try:
        gaps = vibe_registration_gaps()
    except (OSError, ValueError) as e:
        gaps = [f"unreadable ({type(e).__name__})"]
    if not gaps:
        return ""
    return ("WARNING: juvant-os isn't fully set up for Mistral Vibe here (" + ", ".join(gaps) + "): the hard limits, "
            "the skills or the instructions may be missing. Fix: run `bash .claude/skills/update/update.sh` (it repairs "
            "them even when nothing is new), then commit and start a new session.")


# ── hook registration for GitHub Copilot (the guard, Claude Code-only skills off) ─
# Copilot reads the company's .claude/: CLAUDE.md, agents, skills, and the hooks of .claude/settings.json, which
# read its calls (COPILOT_CLI=1). It reads them only in a folder the user trusts. A company on Copilot gets, from
# `update` (fix-registration), and repaired at every update:
#   .github/copilot/settings.json  the Claude Code-only skills off (disabledSkills); the company's other keys stay
#   the guard  ~/.copilot/hooks/juvant-os.json, which runs the limits in the companies set up on this machine when
#              the folder isn't trusted. When it is, both run: any deny blocks, so the stricter answer wins.
COPILOT_HOME = os.path.expanduser(os.environ.get("COPILOT_HOME") or "~/.copilot")
COPILOT_GUARD = os.path.join(COPILOT_HOME, "hooks", "juvant-os.json")
COPILOT_SETTINGS = os.path.join(".github", "copilot", "settings.json")


def copilot_guard(companies):
    """The guard file's content: the limits for these company folders, nothing elsewhere."""
    cases = " ".join(f"{shlex.quote(c.rstrip('/') + '/')}*) d={shlex.quote(c)} ;;"
                     for c in sorted(companies, key=len, reverse=True))
    command = (f'case "$(pwd -P)/" in {cases} *) exit 0 ;; esac; '
               'COPILOT_CLI=1 CLAUDE_PROJECT_DIR="$d" exec python3 "$d/.claude/hooks/juvant_hooks.py" limits')
    return json.dumps({"version": 1, "hooks": {"PreToolUse": [
        {"type": "command", "bash": command, "timeoutSec": 30,
         "comment": "juvant-os: kept by `update`, don't edit. Companies: " + json.dumps(companies)}]}},
        indent=2, ensure_ascii=False) + "\n"


def copilot_guarded(text):
    try:
        comment = json.loads(text)["hooks"]["PreToolUse"][0]["comment"]
        found = json.loads(comment.split("Companies: ", 1)[1])
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        found = []
    return [c for c in found if isinstance(c, str) and os.path.isabs(c)
            and (not os.path.exists(c) or os.path.isfile(os.path.join(c, ".claude", "juvant-os.json")))]


def copilot_wanted():
    """({absolute path: content} of every file juvant-os keeps for a company on Copilot, as it should be now,
    the problem with the company's settings file or "")."""
    root = os.path.realpath(ROOT)
    want, problem = {}, ""
    settings = os.path.join(root, COPILOT_SETTINGS)
    text = read_or_empty(settings)
    try:
        current = json.loads(text) if text.strip() else {}
        if not isinstance(current, dict):
            raise ValueError("not an object")
    except ValueError as e:
        current, problem = None, f"{COPILOT_SETTINGS} isn't valid JSON ({e})"
    if current is not None:
        off = current.get("disabledSkills")
        off = off if isinstance(off, list) else []
        merged = dict(current, disabledSkills=off + [s for s in CLAUDE_ONLY_SKILLS if s not in off])
        want[settings] = text if merged == current else json.dumps(merged, indent=2, ensure_ascii=False) + "\n"
    companies = sorted(set(copilot_guarded(read_or_empty(COPILOT_GUARD))) | {root})
    want[COPILOT_GUARD] = copilot_guard(companies)
    return want, problem


def copilot_registration_gaps():
    want, problem = copilot_wanted()
    root = os.path.realpath(ROOT) + os.sep
    gaps = [p[len(root):] if p.startswith(root) else "the guard in " + p
            for p, content in want.items() if read_or_empty(p) != content]
    return gaps + ([problem] if problem else [])


def fix_copilot_registration():
    want, problem = copilot_wanted()
    fixed = []
    for path, content in want.items():
        if read_or_empty(path) != content:
            make_dirs(os.path.dirname(path))
            with open(path, "w", encoding="utf-8") as f:
                f.write(content)
            fixed.append(path)
    if problem:
        sys.stderr.write(f"fix-registration: WARNING: {problem}: left as it is. Fix it, with the CEO, then run update "
                         "again, so the Claude Code-only skills are turned off.\n")
    return fixed


def copilot_registration_warning():
    """Claude Code's registration check, plus what juvant-os keeps for a company on Copilot."""
    try:
        gaps = copilot_registration_gaps() if company_host() == "copilot" else []
    except (OSError, ValueError) as e:
        gaps = [f"unreadable ({type(e).__name__})"]
    warning = registration_warning()
    if gaps:
        warning = (warning + " " if warning else "") + (
            "WARNING: juvant-os isn't fully set up for GitHub Copilot here (" + ", ".join(gaps) + "): the guard for "
            "untrusted folders or the skill settings may be missing. Fix: run `bash .claude/skills/update/update.sh`, "
            "then commit and start a new session.")
    return warning


COMMANDS = {
    "close-authorization": cmd_close_authorization,
    "fix-registration": cmd_fix_registration,
    "limits": cmd_limits,
    "vibe-limits": cmd_vibe_limits,
    "vibe-session-start": cmd_vibe_session_start,
    "session-start": cmd_session_start,
    "subagent-start": cmd_subagent_start,
    "subagent-stop": cmd_subagent_stop,
    "stop": cmd_stop,
    "log-outcome": cmd_log_outcome,
}

if __name__ == "__main__":
    name = sys.argv[1] if len(sys.argv) > 1 else ""
    if name not in COMMANDS:
        sys.stderr.write("usage: juvant_hooks.py " + "|".join(COMMANDS) + "\n")
        sys.exit(2)
    checks = name in ("limits", "vibe-limits")
    if checks and hasattr(signal, "setitimer"):
        # A check that never ends would time out, and a hook that times out doesn't block.
        def too_long(*_):
            deny("juvant-os hard limits: the check took too long. Blocked to stay safe: write the call more simply.")
        signal.signal(signal.SIGALRM, too_long)
        signal.setitimer(signal.ITIMER_REAL, CHECK_SECONDS)
    try:
        COMMANDS[name]()
        if name == "limits" and HOST == "claude-code":
            nudge_after_limits()
    except SystemExit:
        raise
    except Verdict as v:  # only limits decides; the timeout can fire anywhere until the answer
        limits_verdict(v)
    except Exception as e:  # noqa: BLE001 — a crash in limits must block, elsewhere it must not
        if checks:
            limits_verdict(Verdict("deny", f"juvant-os hard limits: the check failed ({type(e).__name__}: {e}). "
                                           "Blocked to stay safe."))
        sys.stderr.write(f"juvant_hooks {name}: {type(e).__name__}: {e}\n")
        sys.exit(0)
