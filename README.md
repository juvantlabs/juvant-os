<div align="center">

# 🧭 juvant-os

### Run your company with an AI Chief of Staff, without losing control of it.

One agent you talk to, three advisors who never veto,<br>
memory you can read in git, and hard limits that hold.

[![CI](https://github.com/juvantlabs/juvant-os/actions/workflows/v2.yml/badge.svg)](https://github.com/juvantlabs/juvant-os/actions/workflows/v2.yml)
[![Release](https://img.shields.io/github/v/release/juvantlabs/juvant-os?label=release)](https://github.com/juvantlabs/juvant-os/releases/latest)
[![License: MIT](https://img.shields.io/badge/license-MIT-yellow.svg)](LICENSE)
[![Runs on Claude Code](https://img.shields.io/badge/runs%20on-Claude%20Code-blueviolet)](https://docs.anthropic.com/en/docs/claude-code)
[![Runs on Mistral Vibe](https://img.shields.io/badge/runs%20on-Mistral%20Vibe-orange)](https://github.com/mistralai/mistral-vibe)
[![Runs on GitHub Copilot CLI](https://img.shields.io/badge/runs%20on-GitHub%20Copilot%20CLI-black)](https://github.com/github/copilot-cli)

[**Quick start**](#-quick-start) · [**How it works**](#%EF%B8%8F-how-it-works) · [**Hard limits**](#%EF%B8%8F-hard-limits) · [**Claude Code, Vibe or Copilot**](#-claude-code-mistral-vibe-or-github-copilot) · [**Skills**](#-skills) · [**Extensions**](#-extensions) · [**Try Morvento**](#-try-it-on-morvento)

</div>

---

## ✨ What is juvant-os?

juvant-os turns a private git repository into a small company's operating system. You open the repository in an agent program, [Claude Code](https://docs.anthropic.com/en/docs/claude-code), [Mistral Vibe](https://github.com/mistralai/mistral-vibe) or [GitHub Copilot CLI](https://github.com/github/copilot-cli), and work from there.

You, the CEO, talk to one agent: your **Chief of Staff**. It does the small things itself and hands the rest to collaborators. Before anything is signed, sent or paid, **legal**, **finance** and **ethics** read it with fresh eyes. They advise; you decide.

Everything the company knows is plain markdown in its own repository: decisions, facts, journal, deadlines. Nothing runs behind your back. A few rules aren't left to the model at all: **a hook checks them before every tool call.**

<table>
<tr>
<td width="33%" valign="top">

### 🗣️ One conversation
The Chief of Staff is the only agent you have to talk to. It briefs collaborators, keeps track of what's open, and tells you what's waiting for you.

</td>
<td width="33%" valign="top">

### 📜 One manifesto
A single page says how your company thinks. Every agent gets it at the start of every session, so your values reach cases no rule foresaw.

</td>
<td width="33%" valign="top">

### 🔒 Hard limits
Agents draft, you send. No payments. No secrets in the repo. Nothing overwritten or deleted without you. Enforced by a hook, not left to good intentions.

</td>
</tr>
</table>

---

## 🏗️ How it works

```mermaid
flowchart LR
    CEO(["👤 CEO"]) <--> CoS["🧭 Chief of Staff<br/><i>CLAUDE.md + manifesto</i>"]
    CoS --> C["🤝 Collaborators<br/><i>subagents or sessions</i>"]
    CoS -. "before it's signed, sent or paid" .-> R["⚖️ Legal · 💶 Finance · 🌱 Ethics<br/><i>fresh-context reviewers</i>"]
    CoS <--> M[("🧠 memory/<br/><i>markdown in git</i>")]
    H{{"🛡️ Hooks<br/>hard limits"}} -. "every tool call" .- CoS
    H -. "every tool call" .- C
```

| Piece | What it is | Where it lives |
|---|---|---|
| 🧭 **Chief of Staff** | Your counterpart. Does small work itself, gives bigger work to collaborators, brings decisions back to you with a recommendation. | `CLAUDE.md` (Vibe reads it through `AGENTS.md`, a link to it; Copilot reads it directly) |
| 📜 **Manifesto** | One page: who you are, what you value, how you decide, what you never do, how you sound. | `manifesto.md` |
| ⚖️💶🌱 **Advisors** | Legal, finance and ethics. Reviewers that return a verdict and findings, never a decision. Each has a name and a role card with your positions: payment terms, liability caps, cash buffer, the lines you hold. | `roles/*.md`, `.claude/agents/` |
| 🤝 **Collaborators** | Marketing, technology, anything else: agents with a brief and the right skills. | started on demand |
| 🧠 **Memory** | Decisions, durable facts, a daily journal, deadlines, project cards. Searchable with `grep`, reviewable in every commit. | `memory/` |
| 🛡️ **Hooks** | The hard limits, the manifesto at session start, private files, an activity log. | `.claude/hooks/` |

---

## 🛡️ Hard limits

The same in every session, for every agent, checked before the tool runs:

| | Limit | In practice |
|:-:|---|---|
| ✉️ | **Outbound is draft-only** | Agents draft mail, posts, invites and contracts. Sending, forwarding, replying, publishing and sharing are denied: the CEO sends. |
| 💳 | **No money movement** | Payments, transfers, refunds and issuing invoices are denied. Reading the bank and the invoices is fine. Money moves in the vendor's own UI, by the CEO. |
| 🔑 | **No secrets** | Secret-shaped text is refused in files, memory and commands. The CEO stores secrets from their own terminal. |
| 🗑️ | **Nothing lost without the CEO** | Overwriting, deleting, moving or renaming documents and mail, `git reset --hard` and `git clean -f` ask the CEO. Force push is denied. Creating never asks. |

A company can **add** its own rules in `.claude/limits-company.json`, but never remove one. The `private-file` skill makes a file **private** to some roles only. For a long unattended task, the CEO approves an **authorization** once, at the start; money, outbound and secrets stay denied anyway.

> [!IMPORTANT]
> The hard limits are **guardrails against mistakes, not isolation.** They stop an agent from doing the wrong thing by accident. They aren't a sandbox against a determined attacker on your machine.

> [!WARNING]
> **Browser and screen control are outside the limits.** A browser extension such as Claude in Chrome, or computer use, works by clicking and typing in pages and apps where you're signed in. To the limits, a click on "Send" or "Pay" there is like any other click. Use them only in a session you're watching, never in an unattended task.

---

## 🔀 Claude Code, Mistral Vibe or GitHub Copilot

A company runs on one program, chosen at setup. All three run the same Chief of Staff, advisors, memory, skills and hard limits: one rule engine checks the limits, with a small adapter for each program.

| | Claude Code | Mistral Vibe | GitHub Copilot CLI |
|---|:-:|:-:|:-:|
| Chief of Staff, advisors, memory, manifesto | ✅ | ✅ | ✅ |
| Hard limits | ✅ | ✅ | ✅ |
| A limit that asks the CEO | asks | blocks, and says why | asks (blocks in `-p` and autopilot) |
| Files private to some roles | ✅ | only the Chief of Staff's own session reads them | ✅ |
| Skills | ✅ all 32 | ✅ all but the three below | ✅ all but the three below |
| Collaborator sessions in the background (`start-collaborator`) | ✅ | ➖ subagents only | ➖ subagents only |
| Long unattended tasks (`long-task`) | ✅ | ➖ | ➖ |
| Dashboard published on claude.ai (`dashboard`) | ✅ | ➖ | ➖ |
| Remote Control from your phone | ✅ | ➖ | ➖ |

Vibe can't ask the CEO from a hook. So a call that Claude Code would put to the CEO, such as a change in `.claude/` or to the private-file registry, is blocked on Vibe: the agent tells the CEO what it meant to do, and the CEO does it themselves.

Copilot reads the company's `.claude/` folder as it is: `CLAUDE.md`, the advisors, the skills and the hooks. Copilot is billed by usage, unlike a flat Claude plan: check its pricing before long sessions.

---

## 🧰 Skills

32 skills ship with the framework. The Chief of Staff and the advisors load them when a task matches.

| | Area | Skills |
|:-:|---|---|
| ⚖️ | **Legal** | `review-contract` · `triage-nda` · `legal-risk-assessment` · `compliance-check` · `vendor-check` |
| 💶 | **Finance** | `cash-flow-snapshot` · `invoice-chase` · `month-end-prep` · `reconciliation` · `variance-analysis` · `financial-statements` |
| 📣 | **Marketing** | `brand-review` · `campaign-plan` · `content-creation` · `competitive-brief` |
| 💼 | **Running the business** | `business-pulse` · `monday-brief` · `inbox-manager` · `proposal-builder` |
| 🧠 | **Memory** | `decision` · `knowledge` · `new-project` · `wrap-up` |
| 🤝 | **Working with agents** | `start-collaborator` · `long-task` |
| 🔐 | **Control** | `private-file` · `project-repo` · `dashboard` |
| 🔄 | **Framework** | `update` · `extensions` · `bugfix` · `country-pack` |

Many legal, finance, marketing and small-business skills are adapted from [anthropics/knowledge-work-plugins](https://github.com/anthropics/knowledge-work-plugins) (Apache 2.0): company context, draft-only outbound, local practice. Details in [`framework/skills/THIRD_PARTY.md`](framework/skills/THIRD_PARTY.md).

**Country packs.** Skills are country-neutral. A country pack adds local legal, tax, marketing and format rules. 🇮🇹 **Italy** ships today (`--country it`: e-invoicing, F24, GDPR practice, formats). For another country, the `country-pack` skill drafts one with you in the first session.

---

## 🧩 Extensions

An **extension** adds skills, and possibly stricter limits, to the companies that choose it. It's developed and released outside juvant-os: the official ones are in [**juvantlabs/juvant-os-extensions**](https://github.com/juvantlabs/juvant-os-extensions).

What every company needs goes into juvant-os; what only some need becomes an extension. Ask the Chief of Staff, for example *"install the `hello` extension from juvantlabs/juvant-os-extensions"*. It tells you what the extension does and **which new permissions it asks for**, and installs it only after you confirm.

- 📄 **Text only.** Skills and limits, never scripts, hooks or settings.
- 🔒 **Only stricter.** An extension can add rules that deny or ask. It can never loosen a hard limit.
- 📌 **Pinned.** Only published GitHub releases install, pinned to their commit and checked again at every session start.

How to use, write and release one: [juvant-os-extensions](https://github.com/juvantlabs/juvant-os-extensions#readme).

---

## 🚀 Quick start

**You need:** `git`, `bash`, `python3` and `curl` on macOS or Linux, plus [Claude Code](https://docs.anthropic.com/en/docs/claude-code), [Mistral Vibe](https://github.com/mistralai/mistral-vibe) or [GitHub Copilot CLI](https://github.com/github/copilot-cli).

**1. Get an official release.** juvant-os installs from nothing else:

```bash
git clone --branch v2.2.2 https://github.com/juvantlabs/juvant-os.git /tmp/juvant-os
```

**2. Create the company.** On Claude Code:

```bash
bash /tmp/juvant-os/setup.sh ~/Projects/acme --company "Acme" --language English
cd ~/Projects/acme && git init
claude --name cos --remote-control
```

On Mistral Vibe (juvant-os v2.3.0 or later, tested with Vibe 3.2), add `--host vibe` and start `vibe`:

```bash
bash /tmp/juvant-os/setup.sh ~/Projects/acme --company "Acme" --language English --host vibe
cd ~/Projects/acme && git init
vibe
```

Start `vibe` in the company folder itself, not a subfolder, and trust the folder when Vibe asks: otherwise it reads neither the instructions nor the skills nor the advisors.

**The guard.** Vibe applies the company's hard limits only when it loads the company's settings, and it loads them only in a trusted company folder. For the other cases (a folder not trusted yet, a subfolder), setup also writes a guard into your own Vibe settings, `~/.vibe/hooks.toml`, which applies the hard limits to this company anyway.

The guard is in your user folder, not in the company repository, so it exists only on the computer where you ran setup. Anyone who opens the company with Vibe on another computer runs `bash .claude/skills/update/update.sh` in it once, to add the guard there.

When both are loaded, Vibe shows `Duplicate hook name: 'juvant-limits'`. That's expected: Vibe keeps the company's own hook and skips the guard, so the limits run once.

On GitHub Copilot CLI (juvant-os v2.3.0 or later, tested with Copilot CLI 1.0.124), add `--host copilot` and start `copilot`:

```bash
bash /tmp/juvant-os/setup.sh ~/Projects/acme --company "Acme" --language English --host copilot
cd ~/Projects/acme && git init
copilot
```

Trust the folder when Copilot asks: otherwise it reads neither the instructions nor the skills nor the company's hooks. Like on Vibe, setup writes a guard into your own Copilot settings, `~/.copilot/hooks/juvant-os.json`, which applies the hard limits to this company in a folder that isn't trusted; on another computer, run `bash .claude/skills/update/update.sh` once to add it there. In a trusted folder both run, and the stricter answer wins. Leave Copilot's programmatic tool calling off (the default) in a company folder.

Add `--country it` for the Italian pack. You can also pass `--ceo`, `--cos`, `--legal`, `--finance` and `--ethics` names; the Chief of Staff fills in whatever you leave out with you.

**3. In the first session,** the Chief of Staff writes the manifesto with you, names the advisors, fills in the role cards and records the setup as your first decision. Then commit, ideally to a **private** repository.

**4. Stay up to date.** Ask *"is there an update for juvant-os?"*. The `update` skill installs the latest official release. It never touches the files your company has made its own: manifesto, role cards, `CLAUDE.md`, memory.

> [!TIP]
> Found a defect in the framework? The `bugfix` skill sends the fix upstream as a draft pull request, or as a private security report.

---

## 🧪 Try it on Morvento

[`examples/morvento/`](examples/morvento/) is a complete company to play with: a **fictional** Italian B2B software and consulting firm, six people, on Microsoft 365. It has a manifesto, named advisors (Ettore, Greta, Leone), a Chief of Staff called Nora, memory, and test documents with known problems: a client contract with bad clauses, a client who pays late.

```bash
cp -R examples/morvento /tmp/morvento && cd /tmp/morvento
git init && claude
```

Then try *"review the contract in samples/contracts"* or *"who owes us money?"*.

---

## 📁 Repository layout

| Path | What |
|---|---|
| 📦 [`framework/`](framework/) | What `setup` and `update` install in a company: agents, skills, hooks, dashboard, templates, country packs. [`FILES`](framework/FILES) lists every path. |
| 🧰 [`setup.sh`](setup.sh) | Creates a company repository from a release. |
| 🧪 [`examples/morvento/`](examples/morvento/) | The fictional reference company. CI keeps its framework files in sync. |
| ✅ [`tests/`](tests/) | Lint, the `FILES` check, unit and end-to-end tests: `bash tests/run.sh`. |
| 📚 [`docs/`](docs/) | [Moving from v1](docs/migrating-from-v1.md), and how maintainers change the hooks and review adopter fixes. |
| 🧳 [`tools/`](tools/) | The v1 to v2 migration script. |

In a company, the framework lives in `.claude/`, and the hard limits in `.claude/hooks/juvant_hooks.py`, with an adapter for each program. On Mistral Vibe, `update` also keeps `.vibe/` (settings, hooks, the advisors as Vibe subagents) and the `AGENTS.md` link; on GitHub Copilot, `.github/copilot/settings.json` (the Claude Code-only skills off) and the guard.

---

## ↩️ Coming from v1

v1 is frozen on the [`v1` branch](https://github.com/juvantlabs/juvant-os/tree/v1). Instances on v1.22.2 or later sync from there and aren't affected by v2.

> [!WARNING]
> **On an older v1, don't sync from `main`.** Move to v1.22.2 or later from the `v1` branch first. v2 doesn't install over v1: see [moving a company from v1 to v2](docs/migrating-from-v1.md).

v2 is much lighter. Instead of a dozen named C-level agents, a database and scheduled jobs, it has one Chief of Staff, three advisors, markdown memory in git and hooks written in Python.

---

## 🤝 Contributing and security

- 🐛 **Contributions:** see [CONTRIBUTING.md](CONTRIBUTING.md). Companies running juvant-os send framework fixes with the `bugfix` skill.
- 🔐 **Vulnerabilities:** report them privately, as described in [SECURITY.md](SECURITY.md). Please don't open a public issue.

---

<div align="center">

**MIT licensed** · see [LICENSE](LICENSE)

Maintained by [juvantlabs](https://github.com/juvantlabs)

</div>
