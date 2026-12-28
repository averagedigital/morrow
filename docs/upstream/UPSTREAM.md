# Hermes Autonomous

The board in `morrow/board.py` and its SQL callers in `morrow/service.py` derive from
[xiaok/hermes-autonomous](https://github.com/xiaok/hermes-autonomous/tree/450f5a39218fa657c1931e52eaaa9a4a53201ce7),
commit `450f5a39218fa657c1931e52eaaa9a4a53201ce7`. See LICENSE in this directory.

Adapted from `scripts/followups.py`: followups table, key-based upsert, due predicate,
checks, close and delivery receipts. Source, origin and expiry are explicit.
A delivered question waits for new information. The review and immediate delivery
checks share the same gate, with configurable local time, budget and conversation pause.
The review uses the source, timing, specificity and repetition criteria from
`prompts/review.md` and `prompts/decide.md`. State changes use tools.
