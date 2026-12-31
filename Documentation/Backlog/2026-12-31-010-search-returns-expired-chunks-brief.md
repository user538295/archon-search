# Feature Brief: Search returns expired chunks

## Problem
A chunk past its `expires_at` date stays in search results until a cleanup pass deletes it. The search paths apply no expiry filter, and scheduled cleanup is off by default (`[maintenance].interval_hours = 0`, `config.py:156`).

## Goal
Expired content is not returned to a caller, whether or not cleanup has run.

## Open Questions
- Which read surfaces must hide it: search, search with context, explain, the document list, graph results.
- Filter at read time, turn scheduled cleanup on by default, or both.

## Context
Found while scoping [S12 Expiring documents](./interface-parity/12_expiring_chunks-brief.md), which lists overdue files and does not change search.
