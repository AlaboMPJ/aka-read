# aka-read

Read Claude Code conversations the way you read notes, and measure what you keep doing.

A long agent session is not a stream, it is a document whose structure the terminal throws away.
Your own prompts are the spine, the assistant's prose is the body, and the tool calls are
apparatus that should stay folded shut until you want them. Scrolling back five pages to find a
finding you already read costs minutes and usually fails.

    python3 serve.py            # http://localhost:4477

It reads `~/.claude/projects/*/*.jsonl` directly. Nothing to export, nothing to sync, and a
session open here is the same bytes the CLI is still appending to. It writes nothing except its
own caches under `~/.cache/`.

## What it does

DIGEST FIRST. Opening a session lands on what the session produced, not on turn one: the files it
wrote, the sentences that stated a result, the sentences where something was found wrong, what was
deferred, your questions, and the clock. Every line jumps to its turn.

Nothing on that page is a summary. A summary would have to be written by a model that was not
there, and it would read exactly as plausibly whether or not it was true. The digest is built from
artefacts and markers instead: which files were written is a fact, and which sentences carry
correction or deferral language is a fact.

SEARCH THAT KEEPS YOUR PLACE. Results open in a panel under the bar. Session-scoped search runs in
the browser against turns already loaded. Enter opens the first hit.

THE PATTERN LAYER, across every session:

- Subjects returned to across many sessions that produced few files, which is a thing being
  discussed instead of made.
- Pairs of subjects that keep arriving together and have never had a session of their own.
- Web searches whose every distinctive term was already in your own notes.
- Questions you asked that the session never came back to.
- Tools and skills you built and never invoked again.

## Two measurement notes, because both were wrong first

A signal that fires on most rows carries no information. The re-derivation check first asked
whether the corpus mentioned a subject, and a notes file mentions every subject, so it fired on
eight rows of fourteen. Comparing the actual query strings is what made it a signal.

A check that cannot fail in the direction that matters is not a check. The unused-tool measurement
first took a tool's birth date from its file mtime, so anything edited that day could have no
later session, and it reported that 2 of 143 things were unused. Birth is now the first session
that names it. Skills count as used only when invoked, because a skill's name appears in every
session's listing whether or not it ran, and counting that reported all of them healthy.

## Privacy

Everything is local and bound to 127.0.0.1. A search history is one of the most revealing things a
person owns, so quoted queries are filtered at the server for health, sexuality, gender,
immigration and money terms before they reach any response. That filter is deliberately not in the
UI: a rule the caller has to remember is not a control.

MIT.
