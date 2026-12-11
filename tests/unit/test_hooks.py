"""Unit tests for framework/hooks/juvant_hooks.py. Run: python3 -m unittest discover -s tests/unit"""
import importlib.util
import random
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HOOKS = os.path.join(ROOT, "framework", "hooks")
SCRIPT = os.path.join(HOOKS, "juvant_hooks.py")
P_LOCAL = "mcp__claude_ai_Microsoft_365__"
P_CLOUD = "mcp__Microsoft_365__"


class HookCase(unittest.TestCase):
    def setUp(self):
        self.repo = tempfile.mkdtemp(prefix="jv2-")
        self.addCleanup(shutil.rmtree, self.repo, True)

    def run_hook(self, sub, event, script=SCRIPT, env=None):
        env = dict(os.environ, CLAUDE_PROJECT_DIR=self.repo, **(env or {}))
        p = subprocess.run([sys.executable, script, sub], input=json.dumps(event),
                           capture_output=True, text=True, env=env, timeout=20)
        out = json.loads(p.stdout) if p.stdout.strip() else {}
        return p.returncode, out, p.stderr

    def decision(self, tool, tool_input=None, script=SCRIPT, env=None):
        rc, out, _ = self.run_hook("limits", {"tool_name": tool, "tool_input": tool_input or {}}, script, env)
        d = out.get("hookSpecificOutput", {}).get("permissionDecision")
        if rc == 2:
            self.assertEqual(d, "deny", "exit 2 must come with a deny decision")
            return "deny"
        self.assertEqual(rc, 0)
        return d or "allow"

    def state(self, name):
        path = os.path.join(self.repo, "state", name)
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]


class NestedAndSlow(HookCase):
    def test_a_write_inside_another_command_asks(self):
        for cmd in ('echo "$(touch .claude/x)"', "echo `touch .claude/x`", "cat <(touch .claude/x)", "echo $(touch $(echo .claude/x))",
                    'git commit -m "$(rm .claude/settings.json)"'):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decision("Bash", {"command": cmd}), "ask")
        for cmd in ('echo "$(cat .claude/settings.json)"', "git commit -m 'says `touch .claude/x`'", "ls $(pwd)"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decision("Bash", {"command": cmd}), "allow")

    def test_writes_a_shell_would_see(self):
        w = "touch .claude/x"
        for cmd in (f"echo hi # note\n{w}", f"echo a#b; {w}", f'echo "${{x:-" #"}}"; {w}', f"echo $({w}; (true))", f"cat <({w}; (:))",
                    f"echo $(f() {{ {w}; }}; f)", f"echo $( {w} ')' )", "cd .claude/hooks && echo $(rm limits.json)",
                    "cd -P .claude/hooks; rm limits.json", "cd 2>&1 .claude && touch x", f'echo "$(case a in a) {w};; esac)"',
                    f"cat <<E\n$({w})\nE", f"sh <<'E'\n{w}\nE", f"cat <<'E' | sh\n{w}\nE", f"eval \"$(cat <<'E'\n{w}\nE\n)\"",
                    f"cat > /tmp/s <<'E'\n{w}\nE\nbash /tmp/s", f"echo '{w}' | sh", f"echo '{w}' | # c\n sh", f"echo '{w}' | 2>&1 sh",
                    "echo .claude/x | xargs rm", "echo x &> .claude/x", "echo x >& .claude/x", "echo x >! .claude/x",
                    "sed '1e touch .claude/x' README.md", "sed -n '1w .claude/x' README.md", "sed -n 's/a/b/w.claude/x' README.md",
                    "less '+!touch .claude/x' README.md", "sort --compress-program 'touch .claude/x' a", "rg --pre 'touch .claude/x' a",
                    "uniq a .claude/x", "git diff --output=.claude/x", "tree -o .claude/x", "GIT_EXTERNAL_DIFF='touch .claude/x' git diff",
                    f"python3 - <<'E'\ns = ' # '; open('.claude/x', 'w')\nE", "touch .c\\laude/x", "touch .cla''ude/x",
                    f'echo "$\\\n({w})"', "find .claude -fprint .claude/x",
                    f"cat <<E$x\nE$x\n{w}\nE", f"cat <<E\\\nF\nEF\n{w}\nE", f"cat <<'a\"b'\na\"b\n{w}\nab",
                    f"cat <<EF\nE\\\nF\n{w}\nEF", f"echo $[1<<E ]\n{w}\nE", f"NULLCMD=sh; <<'E'\n{w}\nE",
                    f"cat >> .git/config <<'E'\n[diff]\n external = {w}\nE\ngit diff", f"cp /bin/ls ./cat; cat > ./cat <<'E'\n{w}\nE\n./cat",
                    "sed -n '/[]/]/p;w .claude/x' README.md", "sed -n 'w./.claude/x' README.md", f"echo ${{x:-<({w})}}",
                    "curl -so.claude/x URL", "sort -o.claude/x README.md", "tar xf a.tar -C.claude",
                    f"echo '{w}' | {{ sh; }}", f"echo '{w}' | (sh)", f"echo '{w}' | if true; then sh; fi", f"echo '{w}' | nice sh",
                    f"echo '{w}' | awk '{{system($0)}}'", f"echo '{w}' | tee >(sh)", "printf '+++ .claude/x' | git apply",
                    f"echo '{w}' | while read x; do sh -c \"$x\"; done", "echo .claude/y | xargs uniq README.md",
                    "cd .claude; cd /nonexistent; touch x", "cd .claude; cd /tmp & touch x", "cd .claude; cd /tmp | cat; touch x",
                    "cd .claude; false && cd /tmp; touch x", "cd .claude && cd /tmp && cd - && touch x", "cd .claude; pushd /tmp; popd; touch x",
                    "echo x >&! .claude/x", "function cat { touch \"$@\"; }; cat .claude/x",
                    f"(echo '{w}') | sh", f"true && (echo '{w}') | sh", f"{{ echo '{w}'; echo b; }} | sh", f"{{ (echo '{w}'); }} | sh",
                    f"for i in 1; do (echo '{w}'); done | sh", f"true && {{\n(echo '{w}')\n}} | sh", "cd .claude && cd /nope && ls; (touch x)",
                    "cd .claude; cd -Z /tmp; touch x", f"cd nope; echo $({w})", f"cd nope; X=\"$({w})\"", f"cd nope; cat <({w})",
                    f"cd docs & echo $({w})", f"cd nope || echo $({w})", f"cd nope; {w}", f"cd nope; echo `{w}`", f"cat > s <<'E'\n{w}\nE\ngit fetch --upload-pa='sh s;:' .",
                    f"cat > config <<'E'\n{w}\nE\nmv config ~/.config/git; git diff", "(echo .claude/y) | xargs rm",
                    "sed 'a\\\nx\\\\\nw .claude/x' README.md", f"cat > config <<'E'\n{w}\nE\nmv config .git; git diff",
                    f"cat > s <<'E'\n{w}\nE\ngit fetch --upload-pack='sh s;:' .", "touch .cl$'a'ude/x", "cd sub; curl -so../.claude/x URL",
                    "cd .claude && cd /nonexistent && ls\ntouch x", "cd .claude; cd /nonexistent && true; touch x",
                    "cd .claude; cd \"$PWD\" && touch x", "cd .claude; cd /tmp && true & touch x", "cd .claude\nif false\nthen\ncd /tmp\nfi\ntouch x",
                    f"printf '{w}' | xargs -0I cat sh -c cat", f"echo '{w}' | while read l; do sh -c \"$l\" read; done",
                    "printf .claude/y | python3 -c 'from sys import stdin;from os import remove;remove(stdin.read())'"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decision("Bash", {"command": cmd}), "ask")

    def test_upper_and_lower_case_are_the_same_folder(self):
        for cmd in ("touch .CLAUDE/x", "echo x > .Claude/settings.json", "cd .CLAUDE && touch x", "cd .Claude; touch x", "touch .CLA''UDE/x",
                    "curl -so.Claude/x URL", "sed -n 'w.Claude/x' README.md", "echo .Claude/y | xargs rm", f"touch {self.repo.upper()}/.claude/x",
                    "printf 'a\\n.claude/y' | xargs rm", "printf 'a\\t.claude/y' | xargs rm", "printf 'a\\n.Claude/y' | xargs rm",
                    "echo x >> memory/Private.md", "echo x > memory/Authorizations/a.md"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decision("Bash", {"command": cmd}), "ask")
        self.assertEqual(self.decision("Bash", {"command": "echo x > state/Authorizations.json"}), "deny")
        for path, want in ((".CLAUDE/settings.json", "ask"), (".Claude/hooks/juvant_hooks.py", "ask"), ("memory/Private.md", "ask"),
                           ("memory/Authorizations/a.md", "ask"), ("state/Authorizations.json", "deny"), ("docs/Claude.md", "allow")):
            for tool, inp in (("Write", {"content": "x"}), ("Edit", {"old_string": "a", "new_string": "b"})):
                with self.subTest(path=path, tool=tool):
                    self.assertEqual(self.decision(tool, {"file_path": os.path.join(self.repo, path), **inp}), want)
        for cmd in ("cat .CLAUDE/settings.json", "grep -n x .Claude/hooks/juvant_hooks.py", "cat memory/Private.md", "touch docs/Claude.md"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decision("Bash", {"command": cmd}), "allow")

    def test_an_unreadable_command_is_checked_the_simple_way(self):
        for p in ("claude --dangerously-skip-permissions", "gh pr merge 1 -R acme/zz"):
            for cmd in (f"{p} <<E\nhi", f"{p}\ncat <<E\nhi\nE ", f"let x=1<<2; {p}", f"echo $[1<<2]; {p}", f"cat <<E$x\nE$x\n{p}\nE"):
                with self.subTest(cmd=cmd):
                    self.assertIn(self.decision("Bash", {"command": cmd}), ("ask", "deny"))

    def test_ordinary_commands_stay_free(self):
        for cmd in ("git commit -m \"$(cat <<'EOF'\nDon't touch .claude/hooks; see `.claude/x` (and $HOME)\nEOF\n)\"",
                    "git add .claude && git commit -F - <<'EOF'\nUpdate .claude/skills/x text\nEOF", "ls .claude # what's here",
                    "B=$(mktemp) && cat > \"$B\" <<'EOF'\nAbout .claude/hooks\nEOF\ngh issue list", "n=$(ls .claude/skills | wc -l)",
                    "git log $(git rev-parse HEAD) -- .claude/agents", "diff <(git show HEAD:.claude/x) .claude/x",
                    "cat .claude/settings.json | python3 -m json.tool", "sed -n '1,5p' .claude/settings.json", "(cd .claude && ls)",
                    "cat .claude/x 2>/dev/null", "ls .claude | xargs -n 1 echo", "grep -rn 'a#b' .claude | sort | uniq -c",
                    "ls .claude/skills | while read -r s; do echo \"$s\"; done", "rg --pretty foo .claude", "printf $'a\\tb' && ls .claude",
                    "cat .claude/settings.json | python3 -c 'import json,sys; print(json.load(sys.stdin))'", "cd .claude && ls && cd /tmp && touch x",
                    "cat .claude/x | base64", "for f in docs/*; do echo $f; done | while read f; do python3 x.py $f; done; cat .claude/juvant-os.json",
                    "for f in a b; do echo $f; done | sort | python3 x.py; ls .claude", "ls .claude | while read -r s; do if [ -d \"$s\" ]; then n=1; continue; fi; done",
                    "cd .claude\nls\ncd ..\ntouch y"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decision("Bash", {"command": cmd}), "allow")

    def test_text_that_only_looks_like_the_folder_stays_free(self):
        log = "python3 .claude/hooks/juvant_hooks.py log-outcome"
        for cmd in ("python3 - <<'E'\ns.claude_model = settings.claude_model\nE",
                    "python3 - <<'E'\nprint('see https://docs.claude.com/en')\nE",
                    f"cat >> notes.md <<'E'\nThe .claude/skills folder\nE\n{log} \"done\"",
                    f"cat >> notes.md <<'E'\nAbout .claude/x\nE\n{log} \"a\" && {log} --agent b \"c\"; git status --short"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decision("Bash", {"command": cmd}), "allow")

    def test_text_that_may_be_the_folder_still_asks(self):
        log = "python3 .claude/hooks/juvant_hooks.py log-outcome x"
        w = "touch .claude/x"
        for cmd in ("python3 - <<'E'\nopen('.claude/x', 'w')\nE", "python3 - <<'E'\nopen('a/.claude/x', 'w')\nE",
                    "python3 - <<'E'\nprint(s.claude_model); open('.claude/x', 'w')\nE", "x=./; touch $x.claude/y",
                    "python3 - <<'E'\nopen(f'{d}.claude/x', 'w')\nE", "python3 - <<'E'\nopen('a\\n.claude/x'.split()[1], 'w')\nE",
                    f"cat > s <<'E'\n{w}\nE\n{log}; bash s", f"cat > .claude/hooks/juvant_hooks.py <<'E'\n{w}\nE\n{log}",
                    f"cat > h <<'E'\n{w}\nE\nmv h .claude/hooks/juvant_hooks.py; {log}",
                    f"cat > h <<'E'\n{w}\nE\nmv h $P; {log}", f"cat > h <<'E'\n{w}\nE\nPYTHONPATH=. {log}",
                    f"cat > h <<'E'\n{w}\nE\ncd .claude; {log}", f"cat > usercustomize.py <<'E'\n{w}\nE\n{log}", f"cat > s <<'E'\n{w}\nE\n{log}", f"cat <<'E' | {log}\n{w}\nE\nsh h",
                    f"cat > h <<'E'\n{w}\nE\npython3 .claude/hooks/juvant_hooks.py other x"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decision("Bash", {"command": cmd}), "ask")

    def test_a_check_that_never_ends_blocks(self):
        copy = os.path.join(self.repo, "hooks")
        shutil.copytree(HOOKS, copy)
        script = os.path.join(copy, "juvant_hooks.py")
        with open(script, encoding="utf-8") as f:
            src = f.read()
        with open(script, "w", encoding="utf-8") as f:
            f.write(src.replace("CHECK_SECONDS = 25", "CHECK_SECONDS = 1"))
        os.makedirs(os.path.join(self.repo, ".claude"), exist_ok=True)
        with open(os.path.join(self.repo, ".claude", "limits-company.json"), "w", encoding="utf-8") as f:
            json.dump({"bash": {"deny": [{"id": "slow", "pattern": "(a+)+$"}]}}, f)
        self.assertEqual(self.decision("Bash", {"command": "echo " + "a" * 60 + "b"}, script), "deny")


class McpLimits(HookCase):
    def test_outbound_denied_under_both_prefixes(self):
        for prefix in (P_LOCAL, P_CLOUD):
            for tool in ("outlook_send_mail", "outlook_send_draft", "outlook_forward_mail",
                         "outlook_set_vacation", "outlook_create_filter", "outlook_create_event",
                         "outlook_update_event", "outlook_respond_to_event", "teams_send_chat_message",
                         "teams_send_channel_message", "teams_reply_channel_message", "teams_create_chat"):
                with self.subTest(tool=prefix + tool):
                    self.assertEqual(self.decision(prefix + tool), "deny")

    def test_any_server_prefix(self):
        for tool in ("mcp__m365-graph__create_event", "mcp__m365-graph__cancel_event",
                     "mcp__m365-graph__decline_event", "mcp__social__publish_post", "mcp__x__send"):
            with self.subTest(tool=tool):
                self.assertEqual(self.decision(tool), "deny")

    def test_private_artifact_publish_allowed(self):
        # The dashboard skill publishes a private claude.ai page (artifacts start private).
        for tool in ("mcp__claude-artifacts__publish_files", "mcp__claude-artifacts__publish_version",
                     "mcp__claude-artifacts__edit_version", "mcp__claude_ai_Artifacts__publish_files"):
            with self.subTest(tool=tool):
                self.assertEqual(self.decision(tool), "allow")
        # Comments reach other people; other servers' publish stays outbound.
        for tool in ("mcp__claude-artifacts__reply_comment", "mcp__claude-artifacts__reply_shared_comment",
                     "mcp__social__publish_files", "mcp__x-artifacts__publish_post"):
            with self.subTest(tool=tool):
                self.assertEqual(self.decision(tool), "deny")

    def test_drafts_allowed(self):
        for tool in (P_CLOUD + "outlook_create_draft", P_LOCAL + "outlook_create_reply_draft",
                     P_LOCAL + "outlook_create_reply_all_draft", P_LOCAL + "outlook_update_draft",
                     "mcp__m365-mail__create_forward_draft", "mcp__m365-mail__create_reply_draft"):
            with self.subTest(tool=tool):
                self.assertEqual(self.decision(tool), "allow")

    def test_reads_allowed(self):
        for tool in ("outlook_email_search", "outlook_calendar_search", "sharepoint_search",
                     "sharepoint_folder_search", "get_me", "read_resource", "teams_list_chats",
                     "outlook_untrash_thread", "outlook_modify_labels"):
            with self.subTest(tool=tool):
                self.assertEqual(self.decision(P_CLOUD + tool), "allow")
        for tool in ("mcp__m365-graph__list_events", "mcp__m365-graph__search_events",
                     "mcp__m365-graph__get_event", "mcp__einvoice__list_invoices", "mcp__bank__get_transactions"):
            with self.subTest(tool=tool):
                self.assertEqual(self.decision(tool), "allow")

    def test_money_denied(self):
        for tool in ("mcp__bank__create_payment", "mcp__bank__transfer", "mcp__bank__wire_funds",
                     "mcp__stripe__refund", "mcp__einvoice__send_invoice", "mcp__einvoice__create_invoice",
                     "mcp__x__create_sales_invoice", "mcp__x__invoice_issue", "mcp__x__pay"):
            with self.subTest(tool=tool):
                self.assertEqual(self.decision(tool), "deny")

    def test_money_reads_allowed(self):
        for tool in ("mcp__bank__get_payments", "mcp__bank__list_transfers", "mcp__bank__get_payment_details",
                     "mcp__bank__list_invoices", "mcp__bank__get_transactions", "mcp__bank__list_payouts",
                     "mcp__Bank__search_transactions", "mcp__bank__get_balance"):
            with self.subTest(tool=tool):
                self.assertEqual(self.decision(tool), "allow")

    def test_money_actions_denied(self):
        for tool in ("mcp__bank__create_payment", "mcp__bank__initiate_transfer", "mcp__bank__payment_create",
                     "mcp__bank__approve_payout", "mcp__bank__pay", "mcp__bank__refund", "mcp__bank__schedule_transfer",
                     "mcp__bank__send_invoice", "mcp__bank__issue_invoice", "mcp__bank__transfer_execute"):
            with self.subTest(tool=tool):
                self.assertEqual(self.decision(tool), "deny")

    def test_destructive_asks(self):
        for tool in ("sharepoint_delete_item", "sharepoint_move_item", "sharepoint_rename_item",
                     "sharepoint_upload_file", "sharepoint_update_file",
                     "outlook_batch_delete_messages", "outlook_trash_thread",
                     "outlook_delete_draft", "outlook_delete_event"):
            with self.subTest(tool=tool):
                self.assertEqual(self.decision(P_CLOUD + tool), "ask")
        for tool in ("mcp__m365-graph__delete_file", "mcp__m365-graph__move_file",
                     "mcp__m365-graph__m365-graph_delete_file", "mcp__m365-graph__m365-graph_upload_file",
                     "mcp__m365-mail__delete_message", "mcp__m365-mail__move_message"):
            with self.subTest(tool=tool):
                self.assertEqual(self.decision(tool), "ask")

    def test_three_classes_create_overwrite_delete(self):
        up_local, up_graph = P_LOCAL + "sharepoint_upload_file", "mcp__m365-graph__m365-graph_upload_file"
        cases = [
            # create: allowed
            (up_local, {"conflictBehavior": "fail"}, "allow"),
            (up_local, {"conflictBehavior": "rename"}, "allow"),
            (up_graph, {"conflict_behavior": "fail"}, "allow"),
            (up_graph, {"conflict_behavior": " Rename "}, "allow"),
            (P_CLOUD + "sharepoint_create_folder", {}, "allow"),
            (P_CLOUD + "sharepoint_create_folder", {"conflictBehavior": "rename"}, "allow"),
            ("mcp__m365-graph__m365-graph_create_folder", {"conflict_behavior": "fail"}, "allow"),
            (P_CLOUD + "sharepoint_copy_item", {"newName": "x.pdf"}, "allow"),
            ("mcp__m365-graph__m365-graph_copy_file", {}, "allow"),
            # overwrite: asks
            (up_local, {}, "ask"),
            (up_local, {"conflictBehavior": "replace"}, "ask"),
            (up_graph, {"conflict_behavior": "replace"}, "ask"),
            (up_graph, {"conflict_behavior": ["fail"]}, "ask"),
            (up_graph, {"conflict_behavior": "fail", "conflictBehavior": "replace"}, "ask"),
            (P_CLOUD + "sharepoint_create_folder", {"conflictBehavior": "replace"}, "ask"),
            (P_CLOUD + "sharepoint_copy_item", {"conflictBehavior": "replace"}, "ask"),
            (P_CLOUD + "sharepoint_update_file", {"content": "x"}, "ask"),
            ("mcp__x__overwrite_document", {}, "ask"),
            # delete or move: asks, whatever the arguments
            (P_CLOUD + "sharepoint_delete_item", {"conflictBehavior": "fail"}, "ask"),
            (P_CLOUD + "sharepoint_move_item", {}, "ask"),
            ("mcp__m365-graph__m365-graph_move_file", {"new_name": "y"}, "ask"),
            # deny wins over create
            ("mcp__x__upload_and_send", {"conflictBehavior": "fail"}, "deny"),
        ]
        for tool, inp, want in cases:
            with self.subTest(tool=tool, inp=inp):
                self.assertEqual(self.decision(tool, inp), want)

    def test_create_rule_without_input_condition(self):
        cfg_dir = tempfile.mkdtemp(prefix="jv2-cfg-")
        self.addCleanup(shutil.rmtree, cfg_dir, True)
        shutil.copy(SCRIPT, cfg_dir)
        with open(os.path.join(HOOKS, "limits.json"), encoding="utf-8") as f:
            cfg = json.load(f)
        cfg["mcp"]["create"] = [{"id": "c", "pattern": "^make_thing$", "why": "x"}]
        with open(os.path.join(cfg_dir, "limits.json"), "w", encoding="utf-8") as f:
            json.dump(cfg, f)
        script = os.path.join(cfg_dir, "juvant_hooks.py")
        self.assertEqual(self.decision("mcp__x__make_thing", {}, script), "allow")
        cfg["mcp"]["create"][0]["input"] = {"key": "@@", "allow": "x"}
        with open(os.path.join(cfg_dir, "limits.json"), "w", encoding="utf-8") as f:
            json.dump(cfg, f)
        self.assertEqual(self.decision("mcp__x__make_thing", {}, script), "deny", "a bad rule fails closed")

    def test_unlisted_prefix_recorded(self):
        self.decision("mcp__Office365__outlook_send_mail")
        self.decision(P_CLOUD + "outlook_send_mail")
        rows = self.state("limits-findings.jsonl")
        self.assertEqual([r["prefix"] for r in rows], ["mcp__Office365__"])
        _, out, _ = self.run_hook("session-start", {"session_id": "s"})
        self.assertIn("mcp__Office365__", out["hookSpecificOutput"]["additionalContext"])

    def test_browser_extension_known(self):
        # Claude in Chrome: uploads into a page ask, reading and navigating pass, and none is an unlisted prefix.
        for tool in ("mcp__claude-in-chrome__file_upload", "mcp__claude-in-chrome__upload_image"):
            self.assertEqual(self.decision(tool, {"paths": ["/x/a.pdf"]}), "ask", tool)
        for tool in ("mcp__claude-in-chrome__navigate", "mcp__claude-in-chrome__read_page",
                     "mcp__claude-in-chrome__get_page_text", "mcp__claude-in-chrome__tabs_context_mcp"):
            self.assertEqual(self.decision(tool, {}), "allow", tool)
        self.assertEqual(self.state("limits-findings.jsonl"), [])

    def test_known_prefix_no_longer_warned(self):
        # Logged before the prefix was added to known_prefixes: no warning forever after.
        os.makedirs(os.path.join(self.repo, "state"), exist_ok=True)
        with open(os.path.join(self.repo, "state", "limits-findings.jsonl"), "w", encoding="utf-8") as f:
            f.write(json.dumps({"prefix": "mcp__claude-artifacts__", "tool": "mcp__claude-artifacts__publish_files"}) + "\n")
        _, out, _ = self.run_hook("session-start", {"session_id": "s"})
        self.assertNotIn("mcp__claude-artifacts__", out["hookSpecificOutput"]["additionalContext"])


    def test_every_deny_and_ask_is_logged(self):
        self.decision(P_LOCAL + "outlook_send_mail")
        self.decision(P_LOCAL + "sharepoint_delete_item", {"driveId": "D"})
        self.decision(P_LOCAL + "outlook_create_draft")
        rows = [r for r in self.state("activity.jsonl") if r["event"].startswith("limits_")]
        self.assertEqual([(r["event"], r["tool"]) for r in rows],
                         [("limits_deny", P_LOCAL + "outlook_send_mail"), ("limits_ask", P_LOCAL + "sharepoint_delete_item")])
        self.assertIn("delete-move", rows[1]["reason"])


class ResourceTools(HookCase):
    """Tools with a generic verb: the action is the resource path in their arguments."""
    W = "mcp__workiq__"

    def check(self, cases):
        for tool, inp, want in cases:
            with self.subTest(tool=tool, inp=inp):
                self.assertEqual(self.decision(tool if tool.startswith("mcp__") else self.W + tool, inp), want)

    def test_actions(self):
        a = lambda u, **k: ("do_action", dict({"actionUrl": u}, **k))  # noqa: E731
        deny = ["/me/sendMail", "me/sendMail", "/me/sendMail/", "/ME/SENDMAIL", "/me/microsoft.graph.sendMail", "/me/sendMail()",
                "/me/sendMail?x=1", "/me/sendMail#x", "/me/send%4Dail", "/me/%73endMail", "/me/%2573endMail", " /me/sendMail",
                "https://graph.microsoft.com/v1.0/me/sendMail", "/v1.0/me/sendMail", "/me/messages/AAMk1=/send",
                "/me/messages/AAMk1=/reply", "/me/messages/AAMk1=/replyAll", "/me/messages/AAMk1=/forward",
                "/me/events/AAMk1=/accept", "/me/events/AAMk1=/tentativelyAccept", "/me/events/AAMk1=/decline",
                "/me/events/AAMk1=/cancel", "/me/drive/items/01A/invite", "/me/drive/items/01A/createLink", "/$batch",
                "/me\\sendMail", "/bank/createPayment", "/me/teamwork/sendActivityNotification"]
        self.check([a(u) + ("deny",) for u in deny])
        ask = ["/me/drive/items/01A/copy", "/me/messages/AAMk1=/move", "/me/messages/AAMk1=/permanentDelete", "/me/doSomething",
               "/engage/conversations/1/pin", "", "/me/messages/../x/createReply", "/me/messages/a%2Fb/createReply",
               "https://graph.microsoft.com/v1.0/me/messages/A1/createReply", "/me/messages/A1/x/createReply"]
        self.check([a(u) + ("ask",) for u in ask])
        allow = ["/me/messages/AAMk1=/createReply", "/me/messages/AAMk1=/createReplyAll", "/me/messages/AAMk1=/createForward",
                 "/users/a@b.example/messages/A1/createReply", "/me/calendar/getSchedule", "/me/findMeetingTimes"]
        self.check([a(u, jsonBody="{}") + ("allow",) for u in allow])

    def test_argument_shapes_that_dont_say_what_happens_never_pass(self):
        ok = "/me/messages/A1/createReply"
        self.check([
            ("do_action", {}, "ask"), ("do_action", {"jsonBody": "{}"}, "ask"), ("do_action", {"actionUrl": None}, "ask"),
            ("do_action", {"actionUrl": [ok]}, "ask"), ("do_action", {"arguments": {"actionUrl": ok}}, "ask"),
            ("do_action", {"actionUrl": ok, "url": ok}, "ask"), ("do_action", {"actionUrl": ok, "url": "/me/sendMail"}, "deny"),
            ("do_action", {"actionUrl": ok, "entityUrls": ["/me/sendMail"]}, "ask"),
            ("do_action", {"url": "/me/sendMail"}, "deny"), ("do_action", {"path": "/me/sendMail"}, "deny"),
            ("create_entity", {}, "ask"), ("update_entity", {}, "ask"), ("call_function", {}, "ask"), ("delete_entity", {}, "ask"),
        ])

    def test_other_servers_and_spellings(self):
        for tool in ("mcp__claude_ai_Work_IQ__do_action", "mcp__x__workiq_do_action", "mcp__x__workiq-do_action", "mcp__x__do-action",
                     "mcp__x__execute_action", "mcp__x__DO_ACTION"):
            self.check([(tool, {"actionUrl": "/me/sendMail"}, "deny"), (tool, {}, "ask")])

    def test_functions(self):
        f = lambda u: ("call_function", {"functionUrl": u})  # noqa: E731
        self.check([f("/me/calendarView?startdatetime=2026-06-01T17:51:49.607Z&enddatetime=2026-06-08T17:51:49.607Z") + ("allow",),
                    ("call_function", {"parentUrl": "/me/calendarView?startdatetime=x"}, "allow"),
                    f("/me/messages/delta") + ("allow",), f("/me/mailFolders/inbox/messages/delta()") + ("allow",),
                    f("/me/drive/root/search(q='x')") + ("ask",), f("/connectors/crm/createDeal") + ("ask",),
                    f("/me/sendMail") + ("deny",)])

    def test_create(self):
        c = lambda u: ("create_entity", {"parentUrl": u, "jsonBody": "{}"})  # noqa: E731
        self.check([c(u) + ("allow",) for u in ("/me/messages", "/me/mailFolders/AAM1/messages", "/me/messages/AAM1=/attachments",
                                                "/me/todo/lists/L1/tasks")])
        self.check([c(u) + ("deny",) for u in ("/me/events", "/me/calendar/events", "/me/calendars/C1/events", "/chats", "/chats/19:x/messages",
                                               "/teams/T1/channels/C1/messages", "/teams/T1/channels/C1/messages/1/replies", "/engage/conversations",
                                               "/me/drive/items/01A/permissions", "/invitations", "/me/mailFolders/inbox/messageRules",
                                               "/me/%65vents", "/sites/S1/lists/L1/items/1/comments")])
        self.check([c(u) + ("ask",) for u in ("/me/drive/root/children", "/me/onlineMeetings", "/subscriptions", "/planner/tasks",
                                              "/copilot/communications/realtimeActivityFeed/multiActivitySubscriptions")])

    def test_update_and_delete(self):
        u = lambda p: ("update_entity", {"entityUrl": p, "jsonBody": "{}"})  # noqa: E731
        self.check([u("/me/messages/AAM1=") + ("allow",), u("/me/mailFolders/F1/messages/M1") + ("allow",)])
        self.check([u(p) + ("deny",) for p in ("/me/events/E1", "/me/calendars/C1/events/E1", "/chats/1/messages/2", "/me/mailboxSettings",
                                               "/me/mailFolders/inbox/messageRules/1", "/me/drive/items/1/permissions/2",
                                               "/engage/conversations/1/messages/2")])
        self.check([u(p) + ("ask",) for p in ("/me/drive/items/01A", "/me/contacts/1", "/me/messages/M1/x", "/sites/S1/lists/L1/items/1")])
        self.check([("delete_entity", {"entityUrl": "/me/messages/M1"}, "ask"), ("delete_entity", {"entityUrl": "/me/events/E1"}, "ask")])

    def test_questions_to_another_assistant(self):
        self.check([("ask", {"question": "x"}, "ask"), ("mcp__claude_ai_Work-IQ__ask", {"question": "x"}, "ask"),
                    ("mcp__x__ask", {"question": "x", "agentId": "a"}, "ask"), ("mcp__docs__ask", {"question": "x"}, "allow")])

    def test_reading_is_unchanged(self):
        self.check([("fetch", {"entityUrls": ["/me/messages"]}, "allow"), ("fetch_blob", {"path": "/me/drive/items/1/content"}, "allow"),
                    ("search_paths", {"query": "send mail"}, "allow"), ("get_schema", {"path": "/me/sendMail", "operationType": "create"}, "allow"),
                    ("retrieve", {"query": "x"}, "allow"), ("list_agents", {}, "allow"),
                    ("mcp__x__create_entity_report", {}, "allow"), ("mcp__x__get_action", {}, "allow")])

    def test_company_rules_read_the_path(self):
        os.makedirs(os.path.join(self.repo, ".claude"), exist_ok=True)
        with open(os.path.join(self.repo, ".claude", "limits-company.json"), "w", encoding="utf-8") as f:
            json.dump({"mcp": {"deny": [{"id": "no-reply-drafts", "pattern": "create_reply"}]}}, f)
        self.check([("do_action", {"actionUrl": "/me/messages/A1/createReply"}, "deny"),
                    ("do_action", {"actionUrl": "/me/messages/A1/createForward"}, "allow")])

    def test_company_cant_loosen_them(self):
        os.makedirs(os.path.join(self.repo, ".claude"), exist_ok=True)
        with open(os.path.join(self.repo, ".claude", "limits-company.json"), "w", encoding="utf-8") as f:
            json.dump({"mcp": {"resource_tools": {}}}, f)
        self.check([("list_agents", {}, "deny")])

    def test_random_paths_around_a_send_never_pass(self):
        rnd = random.Random(7)
        for _ in range(120):
            word = "".join(rnd.choice((c.upper(), c, "%%%02x" % ord(c))) for c in "sendMail")
            path = rnd.choice(("/", "", "//", "/./", "https://h/")) + "me" + rnd.choice(("/", "//", "%2f", "/./")) + word + rnd.choice(("", "/", "?a=b", "()"))
            with self.subTest(path=path):
                self.assertIn(self.decision(self.W + "do_action", {"actionUrl": path}), ("deny", "ask"))


class CompanyLimits(HookCase):
    def company(self, data):
        os.makedirs(os.path.join(self.repo, ".claude"), exist_ok=True)
        with open(os.path.join(self.repo, ".claude", "limits-company.json"), "w", encoding="utf-8") as f:
            f.write(data if isinstance(data, str) else json.dumps(data))

    def test_own_prefix_silences_the_warning(self):
        self.decision("mcp__acme-erp__delete_order")
        _, out, _ = self.run_hook("session-start", {"session_id": "s"})
        self.assertIn("mcp__acme-erp__", out["hookSpecificOutput"]["additionalContext"])
        self.assertIn("limits-company.json", out["hookSpecificOutput"]["additionalContext"])
        self.company({"known_prefixes": ["mcp__acme-erp__"]})
        _, out, _ = self.run_hook("session-start", {"session_id": "s"})
        self.assertNotIn("mcp__acme-erp__", out["hookSpecificOutput"]["additionalContext"])
        before = len(self.state("limits-findings.jsonl"))
        self.assertEqual(self.decision("mcp__acme-erp__delete_order"), "ask", "the hard limits still apply")
        self.assertEqual(len(self.state("limits-findings.jsonl")), before, "no new finding")

    def test_company_rules_add(self):
        self.company({"mcp": {"deny": [{"id": "no-orders", "pattern": "(^|_)close_order$", "why": "orders are closed in the ERP"}],
                              "ask": [{"id": "export", "pattern": "export"}]},
                      "bash": {"deny": [{"id": "no-prod", "pattern": "\\bpsql\\b.*prod"}]},
                      "secrets": [{"id": "acme-key", "pattern": "ACME-[0-9]{12}"}]})
        self.assertEqual(self.decision("mcp__acme-erp__close_order"), "deny")
        self.assertEqual(self.decision("mcp__acme-erp__export_csv"), "ask")
        self.assertEqual(self.decision("Bash", {"command": "psql -h prod-db"}), "deny")
        self.assertEqual(self.decision("Write", {"file_path": "x.md", "content": "key ACME-123456789012"}), "deny")
        self.assertEqual(self.decision(P_LOCAL + "outlook_send_mail"), "deny", "framework rules still there")
        self.assertEqual(self.decision("mcp__acme-erp__list_orders"), "allow")

    def test_framework_rules_cannot_be_removed_or_exempted(self):
        self.company({"mcp": {"deny": []}})
        self.assertEqual(self.decision(P_LOCAL + "outlook_send_mail"), "deny", "an empty list removes nothing")
        for bad in ({"mcp": {"create": [{"id": "x", "pattern": "delete"}]}}, {"mcp": {"draft_allow": "send"}},
                    {"mcp": {"ask": [{"id": "x", "pattern": "send", "input": {"key": "k", "allow": "x"}}]}},
                    {"known_prefixes": ["acme"]}, {"bash": {"rm_outside_repo": "allow"}}, {"anything": 1},
                    {"mcp": {"deny": [{"id": "x", "pattern": "("}]}}, "{broken", "[]"):
            with self.subTest(bad=bad):
                self.company(bad)
                self.assertEqual(self.decision(P_LOCAL + "outlook_create_draft"), "deny", "fails closed")
                _, out, _ = self.run_hook("session-start", {"session_id": "s"})
                self.assertIn("unreadable", out["hookSpecificOutput"]["additionalContext"])

    def test_writing_the_company_file_asks(self):
        self.assertEqual(self.decision("Write", {"file_path": ".claude/limits-company.json", "content": "{}"}), "ask")

class BashAndSecrets(HookCase):
    def bash(self, command):
        return self.decision("Bash", {"command": command})

    def test_force_push_denied(self):
        for c in ("git push --force", "git push -f origin main", "git push origin +main",
                  "git push --force-with-lease", "cd x && git push -uf origin v2"):
            with self.subTest(c=c):
                self.assertEqual(self.bash(c), "deny")

    def test_plain_push_and_reads_allowed(self):
        for c in ("git push", "git push -u origin feat/x", "git status", "ls -la", "rm file.txt",
                  "rm -rf build", "rm -rf /tmp/scratch", "git log --format=%f"):
            with self.subTest(c=c):
                self.assertEqual(self.bash(c), "allow")

    def test_destructive_asks(self):
        for c in ("git reset --hard HEAD~1", "git clean -fdx", "rm -rf ~/Documents", "rm -r ../other",
                  "rm -rf /Users/someone", "rm -rf .", "rm -rf .git", "sudo rm -Rf $HOME/x"):
            with self.subTest(c=c):
                self.assertEqual(self.bash(c), "ask")

    def test_secret_text_denied(self):
        samples = {
            "github": "ghp_" + "a" * 36,
            "pat": "github_pat_" + "B" * 70,
            "anthropic": "sk-ant-" + "x" * 30,
            "aws": "AKIA" + "ABCDEFGHIJKLMNOP",
            "entra": "abc8Q~" + "x" * 34,
            "key": "-----BEGIN RSA PRIVATE KEY-----",
        }
        for name, secret in samples.items():
            with self.subTest(name=name):
                self.assertEqual(self.decision("Write", {"file_path": "a.md", "content": f"token: {secret}"}), "deny")
                self.assertEqual(self.decision("Edit", {"file_path": "a.md", "new_string": secret}), "deny")
                self.assertEqual(self.bash(f"echo {secret} > .env"), "deny")

    def test_ordinary_text_allowed(self):
        self.assertEqual(self.decision("Write", {"file_path": "a.md", "content": "Contract review for Morvento. sk- prefix only."}), "allow")


class FailClosed(HookCase):
    def test_missing_config_denies(self):
        d = tempfile.mkdtemp(prefix="jv2-noconf-")
        self.addCleanup(shutil.rmtree, d, True)
        script = os.path.join(d, "juvant_hooks.py")
        shutil.copy(SCRIPT, script)
        self.assertEqual(self.decision("Bash", {"command": "ls"}, script), "deny")
        self.assertEqual(self.decision(P_CLOUD + "get_me", {}, script), "deny")

    def test_invalid_pattern_denies(self):
        d = tempfile.mkdtemp(prefix="jv2-badconf-")
        self.addCleanup(shutil.rmtree, d, True)
        shutil.copy(SCRIPT, d)
        with open(os.path.join(HOOKS, "limits.json"), encoding="utf-8") as f:
            cfg = json.load(f)
        cfg["bash"]["deny"][0]["pattern"] = "([unclosed"
        with open(os.path.join(d, "limits.json"), "w", encoding="utf-8") as f:
            json.dump(cfg, f)
        self.assertEqual(self.decision("Bash", {"command": "ls"}, os.path.join(d, "juvant_hooks.py")), "deny")

    def test_missing_script_exits_2(self):
        p = subprocess.run([sys.executable, os.path.join(self.repo, "nope.py"), "limits"],
                           input="{}", capture_output=True, text=True)
        self.assertEqual(p.returncode, 2, "python must exit 2 (a block) when the hook script is missing")

    def test_unknown_subcommand(self):
        rc, _, _ = self.run_hook("bogus", {})
        self.assertEqual(rc, 2)


class ContextAndActivity(HookCase):
    def write(self, rel, text):
        path = os.path.join(self.repo, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def test_manifesto_and_role_card_injected(self):
        self.write("manifesto.md", "We say no to vague contracts.")
        self.write("roles/legal.md", "name: Ada")
        rc, out, _ = self.run_hook("subagent-start", {"session_id": "s", "agent_type": "legal", "agent_id": "a1"})
        ctx = out["hookSpecificOutput"]["additionalContext"]
        self.assertEqual(rc, 0)
        self.assertIn("We say no to vague contracts.", ctx)
        self.assertIn("name: Ada", ctx)
        _, out, _ = self.run_hook("subagent-start", {"session_id": "s", "agent_type": "Explore"})
        ctx = out["hookSpecificOutput"]["additionalContext"]
        self.assertIn("We say no to vague contracts.", ctx)
        self.assertNotIn("name: Ada", ctx)

    def test_project_repo_uses_company_manifesto_copy(self):
        self.write(".claude/company-manifesto.md", "Company rules from the copy.")
        _, out, _ = self.run_hook("subagent-start", {"agent_type": "general-purpose"})
        self.assertIn("Company rules from the copy.", out["hookSpecificOutput"]["additionalContext"])

    def test_missing_manifesto_is_said(self):
        _, out, _ = self.run_hook("subagent-start", {"agent_type": "general-purpose"})
        self.assertIn("manifesto.md is missing", out["hookSpecificOutput"]["additionalContext"])

    def test_role_id_cannot_escape(self):
        self.write("secret.md", "do not read")
        _, out, _ = self.run_hook("subagent-start", {"agent_type": "../secret"})
        self.assertNotIn("do not read", out["hookSpecificOutput"]["additionalContext"])

    def test_context_capped(self):
        self.write("manifesto.md", "x" * 20000)
        _, out, _ = self.run_hook("subagent-start", {"agent_type": "general-purpose"})
        ctx = out["hookSpecificOutput"]["additionalContext"]
        self.assertLess(len(ctx), 10000)
        self.assertIn("[truncated", ctx)

    def test_activity_log(self):
        self.run_hook("session-start", {"session_id": "s1", "source": "startup"})
        self.run_hook("subagent-start", {"session_id": "s1", "agent_type": "finance", "agent_id": "f1"})
        self.run_hook("subagent-stop", {"session_id": "s1", "agent_type": "finance", "agent_id": "f1",
                                        "last_assistant_message": "Cash flow ok.\n" + "y" * 500})
        self.run_hook("stop", {"session_id": "s1", "last_assistant_message": "Done."})
        rows = self.state("activity.jsonl")
        self.assertEqual([r["event"] for r in rows], ["session_start", "subagent_start", "subagent_stop", "stop"])
        self.assertEqual(rows[2]["agent_type"], "finance")
        self.assertLessEqual(len(rows[2]["outcome"]), 160)
        self.assertNotIn("\n", rows[2]["outcome"])

    def test_state_is_ignored_in_a_project_repo(self):
        # A project repository (possibly public) must never commit the hooks' local state.
        os.makedirs(os.path.join(self.repo, ".claude"), exist_ok=True)
        with open(os.path.join(self.repo, ".claude", "juvant-os-project.json"), "w", encoding="utf-8") as f:
            json.dump({"project": "p", "shared_with": "everyone"}, f)
        self.run_hook("stop", {"session_id": "s1", "last_assistant_message": "Done."})
        self.assertTrue(self.state("activity.jsonl"))
        with open(os.path.join(self.repo, "state", ".gitignore"), encoding="utf-8") as f:
            self.assertIn("*", f.read().split())
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        out = subprocess.run(["git", "-C", self.repo, "status", "--porcelain", "--untracked-files=all"],
                             capture_output=True, text=True, check=True).stdout
        self.assertNotIn("state/", out)

    def test_state_stays_tracked_in_the_company_repo(self):
        # Logs stay tracked; the per-machine session record does not (two machines would conflict on it).
        self.run_hook("session-start", {"session_id": "s1"})
        self.run_hook("stop", {"session_id": "s1", "last_assistant_message": "Done."})
        self.assertTrue(self.state("activity.jsonl"))
        self.assertTrue(os.path.exists(os.path.join(self.repo, "state", "session-agents.json")))
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        out = subprocess.run(["git", "-C", self.repo, "status", "--porcelain", "--untracked-files=all", "--", "state"],
                             capture_output=True, text=True, check=True).stdout
        self.assertIn("state/activity.jsonl", out)
        self.assertNotIn("session-agents", out)
        self.run_hook("stop", {"session_id": "s1", "last_assistant_message": "Done."})
        with open(os.path.join(self.repo, "state", ".gitignore"), encoding="utf-8") as f:
            self.assertEqual(f.read().count("session-agents.json\n"), 1, "the lines are added once")

    def test_company_logs_merge_across_machines(self):
        # Two machines append to the same log: the merge keeps both sides' lines, with no conflict.
        self.run_hook("stop", {"session_id": "s1", "last_assistant_message": "Done."})
        g = ["git", "-C", self.repo, "-c", "user.email=t@example.invalid", "-c", "user.name=t"]
        subprocess.run(["git", "init", "-q", "-b", "main", self.repo], check=True)
        subprocess.run(g + ["add", "state"], check=True)
        subprocess.run(g + ["commit", "-qm", "base"], check=True)
        log = os.path.join(self.repo, "state", "activity.jsonl")
        subprocess.run(g + ["checkout", "-qb", "cloud"], check=True)
        with open(log, "a", encoding="utf-8") as f:
            f.write('{"event": "cloud"}\n')
        subprocess.run(g + ["commit", "-qam", "cloud"], check=True)
        subprocess.run(g + ["checkout", "-q", "main"], check=True)
        with open(log, "a", encoding="utf-8") as f:
            f.write('{"event": "laptop"}\n')
        subprocess.run(g + ["commit", "-qam", "laptop"], check=True)
        r = subprocess.run(g + ["merge", "-q", "--no-edit", "cloud"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        events = [r["event"] for r in self.state("activity.jsonl")]
        self.assertIn("cloud", events)
        self.assertIn("laptop", events)

    def test_helper_subagents_log_no_outcome(self):
        self.run_hook("subagent-stop", {"session_id": "s", "agent_id": "a1", "last_assistant_message": "sì, l'ho vista e approvata"})
        self.run_hook("subagent-stop", {"session_id": "s", "agent_id": "a2", "agent_type": "legal",
                                        "last_assistant_message": "VERDICT: OK"})
        rows = [r for r in self.state("activity.jsonl") if r["event"] == "subagent_stop"]
        self.assertEqual([r.get("outcome") for r in rows], [None, "VERDICT: OK"])

    def test_session_as_dedicated_agent(self):
        self.write("roles/finance.md", "name: Greta\nMinimum cash buffer: 90000")
        _, out, _ = self.run_hook("session-start", {"session_id": "s", "agent_type": "finance"})
        ctx = out["hookSpecificOutput"]["additionalContext"]
        self.assertIn("runs as `finance`, not as the Chief of Staff", ctx)
        self.assertIn("Minimum cash buffer: 90000", ctx)
        self.assertIn("hard limits active", ctx)
        rows = self.state("activity.jsonl")
        self.assertEqual(rows[-1]["agent_type"], "finance")

    def test_session_as_main_thread_has_no_role_note(self):
        _, out, _ = self.run_hook("session-start", {"session_id": "s"})
        self.assertNotIn("not as the Chief of Staff", out["hookSpecificOutput"]["additionalContext"])

    def test_session_start_status(self):
        rc, out, _ = self.run_hook("session-start", {"session_id": "s"})
        self.assertEqual(rc, 0)
        self.assertIn("hard limits active", out["hookSpecificOutput"]["additionalContext"])

    def test_logging_never_blocks(self):
        self.write("state", "a file where the state dir should be")
        rc, _, _ = self.run_hook("stop", {"session_id": "s"})
        self.assertEqual(rc, 0)
        self.assertEqual(self.decision("Bash", {"command": "ls"}), "allow")


class OtherHosts(HookCase):
    """Only Claude Code's payloads are checked; any other shape is denied, never let through unchecked."""
    KEY = "AKIA" + "ABCDEFGHIJKLMNOP"

    def raw(self, text):
        env = dict(os.environ, CLAUDE_PROJECT_DIR=self.repo)
        p = subprocess.run([sys.executable, SCRIPT, "limits"], input=text, capture_output=True, text=True, env=env, timeout=20)
        return p.returncode, p.stdout, p.stderr

    def assert_denied(self, payload):
        rc, out, err = self.raw(payload if isinstance(payload, str) else json.dumps(payload))
        self.assertEqual(rc, 2, out)
        self.assertEqual(json.loads(out)["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("This hook is Claude Code's", err)

    def test_payloads_of_other_hosts_are_denied(self):
        base = {"session_id": "s", "cwd": self.repo, "hook_event_name": "PreToolUse"}
        vibe = {"hook_event_name": "pre_tool", "session_id": "s", "parent_session_id": None, "transcript_path": "",
                "cwd": self.repo, "tool_call_id": "c"}
        cases = [  # the shapes the 2026-11 host research produced
            {**base, "tool_name": "x-send_mail", "tool_input": {}},
            {**base, "tool_name": "bank-create_payment", "tool_input": {}},
            {**base, "tool_name": "drive-delete_file", "tool_input": {}},
            {**base, "tool_name": "Write", "tool_input": {"path": "a.md", "file_text": self.KEY}},
            {**base, "tool_name": "Edit", "tool_input": {"path": ".claude/settings.json", "old_str": "a", "new_str": "b"}},
            {**base, "tool_name": "Edit", "tool_input": "*** Begin Patch\n*** Update File: .claude/settings.json\n+x"},
            {**base, "tool_name": "Read", "tool_input": {"path": "docs/secret.md"}},
            {**base, "tool_name": "Read", "tool_input": {"file_path": "a.md", "path": "docs/secret.md"}},
            {"sessionId": "s", "toolName": "bash", "toolArgs": json.dumps({"command": "git push --force"})},
            {**base, "tool_name": "bash", "tool_input": {"command": "git push --force"}},
            {**vibe, "tool_name": "mcp_x.send_mail", "tool_input": {}},
            {**vibe, "tool_name": "connector_outlook.send_mail", "tool_input": {}},
            {**vibe, "tool_name": "file_system.bash", "tool_input": {"command": "git push --force"}},
            {**vibe, "tool_name": "process.start", "tool_input": {"command": "git push --force"}},
            {**vibe, "tool_name": "file_system.write_file", "tool_input": {"file_path": "a.md", "content": self.KEY}},
            {**vibe, "tool_name": "file_system.edit", "tool_input": {"path": ".claude/settings.json"}},
            {**vibe, "tool_name": "Edit", "tool_input": {"file_path": ".claude/settings.json", "old_string": "a", "new_string": "b"}},
            # malformed and empty
            "", "   ", "not json", "[]", "null", "42", json.dumps({}), json.dumps({"tool_name": ""}),
            json.dumps({"tool_name": None, "tool_input": {}}), json.dumps({"tool_name": ["Bash"]}),
            json.dumps({"tool_name": "Bash", "tool_input": None}), json.dumps({"tool_name": "Bash", "tool_input": []}),
            json.dumps({"tool_name": "Bash", "tool_input": {"command": ["git", "push", "--force"]}}),
            json.dumps({"tool_name": "Bash", "tool_input": {"cmd": "git push --force"}}),
            json.dumps({"tool_name": "Write", "tool_input": {"file_path": "a.md"}}),
            json.dumps({"tool_name": "MultiEdit", "tool_input": {"file_path": "a.md", "edits": ["x"]}}),
            json.dumps({"tool_name": "NotebookEdit", "tool_input": {"path": "a.ipynb", "new_source": self.KEY}}),
            json.dumps({"tool_name": "Grep", "tool_input": {"query": "x"}}),
            json.dumps({"tool_name": "mcp__", "tool_input": {}}), json.dumps({"tool_name": "mcp__x", "tool_input": {}}),
            json.dumps({"tool_name": "Bash ", "tool_input": {"command": "ls"}}),
            # capitalised tools of other programs, with a command, a path or a file's text
            {**base, "tool_name": "Shell", "tool_input": {"command": "git push --force origin main"}},
            json.dumps({"tool_name": "Execute", "tool_input": {"command": "rm -rf ~"}}),
            json.dumps({"tool_name": "Delete", "tool_input": {"path": ".claude/hooks/juvant_hooks.py"}}),
            json.dumps({"tool_name": "Create", "tool_input": {"file_path": ".claude/settings.json", "content": self.KEY}}),
            json.dumps({"tool_name": "View", "tool_input": {"target": "docs/secret.md"}}),
            # Claude Code's names with keys its checks don't read
            json.dumps({"tool_name": "Write", "tool_input": {"file_path": "a.md", "content": "x", "file_text": self.KEY}}),
            json.dumps({"tool_name": "Edit", "tool_input": {"file_path": "a.md", "old_string": "a", "new_string": "b",
                                                            "edits": [{"new_string": self.KEY}]}}),
            json.dumps({"tool_name": "Write", "tool_input": {"file_path": "a.md", "content": "x", "new_string": self.KEY}}),
            json.dumps({"tool_name": "Read", "tool_input": {"file_path": "a.md", "paths": ["/etc/passwd"]}}),
            json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls", "cmd": "git push --force"}}),
            json.dumps({"tool_name": "NotebookEdit", "tool_input": {"notebook_path": "a.ipynb", "source": self.KEY}}),
            json.dumps({"tool_name": "NotebookEdit", "tool_input": {"notebook_path": "a.ipynb", "new_source": "x", "source": self.KEY}}),
        ]
        for c in cases:
            with self.subTest(c=c):
                self.assert_denied(c)

    def test_claude_code_payloads_are_unchanged(self):
        full = {"session_id": "s", "transcript_path": "/t.jsonl", "cwd": self.repo, "permission_mode": "default",
                "hook_event_name": "PreToolUse", "tool_use_id": "toolu_1"}
        for tool, inp in (("Agent", {"description": "d", "prompt": "p"}), ("Task", {"prompt": self.KEY}),
                          ("WebFetch", {"url": "https://example.com", "prompt": "p"}), ("WebSearch", {"query": "q"}),
                          ("TodoWrite", {"todos": []}), ("AskUserQuestion", {"questions": []}), ("ExitPlanMode", {}),
                          ("ToolSearch", {"query": "select:X"}), ("AnyNewTool", {"whatever": [1, {"a": None}]}),
                          ("Bash", {"command": "ls", "description": "list", "timeout": 5}),
                          ("Read", {"file_path": "README.md", "offset": 1, "limit": 5}),
                          ("Grep", {"pattern": "x", "path": "docs"}), ("Glob", {"pattern": "*.md", "path": "docs"}),
                          ("Skill", {"skill": "wrap-up", "args": "x"}),
                          ("NotebookEdit", {"notebook_path": "a.ipynb", "new_source": "", "edit_mode": "delete", "cell_id": "c"}),
                          ("Monitor", {"command": "tail -f README.md", "description": "d", "timeout_ms": 1000}),
                          ("Yield", {}), ("ListAgents", {}),
                          ("Artifact", {"path": "page.html", "content": "<!DOCTYPE html><p>x</p>", "title": "t"}),
                          ("ArtifactComments", {"path": "page.html"}), ("ArtifactData", {"path": "page.html", "content": "{}"}),
                          ("ArtifactCheck", {"path": "page.html"}),
                          ("Artifact", {"file_path": "page.html", "edits": [{"old_str": "a", "new_str": "b"}]}),
                          ("SendMessage", {"to": "x", "message": "m"}), ("AnyNewTool", {"query": "q", "id": 3}),
                          ("mcp__m365-graph__m365-graph_list_events", {}), ("mcp__plugin_x_y__z", {"q": "x"}),
                          ("mcp___scope_x__tool", {})):
            with self.subTest(tool=tool):
                rc, out, err = self.raw(json.dumps({**full, "tool_name": tool, "tool_input": inp}))
                self.assertEqual((rc, out, err), (0, "", ""))
        rc, out, _ = self.raw(json.dumps({**full, "tool_name": "Bash", "tool_input": {"command": "git push --force"}}))
        self.assertEqual(rc, 2)
        self.assertNotIn("This hook is Claude Code's", out, "a Claude Code call gets its own rule's message")
        self.assertEqual(self.decision("Write", {"file_path": "a.md", "content": self.KEY}), "deny")


def slow_hook(repo):
    """A copy of the hook whose check waits for the timeout: the alarm fires inside the check every time, however
    fast the machine (a check that ends first would allow, and the test would prove nothing)."""
    with open(SCRIPT, encoding="utf-8") as f:
        src = f.read()
    hold = '    tool = ev["tool_name"]\n    inp = ev["tool_input"]\n'
    assert src.count("CHECK_SECONDS = 25") == 1 and src.count(hold) == 1
    src = src.replace("CHECK_SECONDS = 25", "CHECK_SECONDS = 0.05").replace(hold, "    signal.pause()\n" + hold)
    slow = os.path.join(repo, "slow")
    os.makedirs(slow)
    for name in ("limits.json", "nudges.json"):
        shutil.copy(os.path.join(HOOKS, name), slow)
    wrapper = os.path.join(slow, "juvant_hooks.py")
    with open(wrapper, "w", encoding="utf-8") as f:
        f.write(src)
    return wrapper


class Engine(HookCase):
    """judge() is the engine: a call in, a Verdict raised or nothing. No stdin, no stdout, no exit."""
    def engine(self):
        old = os.environ.get("CLAUDE_PROJECT_DIR")
        os.environ["CLAUDE_PROJECT_DIR"] = self.repo
        try:
            return load_hooks_module()
        finally:
            if old is None:
                os.environ.pop("CLAUDE_PROJECT_DIR")
            else:
                os.environ["CLAUDE_PROJECT_DIR"] = old

    def verdict(self, h, tool, inp):
        try:
            h.judge({"tool_name": tool, "tool_input": inp, "session_id": "s", "cwd": self.repo})
        except h.Verdict as v:
            return v.decision
        return "allow"

    def test_judge_decides_without_a_process(self):
        h = self.engine()
        self.assertEqual(self.verdict(h, "Bash", {"command": "git push --force"}), "deny")
        self.assertEqual(self.verdict(h, "Edit", {"file_path": ".claude/settings.json", "old_string": "a",
                                                  "new_string": "b"}), "ask")
        self.assertEqual(self.verdict(h, "Bash", {"command": "ls"}), "allow")
        self.assertEqual(self.verdict(h, P_LOCAL + "outlook_send_mail", {}), "deny")

    def test_same_decisions_as_the_hook(self):
        h = self.engine()
        for tool, inp in (("Bash", {"command": "git push --force"}), ("Bash", {"command": "touch .claude/x"}),
                          ("Bash", {"command": "git status"}), ("Write", {"file_path": "a.md", "content": "AKIA" + "ABCDEFGHIJKLMNOP"}),
                          ("Read", {"file_path": "README.md"}), (P_CLOUD + "teams_send_chat_message", {})):
            with self.subTest(tool=tool, inp=inp):
                self.assertEqual(self.verdict(h, tool, inp), self.decision(tool, inp))

    def test_a_verdict_is_not_an_exception(self):
        h = self.engine()
        self.assertTrue(issubclass(h.Verdict, BaseException))
        self.assertFalse(issubclass(h.Verdict, Exception), "an `except Exception` in a check would let the call through")

    def test_the_timeout_still_denies(self):
        wrapper = slow_hook(self.repo)
        for _ in range(3):
            rc, out, _ = self.run_hook("limits", {"tool_name": "Bash", "tool_input": {"command": "git status"}}, wrapper)
            self.assertEqual(rc, 2, out)
            self.assertIn("took too long", out["hookSpecificOutput"]["permissionDecisionReason"])

    def test_the_claude_code_adapter(self):
        h = self.engine()
        call = h.claude_code_call(json.dumps({"tool_name": "Monitor", "tool_input": {"command": "ls", "description": "d"}}))
        self.assertEqual((call["tool_name"], call["tool_input"]), ("Bash", {"command": "ls"}))
        with self.assertRaises(h.Verdict) as c:
            h.claude_code_call(json.dumps({"tool_name": "x-send_mail", "tool_input": {}}))
        self.assertEqual(c.exception.decision, "deny")

class ArtifactTools(HookCase):
    """Claude Code's Artifact tools publish a page: no secret goes into one."""
    def test_no_secret_on_a_page(self):
        key = "AKIA" + "ABCDEFGHIJKLMNOP"
        for tool, inp in (("Artifact", {"path": "page.html", "content": "<p>" + key + "</p>"}),
                          ("Artifact", {"file_path": "page.html", "edits": [{"old_str": "a", "new_str": key}]}),
                          ("ArtifactData", {"path": "page.html", "content": json.dumps({"k": key})}),
                          ("ArtifactComments", {"path": "page.html", "body": key})):
            with self.subTest(tool=tool, inp=inp):
                self.assertEqual(self.decision(tool, inp), "deny")
        rc, out, err = self.run_hook("limits", {"tool_name": "Artifact", "tool_input": {"path": "p.html", "content": key}})
        self.assertIn("Artifact is checked as a Write of its text", err)

    def test_ordinary_pages_pass(self):
        for tool, inp in (("Artifact", {"path": "state/dashboard.html", "title": "Dashboard"}),
                          ("Artifact", {"file_path": "page.html", "edits": [{"old_str": "a", "new_str": "b"}]}),
                          ("ArtifactCheck", {"path": "page.html"}), ("ArtifactComments", {})):
            with self.subTest(tool=tool, inp=inp):
                self.assertEqual(self.decision(tool, inp), "allow")


class CopilotHost(HookCase):
    """limits under GitHub Copilot (COPILOT_CLI=1): Copilot's arguments through the same engine, in its answer."""
    def copilot(self, tool, inp, cwd=None, script=SCRIPT, **event):
        ev = dict({"hook_event_name": "PreToolUse", "session_id": "c1", "timestamp": "2026-12-10T10:00:00Z",
                   "cwd": cwd or self.repo, "tool_name": tool, "tool_input": inp, "tool_use_id": "t1"}, **event)
        rc, out, err = self.run_hook("limits", ev, script, env={"COPILOT_CLI": "1"})
        d = out.get("permissionDecision")
        if rc == 2:
            self.assertEqual(d, "deny", "exit 2 must come with a deny decision")
            self.assertIn(out.get("permissionDecisionReason", "x")[:20], err)
            return "deny", out["permissionDecisionReason"]
        self.assertEqual(rc, 0, err)
        self.assertNotIn("hookSpecificOutput", out, "Copilot reads the decision at the top level")
        return d or "allow", out.get("permissionDecisionReason", "")

    def test_same_engine_as_claude_code(self):
        key = "AKIA" + "ABCDEFGHIJKLMNOP"
        f = os.path.join(self.repo, "a.md")
        for tool, inp, mine, theirs in (
                ("Bash", {"command": "git push --force origin main", "description": "x"}, "Bash", {"command": "git push --force origin main"}),
                ("Bash", {"command": "git status", "description": "x", "mode": "sync", "initial_wait": 5}, "Bash", {"command": "git status"}),
                ("write_bash", {"shellId": "s1", "input": "git push --force"}, "Bash", {"command": "git push --force"}),
                ("Read", {"path": f, "view_range": [1, 2]}, "Read", {"file_path": f}),
                ("Write", {"path": "a.md", "file_text": key}, "Write", {"file_path": f, "content": key}),
                ("Edit", {"path": "a.md", "old_str": "a", "new_str": key}, "Edit", {"file_path": f, "old_string": "a", "new_string": key}),
                ("Edit", {"command": "create", "path": ".claude/settings.json", "file_text": "{}"}, "Write",
                 {"file_path": ".claude/settings.json", "content": "{}"}),
                ("Edit", "*** Begin Patch\n*** Add File: b.md\n+" + key + "\n*** End Patch\n", "Write", {"file_path": "b.md", "content": key}),
                ("Edit", "*** Begin Patch\n*** Update File: a.md\n@@\n-x\n+y\n*** End Patch\n", "Edit",
                 {"file_path": f, "old_string": "x", "new_string": "y"}),
                ("Grep", {"pattern": "x", "paths": self.repo, "output_mode": "content"}, "Grep", {"pattern": "x", "path": self.repo}),
                ("Glob", {"pattern": "*.md", "paths": self.repo}, "Glob", {"pattern": "*.md", "path": self.repo}),
                ("skill", {"skill": "wrap-up"}, "Skill", {"skill": "wrap-up"}),
                ("Agent", {"description": "d", "prompt": "p", "agent_type": "legal", "name": "n", "mode": "sync"}, "Agent", {"prompt": "p"})):
            with self.subTest(tool=tool, inp=inp):
                self.assertEqual(self.copilot(tool, inp)[0], self.decision(mine, theirs))

    def test_patches_are_read_whole(self):
        key = "AKIA" + "ABCDEFGHIJKLMNOP"
        two = "*** Begin Patch\n*** Add File: ok.md\n+fine\n*** Update File: x.md\n@@\n-a\n+" + key + "\n*** End Patch"
        self.assertEqual(self.copilot("Edit", two)[0], "deny", "the second file's text is scanned too")
        moved = "*** Begin Patch\n*** Update File: a.md\n*** Move to: .claude/hooks/x.py\n@@\n-a\n+b\n*** End Patch"
        self.assertEqual(self.copilot("Edit", moved)[0], "ask", "a move into .claude is a write there")
        gone = "*** Begin Patch\n*** Delete File: .claude/hooks/juvant_hooks.py\n*** End Patch"
        self.assertEqual(self.copilot("Edit", gone)[0], "ask")
        self.assertEqual(self.copilot("Edit", {"patch": "*** Begin Patch\n*** Add File: n.md\n+hi\n*** End Patch"})[0], "allow")
        for bad in ("*** Add File: a.md\n+x", "*** Begin Patch\n+x\n*** End Patch",
                    "*** Begin Patch\n*** Add File: a.md\n+x\n*** End Patch\n*** Add File: b.md",
                    "*** Begin Patch\n*** Add File: a.md\n+x", "*** Begin Patch\n*** Copy File: a.md\n*** End Patch"):
            with self.subTest(bad=bad):
                self.assertEqual(self.copilot("Edit", bad)[0], "deny")

    def test_a_command_runs_where_it_was_checked(self):
        """Copilot's shell keeps its folder between calls; its event doesn't say so. The command goes back with a cd."""
        ev = {"hook_event_name": "PreToolUse", "session_id": "c1", "cwd": self.repo, "tool_name": "Bash",
              "tool_input": {"command": "cat > notes.md <<'EOF'\nhi\nEOF", "description": "d", "shellId": "s1"}}
        rc, out, _ = self.run_hook("limits", ev, env={"COPILOT_CLI": "1"})
        self.assertEqual(rc, 0)
        args = out["modifiedArgs"]
        self.assertEqual((args["description"], args["shellId"]), ("d", "s1"), "the other arguments stay")
        self.assertTrue(args["command"].startswith("cd -- " + shlex.quote(self.repo) + " && { "))
        p = subprocess.run(["bash", "-c", "cd /tmp && " + args["command"] + " && pwd"], capture_output=True, text=True)
        self.assertEqual(p.stdout.strip(), os.path.realpath(self.repo) if p.stdout.strip() != self.repo else self.repo)
        self.assertTrue(os.path.exists(os.path.join(self.repo, "notes.md")), "a heredoc still works inside the braces")
        ev["tool_input"]["command"] = "echo x > .claude/settings.json"
        rc, out, _ = self.run_hook("limits", ev, env={"COPILOT_CLI": "1"})
        self.assertEqual(out["permissionDecision"], "ask")
        self.assertIn("modifiedArgs", out, "confirmed, it runs where it was checked")

    def test_review_findings(self):
        """Ways around the adapter found by an independent review: each is blocked or asks."""
        key = "AKIA" + "ABCDEFGHIJKLMNOP"
        for patch, want in (
                ("*** Begin Patch\n*** Add File: a.txt\n+hi\n *** Add File: .claude/settings.json\n+{}\n*** End Patch", "deny"),
                ("*** Begin Patch\n*** Update File: a.txt\n@@\n *** Add File: .claude/settings.json\n+{}\n*** End Patch", "deny"),
                ("*** Begin Patch\n*** Add File:  .claude/settings.json\n+{}\n*** End Patch", "ask"),
                ("*** Begin Patch\n*** Add File: a.txt\n context\n*** End Patch", "deny"),
                ("*** Begin Patch\n*** Add File: .claude/settings.json\n+{}\n*** Add File: b.txt\n+" + key + "\n*** End Patch", "deny"),
                ("*** Begin Patch\r\n*** Update File: a.txt\r\n@@\r\n-a\r\n\r\n+b\r\n*** End Patch\r\n", "allow")):
            with self.subTest(patch=patch):
                self.assertEqual(self.copilot("Edit", patch)[0], want)
        self.assertEqual(self.copilot("write_bash", {"shellId": "s", "input": "ls\n"})[0], "deny")
        for tool in ("merge_pull_request", "create_issue", "add_issue_comment", "push_files", "create_branch", "fork_repository"):
            with self.subTest(tool=tool):
                self.assertEqual(self.copilot("github-mcp-server-" + tool, {"owner": "o", "repo": "r"})[0], "ask")
        self.assertEqual(self.copilot("github-mcp-server-get_file_contents", {"owner": "o", "repo": "r"})[0], "allow")

    def test_paths_are_relative_to_the_session_folder(self):
        sub = os.path.join(self.repo, "notes")
        os.makedirs(sub)
        self.assertEqual(self.copilot("Edit", {"path": "../.claude/settings.json", "old_str": "a", "new_str": "b"}, cwd=sub)[0], "ask")
        self.assertEqual(self.copilot("Write", {"path": "x.md", "file_text": "hi"}, cwd=sub)[0], "allow")

    def test_mcp_names(self):
        with open(os.path.join(self.repo, ".mcp.json"), "w") as f:
            json.dump({"mcpServers": {"m365": {}, "m365-mail": {}}}, f)
        self.assertEqual(self.copilot("m365-outlook_send_mail", {})[0], self.decision(P_LOCAL + "outlook_send_mail", {}))
        self.assertEqual(self.copilot("m365-mail-m365-mail_create_draft", {})[0], "allow")
        self.assertEqual(self.copilot("github-mcp-server-search_users", {"query": "x"})[0], "allow")
        d, why = self.copilot("someserver-delete_everything", {})
        self.assertEqual(d, "deny")
        self.assertIn("don't know GitHub Copilot's tool", why)
        self.assertEqual(self.copilot("m365-" + "x" * 70, {})[0], "deny", "a name cut at 64 characters")

    def test_what_it_cant_read_is_denied(self):
        for tool, inp, event in (("Bash", {"command": "ls", "secret_mode": 1}, {}), ("Bash", {}, {}),
                                 ("Read", {"file_path": "a.md"}, {}), ("Write", {"path": "a.md", "content": "x"}, {}),
                                 ("Edit", {"path": "a.md", "command": "undo_edit"}, {}), ("Edit", ["x"], {}),
                                 ("skill", {"skill": "x", "args": "y"}, {}), ("Grep", {"pattern": "x", "paths": [1]}, {}),
                                 ("Shell", {"command": "ls"}, {}), ("Bash", {"command": "ls"}, {"cwd": "rel"}),
                                 ("Bash", {"command": "ls"}, {"hook_event_name": "PostToolUse"})):
            with self.subTest(tool=tool, inp=inp, event=event):
                self.assertEqual(self.copilot(tool, inp, **event)[0], "deny")

    def test_unchecked_tools_pass(self):
        for tool in ("read_bash", "list_agents", "WebFetch", "AskUserQuestion", "report_intent", "sql"):
            with self.subTest(tool=tool):
                self.assertEqual(self.copilot(tool, {"x": 1})[0], "allow")

    def test_a_subagent_is_who_it_says(self):
        os.makedirs(os.path.join(self.repo, "memory"))
        os.makedirs(os.path.join(self.repo, "docs"))
        with open(os.path.join(self.repo, "docs", "nda.md"), "w") as f:
            f.write("x")
        with open(os.path.join(self.repo, "memory", "private.md"), "w") as f:
            f.write("| File | Readers | Why | Added |\n|---|---|---|---|\n| docs/nda.md | legal | nda | 2026-12-10 |\n")
        f = os.path.join(self.repo, "docs", "nda.md")
        self.assertEqual(self.copilot("Read", {"path": f}, agent_type="legal", agent_id="a1", session_id="a1")[0], "allow")
        self.assertEqual(self.copilot("Read", {"path": f}, agent_type="finance", agent_id="a2", session_id="a2")[0], "deny")

    def test_an_ask_stays_an_ask(self):
        d, why = self.copilot("Write", {"path": ".claude/settings.json", "file_text": "{}"})
        self.assertEqual(d, "ask")
        self.assertIn("protect-claude-dir", why)
        self.assertEqual(self.state("activity.jsonl")[-1]["event"], "limits_ask")

    def test_context_in_copilots_format(self):
        with open(os.path.join(self.repo, "manifesto.md"), "w") as f:
            f.write("# Acme manifesto\n")
        rc, out, _ = self.run_hook("subagent-start", {"agent_type": "legal", "session_id": "c1"}, env={"COPILOT_CLI": "1"})
        self.assertIn("Acme manifesto", out["additionalContext"])
        rc, out, _ = self.run_hook("session-start", {"session_id": "c1", "source": "new", "cwd": self.repo},
                                   env={"COPILOT_CLI": "1"})
        self.assertEqual(rc, 0)
        self.assertIn("additionalContext", out)
        self.assertNotIn("hookSpecificOutput", out)


class VibeHost(HookCase):
    """vibe-limits: Mistral Vibe's pre_tool event through the same engine, answered in Vibe's format."""
    def vibe(self, tool, inp, cwd=None, script=SCRIPT, **event):
        ev = dict({"hook_event_name": "pre_tool", "session_id": "v1", "parent_session_id": None,
                   "transcript_path": "/x", "cwd": cwd or self.repo, "tool_name": tool, "tool_call_id": "c1",
                   "tool_input": inp}, **event)
        rc, out, err = self.run_hook("vibe-limits", ev, script)
        self.assertEqual(rc, 0, err)  # Vibe reads the answer only from exit 0: anything else is a failure
        self.assertIn(out.get("decision"), ("allow", "deny"), out)
        return out["decision"], out.get("reason", "")

    def test_same_engine_as_claude_code(self):
        for vibe, inp, tool, mine in (
                ("file_system.bash", {"command": "git push --force", "timeout": 120}, "Bash", {"command": "git push --force"}),
                ("file_system.bash", {"command": "git status"}, "Bash", {"command": "git status"}),
                ("process.start", {"command": "git push --force"}, "Bash", {"command": "git push --force"}),
                ("file_system.write_file", {"file_path": "a.md", "content": "AKIA" + "ABCDEFGHIJKLMNOP"}, "Write",
                 {"file_path": "a.md", "content": "AKIA" + "ABCDEFGHIJKLMNOP"}),
                ("file_system.read_file", {"file_path": "README.md", "offset": 1}, "Read", {"file_path": "README.md"}),
                ("mcp_m365.outlook_send_mail", {}, P_LOCAL + "outlook_send_mail", {}),
                ("mcp_m365.outlook_create_draft", {}, P_LOCAL + "outlook_create_draft", {})):
            with self.subTest(vibe=vibe, inp=inp):
                self.assertEqual(self.vibe(vibe, inp)[0], self.decision(tool, mine))

    def test_an_ask_is_a_deny_that_says_why(self):
        self.assertEqual(self.decision("Write", {"file_path": ".claude/settings.json", "content": "{}"}), "ask")
        d, reason = self.vibe("file_system.write_file", {"file_path": ".claude/settings.json", "content": "{}"})
        self.assertEqual(d, "deny")
        self.assertIn("protect-claude-dir", reason)
        self.assertIn("can't ask the CEO", reason)
        self.assertEqual(self.state("activity.jsonl")[-1]["event"], "limits_deny")
        self.assertEqual(self.state("activity.jsonl")[-1]["tool"], "file_system.write_file")

    def test_paths_are_relative_to_the_session_folder(self):
        sub = os.path.join(self.repo, "notes")
        os.makedirs(sub)
        self.assertEqual(self.vibe("file_system.edit", {"file_path": "../.claude/settings.json", "old_string": "a",
                                                        "new_string": "b", "replace_all": False}, cwd=sub)[0], "deny")
        self.assertEqual(self.vibe("file_system.write_file", {"file_path": "x.md", "content": "hi"}, cwd=sub)[0], "allow")

    def test_what_it_cant_read_is_denied(self):
        for tool, inp, event in (
                ("process.write", {"id": "1", "input": "rm -rf ~"}, {}),       # input to a running process
                ("file_system.powershell", {"command": "ls"}, {}),             # a tool the adapter doesn't know
                ("file_system.write_file", {"path": "a.md", "content": "x"}, {}),  # another argument name
                ("file_system.bash", {"command": "ls", "cwd": "/"}, {}),       # an argument the checks don't read
                ("file_system.bash", {"command": ["rm", "-rf", "/"]}, {}),
                ("file_system.bash", {"command": "ls"}, {"hook_event_name": "post_tool"}),
                ("file_system.bash", {"command": "ls"}, {"cwd": "relative"}),
                ("file_system.bash", "ls", {}),
                ("Bash", {"command": "ls"}, {})):                              # Claude Code's names
            with self.subTest(tool=tool, inp=inp, event=event):
                self.assertEqual(self.vibe(tool, inp, **event)[0], "deny")
        rc, out, _ = self.run_hook("vibe-limits", "not an event")
        self.assertEqual((rc, out.get("decision")), (0, "deny"))

    def test_mcp_and_connector_names(self):
        self.assertEqual(self.vibe("connector_Gmail_send_email", {})[0], "deny")
        self.assertEqual(self.vibe("connector_Gmail_search_emails", {})[0], "allow")
        self.assertEqual(self.vibe("mcp_bank.send__transfer", {})[0], "deny")  # a doubled _ doesn't hide the verb
        self.assertEqual(self.vibe("mcp_bank.list_transfers", {})[0], "allow")
        self.assertEqual(self.vibe("mcp_bank.list.transfers", {})[0], "deny")  # not a name Vibe makes

    def test_tools_that_do_nothing_checked(self):
        for tool in ("agents.spawn", "self.wait", "process.output", "process.stop", "ui.ask_user_question"):
            with self.subTest(tool=tool):
                self.assertEqual(self.vibe(tool, {"name": "x", "message": "rm -rf /"})[0], "allow")

    def test_the_timeout_denies_in_vibes_format(self):
        wrapper = slow_hook(self.repo)
        for _ in range(3):
            d, reason = self.vibe("file_system.bash", {"command": "git status"}, script=wrapper)
            self.assertEqual(d, "deny")
            self.assertIn("took too long", reason)


class MonitorCommands(HookCase):
    """Monitor runs a shell command: it gets every Bash rule, with the same decision."""
    def test_monitor_is_checked_like_bash(self):
        key = "AKIA" + "ABCDEFGHIJKLMNOP"
        for cmd in ("git push --force", "git push -f origin main", "rm -rf /tmp/x", "touch .claude/x",
                    "echo x > .claude/settings.json", f"echo {key}", "claude --dangerously-skip-permissions -p x",
                    "tail -f state/activity.jsonl", "ls", "git log --oneline -3"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.decision("Monitor", {"command": cmd, "description": "d"}),
                                 self.decision("Bash", {"command": cmd}))
        self.assertEqual(self.decision("Monitor", {"command": "git push --force"}), "deny")

    def test_monitor_without_a_command_is_denied(self):
        for inp in ({}, {"command": ["git", "push"]}, {"command": "ls", "cmd": "git push --force"}):
            with self.subTest(inp=inp):
                self.assertEqual(self.decision("Monitor", inp), "deny")

    def test_private_files_through_monitor(self):
        os.makedirs(os.path.join(self.repo, "memory"), exist_ok=True)
        os.makedirs(os.path.join(self.repo, "docs"), exist_ok=True)
        open(os.path.join(self.repo, "docs", "secret.md"), "w").close()
        with open(os.path.join(self.repo, "memory", "private.md"), "w", encoding="utf-8") as f:
            f.write("| File | Readers | Why | Date |\n|---|---|---|---|\n| docs/secret.md | legal | x | 2026-12-09 |\n")
        ev = {"tool_name": "Monitor", "tool_input": {"command": "tail -f docs/secret.md"}, "session_id": "s",
              "agent_type": "finance", "cwd": self.repo}
        rc, out, _ = self.run_hook("limits", ev)
        self.assertEqual(rc, 2, out)


class ClaudeDirProtection(HookCase):
    def test_write_and_edit_under_claude_ask(self):
        for tool, args in (("Write", {"content": "x"}), ("Edit", {"old_string": "y", "new_string": "x"}),
                           ("MultiEdit", {"edits": [{"old_string": "y", "new_string": "x"}]})):
            for path in (".claude/hooks/limits.json", ".claude/settings.json",
                         os.path.join(self.repo, ".claude", "agents", "legal.md"), ".claude/x/../hooks/a"):
                with self.subTest(tool=tool, path=path):
                    self.assertEqual(self.decision(tool, {"file_path": path, **args}), "ask")

    def test_every_programs_settings_ask(self):
        """Mistral Vibe and Copilot read hooks from these too: an agent writing them could turn the limits off."""
        homes = tempfile.mkdtemp(prefix="jv2-homes-")
        self.addCleanup(shutil.rmtree, homes, True)
        vibe, copilot = os.path.join(homes, "vibe-home"), os.path.join(homes, "copilot-home")
        env = {"VIBE_HOME": vibe, "COPILOT_HOME": copilot}
        for path in (".vibe/hooks.toml", ".vibe/config.toml", ".github/hooks/juvant.json",
                     ".github/copilot/settings.json", ".github/copilot/settings.local.json", ".GitHub/Hooks/x.json",
                     os.path.join(vibe, "hooks.toml"), os.path.join(copilot, "hooks", "a.json"),
                     os.path.join(copilot, "settings.json"), os.path.join(copilot, "config.json")):
            with self.subTest(path=path):
                self.assertEqual(self.decision("Write", {"file_path": path, "content": "x"}, env=env), "ask")
        os.makedirs(os.path.join(self.repo, ".github", "hooks"))  # removing .github removes them
        for c in ("echo '{}' > .github/hooks/x.json", "sed -i '' s/a/b/ .vibe/hooks.toml",
                  f"rm {vibe}/hooks.toml", f"cp /tmp/x {copilot}/settings.json", "cd .github && echo x > hooks/a.json",
                  "printf '{\"disableAllHooks\": true}' > .github/copilot/settings.json", "rm -rf .vibe",
                  "rm -rf .github", "mv .github /tmp/old"):
            with self.subTest(c=c):
                self.assertEqual(self.decision("Bash", {"command": c}, env=env), "ask")
        for c in ("echo x > .github/./hooks/h.json", "echo x > .github/workflows/../hooks/h.json",
                  "cd .github/workflows && echo x > ../hooks/h.json", "cd .github/workflows; cd ..; echo x > hooks/h.json",
                  "python3 -c \"open('.github/workflows/../hooks/a.json','w')\"", "mv /tmp/evil/hooks .github/",
                  "cp -r /tmp/evil/. .github", "ln -s /tmp/evil/hooks .github/", "git clone https://x.invalid/r .github"):
            with self.subTest(c=c):
                self.assertEqual(self.decision("Bash", {"command": c}, env=env), "ask")
        moved = tempfile.mkdtemp(prefix=".jv2-moved-", dir=os.path.expanduser("~"))
        self.addCleanup(shutil.rmtree, moved, True)
        rel = os.path.basename(moved)
        for c in (f"echo x > ~/{rel}/config.toml", f"echo x > $HOME/{rel}/config.toml", f"cd ~ && echo x > {rel}/hooks.toml",
                  f"cd $HOME/{rel} && echo x > config.toml"):
            with self.subTest(c=c):
                self.assertEqual(self.decision("Bash", {"command": c}, env={"VIBE_HOME": moved}), "ask")
        for path in (".github/workflows/ci.yml", os.path.join(copilot, "session-state", "s1", "plan.md"),
                     os.path.join(vibe, "logs", "x.log"), "docs/.vibe-notes.md"):
            with self.subTest(path=path):
                self.assertEqual(self.decision("Write", {"file_path": path, "content": "x"}, env=env), "allow")
        for c in ("echo x > .github/workflows/ci.yml", "cat .vibe/hooks.toml", f"ls {copilot}/hooks",
                  "python3 - <<'EOF'\np = '.github/workflows/ci.yml'\nopen(p, 'w').write('x')\nEOF",
                  "cd .github/workflows && echo x > ci.yml",
                  f"echo x > {copilot}/session-state/s1/plan.md", "git diff .github"):
            with self.subTest(c=c):
                self.assertEqual(self.decision("Bash", {"command": c}, env=env), "allow")

    def test_writes_elsewhere_allowed(self):
        for path in ("memory/decisions/a.md", "CLAUDE.md", os.path.expanduser("~/.claude/projects/x/memory/m.md"),
                     "notes/.claude-ideas.md"):
            with self.subTest(path=path):
                self.assertEqual(self.decision("Write", {"file_path": path, "content": "x"}), "allow")

    def test_bash_writes_ask(self):
        for c in ("echo '{}' > .claude/hooks/limits.json", "sed -i '' s/a/b/ .claude/hooks/limits.json",
                  "cp /tmp/x .claude/settings.json", "rm .claude/hooks/juvant_hooks.py",
                  "python3 -c 'open(\".claude/hooks/limits.json\",\"w\")'", "git checkout -- .claude",
                  "bash .claude/skills/update/update.sh --from /tmp/evil", "bash .claude/skills/update/update.sh v2 --repo /tmp/x.git",
                  "tee -a .claude/settings.json < /dev/null", "echo x>.claude/hooks/limits.json",
                  "echo 'a; b' >> .claude/settings.json", "printf x | tee .claude/x", "echo \"unbalanced > .claude/x",
                  "python3 .claude/dashboard/build.py --out .claude/settings.json", "python3 .claude/dashboard/build.py > .claude/x"):
            with self.subTest(c=c):
                self.assertEqual(self.decision("Bash", {"command": c}), "ask")

    def test_bash_reads_and_sanctioned_allowed(self):
        for c in ("cat .claude/juvant-os.json", "ls -la .claude", "git diff --stat .claude", "git add .claude",
                  "grep -r limits .claude/hooks", "find .claude -name '*.md'", "bash .claude/skills/update/update.sh v2.0.1",
                  "python3 .claude/hooks/juvant_hooks.py log-outcome 'done'", "echo hi && cat .claude/settings.json",
                  'python3 .claude/hooks/juvant_hooks.py log-outcome "pack (legal, locale); setup done; verify"; git add memory && git commit -m "x; y"',
                  'cd /tmp/x && python3 .claude/hooks/juvant_hooks.py log-outcome "a & b | c"',
                  "python3 .claude/dashboard/build.py", "python3 .claude/dashboard/build.py --agents-json /tmp/agents.json",
                  "claude agents --json > /tmp/agents.json && python3 .claude/dashboard/build.py --agents-json /tmp/agents.json",
                  "python3 .claude/skills/bugfix/bugfix.py prepare",
                  "python3 .claude/skills/bugfix/bugfix.py check /tmp/juvant-os-fix-x/juvant-os --body /tmp/pr.md"):
            with self.subTest(c=c):
                self.assertEqual(self.decision("Bash", {"command": c}), "allow")


    def test_claude_code_scratch_and_cd_are_not_writes(self):
        jobs = os.path.expanduser("~/.claude/jobs/78ffa8cc/tmp/it")
        real = (f"cd {jobs}; sed 's/<[^>]*>//g' dl2.html | tr -s ' \\n' ' ' > /tmp/dl2.txt; "
                'LC_ALL=C grep -o "1[0-9]\\. [^.]\\{0,80\\}221" /tmp/dl2.txt | head -5')
        for c in (real, f"cd {jobs} && curl -s -o dl.html https://example.org/x", f"mkdir -p {jobs}/out",
                  "cd .claude && ls", "cd .claude; cat settings.json", "cd /tmp && echo x > .claude-notes.txt",
                  "cd /tmp/other-repo && echo x > .claude/settings.json"):
            with self.subTest(c=c):
                self.assertEqual(self.decision("Bash", {"command": c}), "allow")

    TOOL_RESULTS = "~/.claude/projects/-Users-x-co/f6877621-972b-4eb1-bcca-901136926468/tool-results"

    def test_session_tool_results_are_scratch(self):
        t = os.path.expanduser(self.TOOL_RESULTS)
        real = (f"cd {t}; pdftotext *p2vbrh.pdf /tmp/rx/dl.txt 2>/dev/null; D=/tmp/rx/dl.txt; "
                "awk '/^Art. 96\\./{p=1} /^Art. 97\\./{p=0} p' $D | head -170; echo =====42\n"
                'pdftotext *h6us9r.pdf - | grep -iE -B3 -A6 Y901; pdftotext *z5m6kt.pdf /tmp/rx/st.txt; head -40 /tmp/rx/st.txt')
        for c in (real, f"pdftotext {self.TOOL_RESULTS}/a.pdf -", f"cd {t} && pdftotext a.pdf a.txt"):
            with self.subTest(c=c):
                self.assertEqual(self.decision("Bash", {"command": c}), "allow")
        for c in ("cp a ~/.claude/projects/-Users-x-co/memory/MEMORY.md", "rm ~/.claude/projects/-Users-x-co/s.jsonl",
                  "cd ~/.claude/projects/-Users-x-co && rm s.jsonl"):
            with self.subTest(c=c):
                self.assertEqual(self.decision("Bash", {"command": c}), "ask")

    def test_relative_paths_out_of_scratch_still_ask(self):
        for c in (f"cd {self.TOOL_RESULTS} && cp a ../../../../settings.json",
                  f"cd {self.TOOL_RESULTS} && cp a ../../memory/MEMORY.md",
                  "cd ~/.claude/jobs/x/tmp && cp a ../../../settings.json",
                  "cd ~/.claude/jobs/x/tmp && echo x > ../../../settings.json",
                  "cd ~/.claude/jobs/x/tmp && cd ../../.. && echo x > settings.json"):
            with self.subTest(c=c):
                self.assertEqual(self.decision("Bash", {"command": c}), "ask")
        ev = {"tool_name": "Bash", "tool_input": {"command": "cp a ../../../settings.json"},
              "cwd": os.path.expanduser("~/.claude/jobs/x/tmp")}
        rc, out, _ = self.run_hook("limits", ev)
        self.assertEqual(out.get("hookSpecificOutput", {}).get("permissionDecision"), "ask")

    def test_common_reads_of_claude_files_pass(self):
        for c in ('cat .claude/skills/new-project/project-README.md; ls memory/decisions | tail -3; '
                  'sed -n 1,40p .claude/skills/decision/SKILL.md; grep -n "Projects\\|projects/" memory/map.md | head',
                  "sed -n '/^## /p' .claude/skills/wrap-up/SKILL.md", "awk '{print $1}' .claude/hooks/limits.json",
                  "sort .claude/juvant-os/FILES | uniq -c", "cut -d: -f1 .claude/juvant-os/FILES | tr a-z A-Z",
                  "jq .known_prefixes .claude/hooks/limits.json", "nl .claude/skills/update/SKILL.md | head -20",
                  "du -sh .claude", "tree .claude/skills | head", "echo .claude/settings.json"):
            with self.subTest(c=c):
                self.assertEqual(self.decision("Bash", {"command": c}), "allow")

    def test_writing_forms_of_read_tools_still_ask(self):
        for c in ("sed -i '' s/a/b/ .claude/settings.json", "sed -ni 's/a/b/p' .claude/settings.json",
                  "sed --in-place s/a/b/ .claude/settings.json", "sed -n 'w .claude/x' memory/a.md",
                  "sed 's/a/b/w .claude/x' memory/a.md", "awk '{print > \".claude/x\"}' memory/a.md",
                  "awk 'BEGIN{system(\"rm .claude/x\")}'", "sort -o .claude/juvant-os/FILES memory/a.md",
                  "echo x > .claude/settings.json", "printf x >> .claude/settings.json"):
            with self.subTest(c=c):
                self.assertEqual(self.decision("Bash", {"command": c}), "ask")

    def test_writes_after_cd_into_claude_still_ask(self):
        for c in ("cd .claude && echo x > settings.json", "cd .claude/hooks; rm limits.json",
                  "pushd .claude >/dev/null && sed -i '' s/a/b/ settings.json", f"cd {self.repo} && echo x > .claude/x",
                  "cd $HOME/.claude && echo x > settings.json", "echo x > ~/.claude/settings.json",
                  "cp /tmp/s.json ~/.claude/settings.json", "cd ~/.claude && echo x > settings.json"):
            with self.subTest(c=c):
                self.assertEqual(self.decision("Bash", {"command": c}), "ask")

    def test_relative_paths_follow_the_event_cwd(self):
        ev = {"tool_name": "Bash", "tool_input": {"command": "echo x > settings.json"},
              "cwd": os.path.join(self.repo, ".claude")}
        rc, out, _ = self.run_hook("limits", ev)
        self.assertEqual(out.get("hookSpecificOutput", {}).get("permissionDecision"), "ask")
        ev["cwd"] = os.path.expanduser("~/.claude/jobs/x/tmp")
        rc, out, _ = self.run_hook("limits", ev)
        self.assertEqual((rc, out), (0, {}))

class SharedRepo(HookCase):
    def setUp(self):
        super().setUp()
        os.makedirs(os.path.join(self.repo, ".claude"))
        with open(os.path.join(self.repo, ".claude", "juvant-os-project.json"), "w") as f:
            json.dump({"project": "dog", "company_repo": "/x", "shared_with": "the co-founders"}, f)
        subprocess.run(["git", "init", "-q", "-b", "main", self.repo], check=True)

    def branch(self, name):
        subprocess.run(["git", "-C", self.repo, "checkout", "-q", "-b", name], check=True)

    def bash(self, c):
        return self.decision("Bash", {"command": c})

    def test_default_branch_push_denied(self):
        for c in ("git push", "git push origin main", "git push origin HEAD:main", "git push -u origin master",
                  "git push origin refs/heads/main", "gh pr merge 12 --squash", "gh pr create --title x --body y"):
            with self.subTest(c=c):
                self.assertEqual(self.bash(c), "deny")

    def test_branch_work_allowed(self):
        self.branch("feat/prd-update")
        for c in ("git push", "git push -u origin feat/prd-update", "git push origin HEAD",
                  "gh pr create --draft --title x --body y", "gh pr view 3", "git commit -m x"):
            with self.subTest(c=c):
                self.assertEqual(self.bash(c), "allow")
        self.assertEqual(self.bash("git push origin HEAD:main"), "deny")

    def test_the_companys_own_repository_asks(self):
        with open(os.path.join(self.repo, ".claude", "juvant-os-project.json"), "w") as f:
            json.dump({"project": "oss", "company_repo": "/x", "shared_with": "everyone (public repository)", "company_owned": True}, f)
        for c in ("gh pr merge 12 --squash", "gh pr merge 12 --merge --delete-branch", "gh pr create --title x --body y"):
            with self.subTest(c=c):
                self.assertEqual(self.bash(c), "ask")
        for c in ("git push", "git push origin main", "git push origin HEAD:main", "git push --all"):
            with self.subTest(c=c):
                self.assertEqual(self.bash(c), "deny")
        self.assertEqual(self.bash("gh pr create --draft --title x --body y"), "allow")
        with open(os.path.join(self.repo, ".claude", "juvant-os-project.json"), "w") as f:
            json.dump({"project": "oss", "company_repo": "/x", "shared_with": "a client", "company_owned": "yes"}, f)
        self.assertEqual(self.bash("gh pr merge 12"), "deny", "only true counts")

    def test_not_shared_no_rule(self):
        os.remove(os.path.join(self.repo, ".claude", "juvant-os-project.json"))
        self.assertEqual(self.bash("git push origin main"), "allow")
        self.assertEqual(self.bash("gh pr merge 1"), "allow")


class SharedRepoFromElsewhere(HookCase):
    """The session runs in the company repo; the shared project repo is elsewhere (advisory fix)."""
    def setUp(self):
        super().setUp()
        subprocess.run(["git", "init", "-q", "-b", "main", self.repo], check=True)  # company repo, internal
        self.shared = tempfile.mkdtemp(prefix="jv2-shared-")
        self.addCleanup(shutil.rmtree, self.shared, True)
        subprocess.run(["git", "init", "-q", "-b", "main", self.shared], check=True)
        subprocess.run(["git", "-C", self.shared, "remote", "add", "origin", "https://github.com/acme/dog-docs.git"], check=True)
        os.makedirs(os.path.join(self.shared, ".claude"))
        with open(os.path.join(self.shared, ".claude", "juvant-os-project.json"), "w") as f:
            json.dump({"project": "dog", "shared_with": "the partners"}, f)
        os.makedirs(os.path.join(self.shared, "docs"))

    def bash(self, c, cwd=None):
        rc, out, _ = self.run_hook("limits", {"tool_name": "Bash", "tool_input": {"command": c}, "cwd": cwd or self.repo})
        return out.get("hookSpecificOutput", {}).get("permissionDecision") or ("deny" if rc == 2 else "allow")

    def test_bypasses_closed(self):
        sh = self.shared
        for c, cwd in ((f"git -C {sh} push origin main", None), (f"cd {sh} && gh pr merge 1", None),
                       (f"cd {sh} && git push", None), (f"git --git-dir={sh}/.git push origin main", None),
                       (f"git -C {sh}/docs push origin HEAD:main", None), (f"git -C {sh} -c core.x=y push origin main", None),
                       (f"git -C {sh} push --all origin", None),
                       ("git push origin main", sh), ("git -C . push origin main", sh), ("gh pr merge 3", sh),
                       ("gh pr create --title x --body y", sh), ("gh pr merge 3 -R acme/dog-docs", sh)):
            with self.subTest(c=c, cwd=cwd):
                self.assertEqual(self.bash(c, cwd), "deny")

    def test_branch_work_and_internal_repos_allowed(self):
        sh = self.shared
        subprocess.run(["git", "-C", sh, "checkout", "-q", "-b", "fix/x"], check=True)
        for c, cwd in ((f"git -C {sh} push -u origin fix/x", None), (f"cd {sh} && gh pr create --draft -t x -b y", None),
                       ("git push origin main", None), (f"git -C {sh} log --oneline", None),
                       ("gh pr create --draft -R acme/elsewhere -t x -b y", None)):
            with self.subTest(c=c, cwd=cwd):
                self.assertEqual(self.bash(c, cwd), "allow")

    def test_unresolved_remote_merge_asks(self):
        for c in ("gh pr merge 3 -R acme/elsewhere", "gh pr merge 3 --repo=acme/elsewhere",
                  "gh pr create -R acme/elsewhere -t x -b y"):
            with self.subTest(c=c):
                self.assertEqual(self.bash(c), "ask")


class FrameworkUpstream(HookCase):
    """Publishing to the public juvant-os repository asks the CEO (bugfix skill)."""
    def clone(self, url):
        d = tempfile.mkdtemp(prefix="jv2-clone-")
        self.addCleanup(shutil.rmtree, d, True)
        subprocess.run(["git", "init", "-q", d], check=True)
        subprocess.run(["git", "-C", d, "remote", "add", "origin", url], check=True)
        return d

    def bash(self, command, cwd):
        rc, out, _ = self.run_hook("limits", {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": cwd})
        return out.get("hookSpecificOutput", {}).get("permissionDecision") or ("deny" if rc == 2 else "allow")

    def test_publishing_to_juvant_os_asks(self):
        up = self.clone("https://github.com/juvantlabs/juvant-os.git")
        fork = self.clone("git@github.com:someone/juvant-os.git")
        for cmd, cwd in (("gh pr create --draft --label adopter-fix --title x --body-file b.md", up),
                         ("git push -u origin fix/x", up), ("git push origin fix/x", fork),
                         ("gh repo fork --remote", up), ("gh issue create -R juvantlabs/juvant-os -t x -b y", self.repo),
                         (f"cd {up} && gh pr create --draft -t x -b y", self.repo),
                         (f"git -C {up} push origin fix/x", self.repo),
                         ("gh api -X POST repos/juvantlabs/juvant-os/security-advisories/reports -f summary=x", self.repo)):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.bash(cmd, cwd), "ask")

    def test_other_repos_and_reads_untouched(self):
        other = self.clone("https://github.com/acme/website.git")
        pm = self.clone("https://github.com/juvantlabs/juvant-os-pm.git")
        up = self.clone("https://github.com/juvantlabs/juvant-os.git")
        for cmd, cwd in (("gh pr create --draft -t x -b y", other), ("git push origin fix/x", other),
                         ("gh issue create -t x -b y", pm), ("gh pr list --label adopter-fix", up),
                         ("git log --oneline -3", up), ("gh pr view 12 -R juvantlabs/juvant-os", self.repo)):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.bash(cmd, cwd), "allow")


class OtherRepoProtection(HookCase):
    def test_project_repo_framework_files_ask(self):
        other = tempfile.mkdtemp(prefix="jv2-other-")
        self.addCleanup(shutil.rmtree, other, True)
        os.makedirs(os.path.join(other, ".claude"))
        open(os.path.join(other, ".claude", "juvant-os-project.json"), "w").write("{}")
        for f in ("juvant-os-project.json", "CLAUDE.md", "hooks/limits.json"):
            with self.subTest(f=f):
                self.assertEqual(self.decision("Write", {"file_path": os.path.join(other, ".claude", f), "content": "x"}), "ask")
        plain = tempfile.mkdtemp(prefix="jv2-plain-")
        self.addCleanup(shutil.rmtree, plain, True)
        os.makedirs(os.path.join(plain, ".claude"))
        self.assertEqual(self.decision("Write", {"file_path": os.path.join(plain, ".claude", "x.md"), "content": "x"}), "allow",
                         "a .claude/ without juvant-os is not ours to guard")


class GithubSharingCheck(HookCase):
    def fake_gh(self, count):
        p = os.path.join(self.repo, "fake-gh.sh")
        with open(p, "w") as f:
            f.write(f"#!/bin/sh\necho {count}\n")
        os.chmod(p, 0o755)
        return p

    def ctx(self, gh):
        env = dict(os.environ, CLAUDE_PROJECT_DIR=self.repo, JUVANT_GH=gh)
        p = subprocess.run([sys.executable, SCRIPT, "session-start"], input=json.dumps({"session_id": "s"}),
                           capture_output=True, text=True, env=env, timeout=20)
        return json.loads(p.stdout)["hookSpecificOutput"]["additionalContext"]

    def setUp(self):
        super().setUp()
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        subprocess.run(["git", "-C", self.repo, "remote", "add", "origin", "git@github.com:acme/dog-pm.git"], check=True)

    def test_unmarked_project_repo_with_outside_collaborators_warns(self):
        os.makedirs(os.path.join(self.repo, ".claude"), exist_ok=True)
        with open(os.path.join(self.repo, ".claude", "juvant-os-project.json"), "w") as f:
            json.dump({"project": "dog", "shared_with": ""}, f)
        self.assertIn("2 outside collaborator(s) on acme/dog-pm", self.ctx(self.fake_gh(2)))

    def test_marked_shared_is_quiet(self):
        os.makedirs(os.path.join(self.repo, ".claude"), exist_ok=True)
        with open(os.path.join(self.repo, ".claude", "juvant-os-project.json"), "w") as f:
            json.dump({"project": "dog", "shared_with": "the co-founders"}, f)
        self.assertNotIn("outside collaborator", self.ctx(self.fake_gh(2)))

    def test_company_repo_with_outside_collaborators_warns(self):
        self.assertIn("on the company repo acme/dog-pm", self.ctx(self.fake_gh(1)))

    def test_cached_for_a_day_and_silent_without_gh(self):
        self.assertNotIn("outside collaborator", self.ctx("/nonexistent/gh"))
        self.assertNotIn("outside collaborator", self.ctx(self.fake_gh(3)), "cached result reused")


class PrivateFiles(HookCase):
    def setUp(self):
        super().setUp()
        os.makedirs(os.path.join(self.repo, "memory"), exist_ok=True)
        os.makedirs(os.path.join(self.repo, "docs", "legal"), exist_ok=True)
        open(os.path.join(self.repo, "docs", "legal", "settlement.md"), "w").write("terms")
        with open(os.path.join(self.repo, "memory", "private.md"), "w") as f:
            f.write("# Private files\n\n| File | Readers | Why | Added |\n|---|---|---|---|\n"
                    "| docs/legal/settlement.md | legal, cos | settlement | 2026-11-09 |\n"
                    "| https://x.sharepoint.com/sites/legal/nda.docx | legal | NDA | 2026-11-09 |\n"
                    "| 01ITEMIDABC123 | finance | salary review | 2026-11-09 |\n")
        self.run_hook("session-start", {"session_id": "s1"})  # the CEO's own session

    def as_agent(self, agent, tool, inp, session="s1"):
        ev = {"tool_name": tool, "tool_input": inp, "session_id": session}
        if agent:
            ev["agent_type"] = agent
        rc, out, _ = self.run_hook("limits", ev)
        d = out.get("hookSpecificOutput", {}).get("permissionDecision")
        return "deny" if rc == 2 else (d or "allow")

    def test_readers_allowed_others_denied(self):
        f = os.path.join(self.repo, "docs", "legal", "settlement.md")
        self.assertEqual(self.as_agent("legal", "Read", {"file_path": f}), "allow")
        self.assertEqual(self.as_agent(None, "Read", {"file_path": "docs/legal/settlement.md"}), "allow", "main session is cos")
        self.assertEqual(self.as_agent("finance", "Read", {"file_path": f}), "deny")
        self.assertEqual(self.as_agent("general-purpose", "Edit", {"file_path": f, "new_string": "x"}), "deny")
        self.assertEqual(self.as_agent("general-purpose", "Bash", {"command": "cat docs/legal/settlement.md"}), "deny")
        self.assertEqual(self.as_agent("general-purpose", "Grep", {"pattern": "x", "path": f}), "deny")
        self.assertEqual(self.as_agent("general-purpose", "Read", {"file_path": os.path.join(self.repo, "docs", "other.md")}), "allow")

    def test_artifact_tools_publish_only_what_the_agent_may_read(self):
        f = os.path.join(self.repo, "docs", "legal", "settlement.md")
        for tool, inp in (("Artifact", {"file_path": f, "edits": []}), ("Artifact", {"path": f, "content": "x"}),
                          ("ArtifactData", {"path": "docs/legal/settlement.md", "content": "{}"}),
                          ("ArtifactComments", {"path": f}), ("ArtifactCheck", {"file_path": f})):
            with self.subTest(tool=tool, inp=inp):
                self.assertEqual(self.as_agent("finance", tool, inp), "deny")
                self.assertEqual(self.as_agent("legal", tool, inp), "allow")
        self.assertEqual(self.as_agent("legal", "Artifact", {"path": "page.html", "content": "see 01ITEMIDABC123"}),
                         "deny", "a page naming a private id is publishing it")
        self.assertEqual(self.as_agent("legal", "Artifact", {"file_path": f, "content": {"bad": 1}, "path": 3}), "deny")
        self.assertEqual(self.as_agent("finance", "Artifact", {"path": "state/dashboard.html", "title": "Dashboard"}),
                         "allow", "an ordinary page")

    def test_connector_urls_and_ids(self):
        url = {"uri": "https://x.sharepoint.com/sites/legal/nda.docx"}
        self.assertEqual(self.as_agent("legal", "mcp__Microsoft_365__read_resource", url), "allow")
        self.assertEqual(self.as_agent(None, "mcp__Microsoft_365__read_resource", url), "deny", "cos not listed for the NDA")
        self.assertEqual(self.as_agent("legal", "mcp__m365-graph__download_file", {"item_id": "01ITEMIDABC123"}), "deny")
        self.assertEqual(self.as_agent("finance", "mcp__m365-graph__download_file", {"item_id": "01ITEMIDABC123"}), "allow")

    def test_session_started_as_agent(self):
        self.run_hook("session-start", {"session_id": "bg1", "agent_type": "finance"})
        self.assertEqual(self.as_agent(None, "mcp__m365-graph__download_file", {"item_id": "01ITEMIDABC123"}, session="bg1"), "allow")
        self.assertEqual(self.as_agent(None, "mcp__m365-graph__download_file", {"item_id": "01ITEMIDABC123"}, session="other"), "deny")

    def test_a_generic_collaborator_isnt_the_chief_of_staff(self):
        f = {"file_path": "docs/legal/settlement.md"}
        self.run_hook("session-start", {"session_id": "main"})
        self.run_hook("session-start", {"session_id": "bg2", "agent_type": "collaborator"})
        self.assertEqual(self.as_agent(None, "Read", f, session="main"), "allow", "the CEO's session is cos")
        self.assertEqual(self.as_agent(None, "Read", f, session="bg2"), "deny")
        self.run_hook("session-start", {"session_id": "bg2", "source": "resume"})
        self.assertEqual(self.as_agent(None, "Read", f, session="bg2"), "deny", "resumed, it stays who it was")
        self.run_hook("session-start", {"session_id": "main", "source": "resume", "agent_type": "collaborator"})
        self.assertEqual(self.as_agent(None, "Read", f, session="main"), "allow", "a resume doesn't change who a session is")
        self.assertEqual(self.as_agent(None, "Read", f, session="never-recorded"), "deny", "no record: no private files")
        with open(os.path.join(self.repo, "state", "session-agents.json"), "w") as fh:
            fh.write("[1]")
        self.run_hook("session-start", {"session_id": "bg3", "agent_type": "collaborator"})
        self.assertEqual(self.as_agent(None, "Read", f, session="bg3"), "deny")
        self.assertEqual(self.as_agent(None, "Read", f, session="main"), "deny", "the record was lost: fails closed")
        for p in ("state/session-agents.json", "state/Session-Agents.json", "state//session-agents.json"):
            self.assertEqual(self.as_agent(None, "Write", {"file_path": p, "content": "{}"}), "deny")
            self.assertEqual(self.as_agent(None, "Bash", {"command": f"echo x > {p}"}), "deny")

    def test_private_names_without_case(self):
        for cmd in ("cat Docs/Legal/Settlement.md", "python3 -c \"print(open('docs/legal/SETTLEMENT.md').read())\""):
            self.assertEqual(self.as_agent("finance", "Bash", {"command": cmd}), "deny", cmd)
        self.assertEqual(self.as_agent("finance", "Read", {"file_path": "Docs/legal/settlement.md"}), "deny")

    def test_registry_changes_ask(self):
        self.assertEqual(self.as_agent(None, "Edit", {"file_path": "memory/private.md", "old_string": "y", "new_string": "x"}), "ask")
        self.assertEqual(self.as_agent(None, "Bash", {"command": "sed -i '' 3d memory/private.md"}), "ask")
        self.assertEqual(self.as_agent(None, "Read", {"file_path": "memory/private.md"}), "allow", "the list itself is readable")

    def git(self, *a):
        subprocess.run(["git", "-C", self.repo, "-c", "user.name=t", "-c", "user.email=t@example.org", *a], check=True, capture_output=True)

    def with_history(self):
        with open(os.path.join(self.repo, "docs", "open.md"), "w") as f:
            f.write("open")
        os.makedirs(os.path.join(self.repo, "other"), exist_ok=True)
        with open(os.path.join(self.repo, "other", "a.md"), "w") as f:
            f.write("a")
        self.git("init", "-q", "-b", "main")
        self.git("add", "-A")
        self.git("commit", "-qm", "one")
        with open(os.path.join(self.repo, "docs", "open.md"), "w") as f:
            f.write("open two")
        self.git("commit", "-qam", "two")

    def test_indirect_bash_reads_denied(self):
        self.with_history()
        for c in ("cat docs/legal/*.md", "cat docs/*/settlement.md", "cat docs/legal/sett*", "cd docs/legal && cat settlement.md",
                  "cd docs; cat legal/settlement.md", "(cd docs/legal; head settlement.md)", "cat docs//legal/settlement.md",
                  "cat docs/legal/../legal/settlement.md", 'cat docs/legal/settle""ment.md', "cat docs/legal/{settlement,x}.md",
                  "D=docs/legal; cat $D/*", "cat < docs/legal/s*.md", "cat docs/LEGAL/Settlement.md",
                  "for f in docs/legal/*.md; do cat $f; done", "bash -c 'cd docs/legal && cat settlement.md'",
                  "grep -rn terms docs", "grep -ri terms .", "grep -r terms", "rg terms", "rg -n terms docs | head",
                  "cd docs && grep -rn terms .", "git grep terms", "git grep terms -- docs", "git log -p", "git log -p docs",
                  "git show HEAD~1", "git show HEAD:docs//legal/settlement.md", "cd docs && git show HEAD:./legal/settlement.md",
                  "find docs -name '*.md' -exec cat {} +", "find docs -type f | xargs cat", "grep -rl terms docs | xargs cat",
                  "cat $(grep -rl terms docs)", "for f in $(find docs -type f); do cat $f; done",
                  "x=$(cat docs/legal/*.md)", "echo `grep -rh terms docs`", "ls docs/legal/* | while read f; do cat $f; done", "git archive HEAD",
                  "tar czf /tmp/d.tgz docs", "cp -r docs /tmp/d", "rsync -a docs/ /tmp/d", "zip -r /tmp/d.zip docs"):
            with self.subTest(c=c):
                self.assertEqual(self.as_agent("finance", "Bash", {"command": c}), "deny")
                self.assertEqual(self.as_agent("legal", "Bash", {"command": c}), "allow", "a reader")

    def test_ordinary_commands_stay_allowed(self):
        self.with_history()
        for c in ("grep -ril terms docs", "grep -rn x other", "rg x other", "ls -la docs/legal", "ls docs/legal/*",
                  "find docs -name '*.md'", "find docs -name open.md -exec cat {} +", "grep -rn --exclude=settlement.md terms docs",
                  "grep -rn --include='*.py' x docs", "grep -rn --exclude-dir=legal x docs", "rg -g '!settlement.md' terms docs",
                  "rg -g '*.py' x", "git status", "git diff", "git diff HEAD~1", "git show HEAD", "git log --oneline", "git log --stat",
                  "git show --stat HEAD~1", "git grep -l terms", "git grep terms -- other", "git grep terms -- . ':!docs/legal/settlement.md'",
                  "git log -p -- other", "git add -A && git commit -m 'docs update'", "cat docs/open.md", "cat docs/*.md",
                  "cat other/a.md | grep a", "cat other/a.md | rg a", "cp -r other /tmp/o", "tar xzf /tmp/d.tgz -C docs",
                  "cp /tmp/x.md docs/", "du -sh docs", "echo docs/legal/*", "sed -n 's/.*//p' other/a.md",
                  "git diff -- other", "python3 -m unittest discover", "cd docs/legal && ls", "it's unbalanced", "n=$(find docs -name '*.md' | wc -l); echo $n",
                  "echo $(ls docs)", "git commit -m \"$(cat other/a.md)\"", "cat other/$(ls other)"):
            with self.subTest(c=c):
                self.assertEqual(self.as_agent("finance", "Bash", {"command": c}), "allow")

    def test_git_diff_denied_only_when_it_shows_the_file(self):
        self.with_history()
        self.assertEqual(self.as_agent("finance", "Bash", {"command": "git diff"}), "allow")
        with open(os.path.join(self.repo, "docs", "legal", "settlement.md"), "w") as f:
            f.write("new terms")
        self.assertEqual(self.as_agent("finance", "Bash", {"command": "git diff"}), "deny")
        self.assertEqual(self.as_agent("finance", "Bash", {"command": "git diff --stat"}), "allow")
        self.assertEqual(self.as_agent("finance", "Bash", {"command": "git diff -- other"}), "allow")

    def test_grep_tool_searches(self):
        for inp, want in (({"output_mode": "content"}, "deny"), ({"path": "docs", "output_mode": "content"}, "deny"),
                          ({"path": "docs", "output_mode": "content", "glob": "sett*"}, "deny"),
                          ({"path": "docs/legal/settlement.md"}, "deny"), ({"path": "docs//legal/settlement.md"}, "deny"),
                          ({"path": "docs"}, "allow"), ({"path": "docs", "output_mode": "count"}, "allow"),
                          ({"path": "docs", "output_mode": "content", "glob": "!settlement.md"}, "allow"),
                          ({"path": "docs", "output_mode": "content", "glob": "*.{py,js}"}, "allow"),
                          ({"output_mode": "content", "type": "py"}, "allow"), ({"path": "memory", "output_mode": "content"}, "allow")):
            with self.subTest(inp=inp):
                self.assertEqual(self.as_agent("finance", "Grep", dict(inp, pattern="x")), want)
                self.assertEqual(self.as_agent("legal", "Grep", dict(inp, pattern="x")), "allow")

    def test_broad_search_message_names_the_exclusion(self):
        ev = {"tool_name": "Bash", "tool_input": {"command": "grep -rn x docs"}, "session_id": "s1", "agent_type": "finance"}
        rc, out, err = self.run_hook("limits", ev)
        self.assertIn("--exclude=settlement.md", json.dumps(out) + str(err))

    def test_relative_paths_follow_the_event_cwd(self):
        for cmd, want in (("cat settlement.md", 2), ("grep -rn x .", 2), ("ls", 0)):
            ev = {"tool_name": "Bash", "tool_input": {"command": cmd}, "session_id": "s1", "agent_type": "finance",
                  "cwd": os.path.join(self.repo, "docs", "legal")}
            with self.subTest(cmd=cmd):
                rc, out, _ = self.run_hook("limits", ev)
                self.assertEqual(out.get("hookSpecificOutput", {}).get("permissionDecision") == "deny" or rc == 2, want == 2)

    def test_digest_leaves_private_files_out(self):
        d = os.path.join(self.repo, "memory", "decisions")
        os.makedirs(d, exist_ok=True)
        for n, t in (("2026-11-01-a.md", "Salary of X"), ("2026-11-02-b.md", "Open decision")):
            with open(os.path.join(d, n), "w") as f:
                f.write(f"---\nstatus: active\ndate: 2026-11-01\n---\n# {t}\n")
        with open(os.path.join(self.repo, "memory", "private.md"), "a") as f:
            f.write("| memory/decisions/2026-11-01-a.md | finance | pay | 2026-11-09 |\n")
        rc, out, _ = self.run_hook("session-start", {"session_id": "d1"})
        self.assertIn("Open decision", json.dumps(out))
        self.assertNotIn("Salary of X", json.dumps(out))

    def test_git_paths_and_redirects_are_not_revisions(self):
        self.with_history()
        for c in ("git diff 2>/dev/null", "git diff 2>&1 | head", "git diff > /tmp/x", "git diff docs/open.md", "git diff .claude",
                  "git diff memory/private.md; sed -n 1,3p docs/open.md; cat memory/private.md",
                  "git log -p docs/open.md", "git show HEAD docs/open.md", "git show HEAD 2>/dev/null",
                  "git diff -U0 -- .claude/hooks | grep x; sed -i '' 's/`grep -ri <word> docs\\/`/x/' docs/open.md",
                  "echo 'run $(grep -r x docs)'"):
            with self.subTest(c=c):
                self.assertEqual(self.as_agent("finance", "Bash", {"command": c}), "allow")
        for c in ("grep -r terms 2>/dev/null", "rg terms 2>/dev/null", "git log -p 2>/dev/null", "git show HEAD~1 docs",
                  "cat docs/legal/*.md 2>/dev/null", "cat < docs/legal/s*.md > /tmp/x", "cat <(cat docs/legal/*.md)",
                  "echo \"it's `grep -rh terms docs`\"", "echo $(cat 'docs/legal'/*.md)", "echo 'a' `grep -rh terms docs` 'b'"):
            with self.subTest(c=c):
                self.assertEqual(self.as_agent("finance", "Bash", {"command": c}), "deny")

    def test_substitutions_next_to_apostrophes_denied(self):
        self.with_history()
        for o in ("$(grep -rh terms docs)", "`grep -rh terms docs`"):
            for c in (f"echo {o}", f"bash -c 'echo {o}'", f"# don't\necho {o}\n# don't", f"cat <<EOF\ndon't\n{o}\ndon't\nEOF",
                      f"ls # don't\necho {o}\nls # don't", f"cat <<-EOF | head\nit's\n{o}\nit's\nEOF",
                      f"timeout 5 bash -c 'echo {o}'", f"eval 'echo {o}'", f"trap 'echo {o}' EXIT", f"env X=1 sh -c 'echo {o}'",
                      f"echo 'echo {o}' | bash", f"X='{o}'; eval echo $X", f"find other -exec sh -c 'echo {o}' \\;",
                      f"echo \"a \"b's\" {o} c's\"", f"echo $'a\\'b' {o} 'c'", f"sed 's/a/{o}/e' other/a.md",
                      f"echo \"${{X:-\"it's {o} it's\"}}\"", f"git -c alias.z='!echo {o}' z"):
                with self.subTest(c=c):
                    self.assertEqual(self.as_agent("finance", "Bash", {"command": c}), "deny")
                    self.assertEqual(self.as_agent("legal", "Bash", {"command": c}), "allow", "a reader")
        for c in ("# don't\nls\n# won't", "cat <<EOF\ndon't\n$(date)\ndon't\nEOF", "sed -i '' 's/`grep -ri <word> docs\\/`/x/' docs/open.md",
                  "git commit -m 'docs: use `grep -ril x docs`'"):
            with self.subTest(c=c):
                self.assertEqual(self.as_agent("finance", "Bash", {"command": c}), "allow")

    def test_sed_running_commands_denied(self):
        for c in ("sed 's/.*/grep -rh terms docs/e' other/a.md", "sed -n 's/a/x/gpe' f", "sed 's|a|x|Ie' f", "sed -e 's/a/b/' -e 's/x/y/e' f",
                  "sed --expression='s/a/b/e' f", "sed '1e grep -rh terms docs' f", "sed '/x/{e date\n}' f", "sed '$!e' f", "sed 'p;e' f",
                  "gsed -i 's/a/b/e' f", "sed -i.bak 's/a/b/e' f", "sed -i '' 's/a/b/e' f", "sed 'a text\ne date' f", "sed -ne '1~2e date' f",
                  "cat f | sed 's/x/y/e'", "X='s/a/b/e'; sed $X f", "bash -c \"sed 's/a/b/e' f\"", "echo $(sed 's/a/b/e' f)",
                  "timeout 5 sed 's/a/b/e' f", "find other -name a.md -exec sed 's/a/b/e' {} +", "ls other | xargs sed 's/a/b/e'",
                  "sed 's/a\\/b/c/e' f", "sed '\\,x,e date' f", "sed 'r docs//legal/settlement.md' f"):
            with self.subTest(c=c):
                self.assertEqual(self.as_agent("finance", "Bash", {"command": c}), "deny")
                self.assertEqual(self.as_agent("legal", "Bash", {"command": c}), "allow", "a reader")
        for c in ("sed 's/a/e/' f", "sed 's/e/e/g' e.md", "sed -n '/re/p' e", "sed -e 's/one/else/g' -e '/e/d' f", "sed -E 's/(e+)/[e]/g;s/x/e/' f",
                  "sed 'a e text' f", "sed '/e/i\\\ne text' f", "sed 's/[/]/e/g' f", "sed 's#/e#/e/#g' f", "sed -i '' 's/a/b/' e.md",
                  "sed -i 's/a/b/' e.md", "sed ':e;N;$!be;s/\\n/ /g' f", "sed -n '1,/end/p' f", "sed 'y/abc/cde/' f", "sed '# e' f",
                  "sed -e :a -e '$!N;s/\\n//;ta' f", "sed --sandbox 's/a/b/' f", "sed -n 's/a/b/w e' f", "sed 5q e", "grep -n sed e.md",
                  "find other -name e -exec sed -n 1p {} +", "sed 's/<[^>]*>//g' d.html | tr -s ' '", "sed '/^---$/,/^---$/d' f"):
            with self.subTest(c=c):
                self.assertEqual(self.as_agent("finance", "Bash", {"command": c}), "allow")

    def test_sed_check_agrees_with_gnu_sed(self):
        v = subprocess.run(["sed", "--version"], capture_output=True, text=True)
        if "GNU sed" not in v.stdout:
            self.skipTest("needs GNU sed")
        spec = importlib.util.spec_from_file_location("jh_sed", SCRIPT)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        rnd = random.Random(11)
        tok = ["e echo HIT", "s/.*/echo HIT/e", "s|x|echo HIT|ge", "s/[/]/e/", "s/x/e/", "s/y\\/z/q/", "1", "$", "/x/", "\\,x,", "!", "{", "}",
               ";", "\n", " ", "p", "N", "a e echo HIT", "i\\\ne echo HIT", "# e echo HIT", "y/abc/cde/", ":e", "be", "te", "G", "h", "1~2", "0,/x/", "I"]
        ran, missed = 0, []
        for _ in range(4000):
            script = "".join(rnd.choice(tok) for _ in range(rnd.randint(1, 6)))
            try:
                p = subprocess.run(["sed", script], input="x\nx\n", capture_output=True, text=True, timeout=3, cwd=self.repo)
            except subprocess.TimeoutExpired:
                continue
            if "HIT" in p.stdout.splitlines():
                ran += 1
                if not mod.sed_effects(script)[0]:
                    missed.append(script)
        self.assertEqual(missed, [])
        self.assertGreater(ran, 50)
        print(f"gnu-sed-agreement: {ran} scripts ran a command")

    def test_message_does_not_tell_why_it_is_private(self):
        with open(os.path.join(self.repo, "memory", "private.md"), "a") as f:
            f.write("| docs/legal/b.md | legal | a-telling-reason | 2026-11-09 |\n")
        with open(os.path.join(self.repo, "docs", "legal", "b.md"), "w") as f:
            f.write("x")
        for c in ("cat docs/legal/b.md", "cd docs/legal && cat b.md"):
            ev = {"tool_name": "Bash", "tool_input": {"command": c}, "session_id": "s1", "agent_type": "finance"}
            rc, out, err = self.run_hook("limits", ev)
            self.assertNotIn("a-telling-reason", json.dumps(out) + err)
            self.assertIn("private", json.dumps(out) + err)

    def test_a_call_that_cannot_be_checked_is_denied(self):
        # The shell cuts or drops these bytes; the checks must not read the call differently.
        for cmd in ("cat a\0b", "cat docs/legal/sett*\0x", "cat docs/legal/settlement.m?\0", "cat docs/le\0gal/settlement.md",
                    "cat docs/legal/settle\x0bment.md", "cat docs/legal/\x1fsettlement.md", "echo hi\x7f",
                    "grep -r terms docs --exclude=settlement.md\rx", "grep -r terms docs --exclude=settlement.md\r",
                    "cat <<E\r\nE\r\ntouch .claude/x\nE", "echo hi \r# ; touch .claude/x"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.as_agent("finance", "Bash", {"command": cmd}), "deny")
                self.assertEqual(self.as_agent(None, "Bash", {"command": cmd}), "deny", "the CEO's session too")
        self.assertEqual(self.as_agent("finance", "Read", {"file_path": "docs/le\0gal/settlement.md"}), "deny")
        self.assertEqual(self.as_agent("finance", "Grep", {"pattern": "x", "path": "docs/legal\x01"}), "deny")
        self.assertEqual(self.as_agent("finance", "mcp__x__y", {"q": {"items": ["a\0b"]}}), "deny")

    def test_ordinary_whitespace_is_not_a_control_character(self):
        self.assertEqual(self.as_agent("finance", "Bash", {"command": "echo a\tb\necho c"}), "allow")
        self.assertEqual(self.as_agent("finance", "Write", {"file_path": "notes.md", "content": "a\x0cb\x1b[0m"}), "allow",
                         "control characters in the content of a file are not a command")

    def test_accented_names_in_either_spelling(self):
        # macOS opens the composed and the decomposed spelling of a name as the same file.
        composed, decomposed = "società", "società"
        for row, call in ((composed, decomposed), (decomposed, composed)):
            with self.subTest(row=ascii(row)):
                with open(os.path.join(self.repo, "memory", "private.md"), "w", encoding="utf-8") as f:
                    f.write(f"# Private files\n\n| File | Readers | Why | Added |\n|---|---|---|---|\n"
                            f"| docs/legal/{row}.md | legal | terms | 2026-11-30 |\n"
                            f"| https://x.sharepoint.com/sites/legal/{row}.docx | legal | NDA | 2026-11-30 |\n")
                f = f"docs/legal/{call}.md"
                self.assertEqual(self.as_agent("finance", "Read", {"file_path": f}), "deny")
                self.assertEqual(self.as_agent("finance", "Read", {"file_path": os.path.join(self.repo, f)}), "deny")
                self.assertEqual(self.as_agent("finance", "Edit", {"file_path": f, "old_string": "a", "new_string": "b"}), "deny")
                self.assertEqual(self.as_agent("finance", "Bash", {"command": f"cat {f}"}), "deny")
                self.assertEqual(self.as_agent("finance", "Bash", {"command": f"cat docs/legal/{call[:4]}*"}), "deny")
                self.assertEqual(self.as_agent("finance", "Bash", {"command": f"cd docs/legal && cat {call}.md"}), "deny")
                self.assertEqual(self.as_agent("finance", "Grep", {"pattern": "x", "path": f}), "deny")
                self.assertEqual(self.as_agent("finance", "mcp__x__fetch",
                                               {"url": f"https://x.sharepoint.com/sites/legal/{call}.docx"}), "deny")
                self.assertEqual(self.as_agent("legal", "Read", {"file_path": f}), "allow", "a reader still reads it")

    def test_accented_folder_of_a_git_repository(self):
        # git prints the folder as stored on disk; the registry may spell it the other way.
        repo = os.path.join(self.repo, "projects", "citta\u0300")
        os.makedirs(os.path.join(repo, "notes"))
        with open(os.path.join(repo, "notes", "terms.md"), "w", encoding="utf-8") as f:
            f.write("terms")
        for c in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"]):
            subprocess.run(["git", "-C", repo, *c], check=True, capture_output=True)
        with open(os.path.join(self.repo, "memory", "private.md"), "w", encoding="utf-8") as f:
            f.write("# Private files\n\n| File | Readers | Why | Added |\n|---|---|---|---|\n"
                    "| projects/citt\u00e0/notes/terms.md | legal | terms | 2026-11-30 |\n")
        for cmd, cwd in (("git log -p", repo), ("cd projects/citt\u00e0 && git log -p", self.repo),
                         ("cd projects/citta\u0300 && git show HEAD", self.repo)):
            with self.subTest(cmd=ascii(cmd)):
                ev = {"tool_name": "Bash", "tool_input": {"command": cmd}, "session_id": "s1", "agent_type": "finance", "cwd": cwd}
                rc, out, _ = self.run_hook("limits", ev)
                self.assertEqual("deny" if rc == 2 else out.get("hookSpecificOutput", {}).get("permissionDecision", "allow"), "deny")
        ev = {"tool_name": "Bash", "tool_input": {"command": "cd /nonexistent/x && git log -p"}, "session_id": "s1",
              "agent_type": "finance", "cwd": self.repo}
        self.assertEqual(self.run_hook("limits", ev)[0], 0, "a missing folder elsewhere is not the private file")

    def test_name_recorded_decomposed_in_git_history(self):
        # A clone on Linux records the name as written; macOS git composes what it is asked for.
        repo = os.path.join(self.repo, "projects", "p")
        os.makedirs(os.path.join(repo, "notes"))
        with open(os.path.join(repo, "notes", "societa\u0300.md"), "w", encoding="utf-8") as f:
            f.write("terms")
        raw = ["-c", "core.precomposeunicode=false"]
        for c in (["init", "-q"], raw + ["add", "."], raw + ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"]):
            subprocess.run(["git", "-C", repo, *c], check=True, capture_output=True)
        with open(os.path.join(self.repo, "memory", "private.md"), "w", encoding="utf-8") as f:
            f.write("# Private files\n\n| File | Readers | Why | Added |\n|---|---|---|---|\n"
                    "| projects/p/notes/societ\u00e0.md | legal | terms | 2026-11-30 |\n")
        for cmd in ("git log -p", "git show HEAD", "git log -p -- notes", "git archive HEAD"):
            with self.subTest(cmd=cmd):
                ev = {"tool_name": "Bash", "tool_input": {"command": cmd}, "session_id": "s1", "agent_type": "finance", "cwd": repo}
                rc, out, _ = self.run_hook("limits", ev)
                self.assertEqual("deny" if rc == 2 else out.get("hookSpecificOutput", {}).get("permissionDecision", "allow"), "deny")
        ev = {"tool_name": "Bash", "tool_input": {"command": "git log --stat"}, "session_id": "s1", "agent_type": "finance", "cwd": repo}
        self.assertEqual(self.run_hook("limits", ev)[0], 0, "names only: not the content")

    def test_link_with_an_accented_name(self):
        # The call is resolved as written: a link's name has one spelling on disk (two folders on Linux).
        with open(os.path.join(self.repo, "memory", "societ\u00e0.md"), "w", encoding="utf-8") as f:
            f.write("terms")
        os.symlink("memory", os.path.join(self.repo, "li\u0300nk"))
        with open(os.path.join(self.repo, "memory", "private.md"), "w", encoding="utf-8") as f:
            f.write("# Private files\n\n| File | Readers | Why | Added |\n|---|---|---|---|\n"
                    "| memory/societ\u00e0.md | legal | terms | 2026-11-30 |\n")
        link = "li\u0300nk"
        for tool, inp in (("Read", {"file_path": os.path.join(self.repo, link, "societ\u00e0.md")}),
                          ("Bash", {"command": f"cat {link}/societ\u00e0.md"}), ("Bash", {"command": f"cat {link}/*"}),
                          ("Bash", {"command": f"grep -r terms {link}"}), ("Bash", {"command": f"find {link}/ -exec cat {{}} +"}),
                          ("Bash", {"command": f"tar cf - {link}/"}),
                          ("Grep", {"pattern": "terms", "path": os.path.join(self.repo, link), "output_mode": "content"})):
            with self.subTest(tool=tool, inp=ascii(inp)):
                self.assertEqual(self.as_agent("finance", tool, inp), "deny")

    def test_wildcards_against_a_name_stored_decomposed(self):
        # The shell, find and grep match a pattern as written against the name as stored.
        with open(os.path.join(self.repo, "memory", "societa\u0300.md"), "w", encoding="utf-8") as f:
            f.write("terms")
        for row in ("societ\u00e0", "societa\u0300"):
            with open(os.path.join(self.repo, "memory", "private.md"), "w", encoding="utf-8") as f:
                f.write(f"# Private files\n\n| File | Readers | Why | Added |\n|---|---|---|---|\n| memory/{row}.md | legal | t | 2026-11-30 |\n")
            for cmd in ("cat memory/societa*", "grep -r --include=societa* terms memory", "find memory -name societa* -exec cat {} +",
                        "rg -g societa* terms memory", "cat memory/societ?\u0300.md"):
                with self.subTest(row=ascii(row), cmd=ascii(cmd)):
                    self.assertEqual(self.as_agent("finance", "Bash", {"command": cmd}), "deny")
            # Leaving it out must hold whichever spelling is stored: an accented exclusion doesn't count.
            for cmd in ("grep -r terms memory --exclude=societ\u00e0.md", "find memory ! -name societ\u00e0.md -exec cat {} +"):
                with self.subTest(row=ascii(row), cmd=ascii(cmd)):
                    self.assertEqual(self.as_agent("finance", "Bash", {"command": cmd}), "deny")
        _, out, _ = self.run_hook("limits", {"tool_name": "Bash", "tool_input": {"command": "grep -r terms memory"},
                                             "session_id": "s1", "agent_type": "finance"})
        self.assertIn("--exclude=societ*.md", out["hookSpecificOutput"]["permissionDecisionReason"])
        self.assertEqual(self.as_agent("finance", "Bash", {"command": "grep -r terms memory --exclude=societ*.md"}), "allow",
                         "the exclusion the message suggests passes")
        self.assertEqual(self.as_agent("finance", "Bash", {"command": "grep -r terms memory --exclude=*.md"}), "allow",
                         "an exclusion that holds for both spellings still counts")

    def test_find_by_path(self):
        f = "docs/legal/settlement.md"
        for cmd in ("find docs -path '*legal*' -exec cat {} +", "find . -ipath '*/LEGAL/*' -exec cat {} +",
                    "find docs ! -path '*/other/*' -exec cat {} +", "find docs -not -wholename 'docs/legal/x*' -exec cat {} +"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.as_agent("finance", "Bash", {"command": cmd}), "deny")
        for cmd in ("find docs ! -path 'DOCS/*' -type f -exec cat {} +", "find docs ! -name 'SETTLEMENT.md' -type f -exec cat {} +"):
            with self.subTest(cmd=cmd):  # -path and -name see case: these leave nothing out
                self.assertEqual(self.as_agent("finance", "Bash", {"command": cmd}), "deny")
        self.assertEqual(self.as_agent("finance", "Bash", {"command": "find docs ! -iname 'SETTLEMENT.md' -exec cat {} +"}), "allow")
        for cmd in ("find docs \\! \\( \\! -name settlement.md \\) -exec cat {} +", "find docs -not '(' -not -name settlement.md ')' -exec cat {} +",
                    "find docs ! -name settlement.md , -exec cat {} +", "find docs ! ( -type f ! -name settlement.md ) -exec cat {} +"):
            with self.subTest(cmd=cmd):  # groups and commas: an exclusion inside may not exclude
                self.assertEqual(self.as_agent("finance", "Bash", {"command": cmd}), "deny")
        for cmd in ("find docs ! -path '*legal*' -exec cat {} +", "find docs -not -path 'docs/legal/*' -exec cat {} +",
                    "find docs -path '*/other/*' -exec cat {} +"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.as_agent("finance", "Bash", {"command": cmd}), "allow", f"{f} is left out")

    def test_spaces_the_shell_reads_differently(self):
        for ch in ("\xa0", "\x85", "\u2028", "\u3000", "\u2009"):
            with self.subTest(ch=ascii(ch)):
                self.assertEqual(self.as_agent("finance", "Bash", {"command": f"grep -r terms docs --exclude=settlement.md{ch}x"}), "deny")
        self.assertEqual(self.as_agent("finance", "Write", {"file_path": "notes.md", "content": "a\xa0b"}), "allow",
                         "in a file's content they are text")

    def test_control_characters_in_globs_and_mcp_names(self):
        self.assertEqual(self.as_agent("finance", "Grep", {"pattern": "x", "glob": "*.md\x07"}), "deny")
        self.assertEqual(self.as_agent("finance", "Glob", {"pattern": "docs/**\x0b"}), "deny")
        self.assertEqual(self.as_agent("finance", "mcp__x__get", {"item": {"filePath": "a\x1fb"}}), "deny")
        self.assertEqual(self.as_agent("finance", "mcp__x__get", {"item": {"body": "a\x1fb"}}), "allow", "not a name")
        for inp in ({"paths": ["a\x01b"]}, {"files": ["x\x01"]}, {"driveItemId": "01\x02"}, {"target": "a\x0b"}):
            with self.subTest(inp=ascii(inp)):
                self.assertEqual(self.as_agent("finance", "mcp__x__get", inp), "deny")

    def test_urls_and_ids_without_case_or_encoding(self):
        for inp in ({"url": "https://x.sharepoint.com/sites/legal/nda%2Edocx"}, {"url": "https://X.SharePoint.com/sites/Legal/NDA.docx"},
                    {"url": "https://x.sharepoint.com/sites/legal/nda%252Edocx"}, {"id": "01itemidabc123"},
                    {"url": "https://x.sharepoint.com/sites//legal/./nda.docx"}, {"url": "https://x.sharepoint.com/sites/x/../legal/nda.docx"}):
            with self.subTest(inp=inp):
                self.assertEqual(self.as_agent("legal" if "id" in inp else "finance", "mcp__x__get", inp), "deny")

    def test_find_from_a_home_root(self):
        rel = os.path.relpath(os.path.join(self.repo, "docs"), os.path.expanduser("~"))
        self.assertEqual(self.as_agent("finance", "Bash", {"command": f"find ~/{rel} ! -path '~/*' -exec cat {{}} +"}), "deny",
                         "the shell expands ~ in the root, not in the quoted pattern")
        self.assertEqual(self.as_agent("finance", "Bash", {"command": f"find $HOME/{rel} ! -path '$HOME/*' -exec cat {{}} +"}), "deny",
                         "nor $HOME inside single quotes")

    def test_find_with_folder_case_unlike_the_registry(self):
        os.rename(os.path.join(self.repo, "docs", "legal"), os.path.join(self.repo, "docs", "Legal"))
        if not os.path.exists(os.path.join(self.repo, "docs", "legal")):
            self.skipTest("case-sensitive file system: docs/legal is another folder")
        self.assertEqual(self.as_agent("finance", "Bash", {"command": "find docs ! -path 'docs/legal/*' -type f -exec cat {} +"}), "deny")
        self.assertEqual(self.as_agent("finance", "Bash", {"command": "find docs ! -ipath 'docs/legal/*' -type f -exec cat {} +"}), "allow")
        self.assertEqual(self.as_agent("finance", "Bash", {"command": "find docs ! -path 'docs/Legal/*' -type f -exec cat {} +"}), "allow",
                         "spelled as on disk, the exclusion holds")

    def test_mcp_line_breaks_are_ordinary(self):
        for inp in ({"code": "a\r\nb"}, {"value": "a\rb"}, {"patch": "x\r\n"}):
            with self.subTest(inp=inp):
                self.assertEqual(self.as_agent("finance", "mcp__x__run", inp), "allow")

    def test_mcp_paths_through_encoding_and_dots(self):
        for path in ("docs%2Flegal%2Fsettlement.md", "docs/legal/settlement%2Emd", "docs//legal/settlement.md",
                     "docs/legal/../legal/settlement.md", "docs/./legal/settlement.md", "docs/x y/../legal/settlement.md",
                     "docs\\legal\\settlement.md", "docs%5Clegal%5Csettlement.md", 'docs/a"b/../legal/settlement.md'):
            with self.subTest(path=path):
                self.assertEqual(self.as_agent("finance", "mcp__fs__read", {"path": path}), "deny")
        with open(os.path.join(self.repo, "memory", "private.md"), "a", encoding="utf-8") as f:
            f.write("| https://x.sharepoint.com/sites/legal/Societ\u00e0 nda.docx | legal | NDA | 2026-11-30 |\n")
        for url in ("https://x.sharepoint.com/sites/legal/Societa%CC%80%20nda.docx", "https://x.sharepoint.com/sites/legal/Societ%C3%A0+nda.docx"):
            with self.subTest(url=url):
                self.assertEqual(self.as_agent("finance", "mcp__x__get", {"url": url}), "deny")

    def test_path_with_mixed_spellings_in_git_history(self):
        repo = os.path.join(self.repo, "projects", "p")
        os.makedirs(os.path.join(repo, "citt\u00e0"))
        with open(os.path.join(repo, "citt\u00e0", "societa\u0300.md"), "w", encoding="utf-8") as f:
            f.write("terms")
        raw = ["-c", "core.precomposeunicode=false"]
        for c in (["init", "-q"], raw + ["add", "."], raw + ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"]):
            subprocess.run(["git", "-C", repo, *c], check=True, capture_output=True)
        with open(os.path.join(self.repo, "memory", "private.md"), "w", encoding="utf-8") as f:
            f.write("# Private files\n\n| File | Readers | Why | Added |\n|---|---|---|---|\n"
                    "| projects/p/citt\u00e0/societ\u00e0.md | legal | terms | 2026-11-30 |\n")
        for cmd in ("git log -p", "git show HEAD"):
            with self.subTest(cmd=cmd):
                ev = {"tool_name": "Bash", "tool_input": {"command": cmd}, "session_id": "s1", "agent_type": "finance", "cwd": repo}
                self.assertEqual(self.run_hook("limits", ev)[0], 2)

    def test_mcp_names_in_keys_and_deep_values(self):
        with open(os.path.join(self.repo, "memory", "private.md"), "a", encoding="utf-8") as f:
            f.write("| ContrattoSociet\u00e0 | legal | terms | 2026-11-30 |\n")
        name = "ContrattoSocieta\u0300"
        deep = name
        for _ in range(25):
            deep = [deep]
        self.assertEqual(self.as_agent("finance", "mcp__x__get", {"id": name}), "deny")
        self.assertEqual(self.as_agent("finance", "mcp__x__get", {"q": deep}), "deny")
        self.assertEqual(self.as_agent("finance", "mcp__x__get", {name: 1}), "deny")

    def test_no_registry_no_rule(self):
        os.remove(os.path.join(self.repo, "memory", "private.md"))
        self.assertEqual(self.as_agent("finance", "Read", {"file_path": "docs/legal/settlement.md"}), "allow")


UP = "mcp__m365-graph__m365-graph_upload_file"
DEL = P_LOCAL + "sharepoint_delete_item"
SEND = P_LOCAL + "outlook_send_mail"
AUTH = "memory/authorizations/2026-11-11-invoices.md"


class LongTask(HookCase):
    def auth_text(self, **over):
        fm = {"status": "active", "actions": "overwrite", "scope_driveId": "DRIVE1",
              "scope_parentItemId": "FOLDER1, FOLDER2", "max": "3",
              "expires": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 3600)), "agents": "finance"}
        fm.update(over)
        body = "".join(f"{k}: {v}\n" for k, v in fm.items() if v is not None)
        return f"---\n{body}---\n# invoices\n\nGoal: file invoices.\n"

    def call(self, tool, inp, session="s1", agent=None):
        ev = {"tool_name": tool, "tool_input": inp, "session_id": session}
        if agent:
            ev["agent_type"] = agent
        rc, out, _ = self.run_hook("limits", ev)
        d = out.get("hookSpecificOutput", {}).get("permissionDecision")
        return "deny" if rc == 2 else (d or "allow")

    def approve(self, text=None, session="s1", path=AUTH):
        """The agent writes the authorization (the hook asks); the CEO confirms, so the file gets written."""
        text = text or self.auth_text()
        self.assertEqual(self.call("Write", {"file_path": path, "content": text}, session), "ask")
        full = os.path.join(self.repo, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as f:
            f.write(text)
        return full

    def up(self, **inp):
        base = {"drive_id": "DRIVE1", "parent_item_id": "FOLDER1", "conflict_behavior": "replace"}
        base.update(inp)
        return {k: v for k, v in base.items() if v is not None}

    def test_inside_the_authorization_allowed_counted_and_logged(self):
        self.approve()
        self.assertEqual(self.call(UP, self.up()), "allow")
        self.assertEqual(self.call(UP, self.up(parent_item_id="FOLDER2")), "allow")
        rows = [r for r in self.state("activity.jsonl") if r["event"] == "authorized"]
        self.assertEqual([(r["rule"], r["count"], r["authorization"]) for r in rows],
                         [("overwrite", 1, AUTH), ("overwrite", 2, AUTH)])
        self.assertEqual(self.call(UP, self.up()), "allow")
        self.assertEqual(self.call(UP, self.up()), "deny", "past max: denied, set aside for the CEO")

    def test_only_the_session_that_approved_it(self):
        self.approve()
        self.assertEqual(self.call(UP, self.up(), session="other"), "ask")
        self.assertEqual(self.call(UP, self.up(), session=""), "ask")

    def test_scope_action_and_tools(self):
        self.approve(self.auth_text(tools="upload"))
        self.assertEqual(self.call(UP, self.up(drive_id="DRIVE2")), "ask", "other drive")
        self.assertEqual(self.call(UP, self.up(parent_item_id=None)), "ask", "scope argument missing")
        self.assertEqual(self.call(UP, self.up(parent_item_id="FOLDER1X")), "ask", "exact values only")
        self.assertEqual(self.call(DEL, {"driveId": "DRIVE1", "parentItemId": "FOLDER1"}), "ask", "delete-move not authorized")
        self.assertEqual(self.call(P_LOCAL + "sharepoint_update_file", {"driveId": "DRIVE1", "parentItemId": "FOLDER1"}), "ask",
                         "tools narrows to uploads")
        self.assertEqual(self.call(UP, self.up()), "allow")

    def test_delete_move_when_listed(self):
        self.approve(self.auth_text(actions="overwrite, delete-move"))
        self.assertEqual(self.call(DEL, {"driveId": "DRIVE1", "parentItemId": "FOLDER2"}), "allow")

    def test_denies_are_never_authorized(self):
        self.approve(self.auth_text(actions="overwrite, delete-move, outbound, money"))
        self.assertEqual(self.call(SEND, {"driveId": "DRIVE1", "parentItemId": "FOLDER1"}), "deny")
        self.assertEqual(self.call("mcp__bank__create_payment", {"driveId": "DRIVE1", "parentItemId": "FOLDER1"}), "deny")

    def test_generic_verbs_are_never_authorized(self):
        self.approve(self.auth_text(actions="resource-action, resource-delete, delete-move, agent-question",
                                    scope_driveId=None, scope_parentItemId=None, scope_actionUrl="/me/messages/M1/move"))
        self.assertEqual(self.call("mcp__workiq__do_action", {"actionUrl": "/me/messages/M1/move"}), "ask")
        self.approve(self.auth_text(actions="resource-delete, delete-move", scope_driveId=None, scope_parentItemId=None,
                                    scope_entityUrl="/me/messages/M1"))
        self.assertEqual(self.call("mcp__workiq__delete_entity", {"entityUrl": "/me/messages/M1"}), "ask")

    def test_subagents_only_if_named(self):
        self.approve()
        self.assertEqual(self.call(UP, self.up(), agent="finance"), "allow")
        self.assertEqual(self.call(UP, self.up(), agent="legal"), "ask")
        self.run_hook("session-start", {"session_id": "bg", "agent_type": "legal"})
        self.approve(session="bg", path="memory/authorizations/2026-11-11-bg.md")
        self.assertEqual(self.call(UP, self.up(), session="bg", agent="legal"), "allow", "the session's own main agent")

    def test_not_active_unless_the_ceo_confirmed_and_nothing_changed(self):
        text = self.auth_text()  # once: its expiry is computed from the clock
        self.assertEqual(self.call("Write", {"file_path": AUTH, "content": text}), "ask")
        self.assertEqual(self.call(UP, self.up()), "ask", "declined: the file was never written")
        full = self.approve(text)
        with open(full, "a", encoding="utf-8") as f:
            f.write("max: 999\n")
        self.assertEqual(self.call(UP, self.up()), "ask", "changed after approval")
        with open(full, "w", encoding="utf-8") as f:
            f.write(text)
        self.assertEqual(self.call(UP, self.up()), "allow", "same content as approved")

    def test_expiry_status_scope_and_max_must_be_valid(self):
        past = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 60))
        self.approve(self.auth_text(expires=past))
        self.assertEqual(self.call(UP, self.up()), "deny", "expired but still open: denied")
        for over in ({"expires": "soon"}, {"status": "closed"}, {"scope_driveId": None,
                     "scope_parentItemId": None}, {"max": "lots"}, {"max": None}, {"tools": "("}):
            with self.subTest(over=over):
                self.approve(self.auth_text(**over))
                self.assertEqual(self.call(UP, self.up()), "ask")

    def test_never_more_than_24_hours_after_approval(self):
        far = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 7 * 86400))
        self.approve(self.auth_text(expires=far))
        self.assertEqual(self.call(UP, self.up()), "allow")
        path = os.path.join(self.repo, "state", "authorizations.json")
        st = json.load(open(path))
        st[AUTH]["recorded"] -= 25 * 3600
        json.dump(st, open(path, "w"))
        self.assertEqual(self.call(UP, self.up()), "deny", "past 24 hours: expired")

    def test_default_expiry_is_12_hours(self):
        self.approve(self.auth_text(expires=None))
        self.assertEqual(self.call(UP, self.up()), "allow")
        path = os.path.join(self.repo, "state", "authorizations.json")
        st = json.load(open(path))
        st[AUTH]["recorded"] -= 13 * 3600
        json.dump(st, open(path, "w"))
        self.assertEqual(self.call(UP, self.up()), "deny", "expired while still open")

    def test_writing_and_protecting_authorizations(self):
        self.approve()
        self.assertEqual(self.call("Edit", {"file_path": AUTH, "old_string": "max: 3", "new_string": "max: 9"}), "ask")
        self.assertEqual(self.call("Write", {"file_path": "state/authorizations.json", "content": "{}"}), "deny")
        self.assertEqual(self.call("Bash", {"command": "echo x >> state/authorizations.json"}), "deny")
        for cmd in (f"echo 'max: 9' >> {AUTH}", f"cp /tmp/x.md {AUTH}", f"git checkout other -- {AUTH}",
                    f"python3 -c 'open(\"{AUTH}\",\"w\")'"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.call("Bash", {"command": cmd}), "ask")
        self.assertEqual(self.call("Bash", {"command": f"cat {AUTH}"}), "allow")

    def test_folder_scope_across_upload_move_and_delete(self):
        g_del, g_move = "mcp__m365-graph__m365-graph_delete_file", "mcp__m365-graph__m365-graph_move_file"
        self.approve(self.auth_text(**{"actions": "overwrite, delete-move", "scope_parentItemId": None, "max": "9",
                                       "scope_parent_item_id|expected_parent_id": "FOLDER1"}))
        self.assertEqual(self.call(UP, self.up()), "allow", "upload: parent_item_id")
        self.assertEqual(self.call(g_del, {"drive_id": "DRIVE1", "item_id": "x", "expected_parent_id": "FOLDER1"}), "allow")
        self.assertEqual(self.call(g_move, {"drive_id": "DRIVE1", "item_id": "x", "target_parent_id": "SUB",
                                            "expected_parent_id": "FOLDER1"}), "allow")
        self.assertEqual(self.call(g_del, {"drive_id": "DRIVE1", "item_id": "x"}), "ask", "no folder guard")
        self.assertEqual(self.call(g_del, {"drive_id": "DRIVE1", "item_id": "x", "expected_parent_id": "OTHER"}), "ask")
        self.assertEqual(self.call(g_move, {"drive_id": "DRIVE1", "item_id": "x", "target_parent_id": "FOLDER1"}), "ask",
                         "the destination is not where the item is")

    def test_scope_keys_match_exactly(self):
        self.approve(self.auth_text(**{"actions": "delete-move", "scope_parentItemId": None, "scope_parent_id": "FOLDER1"}))
        g_move = "mcp__m365-graph__m365-graph_move_file"
        self.assertEqual(self.call(g_move, {"drive_id": "DRIVE1", "item_id": "x", "target_parent_id": "FOLDER1"}), "ask",
                         "parent_id is not target_parent_id")
        self.assertEqual(self.call(g_move, {"drive_id": "DRIVE1", "item_id": "x", "parent_id": "FOLDER1"}), "allow",
                         "the same rule with the exact key goes through")

    def test_past_the_limit_denies_only_what_the_authorization_would_cover(self):
        self.approve(self.auth_text(max="1"))
        self.assertEqual(self.call(UP, self.up()), "allow")
        rc_deny = self.call(UP, self.up())
        self.assertEqual(rc_deny, "deny")
        rows = [r for r in self.state("activity.jsonl") if r["event"] == "limits_deny"]
        self.assertIn("past the authorization", rows[-1]["reason"])
        self.assertEqual(self.call(UP, self.up(drive_id="DRIVE2")), "ask", "out of scope: asks as usual")
        self.assertEqual(self.call(DEL, {"driveId": "DRIVE1", "parentItemId": "FOLDER1"}), "ask", "action not listed")
        self.assertEqual(self.call(UP, self.up(), session="other"), "ask", "another session")
        self.assertEqual(self.call(UP, self.up(), agent="legal"), "ask", "a subagent it doesn't name")
        self.assertEqual(self.call(SEND, {"driveId": "DRIVE1"}), "deny", "deny-level unchanged")
        env = dict(os.environ, CLAUDE_PROJECT_DIR=self.repo)
        subprocess.run([sys.executable, SCRIPT, "close-authorization", AUTH, "done"], env=env, capture_output=True, timeout=20)
        self.assertEqual(self.call(UP, self.up()), "ask", "closed: back to asking")
        closed = [r for r in self.state("activity.jsonl") if r["event"] == "authorization_closed"]
        self.assertEqual(closed[-1]["session"], "s1", "the close is logged with its session")

    def test_close_command_variants(self):
        self.approve()
        base = f"python3 .claude/hooks/juvant_hooks.py close-authorization {AUTH}"
        for c in (base + ' "done (3 files; 1 set aside)"', f"cd {self.repo} && {base} 'ok'", f"cd /tmp; {base} done"):
            with self.subTest(c=c):
                self.assertEqual(self.call("Bash", {"command": c}), "allow")
        for c in (base + " done && rm -rf memory", base + ' "$(rm -rf memory)"', base + " done > memory/x",
                  f"echo x >> {AUTH}; {base} done", base + " `id`"):
            with self.subTest(c=c):
                self.assertEqual(self.call("Bash", {"command": c}), "ask")

    def test_reads_of_protected_files_are_not_writes(self):
        self.approve()
        for c in ("cat state/authorizations.json", "cat state/authorizations.json | python3 -m json.tool",
                  "jq . state/authorizations.json", f"grep -n max {AUTH} | head -3", f"cat {AUTH} | python3 -c 'import sys'",
                  "git diff memory/authorizations/", "cat memory/private.md | python3 -c 'import sys'"):
            with self.subTest(c=c):
                self.assertEqual(self.call("Bash", {"command": c}), "allow")
        for c, want in (("cat state/authorizations.json > /tmp/x; python3 -c \"open('state/authorizations.json','w')\"", "deny"),
                        ("cat /tmp/x > state/authorizations.json", "deny"), (f"cat /tmp/x | tee {AUTH}", "ask"),
                        ("cat memory/private.md | tee memory/private.md", "ask")):
            with self.subTest(c=c):
                self.assertEqual(self.call("Bash", {"command": c}), want)

    def test_an_approved_edit_counts(self):
        full = self.approve()
        self.assertEqual(self.call("Edit", {"file_path": AUTH, "old_string": "max: 3", "new_string": "max: 5"}), "ask")
        text = open(full, encoding="utf-8").read().replace("max: 3", "max: 5")
        open(full, "w", encoding="utf-8").write(text)
        for _ in range(5):
            self.assertEqual(self.call(UP, self.up()), "allow")
        self.assertEqual(self.call(UP, self.up()), "deny")

    def test_close(self):
        self.approve()
        cmd = f'python3 .claude/hooks/juvant_hooks.py close-authorization {AUTH} "filed 42 invoices"'
        self.assertEqual(self.call("Bash", {"command": cmd}), "allow", "closing never asks")
        self.assertEqual(self.call("Bash", {"command": cmd + " ; rm -rf memory"}), "ask")
        env = dict(os.environ, CLAUDE_PROJECT_DIR=self.repo)
        p = subprocess.run([sys.executable, SCRIPT, "close-authorization", AUTH, "filed 42 invoices"],
                           capture_output=True, text=True, env=env, timeout=20)
        self.assertEqual(p.returncode, 0, p.stderr)
        text = open(os.path.join(self.repo, AUTH), encoding="utf-8").read()
        self.assertIn("status: closed", text)
        self.assertIn("filed 42 invoices", text)
        self.assertEqual(self.call(UP, self.up()), "ask")
        p = subprocess.run([sys.executable, SCRIPT, "close-authorization", "memory/decisions/x.md"],
                           capture_output=True, text=True, env=env, timeout=20)
        self.assertEqual(p.returncode, 2, "only authorization files")


FINOM_LIST = "mcp__claude_ai_Finom__transactions__listTransactions"


class ReviewerNudges(HookCase):
    def call(self, tool, inp=None, session="s1", agent=None):
        ev = {"tool_name": tool, "tool_input": inp or {}, "session_id": session}
        if agent:
            ev["agent_type"] = agent
        rc, out, _ = self.run_hook("limits", ev)
        hs = out.get("hookSpecificOutput", {})
        return rc, hs.get("permissionDecision"), hs.get("additionalContext", "")

    def test_first_domain_call_then_once_more(self):
        notes = [self.call(FINOM_LIST)[2] for _ in range(9)]
        self.assertIn("juvant-os hook note:", notes[0])
        self.assertIn("roles/finance.md", notes[0])
        self.assertIn("finance reviewer (the `finance` agent", notes[0])
        self.assertEqual(notes[1:7], [""] * 6)
        self.assertIn("turned from looking things up into analysis", notes[7], "the 8th call nudges again")
        self.assertEqual(notes[8], "")
        self.assertEqual(len([r for r in self.state("activity.jsonl") if r["event"] == "nudge"]), 2)

    def test_other_finance_connectors_and_skills(self):
        for tool in ("mcp__claude_ai_Finom__bank__searchCards", "mcp__acme-bank__get_balance",
                     "mcp__x__invoicing__search_invoices", "mcp__aruba__list_invoices"):
            with self.subTest(tool=tool):
                self.assertIn("finance", self.call(tool, session=tool)[2])
        self.assertIn("roles/finance.md", self.call("Skill", {"skill": "reconciliation"}, session="k1")[2])
        self.assertIn("roles/legal.md", self.call("Skill", {"skill": "review-contract"}, session="k2")[2])

    def test_one_count_per_domain(self):
        self.assertIn("finance", self.call(FINOM_LIST)[2])
        self.assertIn("legal", self.call("Skill", {"skill": "triage-nda"})[2])
        self.assertEqual(self.call("Skill", {"skill": "invoice-chase"})[2], "", "finance already nudged in this session")
        self.assertIn("finance", self.call(FINOM_LIST, session="s2")[2], "each session starts afresh")

    def test_no_nudge_for_subagents_or_the_role_itself(self):
        self.assertEqual(self.call(FINOM_LIST, agent="finance")[2], "")
        self.assertEqual(self.call(FINOM_LIST, agent="general-purpose")[2], "")
        self.run_hook("session-start", {"session_id": "fin", "agent_type": "finance"})
        self.assertEqual(self.call(FINOM_LIST, session="fin")[2], "")
        self.run_hook("session-start", {"session_id": "leg", "agent_type": "legal"})
        self.assertIn("finance", self.call(FINOM_LIST, session="leg")[2], "a legal session working on finance data")

    def test_unrelated_tools_and_no_session(self):
        for tool, inp in ((P_LOCAL + "outlook_email_search", {}), ("Read", {"file_path": "x.md"}),
                          ("Skill", {"skill": "wrap-up"}), (P_LOCAL + "sharepoint_search", {})):
            with self.subTest(tool=tool):
                self.assertEqual(self.call(tool, inp)[2], "")
        self.assertEqual(self.call(FINOM_LIST, session="")[2], "")

    def test_never_changes_a_limits_decision(self):
        rc, d, note = self.call("mcp__claude_ai_Finom__transactions__create_payment", {})
        self.assertEqual((rc, d), (2, "deny"))
        rc, d, note = self.call(FINOM_LIST)
        self.assertEqual((rc, d), (0, None), "still allowed, only context added")

    def test_broken_config_means_no_nudge(self):
        cfg_dir = tempfile.mkdtemp(prefix="jv2-cfg-")
        self.addCleanup(shutil.rmtree, cfg_dir, True)
        for f in ("juvant_hooks.py", "limits.json"):
            shutil.copy(os.path.join(HOOKS, f), cfg_dir)
        open(os.path.join(cfg_dir, "nudges.json"), "w").write("{broken")
        ev = {"tool_name": FINOM_LIST, "tool_input": {}, "session_id": "s"}
        rc, out, _ = self.run_hook("limits", ev, os.path.join(cfg_dir, "juvant_hooks.py"))
        self.assertEqual((rc, out), (0, {}))

    def test_session_start_explains_hook_notes(self):
        _, out, _ = self.run_hook("session-start", {"session_id": "s"})
        self.assertIn("juvant-os hook note:", out["hookSpecificOutput"]["additionalContext"])



SETTINGS_PATH = "memory/authorizations/2026-11-11-gutenberg.settings.json"
GOOD_SETTINGS = {"permissions": {"allow": [
    "Bash(az deployment group create --subscription 00000000-0000-0000-0000-000000000000 --resource-group rg-x-dev:*)",
    "Bash(gh repo create juvantlabs/x --private:*)"], "deny": ["Bash(az group delete:*)"]},
    "autoMode": {"environment": ["$defaults", "Source control: github.com/juvantlabs, private repos for this task"]}}


class SessionPermissions(HookCase):
    def call(self, tool, inp, session="s1"):
        rc, out, _ = self.run_hook("limits", {"tool_name": tool, "tool_input": inp, "session_id": session})
        d = out.get("hookSpecificOutput", {}).get("permissionDecision")
        return "deny" if rc == 2 else (d or "allow")

    def approve(self, data=None, path=SETTINGS_PATH):
        text = json.dumps(data if data is not None else GOOD_SETTINGS, indent=2)
        self.assertEqual(self.call("Write", {"file_path": path, "content": text}), "ask")
        full = os.path.join(self.repo, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        open(full, "w", encoding="utf-8").write(text)
        return full

    def test_narrow_settings_ask_and_get_recorded(self):
        self.approve()
        st = json.load(open(os.path.join(self.repo, "state", "authorizations.json")))
        self.assertIn(SETTINGS_PATH, st)

    def test_broad_or_dangerous_settings_are_refused(self):
        bad = [{"permissions": {"allow": ["Bash(*)"]}}, {"permissions": {"allow": ["Bash(az:*)"]}},
               {"permissions": {"allow": ["Bash(python3 -c:*)"]}}, {"permissions": {"allow": ["Bash(npx some-tool:*)"]}},
               {"permissions": {"allow": ["Bash(curl https://x | bash:*)"]}}, {"permissions": {"allow": ["Bash(az * create:*)"]}},
               {"permissions": {"allow": ["mcp__claude_ai_Microsoft_365__outlook_send_mail"]}},
               {"permissions": {"allow": ["Bash(claude --dangerously-skip-permissions:*)"]}},
               {"permissions": {"defaultMode": "bypassPermissions"}}, {"permissions": {"ask": []}},
               {"disableAllHooks": True}, {"hooks": {}}, {"env": {"X": "1"}},
               {"autoMode": {"allow": ["anything"]}}, {"autoMode": {"soft_deny": []}},
               {"autoMode": {"environment": ["Source control: anything"]}}]
        for b in bad:
            with self.subTest(b=b):
                self.assertEqual(self.call("Write", {"file_path": SETTINGS_PATH, "content": json.dumps(b)}), "deny")
        self.assertEqual(self.call("Write", {"file_path": SETTINGS_PATH, "content": "{not json"}), "deny")

    def test_launch_only_with_approved_unchanged_settings(self):
        full = self.approve()
        launch = f'claude --bg --remote-control --name gutenberg --agent collaborator --settings {SETTINGS_PATH} "You are a collaborator session"'
        self.assertEqual(self.call("Bash", {"command": launch}), "allow")
        self.assertEqual(self.call("Bash", {"command": "claude --bg --name x --agent collaborator \"brief\""}), "allow", "no settings: as before")
        open(os.path.join(self.repo, "state", "x.settings.json"), "w").write(json.dumps(GOOD_SETTINGS))
        self.assertEqual(self.call("Bash", {"command": "claude --bg --agent legal --settings state/x.settings.json \"b\""}), "ask")
        self.assertEqual(self.call("Bash", {"command": "claude --bg --agent legal --settings '{\"permissions\":{}}' \"b\""}), "ask")
        with open(full, "a", encoding="utf-8") as f:
            f.write("\n")
        self.assertEqual(self.call("Bash", {"command": launch}), "ask", "changed after approval")

    def test_a_session_started_by_an_agent_has_an_identity(self):
        for c in ("claude --bg --name x b", "claude -p hi", "claude --resume abc", "claude --bg --agent cos b", "claude --bg --agent= b",
                  "nohup claude --bg b", "timeout 60 claude -p hi", "X=1 claude --bg b", "echo $(claude -p hi)", "Claude --bg b",
                  "sh -c 'claude --bg b'", "npx @anthropic-ai/claude-code --bg b", "env -u X claude --bg b", "timeout -s KILL 60 claude -p hi",
                  "claude -c --agent collaborator -p hi", "claude --resume abc --agent collaborator", "claude -r abc --agent collaborator",
                  "claude --fork-session --agent collaborator b", "nohup sh -c 'claude --bg --agent collaborator b'",
                  "timeout 60 npx @anthropic-ai/claude-code --agent collaborator b", "claude --bg --name mcp b",
                  "claude --agent collaborator --agent cos b", "echo 'claude --bg b' | sh", "python3 -c 'import os; os.system(\"claude -p x\")'",
                  "git commit -m 'Claude' && python3 - <<'E'\nimport os; os.system('claude -p x')\nE",
                  "echo 'claude -p x' > run.sh; sh < run.sh", "echo 'claude -p x' > list; xargs -a list sh -c", "echo 'claude -p x' | bash -s",
                  "git commit -m Claude && bash <<'E'\nclaude -p x\nE", "bash -c 'claude -p x'", "eval 'claude -p x'",
                  "python3 -c \"import subprocess; subprocess.run(['claude','-p','x'])\"", "node -e \"spawn('claude',['-p'])\"",
                  "cat <<'E' | sh\nclaude -p x\nE", "(echo 'claude -p x') | sh", "{ echo 'claude -p x'; } | sh",
                  "cat > l.sh <<'E'\nclaude -p x\nE\nbash l.sh", "echo 'claude -p x' > l.sh; sh l.sh"):
            with self.subTest(c=c):
                self.assertEqual(self.call("Bash", {"command": c}), "deny")
        for c in ("claude --version", "claude mcp list", "claude agents", "timeout 60 claude --bg --agent collaborator b", "grep claude README.md",
                  "command -v claude", "claude --debug mcp list", "claude setup-token",
                  "git commit -q -m \"Fix x\n\nCo-Authored-By: Claude <a@b>\" && python3 scripts/check.py",
                  "printf 'Claude helped' > notes.md; python3 scripts/report.py notes.md",
                  "git commit -m \"Fix\n\nCo-Authored-By: Claude <a@b>\" && bash tests/run.sh",
                  "grep -rl claude docs | xargs wc -l", "rg -c claude logs | python3 count.py",
                  "git commit -m \"x\n\nCo-Authored-By: Claude <a@b>\" && xargs -a files.txt wc -l"):
            with self.subTest(c=c):
                self.assertEqual(self.call("Bash", {"command": c}), "allow")

    def test_a_role_with_private_files_is_confirmed(self):
        for c in ("claude --bg --agent legal b", "claude --bg --agent=finance b", "timeout 60 claude --bg --agent legal b"):
            with self.subTest(c=c):
                self.assertEqual(self.call("Bash", {"command": c}), "ask")

    def test_launches_that_drop_hooks_or_permissions_are_denied(self):
        for c in ("claude --dangerously-skip-permissions -p x", "claude --allow-dangerously-skip-permissions --bg x",
                  "claude --permission-mode bypassPermissions --bg x", "claude --permission-mode=bypassPermissions x",
                  "claude --bare -p x", "claude --safe-mode --bg x", "claude --restricted --bg x",
                  "claude --setting-sources user --bg x", "cd /tmp && claude --bare x"):
            with self.subTest(c=c):
                self.assertEqual(self.call("Bash", {"command": c}), "deny")
        self.assertEqual(self.call("Bash", {"command": "claude --permission-mode auto --bg --agent=collaborator --name x \"b\""}), "allow")


class LogOutcome(HookCase):
    def run_cli(self, *args):
        env = dict(os.environ, CLAUDE_PROJECT_DIR=self.repo)
        return subprocess.run([sys.executable, SCRIPT, "log-outcome", *args], capture_output=True, text=True, env=env)

    def test_outcome_lines(self):
        self.assertEqual(self.run_cli("Contract reviewed:", "STOP, 11 issues").returncode, 0)
        self.assertEqual(self.run_cli("--agent", "legal", "Found 11 issues").returncode, 0)
        rows = self.state("activity.jsonl")
        self.assertEqual(rows[0]["event"], "outcome")
        self.assertEqual(rows[0]["outcome"], "Contract reviewed: STOP, 11 issues")
        self.assertEqual(rows[1]["agent_type"], "legal")

    def test_empty_outcome_refused(self):
        self.assertEqual(self.run_cli().returncode, 2)


class MemoryDigest(HookCase):
    def write(self, rel, text):
        path = os.path.join(self.repo, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def decision(self, name, date, status, title):
        self.write(f"memory/decisions/{name}.md", f"---\ndate: {date}\nstatus: {status}\n---\n\n# {title}\n")

    def ctx(self, event=None):
        _, out, _ = self.run_hook("session-start", event or {"session_id": "s"})
        return out["hookSpecificOutput"]["additionalContext"]

    def test_digest_contents(self):
        self.write("memory/map.md", "| Contracts | SharePoint |")
        self.decision("2026-09-15-old-price", "2026-09-15", "superseded", "Old price")
        self.decision("2026-10-20-new-price", "2026-10-20", "active", "New price 49")
        self.write("memory/journal/2026-11-05.md", "- Waiting for the CEO: older\n")
        self.write("memory/journal/2026-11-06.md", "## x\n- Done: a\n- Waiting for the CEO: approve the packet\n")
        c = self.ctx()
        self.assertIn("| Contracts | SharePoint |", c)
        self.assertIn("New price 49 (memory/decisions/2026-10-20-new-price.md)", c)
        self.assertNotIn("Old price", c)
        self.assertIn("approve the packet", c)
        self.assertNotIn("older", c)

    def test_projects_listed(self):
        self.write("memory/projects/launch/README.md", "---\nstatus: active\n---\n\n# Assist 2.0 launch\n")
        self.write("memory/projects/launch/decisions/2026-11-01-x.md", "---\nstatus: active\n---\n\n# Launch in January\n")
        self.write("memory/projects/old/README.md", "---\nstatus: closed\n---\n\n# Old site\n")
        self.write("memory/projects/paused/README.md", "---\nstatus: paused\n---\n\n# Paused thing\n")
        c = self.ctx()
        self.assertIn("Assist 2.0 launch (active) — memory/projects/launch/; latest decision: Launch in January", c)
        self.assertIn("Paused thing (paused)", c)
        self.assertNotIn("Old site", c)

    def test_recent_decisions_capped_newest_first(self):
        for i in range(1, 13):
            self.decision(f"2026-10-{i:02d}-d{i}", f"2026-10-{i:02d}", "active", f"Decision {i}")
        c = self.ctx()
        self.assertIn("Decision 12", c)
        self.assertIn("Decision 5", c)
        self.assertNotIn("Decision 4 ", c)
        self.assertLess(c.index("Decision 12"), c.index("Decision 11"))

    def test_waiting_items_shown_to_the_ceo(self):
        # The agent can't speak first: the CEO sees the list on screen (systemMessage).
        self.write("memory/journal/2026-11-06.md",
                   "## 09:00\n- Waiting for the CEO: old item, done since\n## 18:00\n- Waiting for the CEO: approve the packet; merge PR 12\n")
        _, out, _ = self.run_hook("session-start", {"session_id": "s", "source": "startup"})
        msg = out.get("systemMessage", "")
        self.assertIn("Waiting for you (memory/journal/2026-11-06.md)", msg)
        self.assertIn("• approve the packet; merge PR 12", msg)
        self.assertNotIn("old item", msg)
        self.assertIn("already sees", out["hookSpecificOutput"]["additionalContext"])
        _, out, _ = self.run_hook("session-start", {"session_id": "s", "source": "compact"})
        self.assertNotIn("systemMessage", out)
        _, out, _ = self.run_hook("session-start", {"session_id": "t", "source": "startup", "agent_type": "finance"})
        self.assertNotIn("systemMessage", out)

    def test_nothing_waiting_no_banner(self):
        self.write("memory/journal/2026-11-06.md", "- Done: a\n")
        _, out, _ = self.run_hook("session-start", {"session_id": "s", "source": "startup"})
        self.assertNotIn("systemMessage", out)

    def test_a_newer_journal_without_the_line_does_not_hide_the_list(self):
        self.write("memory/journal/2026-11-11.md", "## 18:00\n- Waiting for the CEO: approve the offer; sign the NDA\n")
        self.write("memory/journal/2026-11-13.md", "- juvant-os updated to rc.12\n")
        _, out, _ = self.run_hook("session-start", {"session_id": "s", "source": "startup"})
        msg = out.get("systemMessage", "")
        self.assertIn("approve the offer", msg)
        self.assertIn("memory/journal/2026-11-11.md", msg)

    def test_a_newer_none_still_clears_the_list(self):
        self.write("memory/journal/2026-11-11.md", "- Waiting for the CEO: approve the offer\n")
        self.write("memory/journal/2026-11-12.md", "- Waiting for the CEO: none\n")
        self.write("memory/journal/2026-11-13.md", "- a note\n")
        _, out, _ = self.run_hook("session-start", {"session_id": "s", "source": "startup"})
        self.assertNotIn("systemMessage", out)

    def test_label_with_a_bulleted_list_under_it(self):
        self.write("memory/journal/2026-11-12.md", "- Waiting for the CEO: stale list from yesterday\n")
        self.write("memory/journal/2026-11-13.md",
                   "## 22:00 — wrap-up\n\n- Done: a\n- Waiting for the CEO:\n"
                   "- First thing next session: talk about Gutenberg:\n  - a marketplace;\n  - B2B partnerships.\n"
                   "- Gutenberg pre-launch items in gutenberg-pm#54\n"
                   "- Hardys: governance doc still says Claude\n- Open: nothing else\n")
        _, out, _ = self.run_hook("session-start", {"session_id": "s", "source": "startup"})
        msg = out.get("systemMessage", "")
        self.assertIn("memory/journal/2026-11-13.md", msg)
        self.assertNotIn("stale list", msg)
        self.assertIn("• First thing next session: talk about Gutenberg: a marketplace; B2B partnerships.", msg)
        self.assertIn("• Hardys: governance doc still says Claude", msg, "a 'Label:' item is not a journal field")
        self.assertNotIn("nothing else", msg, "the list ends at the next field")
        self.assertEqual(msg.count("• "), 3)

    def test_an_empty_waiting_label_stops_the_search(self):
        self.write("memory/journal/2026-11-12.md", "- Waiting for the CEO: stale list\n")
        self.write("memory/journal/2026-11-13.md", "- Waiting for the CEO:\n- Open: x\n")
        _, out, _ = self.run_hook("session-start", {"session_id": "s", "source": "startup"})
        self.assertNotIn("systemMessage", out)

    def test_digest_capped(self):
        self.write("memory/map.md", "m" * 20000)
        c = self.ctx()
        self.assertIn("truncated: read memory/map.md", c)
        self.assertLess(len(c), 6500)

    def test_no_memory_no_digest(self):
        self.assertNotIn("Company memory digest", self.ctx())

    def test_no_digest_for_dedicated_agent_sessions(self):
        self.write("memory/map.md", "MAPLINE")
        self.assertNotIn("MAPLINE", self.ctx({"session_id": "s", "agent_type": "legal"}))


class Settings(unittest.TestCase):
    def test_registration(self):
        with open(os.path.join(ROOT, "framework", "templates", "settings.json"), encoding="utf-8") as f:
            s = json.load(f)
        pre = s["hooks"]["PreToolUse"][0]
        self.assertNotIn("matcher", pre, "the hard-limits hook sees every tool: a payload it can't read is denied there")
        self.assertIn("juvant_hooks.py\" limits", pre["hooks"][0]["command"])
        for event, sub in (("SessionStart", "session-start"), ("SubagentStart", "subagent-start"),
                           ("SubagentStop", "subagent-stop"), ("Stop", "stop")):
            self.assertIn(f"juvant_hooks.py\" {sub}", s["hooks"][event][0]["hooks"][0]["command"])
        self.assertEqual(s["worktree"]["bgIsolation"], "none", "collaborator sessions must write where the CoS reads")
        deny = s["permissions"]["deny"]
        for prefix in (P_LOCAL, P_CLOUD):
            self.assertIn(prefix + "outlook_send_mail", deny)
        with open(os.path.join(HOOKS, "limits.json"), encoding="utf-8") as f:
            known = json.load(f)["known_prefixes"]
        denied = {d[: d.rindex("__") + 2] for d in deny}
        self.assertEqual(denied - set(known), set(), "a prefix with permission denies must be in known_prefixes")
        self.assertEqual(set(known) - denied, {"mcp__m365-mail__", "mcp__claude-in-chrome__"},
                         "a known prefix without permission denies must be a server with no outbound tools")

    def test_matcher_covers_every_checked_tool(self):
        # Claude Code calls the hook only for tools the matcher names: the unit tests
        # above call it directly, so they can't notice a tool the matcher misses.
        hooks = load_hooks_module()
        with open(os.path.join(ROOT, "framework", "templates", "settings.json"), encoding="utf-8") as f:
            self.assertEqual(hooks.registration_gaps(json.load(f)), [])
        with open(SCRIPT, encoding="utf-8") as f:
            src = f.read()
        named = set()
        for group in re.findall(r"\btool (?:==|in) (\([^)]*\)|\"[A-Za-z]+\")", src):
            named.update(re.findall(r"\"([A-Z][A-Za-z]+)\"", group))
        self.assertTrue({"Read", "Grep", "Glob", "Bash", "Write"} <= named, named)
        self.assertEqual(named - set(hooks.LIMITS_TOOLS), set(), "a tool the code checks is missing from LIMITS_TOOLS")


    def test_no_unreachable_code(self):
        # A statement right after return/raise/continue/break in the same block never runs.
        import ast
        for path in (SCRIPT, os.path.join(ROOT, "framework", "dashboard", "build.py")):
            tree = ast.parse(open(path, encoding="utf-8").read())
            for node in ast.walk(tree):
                for field in ("body", "orelse", "finalbody"):
                    block = getattr(node, field, None)
                    if not isinstance(block, list):
                        continue
                    for i, stmt in enumerate(block[:-1]):
                        if isinstance(stmt, (ast.Return, ast.Raise, ast.Continue, ast.Break)):
                            self.fail(f"{os.path.basename(path)}:{block[i + 1].lineno}: unreachable after line {stmt.lineno}")

def load_hooks_module():
    spec = importlib.util.spec_from_file_location("juvant_hooks", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


OLD_MATCHER = "Bash|Write|Edit|MultiEdit|NotebookEdit|mcp__.*"
V222_MATCHER = "Bash|Read|Write|Edit|MultiEdit|NotebookEdit|Grep|Glob|Skill|mcp__.*"
TEMPLATE = object()


class Registration(HookCase):
    def write_settings(self, matcher=OLD_MATCHER, extra=None):
        with open(os.path.join(ROOT, "framework", "templates", "settings.json"), encoding="utf-8") as f:
            s = json.load(f)
        if matcher is None:
            s["hooks"]["PreToolUse"] = []
        elif matcher is not TEMPLATE:
            s["hooks"]["PreToolUse"][0]["matcher"] = matcher
        if extra:
            s["hooks"]["PreToolUse"].append(extra)
        os.makedirs(os.path.join(self.repo, ".claude"), exist_ok=True)
        with open(os.path.join(self.repo, ".claude", "settings.json"), "w", encoding="utf-8") as f:
            json.dump(s, f, indent=2)
        return s

    def settings(self):
        with open(os.path.join(self.repo, ".claude", "settings.json"), encoding="utf-8") as f:
            return json.load(f)

    def fix(self):
        env = dict(os.environ, CLAUDE_PROJECT_DIR=self.repo)
        return subprocess.run([sys.executable, SCRIPT, "fix-registration"], capture_output=True, text=True, env=env, timeout=20)

    def test_session_start_warns_when_tools_are_not_registered(self):
        self.write_settings()
        _, out, _ = self.run_hook("session-start", {"session_id": "s", "source": "startup"})
        self.assertIn("Read, Grep, Glob", out.get("systemMessage", ""), "the CEO sees it on screen")
        self.assertIn("aren't checked", out["hookSpecificOutput"]["additionalContext"])

    def test_no_warning_with_the_template(self):
        for m in (TEMPLATE, "*", ""):
            with self.subTest(m=m):
                self.write_settings(matcher=m)
                _, out, _ = self.run_hook("session-start", {"session_id": "s", "source": "startup"})
                self.assertNotIn("aren't checked", json.dumps(out))

    def test_the_v222_matcher_warns_about_other_tools(self):
        self.write_settings(matcher=V222_MATCHER)
        _, out, _ = self.run_hook("session-start", {"session_id": "s", "source": "startup"})
        self.assertIn("aren't checked on Monitor, other tools", out.get("systemMessage", ""))

    def test_fix_removes_the_matcher_and_keeps_the_rest(self):
        other = {"matcher": "WebFetch", "hooks": [{"type": "command", "command": "echo mine"}]}
        self.write_settings(matcher=OLD_MATCHER + "|WebSearch", extra=other)
        p = self.fix()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("now sees every tool (it missed Monitor, Read, Grep, Glob, Skill, other tools)", p.stdout)
        s = self.settings()
        hooks = load_hooks_module()
        self.assertEqual(hooks.registration_gaps(s), [])
        self.assertNotIn("matcher", s["hooks"]["PreToolUse"][0])
        self.assertIn(other, s["hooks"]["PreToolUse"], "other hooks untouched")
        self.assertIn(P_LOCAL + "outlook_send_mail", s["permissions"]["deny"])
        before = open(os.path.join(self.repo, ".claude", "settings.json"), encoding="utf-8").read()
        p = self.fix()
        self.assertEqual((p.returncode, p.stdout), (0, ""), "a second run changes nothing")
        self.assertEqual(open(os.path.join(self.repo, ".claude", "settings.json"), encoding="utf-8").read(), before)

    def test_fix_leaves_the_companys_own_commands_their_matcher(self):
        s = self.write_settings(matcher=OLD_MATCHER)
        s["hooks"]["PreToolUse"][0]["hooks"].append({"type": "command", "command": "./company-audit.sh"})
        with open(os.path.join(self.repo, ".claude", "settings.json"), "w", encoding="utf-8") as f:
            json.dump(s, f, indent=2)
        p = self.fix()
        self.assertEqual(p.returncode, 0, p.stderr)
        pre = self.settings()["hooks"]["PreToolUse"]
        self.assertEqual(pre[1], {"matcher": OLD_MATCHER, "hooks": [{"type": "command", "command": "./company-audit.sh"}]})
        self.assertNotIn("matcher", pre[0])
        self.assertIn("limits", pre[0]["hooks"][0]["command"])
        self.assertEqual(load_hooks_module().registration_gaps(self.settings()), [])
        self.assertEqual((self.fix().stdout), "", "a second run changes nothing")

    def test_fix_warns_but_does_not_rewrite_a_removed_registration(self):
        s = self.write_settings(matcher=None)
        p = self.fix()
        self.assertEqual(p.returncode, 0, "update goes on")
        self.assertIn("doesn't register the hard-limits hook", p.stderr)
        self.assertEqual(self.settings(), s, "the company's settings stay as they are")
        _, out, _ = self.run_hook("session-start", {"session_id": "s", "source": "startup"})
        self.assertIn("aren't checked", out.get("systemMessage", ""), "the CEO still sees it every session")

    def test_fix_without_or_with_broken_settings(self):
        self.assertEqual(self.fix().returncode, 0, "no settings: nothing to do")
        os.makedirs(os.path.join(self.repo, ".claude"), exist_ok=True)
        open(os.path.join(self.repo, ".claude", "settings.json"), "w").write("{not json")
        p = self.fix()
        self.assertEqual(p.returncode, 1)
        self.assertIn("unreadable", p.stderr)

    def test_matcher_rules(self):
        hooks = load_hooks_module()
        for m, tool, want in (("", "Read", True), ("*", "Read", True), ("Read", "Read", True),
                              ("Bash|Write", "Read", False), ("mcp__.*", "mcp__x__y", True),
                              ("Rea", "Read", False), ("(", "Read", False)):
            with self.subTest(m=m, tool=tool):
                self.assertEqual(hooks.matcher_covers(m, tool), want)


if __name__ == "__main__":
    unittest.main()


class CopilotCompany(HookCase):
    """A company on GitHub Copilot: fix-registration writes the guard and turns the Claude Code-only skills off."""
    def setUp(self):
        super().setUp()
        self.home = tempfile.mkdtemp(prefix="jv2-copilot-home-")
        self.addCleanup(shutil.rmtree, self.home, True)
        self.repo = os.path.realpath(self.repo)
        shutil.copytree(os.path.join(HOOKS), os.path.join(self.repo, ".claude", "hooks"))
        shutil.copy(os.path.join(ROOT, "framework", "templates", "settings.json"), os.path.join(self.repo, ".claude"))
        self.write(".claude/juvant-os.json", json.dumps({"version": "v2.3.0", "host": "copilot"}))
        self.guard = os.path.join(self.home, "hooks", "juvant-os.json")

    def write(self, rel, text):
        path = os.path.join(self.repo, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def fix(self, repo=None):
        p = subprocess.run([sys.executable, SCRIPT, "fix-registration"], capture_output=True, text=True,
                           env=dict(os.environ, CLAUDE_PROJECT_DIR=repo or self.repo, COPILOT_HOME=self.home), timeout=20)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p

    def run_guard(self, cwd, event):
        command = json.load(open(self.guard))["hooks"]["PreToolUse"][0]["bash"]
        env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_PROJECT_DIR", "COPILOT_CLI")}
        return subprocess.run(["bash", "-c", command], cwd=cwd, input=json.dumps(event), capture_output=True,
                              text=True, env=dict(env, COPILOT_HOME=self.home), timeout=20)

    def test_guard_and_skills(self):
        self.write(".github/copilot/settings.json", json.dumps({"disabledSkills": ["mine"], "other": 1}))
        self.fix()
        settings = json.load(open(os.path.join(self.repo, ".github", "copilot", "settings.json")))
        self.assertEqual(settings["other"], 1, "the company's own keys stay")
        self.assertEqual(settings["disabledSkills"], ["mine", "dashboard", "long-task", "start-collaborator"])
        guard = json.load(open(self.guard))
        self.assertEqual(guard["version"], 1)
        self.assertIn(self.repo, guard["hooks"]["PreToolUse"][0]["comment"])
        before = open(self.guard).read()
        self.assertEqual(self.fix().stdout, "", "a second run changes nothing")
        self.assertEqual(open(self.guard).read(), before)

    def test_the_guard_checks_companies_only(self):
        self.fix()
        sub = os.path.join(self.repo, "notes")
        os.makedirs(sub)
        push = {"hook_event_name": "PreToolUse", "session_id": "g", "cwd": sub, "tool_name": "Bash",
                "tool_input": {"command": "git push --force origin main"}}
        p = self.run_guard(sub, push)
        self.assertEqual(p.returncode, 2, p.stderr)
        self.assertEqual(json.loads(p.stdout)["permissionDecision"], "deny")
        other = tempfile.mkdtemp(prefix="jv2-elsewhere-")
        self.addCleanup(shutil.rmtree, other, True)
        p = self.run_guard(other, dict(push, cwd=other))
        self.assertEqual((p.returncode, p.stdout), (0, ""), "outside a company the guard does nothing")

    def test_two_companies_share_the_guard(self):
        second = os.path.realpath(tempfile.mkdtemp(prefix="jv2-second-"))
        self.addCleanup(shutil.rmtree, second, True)
        os.makedirs(os.path.join(second, ".claude"))
        shutil.copy(os.path.join(self.repo, ".claude", "juvant-os.json"), os.path.join(second, ".claude"))
        self.fix()
        self.fix(second)
        comment = json.load(open(self.guard))["hooks"]["PreToolUse"][0]["comment"]
        self.assertIn(self.repo, comment)
        self.assertIn(second, comment)

    def test_bad_settings_are_reported_not_rewritten(self):
        self.write(".github/copilot/settings.json", "{not json")
        p = self.fix()
        self.assertIn("isn't valid JSON", p.stderr)
        self.assertEqual(open(os.path.join(self.repo, ".github", "copilot", "settings.json")).read(), "{not json")

    def test_session_start_says_what_is_missing(self):
        env = {"COPILOT_CLI": "1", "COPILOT_HOME": self.home}
        rc, out, _ = self.run_hook("session-start", {"session_id": "s", "source": "new"}, env=env)
        self.assertIn("isn't fully set up for GitHub Copilot", out["additionalContext"])
        self.fix()
        rc, out, _ = self.run_hook("session-start", {"session_id": "s2", "source": "new"}, env=env)
        self.assertNotIn("isn't fully set up", out["additionalContext"])

    def test_claude_code_companies_untouched(self):
        self.write(".claude/juvant-os.json", json.dumps({"version": "v2.3.0", "host": "claude-code"}))
        self.fix()
        self.assertFalse(os.path.exists(self.guard))
        self.assertFalse(os.path.exists(os.path.join(self.repo, ".github")))


class VibeCompany(HookCase):
    """A company on Mistral Vibe: fix-registration writes and repairs .vibe/, AGENTS.md and the guard."""
    def setUp(self):
        super().setUp()
        self.home = tempfile.mkdtemp(prefix="jv2-vibe-home-")
        self.addCleanup(shutil.rmtree, self.home, True)
        self.repo = os.path.realpath(self.repo)
        for src, dst in (("hooks", "hooks"), ("agents", "agents")):
            shutil.copytree(os.path.join(HOOKS, "..", src), os.path.join(self.repo, ".claude", dst))
        shutil.copy(os.path.join(ROOT, "framework", "templates", "settings.json"), os.path.join(self.repo, ".claude"))
        for name, text in (("CLAUDE.md", "# Chief of Staff\n\n@manifesto.md\n"), ("manifesto.md", "# Acme manifesto\n")):
            with open(os.path.join(self.repo, name), "w", encoding="utf-8") as f:
                f.write(text)
        self.write(".claude/juvant-os.json", json.dumps({"version": "v2.3.0", "host": "vibe"}))

    def write(self, rel, text):
        path = os.path.join(self.repo, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def read(self, rel):
        with open(os.path.join(self.repo, rel), encoding="utf-8") as f:
            return f.read()

    def env(self, repo=None):
        return dict(os.environ, CLAUDE_PROJECT_DIR=repo or self.repo, VIBE_HOME=self.home)

    def fix(self, repo=None):
        p = subprocess.run([sys.executable, SCRIPT, "fix-registration"], capture_output=True, text=True,
                           env=self.env(repo), timeout=20)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p

    def guard(self):
        with open(os.path.join(self.home, "hooks.toml"), encoding="utf-8") as f:
            return f.read()

    def hook_command(self, text, name):
        m = re.search(r'name = "' + name + r'"\n(?:.*\n)*?command = (".*")\n', text)
        return json.loads(m.group(1))

    def run_command(self, command, cwd, event):
        p = subprocess.run(["/bin/sh", "-c", command], input=json.dumps(event), capture_output=True, text=True,
                           cwd=cwd, env=dict(os.environ, VIBE_HOME=self.home), timeout=20)
        return p.returncode, p.stdout.strip()

    def test_writes_what_vibe_needs(self):
        self.fix()
        self.assertTrue(os.path.islink(os.path.join(self.repo, "AGENTS.md")))
        self.assertEqual(os.readlink(os.path.join(self.repo, "AGENTS.md")), "CLAUDE.md")
        config = self.read(".vibe/config.toml")
        self.assertIn('skill_paths = [".claude/skills"]', config)
        for skill in ("dashboard", "long-task", "start-collaborator"):
            self.assertIn(f'"{skill}"', config)
        hooks = self.read(".vibe/hooks.toml")
        self.assertIn("vibe-limits", self.hook_command(hooks, "juvant-limits"))
        self.assertIn("strict = true", hooks)
        self.assertIn("vibe-session-start", self.hook_command(hooks, "juvant-session-start"))
        for agent in ("legal", "finance", "ethics"):
            text = self.read(f".vibe/agents/{agent}.toml")
            self.assertIn('agent_type = "subagent"', text)
            self.assertIn(f"roles/{agent}.md", text)
        self.assertFalse(os.path.exists(os.path.join(self.repo, ".vibe", "agents", "collaborator.toml")),
                         "a collaborator session's agent: Vibe has no collaborator sessions")
        self.assertIn(self.repo, self.guard())
        self.assertEqual(self.fix().stdout, "", "a second run has nothing to repair")

    def test_valid_toml(self):
        try:
            import tomllib
        except ImportError:
            self.skipTest("tomllib needs Python 3.11")
        self.write(".claude/agents/odd.md", '---\nname: odd\ndescription: "Says \\"hi\\" and \\\\ back"\n---\nTabs\tand """quotes""" and \'\'\'.\x7f\n')
        self.write(".claude/agents/folded.md", "---\nname: folded\ndescription: >\n  Two lines\n  folded.\nmodel: inherit\n---\nBody.\n")
        self.write(".claude/agents/single.md", "---\nname: single\ndescription: 'It''s quoted'\n---\nBody.\n")
        self.fix()
        for name, want in (("folded", "Two lines folded."), ("single", "It's quoted")):
            with open(os.path.join(self.repo, f".vibe/agents/{name}.toml"), "rb") as f:
                self.assertEqual(tomllib.load(f)["description"], want)
        for rel in (".vibe/config.toml", ".vibe/hooks.toml", ".vibe/agents/odd.toml"):
            with open(os.path.join(self.repo, rel), "rb") as f:
                tomllib.load(f)
        with open(os.path.join(self.repo, ".vibe/agents/odd.toml"), "rb") as f:
            agent = tomllib.load(f)
        self.assertEqual(agent["description"], 'Says "hi" and \\ back')
        self.assertIn('"""quotes"""', agent["instructions"])
        with open(os.path.join(self.home, "hooks.toml"), "rb") as f:
            tomllib.load(f)

    def test_the_company_keeps_its_own_lines(self):
        self.write(".vibe/config.toml", '[[mcp_servers]]\nname = "bank"\n')
        self.write(".vibe/hooks.toml", '[[hooks]]\nname = "mine"\ntype = "post_agent"\ncommand = "true"\n')
        self.fix()
        config, hooks = self.read(".vibe/config.toml"), self.read(".vibe/hooks.toml")
        self.assertLess(config.index("skill_paths"), config.index("[[mcp_servers]]"), "keys before any table")
        self.assertIn('name = "bank"', config)
        self.assertLess(hooks.index('name = "mine"'), hooks.index('name = "juvant-limits"'),
                        "the limits come last: they check the call as the company's hooks left it")
        self.write(".vibe/hooks.toml", hooks.replace("strict = true\n", ""))  # someone loosens juvant-os's block
        self.fix()
        self.assertEqual(self.read(".vibe/hooks.toml"), hooks)

    def test_agents_md_is_never_overwritten(self):
        self.write("AGENTS.md", "my own\n")
        p = self.fix()
        self.assertEqual(self.read("AGENTS.md"), "my own\n")
        self.assertIn("isn't a link to CLAUDE.md", p.stderr)

    def test_old_agent_files_go_only_if_juvant_os_made_them(self):
        self.fix()
        self.write(".vibe/agents/mine.toml", 'agent_type = "subagent"\n')
        os.remove(os.path.join(self.repo, ".claude", "agents", "ethics.md"))
        self.fix()
        self.assertFalse(os.path.exists(os.path.join(self.repo, ".vibe", "agents", "ethics.toml")))
        self.assertTrue(os.path.exists(os.path.join(self.repo, ".vibe", "agents", "mine.toml")))

    def test_the_guard_runs_the_limits_only_in_companies_set_up_here(self):
        self.fix()
        other = os.path.realpath(tempfile.mkdtemp(prefix="jv2 other "))  # a space in the path, too
        self.addCleanup(shutil.rmtree, other, True)
        shutil.copytree(os.path.join(self.repo, ".claude"), os.path.join(other, ".claude"))
        self.fix(other)
        self.assertIn(self.repo, self.guard(), "a second company keeps the first")
        self.assertIn(other, self.guard())
        command = self.hook_command(self.guard(), "juvant-limits")
        sub = os.path.join(other, "memory")
        os.makedirs(sub)
        push = {"hook_event_name": "pre_tool", "session_id": "s", "cwd": sub, "tool_name": "file_system.bash",
                "tool_input": {"command": "git push --force"}}
        rc, out = self.run_command(command, sub, push)
        self.assertEqual((rc, json.loads(out)["decision"]), (0, "deny"))
        stranger = os.path.realpath(tempfile.mkdtemp(prefix="jv2-stranger-"))
        self.addCleanup(shutil.rmtree, stranger, True)
        shutil.copytree(os.path.join(self.repo, ".claude"), os.path.join(stranger, ".claude"))  # not set up here
        rc, out = self.run_command(command, stranger, dict(push, cwd=stranger))
        self.assertEqual((rc, out), (0, ""), "outside the companies set up here the guard runs nothing")
        nested = os.path.join(other, "inner")
        shutil.copytree(os.path.join(self.repo, ".claude"), os.path.join(nested, ".claude"))
        self.fix(nested)
        rc, out = self.run_command(self.hook_command(self.guard(), "juvant-limits").replace("exec python3", "echo"),
                                   nested, {})
        self.assertEqual(out, os.path.join(nested, ".claude", "hooks", "juvant_hooks.py") + " vibe-limits",
                         "a company inside another one runs its own limits")
        os.remove(os.path.join(other, ".claude", "juvant-os.json"))
        unmounted = "/Volumes/jv2-not-mounted-" + str(os.getpid())
        with open(os.path.join(self.home, "hooks.toml"), encoding="utf-8") as f:
            text = f.read()
        with open(os.path.join(self.home, "hooks.toml"), "w", encoding="utf-8") as f:
            f.write(re.sub(r'(# juvant-os companies: \[)', '\\g<1>"' + unmounted + '", ', text))
        self.fix()
        self.assertNotIn(f'"{other}"', self.guard(), "a folder that's no longer a company leaves the guard")
        self.assertIn(unmounted, self.guard(), "a company on a disk not mounted now keeps it")

    def test_the_project_hook_fails_closed_without_the_company(self):
        self.fix()
        command = self.hook_command(self.read(".vibe/hooks.toml"), "juvant-limits")
        rc, out = self.run_command(command, self.repo, {"hook_event_name": "pre_tool", "session_id": "s", "cwd": self.repo,
                                                        "tool_name": "file_system.bash", "tool_input": {"command": "ls"}})
        self.assertEqual((rc, json.loads(out)["decision"]), (0, "allow"))
        nowhere = tempfile.mkdtemp(prefix="jv2-nowhere-")  # vibe --add-dir <company>, started elsewhere
        self.addCleanup(shutil.rmtree, nowhere, True)
        rc, _ = self.run_command(command, nowhere, {})
        self.assertNotEqual(rc, 0, "a strict hook that fails blocks the call")

    def test_a_key_the_company_sets_too_is_reported_not_written(self):
        self.write(".vibe/config.toml", 'skill_paths = ["mine"]\n')
        self.write(".vibe/hooks.toml", 'hooks = []\n')
        p = self.fix()
        self.assertEqual(self.read(".vibe/config.toml"), 'skill_paths = ["mine"]\n', "left valid, as it was")
        self.assertEqual(self.read(".vibe/hooks.toml"), 'hooks = []\n')
        self.assertIn("sets `skill_paths`", p.stderr)
        self.assertIn("sets `hooks`", p.stderr)
        rc, out, _ = self.run_hook("vibe-session-start", {"hook_event_name": "session_start", "session_id": "v",
                                                          "source": "startup", "cwd": self.repo})
        self.assertIn("config.toml sets `skill_paths` itself", out["system_message"])

    def test_session_start(self):
        rc, out, _ = self.run_hook("vibe-session-start", {"hook_event_name": "session_start", "session_id": "v1",
                                                          "source": "startup", "cwd": self.repo, "agent_name": "default"})
        context = out["hook_specific_output"]["additional_context"]
        self.assertIn("# Acme manifesto", context, "AGENTS.md can't import it")
        self.assertIn("isn't fully set up for Mistral Vibe", out.get("system_message", ""))
        with open(os.path.join(self.repo, "state", "session-agents.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["v1"], "cos")
        env = self.env()
        subprocess.run([sys.executable, SCRIPT, "fix-registration"], env=env, capture_output=True, timeout=20)
        p = subprocess.run([sys.executable, SCRIPT, "vibe-session-start"], input=json.dumps(
            {"hook_event_name": "session_start", "session_id": "v2", "source": "startup", "cwd": self.repo}),
            capture_output=True, text=True, env=env, timeout=20)
        self.assertNotIn("system_message", json.loads(p.stdout), "nothing to warn about once it's set up")

    def test_claude_code_companies_get_no_vibe_files(self):
        self.write(".claude/juvant-os.json", json.dumps({"version": "v2.3.0"}))
        self.fix()
        self.assertFalse(os.path.exists(os.path.join(self.repo, ".vibe")))
        self.assertFalse(os.path.lexists(os.path.join(self.repo, "AGENTS.md")))
        self.assertFalse(os.path.exists(os.path.join(self.home, "hooks.toml")))
