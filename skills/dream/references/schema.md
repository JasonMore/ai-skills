# Ledger schema and status flow

The ledger is `~/.copilot/dream/ledger.db`. Set `DREAM_HOME` to move it. Set
`DREAM_SESSION_STORE` to read another session store. The tests use both.

## Files in the dream folder

| File | Content |
|---|---|
| `ledger.db` | SQLite ledger. |
| `report.md` | The last report. `report` rewrites it. |
| `rules.md` | All live rules, grouped by status. `report` rewrites it. |

## Tables

| Table | Key columns |
|---|---|
| `rules` | `title`, `wrong_behavior`, `right_behavior`, `rule_text`, `scope`, `status`, `repeat_count`, `session_count`, `first_seen`, `last_seen`, `revision`, `active_since`, `recurrences`, `weak_count`, `merged_into` |
| `corrections` | `rule_id`, `turn_id` (unique), `session_id`, `turn_index`, `ts`, `session_started`, `repository`, `wrong_behavior`, `right_behavior`, `user_text` |
| `judgments` | `turn_id` (key), `is_correction`, `reason`. Every judged turn is here, so no turn is judged twice. |
| `events` | `ts`, `rule_id`, `kind`, `detail`, `actor`. An audit log of each change. The actor is `nightly` or `dashboard`. |
| `merge_snapshots` | Source and target state, moved corrections, and undo time for each merge. |
| `meta` | `watermark`, `scanned_through`, `last_scan_at`, `pending_render`, `render_overflow`, run summary cursor |

`repeat_count` is the number of corrections for the rule. `session_count` is
the number of distinct sessions. `score` and `record` recompute both.

## Watermark

The watermark is a turn id in the session store. `scan` reads turns above it.
`commit-watermark` moves it up. It moves down only with `--rewind`. A rewind
logs a `rewind` event and moves `scanned_through` back, so no rule heals on
turns that were not fully judged. Judged turns stay judged. `record` stores judgments
before the watermark moves, and `scan` skips judged turns. So a run that fails
in the middle loses nothing and counts nothing twice.

## Status flow

| Status | Meaning | Next |
|---|---|---|
| `candidate` | New. Not enough repeats. | `ready` when `score` sees at least 2 corrections in at least 2 different sessions. |
| `ready` | Repeats. Not in effect. | The user promotes a user rule in the dashboard. Nightly promotes repository rules as proposals. |
| `queued` | Chosen for the instructions file. Not in effect until pushed. | `activate` after the push |
| `proposed` | Repository rule written in the report. Not in effect. | `promote --via manual` after the user applies it |
| `active` | In effect. The clock runs from `active_since`. | `healed` or `weak` |
| `weak` | The correction came back. Still in the file. | Nightly rewrites it once. After a second weak result, the user reviews it. |
| `healed` | 14 days with no recurrence, and the scan covered them. | `weak` if it recurs |
| `merged`, `retired` | Not tracked. | None |

A recurrence is a correction linked to the rule when both are true:

- The correction turn is after `active_since`.
- The session started after `active_since`. An older session never loaded the rule.

`strengthen` edits a `candidate` or `ready` rule without promoting it. It
increments the revision and logs the old and new text in `edited`. For a rule
already in effect, `strengthen --via instructions` puts the rule back to
`queued` with the new text and logs the old and new text in `strengthened`.
The clock restarts at the next `activate`. `weak_count` keeps its value.

`dashboard` includes retired rules and their corrections. It omits merged
rules because their corrections now belong to the rule they joined. The
dashboard command also returns recent events, merge history, pending pushes,
cap overflow, the last run summary, and the decision queue. It is read only.
`dashboard --run-id N` reads the nightly events between two report IDs. It
omits the pair list if the judgment times do not match the report counts or
correction IDs. `dashboard --turn-id N` reads the original exchange only
for a judged turn with a matching session ID and turn index.

`merge` stores the source rule and moved correction ids before it changes
them. `unmerge --merge-id N` restores them. Undo later merges first. The
command can check the source and target revisions with `--if-current`.

## Self-healing measure

Each ended measurement window is a `healed` event or a `weak` event. The heal
rate in the report is `healed / (healed + weak)`.

## Instructions block

`render-instructions` rewrites only the text between these two markers.
They must appear once each in the target file.

```markdown
## Learned corrections (managed by dream)
<!-- dream:start -->
Dream rewrites this block each night from corrections that repeat. Do not edit it by hand.

- Indent code with spaces. Never write a tab character.
<!-- dream:end -->
```

The block holds `user` scope rules in status `active`, `weak`, `healed`, and
`queued`. Rules already in effect come first. The cap is 30. Extra rules go to
`overflow` and the report. `--dry-run` shows the result and changes nothing.
The command prints a `commit_message` with the changed rules in the body.
