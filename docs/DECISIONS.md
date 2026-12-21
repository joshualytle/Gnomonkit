# Decisions and held actions

A session that ends its turn on a question for the user used to leave that question only in its chat. Nothing
else (the board, dispatch, a relay, an app) held its text or its options, so the user's phone was not told.
A **decision entry** is that question, written once, in a format an overlay or app can serve. Nothing in it is
specific to one app.

## How an entry is made

At the end of a turn (the Stop hook) the interjector looks at the session's final reply. A reply that ends on a
marked decision makes one entry:

    ## Decision for you
    Ship the cache change in this release?
    1. Ship it now (recommended)
    2. Wait for the next release
    3. Drop the change

The marker is the heading "Decision for you" (or "Decisions for you"), a question, then at least two numbered
options. Text in a fenced block does not count. A "(recommended)" on one option marks it.

- One entry per question: the id is the session id and a hash of the question, so a repeated turn with the
  same question makes no second entry. A different question from the same session supersedes the old one.
- It is cleared when the session's next turn starts, unless an answer already reached the session.
- `GNOMONKIT_DECISION_ENTRIES=off` turns it off.

## Direct asks: the user's own word

Some actions need the user's own word, not an answer another session relays: a delete, a credential action
(signing in, using a stored secret), a change to the session's own instructions or permissions. A session that
refuses a relayed answer for that reason files a **direct** entry in the same turn and tells the session that
relayed it; it never just says "ask the user in my session". A client that reads this record then knows which
session the user must answer in.

    dispatch.py decisions direct --question "Delete the old build folder?" --reason delete \
        --option "Delete it" --option "Keep it"
    dispatch.py decisions answered <id>      # the asker closes it once settled

`--reason` is `delete`, `credential`, `instructions` or `other`; `--option` is optional and repeats. The same ask
(same words, any case or spacing) from the same session is one entry, reopened if it had been closed. Unlike a
decision, a direct entry is not cleared by the session's next turn: it stays `open` until `decisions answered`, or
an answer in the queue for its `answer_item`, closes it. A session closes only its own. `list` and the board show
open ones as "needs your own word", naming the session.

Example entry (kind `direct`, `reason` only on this kind, `recommended` always null, ids start `direct-`):

    {"id": "direct-bbbb2222-3f2a9c0d41", "kind": "direct", "session": "bbbb2222-0000-4000-8000-000000000002",
     "session_name": "main-v1", "project": "demo-repo", "question": "Delete the old build folder?",
     "reason": "delete", "options": [{"n": 1, "text": "Delete it", "recommended": false},
     {"n": 2, "text": "Keep it", "recommended": false}], "recommended": null, "phone_answerable": true,
     "answer_item": "decision:direct-bbbb2222-3f2a9c0d41", "state": "open", "at": "2026-12-13T03:10:00Z",
     "closed_at": null, "answer_id": null}

Every other field is as in the table below; readers that only know `decision` and `held` can show it as a
question with options, since `question`, `options` and `answer_item` are the same.

## The file (format version 1)

`$GNOMONKIT_HOME/dispatch/decisions.json`, also `dispatch.py decisions list --json` and the `decisions` key of
`board --json` (open entries only):

    {"version": 1, "entries": {ID: ENTRY}, "holds": {ID: HOLD}}

| Entry field | Meaning |
|---|---|
| `id` | Stable id (session prefix + hash of the question; `held-...` for a raised hold) |
| `kind` | `decision` (a reply ended on it), `held` (a held action's condition cleared) or `direct` (a session needs the user's own word) |
| `reason` | `direct` only: `delete`, `credential`, `instructions` or `other` |
| `session`, `session_name`, `project` | The asking session |
| `question`, `options[]` | The text, and `{n, text, recommended}` per option |
| `recommended` | The recommended option's number, or null |
| `phone_answerable` | Always true: every entry can be answered from a phone |
| `answer_item` | `decision:<id>`: the item an answer must name |
| `state` | `open`, `answered`, `cleared` or `superseded`; forward only |
| `at`, `closed_at`, `answer_id` | UTC times, and the answer record that closed it |

A hold's fields: `id`, `session`, `description`, `until`, `state` (`holding`, `raised`, `dropped`), `at`,
`raised_at`, `entry` (the entry it raised).

Changes to the format raise `version`; a reader that does not know a version should show nothing rather than guess.

## The answer path

An app answers with the existing answer queue (docs/WHAT-NEEDS-YOU.md, "Answers"): an answer whose `item` is the
entry's `answer_item` and whose `session` is the asking session. It reaches the asker as the user's own words
for that question only, with the proof the queue already checks (a note a session writes carries none). The
entry turns `answered` as soon as such a record is in the asker's queue.

## Held actions

A session that must wait for something the user controls records it instead of waiting to be noticed:

    dispatch.py decisions hold --description "run the full build" --until play-ended

`--until` is `play-ended` (game mode is off), `file:<path>` (the path exists) or `time:<epoch or ISO UTC>`. The
scripted poll checks every hold each pass, with no model call. When one clears it raises one entry, once: "Play
looks finished: run the full build. Run it now?", options *Run it now* (recommended), *Keep holding it*, *Drop
it*. A condition that cannot be read counts as not cleared. `decisions drop ID` ends a hold; `decisions list`
shows what waits.
