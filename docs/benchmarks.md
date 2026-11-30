# Benchmarks

Measured, never assumed (BACKLOG rules for items 15-27): every number names
the machine, the mode and the command. All runs use **recorded model answers**
(`PLANNER_PROVIDER=replay`), so they measure this stack -- the graph, the guard,
DuckDB, tracing, the lock -- not a model provider, and cost $0.

## /query under concurrency -- baseline, before item 20 (2026-11-09)

`python scripts/load_test.py --requests 200`: the real API (`uvicorn app:app`,
one worker) on the committed hospital Gold, `QUERY_MODE=graph` (plan, critic,
guard, execute per request), answer cache off, rate limiter raised for the run.
Every request asks the recorded question "How many hospitals have an overall
star rating of exactly 5?". Machine: the overnight session's Linux sandbox, 4
CPUs, Python 3.13.

| concurrent users | requests | ok | p50 | p95 | p99 | throughput |
|---|---|---|---|---|---|---|
| 1  | 200 | 200 | 26.2 ms  | 30.3 ms  | 33.7 ms  | 38.0 req/s |
| 5  | 200 | 200 | 120.1 ms | 144.6 ms | 153.9 ms | 41.0 req/s |
| 20 | 200 | 200 | 494.3 ms | 534.1 ms | 543.6 ms | 40.2 req/s |

**The bottleneck is visible in the shape, not just the numbers:** throughput
stays flat at about 40 requests a second whatever the concurrency, and latency
grows in step with the number of users (about 25 ms x users). That is the
shape of a queue. What is known to be serialised: every DuckDB execution runs
under one global lock (`app.py`, `_LOCK`; in the graph path it wraps
`runtime.execute_tool`, `agent_graph.py`). What is NOT under that lock: the
plan and critic calls, so with a real model, whose calls take seconds,
concurrent requests do overlap on the slow part. On replayed answers the model
step is near-instant, so this table measures everything else. It does not prove
the lock is the only cap: the GIL, the SQLite tracer and the checkpointer may
also contribute. Part 2 will show how much the lock alone accounts for.

Percentiles: p95/p99 are nearest-rank, p50 is the interpolated median.

Not yet measured: the same on a GitHub runner (`load-test.yml`, dispatch only).

## After item 20 part 2 (2026-11-09)

Same command, same sandbox, same day. Measured in two steps, so each change
shows what it did on its own:

| step | users | p50 | p95 | p99 | throughput |
|---|---|---|---|---|---|
| baseline (above) | 1 / 5 / 20 | 26.2 / 120.1 / 494.3 ms | 30.3 / 144.6 / 534.1 ms | 33.7 / 153.9 / 543.6 ms | 38.0 / 41.0 / 40.2 req/s |
| 1. global lock replaced by a DuckDB cursor per query | 1 / 5 / 20 | 26.6 / 106.4 / 497.7 ms | 32.1 / 177.6 / 598.4 ms | 36.4 / 193.7 / 624.4 ms | 37.0 / 42.8 / 39.6 req/s |
| 2. + one long-lived WAL writer for the tracer | 1 / 5 / 20 | 16.3 / 89.7 / 360.1 ms | 22.0 / 107.8 / 486.6 ms | 24.4 / 126.3 / 494.8 ms | 59.5 / 55.5 / 53.7 req/s |

**What this shows (and what it does not):**
- **The lock was not the cap.** Replacing it changed nothing measurable on its
  own (step 1, within run-to-run noise). With replayed answers DuckDB execution
  is about 1 ms of a 25 ms request, so serialising it cost little. The change
  still matters with a real model: queries, `/raw-sql` and `/mcp` no longer
  wait behind each other, and `/propose`, which held the lock across a model
  call, no longer blocks anyone's queries (it now serialises only with other
  approval runs).
- **The tracer was a real queue.** A profile of one request (cProfile, 30
  requests) put about 18 ms of it in `tracing._write`: a new SQLite connection,
  a full-sync commit and a close per span, about ten spans a run, all under one
  lock. One long-lived writer with WAL and `synchronous=NORMAL` (step 2) cut
  single-user p50 from 26 to 16 ms and raised throughput from ~40 to ~55 req/s.
- **What is left is Python CPU in one process.** Throughput is still flat as
  users increase (55-60 req/s from 1 to 20 users): the graph, the guard's SQL
  parsing and the PHI checks are pure Python under the GIL, so one uvicorn
  worker uses about one core. More throughput needs more processes (item 24,
  two replicas), which needs the state in Postgres first (item 19).
- Runs that call the model are capped at `MAX_CONCURRENT_RUNS` (default 4);
  past `RUN_QUEUE_WAIT_SEC` (default 15 s) a caller gets 429 with
  `Retry-After: 5`. This table does not exercise that limit: its requests
  finish in milliseconds.

## On a GitHub runner (2026-11-09, main before item 20 part 2)

First runner result: `load-test.yml` dispatched on the item 7 branch, which is
`main`, with the global lock and the old tracer. It used `ubuntu-latest`, 200
requests per level, and was run [42657985385](https://github.com/erjonb19/governed-clinical-agent/actions/runs/42657985385).
The weekly SLO check (`slo.py`) passed on it.

| concurrent users | p50 | p95 | p99 | throughput |
|---|---|---|---|---|
| 1  | 18.9 ms  | 26.3 ms  | 58.8 ms  | 47.1 req/s |
| 5  | 84.9 ms  | 106.2 ms | 135.8 ms | 57.7 req/s |
| 20 | 346.2 ms | 430.3 ms | 455.1 ms | 55.2 req/s |

The runner is faster than the session sandbox, and the shape is the same: flat throughput and latency growing with users.

## Two replicas behind a balancer (backlog item 21, 2026-11-30)

`python scripts/load_test.py --users 1 5 20 --requests 200 [--state-db-url <scratch Postgres>] [--replicas 2]`,
recorded answers (`PLANNER_PROVIDER=replay`, `LLM_CACHE=0`), on a 4-CPU Linux container (Python 3.13),
with the API processes, the balancer (`scripts/lb.py`), the Postgres 16 server and the load
generator all on the same 4 CPUs. The two-replica setup was run twice and agreed (33.6 and 33.9
req/s at 20 users). The raw outputs (`--json`) are committed in `docs/measurements/replicas_2026-11-30_*.json`.

| setup | 1 user p50 / p95 | 5 users p50 / p95 | 20 users p50 / p95 | throughput 1 / 5 / 20 users |
|---|---|---|---|---|
| 1 process, state in local SQLite (as the load test always ran) | 16.9 / 22.3 ms | 103.5 / 141.0 ms | 397.0 / 430.9 ms | 56.5 / 46.4 / 50.1 req/s |
| 1 process, state in Postgres | 64.1 / 91.1 ms | 224.6 / 303.7 ms | 943.2 / 1050.0 ms | 15.0 / 21.5 / 21.0 req/s |
| 2 replicas + `scripts/lb.py`, shared Postgres | 59.4 / 71.4 ms | 140.3 / 194.5 ms | 574.0 / 705.0 ms | 16.5 / 34.0 / 33.6 req/s |

What this shows, and what it does not:

- **The shared state store is the big cost, not the second hop.** Moving state from local
  SQLite to Postgres cut throughput from 50 to 21 req/s at 20 users: every `/query` now makes
  network round trips for the graph checkpoints (one per step, `PostgresSaver`), the model
  budget (charge and settle), and the background audit writer. On Render the store is Neon in
  the same AWS region over TLS, so its round trips are longer than this local socket.
- **A second replica helps once state is shared:** 21 -> 34 req/s at 20 users (about 1.6x) on
  the same Postgres, and p50 at 20 users 943 -> 574 ms. It is not 2x because both replicas,
  the balancer, Postgres and the load generator share 4 CPUs here.
- Two replicas on Postgres are still slower than one process on local SQLite (34 vs 50 req/s).
  Durable state costs throughput; that is the trade item 19 made for an approval queue that
  survives a redeploy.

**At 10x and 100x** (reasoning, not measured):

- **10x** (a few hundred req/s of recorded answers; real model calls would hit the providers'
  rate limits long before this): more replicas behind a real balancer, and the checkpoint
  traffic trimmed -- the `/query` graph needs its checkpoints only to resume a failed run, so
  checkpointing only `/propose` (the one graph that parks at an interrupt) would remove most of
  the per-request writes. The trace file would move off the shared volume (one host only) to
  Postgres or an OTLP collector, since SQLite cannot be shared across hosts.
- **100x**: the data backend becomes the limit. Each replica reads the hospital Gold from a
  local DuckDB file (read-only, so a copy per replica scales out), but a shared, larger dataset
  belongs in Databricks SQL (`DATA_BACKEND=databricks`, verified once), which moves query cost
  to the warehouse. The per-replica in-memory pieces (rate-limit windows, the failed-key
  counter, the answer cache) would need a shared store too, or the limits loosen by the
  replica count.

The deploy runs one instance on Render's free plan; nothing here changes it.
