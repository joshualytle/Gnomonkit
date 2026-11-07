# Decision: no semantic reranking of lessons (for now)

Status: decided, to be revisited on the evidence below.

## Question

Should lesson matching add a semantic reranking step (embeddings or a model) on top of the lexical
(bm25 with gates) matching it uses today?

## What the stale-memory work showed

The failure the stale-memory scenario (`b10-stale-lesson-names-gone-file`) exercises is not that the
wrong lesson was retrieved. The lesson was found and was about the right task; it was out of date. A
reranker orders candidates by closeness to the prompt, and an old lesson is as close to the prompt as it
ever was, so reranking cannot fix this. Dating each lesson and flagging file and flag names the
repository no longer has (core 1.20.0) addresses the actual failure, locally and without a model.

The bench scenario has not been run against a live model in this change; it is built and its scorer is
tested. So this decision rests on the mechanism, not on a measured difference between arms.

## Decision

Do not add reranking now. Lexical matching stays: it is fast on every prompt, needs nothing but Python,
and has no model to download or secret-bearing text to send anywhere.

## What would change it

Reopen when a round shows the *right* lesson in the register but not injected: a scenario where the
prompt and the lesson share meaning but too few words to pass the two-shared-terms gate. That is a
retrieval miss and the only case reranking or query expansion would help. Until then a miss is more
cheaply handled by rewording the lesson (`gnomonkit lessons reword`) so it carries the words people use.
