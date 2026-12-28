# Agent skills

## Issue tracker: GitHub

Issues and PRDs for this repo live as GitHub issues. Use the `gh` CLI for all operations.

Repository: `cfoucher/frame-curator`.

### Conventions

- Create: `gh issue create --title "..." --body "..."`
- Read: `gh issue view <number> --comments`
- List: `gh issue list --state open`
- Comment: `gh issue comment <number> --body "..."`
- Label: `gh issue edit <number> --add-label "..."` or `--remove-label "..."`
- Close: `gh issue close <number> --comment "..."`

### Pull requests as a triage surface

**PRs as a request surface: no.**

GitHub shares one number space across issues and pull requests. Resolve an
ambiguous reference such as `#42` with `gh pr view 42`, falling back to
`gh issue view 42`.

### Skill operations

When a skill says “publish to the issue tracker”, create a GitHub issue.

When a skill says “fetch the relevant ticket”, run:

`gh issue view <number> --comments`

### Wayfinding operations

A wayfinding map is an issue labelled `wayfinder:map`. Its child tickets use
`wayfinder:<type>`, where the type is `research`, `prototype`, `grilling`, or
`task`.

Use GitHub sub-issues and native issue dependencies when available. Otherwise,
use task lists and `Blocked by: #<number>` references.

Claim a ticket with `gh issue edit <number> --add-assignee @me`. Resolve it by
adding the result as a comment and closing the issue.

## Triage labels

| Canonical role    | GitHub label       | Meaning                                  |
| ----------------- | ------------------ | ---------------------------------------- |
| `needs-triage`    | `needs-triage`     | Maintainer needs to evaluate the issue   |
| `needs-info`      | `needs-info`       | Waiting for more information             |
| `ready-for-agent` | `ready-for-agent`  | Fully specified and ready for an agent   |
| `ready-for-human` | `ready-for-human`  | Requires human implementation            |
| `wontfix`         | `wontfix`          | Will not be actioned                      |

When a skill mentions a canonical role, use the corresponding GitHub label.

## Domain docs

This repository uses a single-context domain-documentation layout.

### Before exploring

Read these files when they exist:

- `CONTEXT.md` at the repository root
- Relevant ADRs under `docs/adr/`
- `docs/maintainers.md` for technical notes and release checks

If they do not exist, proceed silently. Domain-modeling skills create them
lazily when terminology or architectural decisions are actually resolved.

### Use the glossary vocabulary

Use domain terms as defined in `CONTEXT.md` in issue titles, proposals, tests,
and implementation work. Avoid synonyms that the glossary explicitly rejects.

If a required concept is missing, reconsider whether it belongs to the domain
or note it for domain modeling.

### Flag ADR conflicts

If proposed work contradicts an existing ADR, surface the conflict explicitly
instead of silently overriding the recorded decision.
