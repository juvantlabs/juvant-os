---
name: new-project
description: "Start a new project's memory: memory/projects/<slug>/ with its card, decisions, knowledge and journal. Use when the CEO starts a project, or when work keeps coming back to a project that has no folder yet."
---

# Start a project

A project's memory lives in `memory/projects/<slug>/`, apart from the company's own memory, so it can be closed or handed over by moving one folder.

1. Agree a short slug with the CEO (lowercase, hyphens: `assist-2-launch`, `website-redesign`). Check `memory/projects/` for an existing one.
2. Create `memory/projects/<slug>/README.md` from `.claude/skills/new-project/project-README.md`, filling the name, today's date and what the CEO has told you of the goal, people and where things live. Leave unknown sections with their comment.
3. Create `decisions/`, `knowledge/` and `journal/` inside it (an empty `.gitkeep` in each).
4. Add the project to `memory/map.md` (one line: name, folder, code repo if any).
5. **Code repository.** Ask the CEO whether the project will have code. If it will and the company names a project template (a line `Project template: <owner>/<repo>` in its `CLAUDE.md`), say that the repository starts from it, one product per repository unless the company's standard says otherwise, and give the command for the CEO to run: `gh repo create <owner>/<slug> --private --template <owner>/<repo>`. If the code will belong to another company (for example a partner's new company), say that the company's own reusable components should reach it as versioned packages, not copied code, and ask the CEO before starting it from the template.
6. Fill **Repositories and audience** in the card: each repository and who reads it. For each repository the project owns, offer to link it with the `project-repo` skill (hard limits and manifesto in that repository; `--shared-with` when people outside the company read it).
7. Record the start with the `decision` skill, in the project's `decisions/`.

When a project ends: set `status: closed` in its card, write a last journal entry, and record the decision. The folder stays for the history.
