# framework/

Everything `setup` and `update` copy into a company repo. Generic: nothing here names a company.

| Folder | Holds | In a company repo |
|---|---|---|
| `agents/` | `legal`, `finance`, `ethics`, `collaborator` | `.claude/agents/` (on Mistral Vibe, also as `.vibe/agents/*.toml`) |
| `skills/` | our skills and the vendored ones | `.claude/skills/` |
| `hooks/` | hard limits (one engine, an adapter each for Claude Code, Mistral Vibe and GitHub Copilot), culture injection, self-check, activity log | `.claude/hooks/` |
| `dashboard/` | the read-only page generator | `.claude/dashboard/` |
| `templates/` | `CLAUDE.md`, `manifesto.md`, `roles/`, `settings.json` | copied once by `setup`, then owned by the company |

`FILES` lists the framework-owned paths. Templates are copied by `setup` only; `update` never overwrites what the company has made its own. On Mistral Vibe, `update` also writes `.vibe/` and `AGENTS.md` (a link to `CLAUDE.md`), and the guard in `~/.vibe/hooks.toml`; on GitHub Copilot, `.github/copilot/settings.json` and the guard in `~/.copilot/hooks/juvant-os.json`: see the hook registration sections of `hooks/juvant_hooks.py`.
