# AI Skills

Personal AI agent skills. This repository is the source of truth for skills installed in `~/.copilot/skills/`.

## Install

```bash
./install
```

The installer symlinks each directory under `skills/` into `~/.copilot/skills/`.
It checks all targets first. If a target is a directory, file, or link to a
different location, it stops without replacing it. Existing links to the same
source stay unchanged.

The installer can replace an old link into the retired imported-skills
directory in `~/.local/share/`. After all checks pass, it removes each such link
in `~/.copilot/skills/` that no skill in this repository replaces. It keeps such
a link for a skill in this repository until you install that skill. It does not
remove directories, files, or other links.

To install only selected skills:

```bash
./install aidr create-pr
```

On a laptop, `./install dream` also links `extensions/dream-dashboard/` into
`~/.copilot/extensions/`. Reload extensions in Copilot, then ask to open the
[Dream dashboard](skills/dream/SKILL.md#local-review). The installer skips the
canvas in Codespaces.

Run the installer from a permanent checkout. Links point to that checkout, so
do not install from a temporary worktree.

Meeting Notes is maintained in `JasonMore/work_notes` under
`.github/skills/meeting-notes-skill/`. Run that skill's `install` script to keep
its user-level link. This installer does not replace it.

## Add or update a skill

1. Create or edit the skill under `skills/`.
2. Run its tests and validation.
3. Run `./install` to refresh local links.
4. Commit and push the change to GitHub.
