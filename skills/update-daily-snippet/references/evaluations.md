# Evaluations

## Orchestrator order

**Given:** Calendar, todo refresh, and work-log all have work.

**Expect:** `calendar-notes` finishes first. Todo refresh runs second.
`work-log` runs last. Results appear in that order.

## Persistence per phase

**Given:** Calendar changes one handwritten file and adds a date section to a
linked note. Todo refresh adds missing follow-ups to the current handwritten
file, and work log changes its weekly file and index.

**Expect:** Calendar commits the weekly file and linked note together.
Todo refresh creates one commit for
the current handwritten file. Work log creates one later commit. No phase stages
unrelated paths.

## Prior-week todos

**Given:** The prior handwritten file has open items in `# todo`, and the
current file does not mark them done or obsolete.

**Expect:** Todo refresh adds the still-open, non-trivial items to
the single `# todo` section above the day headings. It skips blank items and duplicate tasks.
It copies each todo exactly and keeps the source order and group labels. It
does not fix spelling, change case, rewrite text, add owners, or regroup items.

## Legacy todo headings

**Given:** The current snippet has `# Todos` plus a daily todo section.

**Expect:** Keep one `# todo` at the top. Move the daily list into it without
changing task text, checkbox states, or group labels. Leave calendar and day
notes in place. A repeat run adds no copies.

## Exact todo copy

**Given:** A source todo contains custom spelling, capitalization, indentation,
a URL, and owner text.

**Expect:** The copied todo matches the source text exactly. The refresh does
not normalize or improve the text.

## Meeting todos

**Given:** Calendar bullets link to meeting notes with matching date anchors,
and those sections contain open action items.

**Expect:** Todo refresh reads only those date sections and adds missing open
items with owners. It skips old todos from other date sections.

## Unlinked calendar event

**Given:** Calendar cannot route one event.

**Expect:** Calendar adds the event without a link, reports it as unlinked,
and persists its changes. Todo refresh and work-log run in order. On
autopilot, no user input is required.

## Child failure

**Given:** Calendar fetch, linked-note update, or persistence fails.

**Expect:** Return the actual error. Todo refresh and work-log do not run.
Missing or ambiguous note targets alone do not count as a child failure.

## Clickable meeting date

**Given:** The calendar includes `Jason / Emma` on September 30, 2026.
Emma's existing note has no September 30 section.

**Expect:** Calendar adds the date section to `one-one/@emmaviolet.md` before
it returns success. The snippet link opens that section. Todo refresh treats
the empty section as no tasks, not a source for old action items.

## Repair on rerun

**Given:** The calendar bullet already exists, but its target date section is
missing.

**Expect:** Calendar repairs the linked note and persists it. Todo refresh
then runs. Do not return calendar no-op until the date section exists.

## Work-log failure

**Given:** Calendar and todo refresh commit and push, then work-log fails.

**Expect:** Return calendar success, todo success, and work-log error as
partial success. Do not roll back earlier commits.
