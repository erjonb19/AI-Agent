# 2026-12-04: any analyst could overwrite another user's answer rating

Short, blameless note (SECURITY_STANDARDS section 20). Facts only.

## What the gap was

- `POST /feedback` (role `analyst`, `ROUTE_ROLES` in `app.py`) stores a thumbs up or down per
  answer, keyed on `trace_id`, in the `answer_feedback` table (`feedback.py`).
- The store was an upsert on `trace_id` with no owner column. Whoever posted last for a trace id
  replaced the earlier rating and reason. Nothing recorded who rated.
- So any key with role analyst or higher could silently replace another user's rating, if they
  knew the trace id (16 hex characters from a uuid4, 60 random bits; `/traces` is admin-only, so in practice it had to
  be shared with them). That is a broken object-level authorization (SECURITY_STANDARDS
  6.3: "every object").
- Impact: the integrity of ratings, which feed the thumbs-down share in `/metrics` and
  `scripts/feedback_to_cases.py` (candidate eval cases). No data was exposed: the route returns
  no other user's rating (it returns only the caller's own `{ok, trace_id, rating}`), and the guard
  and PHI rules were not involved.

## Timeline (UTC)

- 2026-11-19 05:47: `/feedback` merged (#168, item 24). Everyone used one shared `API_KEY`, so all
  callers were one identity: there was no per-user rating to protect.
- 2026-11-25 04:32: per-user keys and roles merged (#179, item 22). From here, two users could be
  told apart and could rate the same answer. The same PR recorded the gap as a known follow-up
  under item 22 in `docs/BACKLOG.md`: "`/feedback` does not record who rated (any analyst can
  re-rate a trace)". #188 (2026-11-30) listed it again as still left.
- 2026-11-30: the owner created per-user keys on the deploy (owner step 15), with the gap open.
- 2026-12-04: the owner asked to confirm the SECURITY_STANDARDS 6.3 tests. The cross-user tests
  written for that pinned the gap, and it was fixed in #199, merged 05:45.

Whether any rating was actually overwritten on the deploy cannot be told: the old table did not
record who rated.

## How the 6.3 tests caught it

- The gap was already known (above); it was not discovered by these tests. What was missing was a
  test that failed while it was open, so it had stayed a follow-up.
- `tests/integration/test_authz_6_3.py` (added in #199) checks each per-user object with a second
  user who should be denied. `test_user_keys.py` already covered role checks; nothing tested one
  user against another user's object.
- On the code before the fix (`c8644d2^`) the file gives `2 failed, 22 passed`:
  - `test_another_user_cannot_overwrite_a_rating`: the second analyst's rating was accepted.
  - `test_ratings_stored_before_the_rater_column_get_it_added`: `TypeError`, the old `rate()` took
    no rater (`rated_by`).
- With the fix: `24 passed`.

## The fix (#199)

- `feedback.py`: a `rated_by` column; `_add_rated_by()` adds it to a table made before it (the
  deploy's Neon table). `rate()` only updates a row whose `rated_by` is NULL, is the same user,
  or when `may_replace_others` is true; otherwise it raises `PermissionError`.
- `app.py` `/feedback`: the rater is the per-user key's user, else `owner` (the shared `API_KEY`,
  or local dev with no key); only an admin may replace someone else's rating, and the shared
  `API_KEY` is role admin, so its holders can still replace any rating; a refusal is a 403 and an
  `_audit_refused` event (written when an audit logger is attached). The 403 tells the caller that
  someone else rated that answer, nothing more.

## What the fix did not cover

- **Who may rate first.** #199 made a rating belong to whoever rated *first*, but `/feedback` only
  checked that the trace existed (`tracing.get_tracer().get_trace`), not who had asked. So Bob could
  be the first to rate Ann's answer, and Ann then got 403 on her own answer. The owner found this
  reviewing #199. A trace did not record its asker.
- Fixed in #206: `tracing.py` keeps the asker in a separate `asked_by` column, written by
  `start_trace` in the same INSERT that creates the trace (from `tracing.asking(user)`) and read by
  `asker()`. It is outside the trace's attrs and spans, so `/traces` does not return it and the OTLP
  export does not send it. `/query`, `/raw-sql` and `/propose` in `app.py` run inside `asking()`
  with the key's user (else `owner`), never a name from the body. `/feedback` refuses anyone but the
  asker or an admin (403, audited), and answers 503 if the asker cannot be read. Test:
  `test_another_user_cannot_be_first_to_rate_someone_elses_answer` in
  `tests/integration/test_authz_6_3.py`, which failed on main (`assert 200 == 403`).
- Still open after #206: a trace with no asker (one from before #206, or the `/findings` trace)
  keeps the first-rater rule; the 403 tells a caller that someone else asked (not who); everyone
  on the shared `API_KEY` is one admin "owner" and can rate any answer.

## What is left

- Ratings stored before the fix have `rated_by` NULL, so the first new rating on one of them,
  by anyone with role analyst or higher, replaces it once and claims it (after that it belongs to
  that user; an admin can still replace it). This is by design in
  the `WHERE ... rated_by IS NULL` clause, as there is no rater to protect.
- Change for next time: a known authorization gap gets a failing (xfail) test when it is recorded,
  not only a backlog note; and every new per-user object gets a second-user denial test in
  `tests/integration/test_authz_6_3.py` in the same PR (SECURITY_STANDARDS 6.3).
