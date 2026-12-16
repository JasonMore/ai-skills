# Nightly automation prompt

Use this text as the prompt of the daily automation. The marker `[dream-run]`
must stay in the prompt. The scan skips every session that has it, so the
nightly run does not learn from itself.

```text
[dream-run] Run the nightly dream pass. Work alone and do not ask questions.

Use the `dream` skill. Read its SKILL.md and the three files in its references folder first. Then follow the nightly workflow in order:

1. Check status. If the ledger has no watermark, run init with --since-days 7.
2. Scan, judge, record, and commit the watermark in batches of 40. Stop when no pairs remain or after 600 pairs.
3. Run score. Merge duplicate rules.
4. Promote ready rules. Use --via instructions for user scope and --via proposal for repository scope. Rewrite weak rules with strengthen.
5. Update the dotfiles instructions file as the skill describes. Use the checkout at /Users/jasonmore/code/dotfiles. Skip this step and add a report note if the branch is not main, the instructions file has uncommitted changes, or git pull --ff-only fails. Commit only that file, only when it changed. If signing fails, commit without signing. Push to main. Never force push. Run activate only after the push works.
6. Write the report with one note for each step that was skipped or failed. Print report.md as your final answer.

Do not open pull requests. Do not write to the session store. Do not change ledger.db with SQL. If a step fails, add a note and go on to the next step.
```

## Schedule

Run it once a day, at night, on the laptop that holds the session store and the
dotfiles checkout. Use any hour when no one is working in the dotfiles repository.
