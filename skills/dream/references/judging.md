# Judging corrections and writing rules

## What a pair holds

`scan` prints one JSON line for each user message that might be a correction.

| Field | Meaning |
|---|---|
| `turn_id` | The row id in the session store. Use it in every judgment. |
| `user_message` | What the user wrote. Long text is cut in the middle. |
| `prev_assistant_response` | What the agent did just before. `null` for the first turn. |
| `prev_user_message` | What the user asked just before. |
| `repository` | The repository of the session. Use it for repository scope. |
| `score`, `signals` | A cheap keyword score. It only sorts the pairs. A score of 0 does not mean "not a correction". |

The scan already skips empty text, system notices, relayed coordinator
messages, already judged turns, and sessions with `[dream-run]`. It also skips
the first message of each session. That message cannot correct an earlier turn.
It is a kickoff or an automation prompt. Use `scan --first-turns` to see them.
Long messages get a lower score, because a real correction is usually short.
The score never hides a pair. Pairs with no keyword signal are shorter, so they cost less to read.

## Decide: correction or not

A correction needs two things:

1. The user says that an earlier agent action or answer was wrong, unwanted,
   or against a known preference.
2. The user says or shows what the agent should do instead.

| Message | Judgment |
|---|---|
| "no, I said use spaces" after the agent used tabs | Correction |
| "undo it, that only works on this computer" | Correction |
| "all my work content is included and not private" after the agent added a privacy caveat | Correction. It has no keyword, and it fixes an unwanted caveat. |
| "why are you driving the canvas directly vs use the cli?" | Correction. It is a question, but it names a better way. |
| "now add tests" | Not a correction. It is a new request. |
| "do it", "sure merge it" | Not a correction. It is approval. |
| "what is this error?" | Not a correction. It is a question. |
| Automation prompt text, kickoff text, agent reports | Not a correction. |
| "always commit and push for this repo" after the agent committed and then asked about the push | Correction. It fixes what the agent just did and sets a standing rule. |
| "for this hackathon, open PRs ready for review" | Not a correction. It is a temporary instruction for one project. |
| A report from a child session, such as "Phase 2 is complete" | Not a correction. An agent wrote it. |

When you are not sure, judge `is_correction: false` and give a short `reason`.
A missed correction comes back and the ledger sees it again. A false
correction adds noise to a rule.

## Match to an existing rule

Run `rules --compact` and `rules --compact --status retired` before each batch.
Compare the wrong and right behavior, not the words. Two corrections match
when the same agent mistake caused them and the same fix solves them.

- If a rule matches, use `rule_id`. This is how recurrences get counted.
  Link to an `active`, `weak`, or `healed` rule too. Do not make a new rule.
- If a rejected rule matches, link to its `rule_id`. It stays `retired`.
  Do not merge it into a live rule or promote it.
- If two new corrections in the same batch match, give the first a `key` and
  give the next one `rule_key`.
- If nothing matches, write a `new_rule`. A new rule with the same title and
  scope as an existing rule joins that rule.
- If you find two rules for one mistake, run `merge`.

## Write a rule

| Field | Guide |
|---|---|
| `title` | Up to 80 characters. A short noun phrase. |
| `wrong_behavior` | What the agent did. One sentence. |
| `right_behavior` | What the user wants. One sentence. |
| `rule_text` | The instruction. Up to 199 characters. One line. |
| `scope` | `user` or `owner/repo`. |

Choose `user` scope when the rule helps in any repository: tone, format,
workflow, tool choice, git habits. Choose `owner/repo` when the rule names
files, tools, or conventions that exist only in one repository. Use the
`repository` field of the pair.

A null `repository` does not mean `user` scope. A coordinator chat has no
repository, but its child sessions work in one. When `repository` is null,
find the repository in the user words, the previous agent response, and the
session summary. Words such as "this repo" point to a repository. Use
`user` scope only when no single repository is the target.

Write `rule_text` as an instruction to the agent:

- Start with a verb. Say when it applies. Say what to do, not only what to avoid.
- Use ASD-STE100 Simplified Technical English. Use short, active sentences.
- Do not use en dashes or em dashes.
- Do not copy secrets, tokens, internal URLs, or private repository names.
  The dotfiles repository can be public.

| Weak | Strong |
|---|---|
| "Be careful with formatting." | "In pull request text, use ASD-STE100 Simplified Technical English. Keep sentences short." |
| "Do not use tabs." | "Indent code with spaces. Never write a tab character, even in Makefiles." |
| "Use the right tool." | "To query Datadog, use the dd-pup CLI. Do not drive the browser canvas." |

## Strengthen a weak rule

A weak rule failed. The agent saw the text and still made the mistake. Run
`show --rule-id N` and read each correction that came back. Then change the
text so the agent cannot miss it:

1. Name the trigger more exactly. Say when the rule applies.
2. Name the wrong action in the rule.
3. Add the reason in a few words, so the agent can apply it to new cases.
4. Keep it under 200 characters. If it does not fit, split it into two rules.

## Judgments input

`record` reads JSON on stdin. The input is an object with a `judgments` list.
Judge every `turn_id` from the batch.

```json
{"judgments": [
  {"turn_id": 7101, "is_correction": false, "reason": "new request"},
  {"turn_id": 7102, "is_correction": true,
   "wrong": "Indented with tabs", "right": "Indent with spaces",
   "new_rule": {"key": "spaces", "title": "Use spaces, not tabs",
     "wrong_behavior": "Indents code with tabs",
     "right_behavior": "Indents code with spaces",
     "rule_text": "Indent code with spaces. Never write a tab character.",
     "scope": "user"}},
  {"turn_id": 7103, "is_correction": true, "rule_key": "spaces"},
  {"turn_id": 7104, "is_correction": true, "rule_id": 3}
]}
```

`record` is all or nothing. If one item is not valid, it stores nothing and
prints the item number. Fix the item and run it again.
