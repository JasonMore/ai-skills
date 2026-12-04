# Imported agent skills

These skills support the installed `mattcosta7-mode` agent. The files are copied
without edits from
[mattcosta7/dotfiles at 64291d0](https://github.com/mattcosta7/dotfiles/tree/64291d0fee8e77c307d62a5b5e20e1c4eba800a7/copilot/skills).
[upstream-skills.json](upstream-skills.json) records the full revision, source
paths, original source revisions where supplied, and SHA-256 file hashes.

## Included skills

| Group | Skills |
|---|---|
| Engineering | `principles`, `tdd`, `typescript-best-practices`, `typescript-magician`, `statechart` |
| Writing | `unslop`, `technical-writing`, `documentation` |
| Web and tests | `best-practices`, `benchmark-checklist`, `vite`, `vitest`, `playwright-cli`, `playwright-component-testing`, `playwright-trace` |
| Context and lessons | `recall`, `reflect`, `teach`, `sharpen`, `why`, `blast-radius`, `show-me-your-work`, `correct` |
| Verification and setup | `create-verification-skill`, `maintain-verification-skill`, `setup-mattcosta7`, `ship-check` |
| Coordination | `playbooks`, `babysit`, `arena`, `interrogate` |
| Web reference dependencies | `performance`, `core-web-vitals`, `accessibility`, `web-quality-audit`, `seo` |

`reflect` is the upstream lessons skill. The earlier personal skill with that
name writes performance reflections. It now uses the name
`performance-reflection` and stays only in `~/.copilot/skills`. Its source,
`github/reflect-skill`, is private and has no license, so this public
repository does not include it.

The dotfiles snapshot omits `seo`, but `web-quality-audit` links to it.
The exact `seo` skill and its reference file come from
[addyosmani/web-quality-skills at afa8da9](https://github.com/addyosmani/web-quality-skills/tree/afa8da942115f2961fdbfa80807ea0b232ff6c00/skills/seo).
No unrelated skill replaces a missing name.

## Licenses

| Source | Skills | Notice |
|---|---|---|
| Lauren Tan's pstack, adapted by mattcosta7 | Engineering and workflow skills other than `typescript-magician`; writing skills other than `documentation` | [MIT notice](NOTICE-pstack-LICENSE.txt) |
| Matteo Collina | `documentation`, `typescript-magician` | [MIT license](licenses/mcollina_skills-LICENSE) |
| Addy Osmani | `best-practices` and the five web reference dependencies | [MIT license](licenses/addyosmani_web-quality-skills-LICENSE) |
| Anthony Fu | `vite`, `vitest` | [MIT license](licenses/antfu_skills-LICENSE) |
| Microsoft Playwright | The three Playwright skills | [Apache 2.0 license](licenses/microsoft_playwright-LICENSE) and [NOTICE](licenses/microsoft_playwright-NOTICE) |

The original license references remain in the copied files. The pstack notice
is at the repository root so their relative paths still resolve.

## Limits

The upstream content is preserved rather than rewritten to local style.
Seven imported `SKILL.md` files exceed the local 200-line limit:
`accessibility`, `best-practices`, `core-web-vitals`, `performance`,
`playwright-cli`, `seo`, and `web-quality-audit`.

The repository's quick validator does not accept the upstream `argument-hint`
field in `arena`, `babysit`, `interrogate`, and `ship-check`, or
`user-invocable` in `playbooks`. Those fields remain unchanged. Validate their
YAML, names, descriptions, bundled files, and source hashes separately. Do not
report these five files as passing that validator.
Copilot CLI accepts both fields: `copilot skill list` (version 1.0.120)
shows all five skills without errors, and its skill schema reads
`argument-hint`. No metadata change is necessary.

Installing guidance does not install its runtime tools. `babysit` needs Bash,
`gh`, and `jq`; its scripts are included. Playwright work needs compatible
project packages, browser tools, and browser engines. Vite and Vitest guidance
does not authorize a project upgrade. Inspect project versions before use.

Some workflows name Architect, Builder, Tester, Reviewer, PR Shepherd, or a
`ship-check` dynamic workflow. These agents and workflows are not installed by
this skill import. Their named execution paths need those separate components;
do not claim they are available or start a replacement workflow automatically.
`ship-check` also documents a manual path.

## Persistent installation

The installed links use the permanent checkout at
`~/.local/share/ai-skills`, not a session worktree. That checkout retains the
import commit and its source files after the session worktree is removed.
Existing skills and links from other sources stay unchanged.

For later updates, inspect that checkout's branch, changes, and installed link
targets first. Update it from the intended GitHub revision without discarding
local edits. Run its `install` script with the selected skill names. The
installer refuses conflicting targets instead of deleting or redirecting them.
