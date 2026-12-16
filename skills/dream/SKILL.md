---
name: dream
description: >
  Nightly learning loop for Copilot corrections. Reads the local Copilot session
  store, records every time the user corrected the agent in a SQLite ledger at
  ~/.copilot/dream/ledger.db, merges duplicates, promotes rules that repeat into
  the managed block of the dotfiles Copilot instructions file, and measures
  whether each rule works. Use when the prompt contains [dream-run], or when the
  user asks to run dream, review corrections, check learned rules, or see the
  Dream report or dashboard.
---

# Dream

Dream learns from corrections. A correction is a time the user told the agent
that it was wrong. The ledger keeps each correction and links it to a rule.
When a rule repeats, dream promotes it to the user's instructions file. Then
dream checks if the correction comes back. If it does not, the rule works.
If it does, the rule is weak and dream writes a stronger one.

Read these files before the first run:

- [judging and writing rules](references/judging.md)
- [ledger schema and status flow](references/schema.md)
- [nightly automation prompt](references/nightly-prompt.md)

## Command

All work goes through one script. It uses only the Python standard library.

```bash
DREAM="python3 $HOME/.copilot/skills/dream/scripts/dream.py"
```

The ledger lives in `~/.copilot/dream/`. Set `DREAM_HOME` to use another folder.
The script opens `~/.copilot/session-store.db` read-only. It never writes there.

| Command | Use |
|---|---|
| `init [--since-days N]` | Set the first watermark. Run once. |
| `scan [--limit N] [--first-turns]` | Print new pairs as JSON lines, best score first. Read only. |
| `rules [--status a,b] [--compact]` | List rules for duplicate matching. |
| `show --rule-id N` | One rule with its corrections and events. |
| `record` | Store judgments from stdin. Safe to run twice. |
| `commit-watermark --id N [--rewind]` | Move the watermark after `record` works. `--rewind` allows a lower id. |
| `score` | Update counts. Move rules through the status flow. |
| `promote --rule-id N --via V` | `instructions`, `proposal`, or `manual`. |
| `strengthen --rule-id N --rule-text T --via V` | Edit a rule. A candidate or ready rule keeps its status. |
| `render-instructions --target FILE` | Rewrite the dream block in the file. |
| `activate --ref SHA` | Start the clock for pushed rules. |
| `merge --from-id A --into-id B` | Merge a duplicate rule. |
| `retire --rule-id N` | Stop tracking a rule. |
| `report [--note T]` | Write `report.md` and `rules.md`. |
| `status` | Show the watermark and counts. |
| `dashboard` | Read rules, corrections, and self-healing results as JSON. |

## Local review

When the user asks to review rules on their laptop, open the `dream-dashboard`
canvas with input `{}`. Do not run the nightly workflow for a review. The
`summary` action reads counts without returning the user's words. If the canvas
is not available, run `./install dream` in the permanent ai-skills checkout
and reload extensions.

The dashboard reads the local ledger. It does not collect turns from other
machines. Select a rule to see the original corrections. Choose:

- **Promote** to skip the repeat threshold. A user rule goes into the queue
  for the next nightly dotfiles update. A repository rule becomes a proposal.
- **Edit** to change the text. An edit to a user rule already in effect goes
  back into the queue. It does not start a new check until the push succeeds.
- **Reject** to retire the rule. Dream keeps its history. The next nightly
  update removes it from the instructions.

The buttons use `promote --force`, `strengthen`, and `retire` with
`--if-current STATUS:REVISION`. If the rule changed, refresh before you retry.
Cloud agents get the instructions from dotfiles, not from the dashboard.

## Nightly workflow

The automation prompt has the marker `[dream-run]`. The scan skips every
session that has this marker, so the nightly run never learns from itself.

1. Run `$DREAM status`. If there is no watermark, run `$DREAM init --since-days 7`.
2. Learn from new turns. Repeat until `remaining` is `false` or you have judged
   600 pairs in this run:
   1. Run `$DREAM scan --limit 40`. The last line has `"type": "batch"`.
   2. Run `$DREAM rules --compact` and `$DREAM rules --compact --status retired`
      to match both live and rejected rules.
   3. Judge every pair. Follow [judging](references/judging.md). A pair is a
      correction only when the user says an earlier agent action was wrong,
      unwanted, or against a known preference. The keyword score only sorts the
      pairs. Never skip a pair because its score is 0. Many real corrections
      have no keyword. Quiet pairs have short text, so they are cheap to judge.
   4. Send all judgments to `$DREAM record` on stdin. Include the non-corrections.
      Then the next run does not judge them again.
   5. Run `$DREAM commit-watermark --id <watermark_to>`. Do this only after
      `record` succeeds. If the run fails first, no turn is lost.
3. Run `$DREAM score`. Read the `changes` it prints.
4. Look for duplicate rules in `$DREAM rules --compact`. Merge them with `merge`.
5. Promote rules that are `ready`:
   - `user` scope: check that `rule_text` is clear and under 200 characters.
     Then run `promote --rule-id N --via instructions`. This queues the rule.
   - Repository scope: run `promote --rule-id N --via proposal --ref owner/repo`.
     The proposal goes in the report only. Do not open pull requests.
6. Rewrite rules that are `weak`. Run `$DREAM show --rule-id N`, read the
   corrections that came back, and write a stronger `rule_text`. Make the
   trigger more exact, add the reason, or name the wrong action.
   Run `strengthen --via instructions` for `user` scope or `--via proposal`
   for a repository.
7. Update the instructions file. Follow the next section.
8. Run `$DREAM report` with one `--note` for each skipped or failed step.
   Print `~/.copilot/dream/report.md` in your final answer.

## Update the dotfiles instructions file

The main channel for `user` rules is the managed block in
`/Users/jasonmore/code/dotfiles/.copilot/copilot-instructions.md`. Local sessions
and cloud agents both read this file. Only dream may edit the text between
`<!-- dream:start -->` and `<!-- dream:end -->`.

Set `DOT=/Users/jasonmore/code/dotfiles` and `FILE=$DOT/.copilot/copilot-instructions.md`.
Stop this step and add a report note if any check fails. Queued rules stay
queued and the next night tries again. Never use `--force` for pushes.

1. `git -C $DOT branch --show-current` must print `main`.
2. `git -C $DOT status --porcelain -- .copilot/copilot-instructions.md` must print nothing.
3. `git -C $DOT pull --ff-only` must succeed.
4. Run `$DREAM render-instructions --target $FILE`. It fails if the markers are
   missing or duplicated. It changes nothing outside the markers. The JSON has
   `changed`, `commit_message`, `queued`, and `overflow`.
5. If `changed` is `true`, commit only that file with the `commit_message`:
   `git -C $DOT commit -m "<commit_message>" -- .copilot/copilot-instructions.md`.
   If signing fails, commit again without signing. Never make an empty commit.
6. Run `git -C $DOT push origin main`. If the push fails, add a report note and stop.
7. If the push worked (the branch is not ahead of origin) and `queued` is not
   empty, run `$DREAM activate --ref $(git -C $DOT rev-parse HEAD)`. This
   starts the self-healing clock. Do not run it before the push.
8. The block holds at most 30 rules. Rules over the cap are in `overflow` and
   in the report. They are not added. The user consolidates them by hand.

Only rules that are in the pushed file count as active. New sessions load the
file at the start. A correction in a session that began before `activate` does
not count against the rule.

## Self-healing

- An `active` rule with no recurrence for 14 days is `healed`. The scan must
  cover the whole window before dream calls a rule healed.
- A rule is `weak` when the same correction returns in a session that started
  after the rule went active. The rule stays in the file until you strengthen it.
- A healed rule that recurs becomes `weak` again.

## Rules for the agent

- Judge only the user's words. Do not treat agent reports, automation prompts,
  or kickoff text as corrections.
- Do not put secrets, tokens, internal URLs, or private repository names in
  `rule_text`. The dotfiles repository may be public.
- Do not edit the instructions file by hand. Use `render-instructions`.
- Do not delete or edit `ledger.db` with SQL. Use the commands.
- To judge old turns again, run `commit-watermark --id N --rewind`. Turns that
  already have a judgment stay skipped, so nothing counts twice.

## Check your work

Run the tests after any change to this skill:

```bash
python3 -m unittest discover -s ~/.copilot/skills/dream/tests
```
