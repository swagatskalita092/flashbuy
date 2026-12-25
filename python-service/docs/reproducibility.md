# Reproducing FlashBuy measurements

> Since 25 December 2026 load tests need `LOADTEST_TRUSTED_PROXIES=private_ranges docker compose up -d`. Without it all simulated buyers count as one address and get HTTP 429. The runs below were made before that change.

This file is the shortest path from a checkout of this repo to the
headline load-test commands, plus the machine those numbers were taken
on. It does not replace [load_test_results.md](load_test_results.md) or
[ENGINEERING_JOURNAL.md](ENGINEERING_JOURNAL.md). Those remain the
lab notes for every finding.

## Machine used for the 2026-09-16 baseline re-run

Collected on this host immediately before the re-run. The original
2026-08-26 write-up only said "one Windows development machine" and did
not record CPU or RAM, so this cannot be proven identical to that first
laptop from hardware fingerprints. Leftover Compose containers on this
host dated several days earlier match later documented runs (SSE,
chaos) on "the same laptop." Treat the specs below as the environment
for the **fresh 2026-09-16 baseline**, and as the best available
description of the Windows Docker laptop used for FlashBuy work.

| | |
| --- | --- |
| CPU | 11th Gen Intel Core i5-1135G7 @ 2.40 GHz |
| Cores | 4 physical / 8 logical |
| RAM | 15.76 GB |
| OS | Microsoft Windows 11 Home Single Language, 64-bit, build 10.0.26200 |
| Docker Desktop | 4.63.0 (4.63.0.220185) |
| Docker Engine | 29.2.1 (client and server) |
| Locust (in-container) | 2.46.4 |

All commands below are run from `python-service/`.

```bash
docker compose up -d
```

On this re-run, Grafana failed to bind host port 3000 (already in use).
That service is not on the Locust path. `app1` and `app3` also exited
once on the known startup `CREATE TABLE` race; they came up cleanly
after `docker compose start app1 app3`. Confirm `/health` on all three
replicas before starting Locust.

## 500-user baseline (stock exhaust)

Default `LOADTEST_MODE` (`stock_exhaust`). Locust creates a fresh
product with stock 500, 500 users join, poll status, then checkout.

```bash
docker compose run --rm locust locust -f locustfile.py --host http://lb:80 \
  --headless --users 500 --spawn-rate 25 --run-time 3m \
  --csv=results/baseline_rerun
```

The Compose `locust` service has no bind mount. `--rm` deletes
`/app/results` unless you add a volume, for example:

```bash
docker compose run --rm --no-TTY \
  -v "$(pwd)/evidence/baseline_rerun_YYYY-MM-DD:/app/results" \
  locust locust -f locustfile.py --host http://lb:80 \
  --headless --users 500 --spawn-rate 25 --run-time 3m \
  --csv=results/baseline_rerun --csv-full-history
```

On Windows PowerShell, capture the console with `Tee-Object`.
`--csv-full-history` writes per-endpoint RPS into the history CSV so
checkout throughput can be read separately from status polls.

### Fresh re-run: 2026-09-16 (clean)

Raw artifacts:

- [evidence/baseline_rerun_2026-09-16_clean/baseline_rerun_stats.csv](../evidence/baseline_rerun_2026-09-16_clean/baseline_rerun_stats.csv)
- [evidence/baseline_rerun_2026-09-16_clean/baseline_rerun_failures.csv](../evidence/baseline_rerun_2026-09-16_clean/baseline_rerun_failures.csv)
- [evidence/baseline_rerun_2026-09-16_clean/baseline_rerun_stats_history.csv](../evidence/baseline_rerun_2026-09-16_clean/baseline_rerun_stats_history.csv)
- [evidence/baseline_rerun_2026-09-16_clean/baseline_rerun_exceptions.csv](../evidence/baseline_rerun_2026-09-16_clean/baseline_rerun_exceptions.csv)
- [evidence/baseline_rerun_2026-09-16_clean/console.txt](../evidence/baseline_rerun_2026-09-16_clean/console.txt)
- [evidence/baseline_rerun_2026-09-16_clean/docker_stats.tsv](../evidence/baseline_rerun_2026-09-16_clean/docker_stats.tsv)

Product `147f4abc-4a13-4dc0-94db-1df508f4e403`. Stack at git `1e5fc1c`
(three FastAPI replicas behind Caddy). Locust exit **0**, no CPU
warning. `psql`: 500 orders, 500 distinct idempotency keys, stock 0.

| | |
| --- | ---: |
| Total HTTP requests | 3735 |
| Successful checkouts (HTTP 201) | **500** |
| Checkout failures | **0** |
| Join requests | 500 (0 failed) |
| Status polls | 2735 (0 failed) |
| HTTP 500 / 503 | **0** / **0** |
| Final stock | **0** |
| Oversold units | **0** |
| Peak checkout RPS (history ticker) | **17.90** |
| Peak aggregate RPS (history ticker) | 163.00 |
| Average aggregate RPS over the checkout window | 115.75 |

Latency (Locust, milliseconds):

| Endpoint | p50 | p95 | p99 | avg | max |
| --- | ---: | ---: | ---: | ---: | ---: |
| `POST /checkout` | 150 | 790 | 1200 | 253 | 1306 |
| `POST /waiting-room/join` | 210 | 510 | 610 | 238 | 626 |
| `GET /waiting-room/status` | 55 | 310 | 440 | 104 | 561 |

Checkout p50/p95 match the 2026-08-26 headline (140/780) within normal
laptop variance. Correctness is the same: 500 reservations, stock 0, no
oversell.

## What the latency columns measure

Latency figures are per request, as Locust records them. The checkout p50 / p95 / p99 is the `POST /checkout` call only. Time spent in the waiting room is recorded separately as `POST /waiting-room/join` and `GET /waiting-room/status` and is not included in the checkout latency. Peak checkout RPS (17.90) is the highest per-second value in the Locust history file. The 500 checkouts finished within about 32 seconds of the first one, so the Requests/s column of baseline_rerun_stats.csv (about 15.5) is the average over that active window. The 3 minute run time is the configured limit, not how long the sale took.

- checkout: the checkout call only.
- join: the waiting-room join call.
- status: one poll of ticket status; the default `stock_exhaust` mode polls, it does not use SSE.

## 2026-10-29 verification run (not the committed headline)

Same shape as the headline: 500 users, spawn 25/s, 3 minutes, stock 500, three replicas behind Caddy. Product `4de2bf67-e4c8-44a9-bc86-389e29e10c6a`. Locust 2.47.0 in the container (`Starting Locust 2.47.0` in console.txt). This is a later laptop re-run, not a replacement for the 2026-09-16 CSV.

Raw artifacts:

- [evidence/verification_rerun_2026-10-29/oct29_stats.csv](../evidence/verification_rerun_2026-10-29/oct29_stats.csv)
- [evidence/verification_rerun_2026-10-29/oct29_failures.csv](../evidence/verification_rerun_2026-10-29/oct29_failures.csv)
- [evidence/verification_rerun_2026-10-29/oct29_stats_history.csv](../evidence/verification_rerun_2026-10-29/oct29_stats_history.csv)
- [evidence/verification_rerun_2026-10-29/oct29_exceptions.csv](../evidence/verification_rerun_2026-10-29/oct29_exceptions.csv)
- [evidence/verification_rerun_2026-10-29/console.txt](../evidence/verification_rerun_2026-10-29/console.txt)
- [evidence/verification_rerun_2026-10-29/psql_check.txt](../evidence/verification_rerun_2026-10-29/psql_check.txt)

| | |
| --- | ---: |
| Successful checkouts (HTTP 201) | **500** (0 checkout failures) |
| Final stock | **0** at Locust end-of-test (`LOADTEST final stock=0` in console.txt). At the later psql check the live stock was 500 and the orders were `expired` 500 ([psql_check.txt](../evidence/verification_rerun_2026-10-29/psql_check.txt)). Unconfirmed reservations expire after 300 seconds (`RESERVATION_TTL_SECONDS` default) and the sweeper returns stock. |
| Distinct idempotency keys | **500** ([psql_check.txt](../evidence/verification_rerun_2026-10-29/psql_check.txt), live Postgres after the test) |
| `POST /checkout` p50 / p95 / p99 | 220 / 1100 / 1800 |
| Peak checkout RPS | **19.80** (max of the current req/s column for POST /checkout in the Locust periodic stats table in console.txt; not `oct29_stats_history.csv`) |
| Average checkout RPS over the checkout window | 18.69 (`Requests/s` column of `oct29_stats.csv`; the 500 orders were created within about 25 seconds, see psql_check.txt) |
| Join failures | 1 HTTP 502 |
| Locust exit | 1 |

One HTTP 502 on `POST /waiting-room/join` (Caddy, documented in [load_test_results.md](load_test_results.md) Phase 5B). Locust therefore exited 1 even though the sale itself was clean (500 of 500 checkouts, stock 0).

console.txt was re-encoded from UTF-16 LE to UTF-8 (content unchanged, checked) so it displays on GitHub. console.txt is a PowerShell capture. Lines starting with 'docker :' and 'At ...ps1' are PowerShell wrapping Docker's stderr; Locust output follows.

`oct29_stats_history.csv` contains only Aggregated rows, so it does not record per-endpoint peak RPS. Peak checkout 19.80 is the maximum of the current req/s column for POST /checkout across the periodic stats table in [console.txt](../evidence/verification_rerun_2026-10-29/console.txt).

Run on the owner's own laptop. Latency was higher than on 2026-09-16; this was not investigated further. The README headline stays on the committed 2026-09-16 run.

## Docker trap hit during the 2026-10-29 verification run

The isolated pytest suite failed on the first attempt during this
pass. Leftover `postgres-test` and `redis-test` containers had
survived a Docker Desktop restart and were pointing at a dead Docker
network. Fixing it took two commands:

```bash
docker rm -f postgres-test redis-test
docker compose --profile test run --rm --no-TTY test-runner
```

After that the suite passed 21 of 21 in 10.43 seconds, live replicas
untouched. Not a code bug, but worth checking for first if the
isolated suite fails with a network error after restarting Docker
Desktop.

## What else the 2026-10-29 pass reconfirmed

This load-test run was one part of a full from-scratch re-verification
(fresh clone, clean rebuild) done to settle a contradiction between two
earlier internal notes. The same pass also confirmed, independently of
this file:

- GitHub Actions CI is real and green: the last four runs of
  `tests.yml` on `main` all passed (2m47s to 2m55s each).
- The isolated pytest suite (21 tests) passes clean, see the Docker
  trap note above.
- The architecture diagram in the root README still matches the
  running system (leader lock, epoch fencing, waiting room, status
  codes).
- `java-service/` is still an untouched placeholder.

The README's headline numbers stay on the committed 2026-09-16 run by
design, not because the 2026-10-29 run found a problem with them.

## A note on comparing throughput across dates

The original 2026-08-26 **204.00 req/s peak aggregate RPS** figure was
measured on a **single Uvicorn worker**, before multi-instance Compose
existed. Phase 5A (three replicas, Caddy, Redis leader election) landed
on 2026-09-06 (`a36e2a0`). That 204.00 number was **dominated by cheap
status-polling requests** (3259 of 4259 total requests that day), not
checkout throughput. Peak checkout RPS that day was approximately
**16.5**.

After the SSE fix (2026-09-05, `c50b945`) and Phase 5A, the intended
client path no longer 1 Hz polls for admission. Later stress tests use
`LOADTEST_MODE=token_stress_sse` / `stock_exhaust_sse`. **Aggregate RPS
is therefore not a comparable metric** across these two points in the
project's history: the request mix changed, and 204.00 was never a
checkout-capacity number.

The metric that **is** comparable and stable is **checkout RPS**. It has
stayed in the 16-20 range throughout, because the waiting room
deliberately caps admission at **20 buyers/sec/product**. That is the
rate limiter working as intended, not a performance ceiling being hit.

| Run | Architecture | Peak checkout RPS |
| --- | --- | ---: |
| 2026-08-26 | Single worker, status polling | ~16.5 |
| 2026-09-05 | Three replicas + leader lock (XFF fix proof) | 19.80 |
| 2026-09-16 clean | Same 3-replica stack, polling baseline command | 17.90 |

This is a deliberate architectural choice: fairness and correctness
under load (one drip, no 3× admission, no oversell). It is not a
throughput limitation to be improved by adding replicas or removing the
waiting room.

Checkout latency across those same three runs, in milliseconds:

| Run | p50 | p95 | p99 |
| --- | ---: | ---: | ---: |
| 2026-08-26 (single worker) | 140 | 780 | 970 |
| 2026-09-05 (post-leader-lock) | 25 | 120 | 180 |
| 2026-09-16 clean | 150 | 790 | 1200 |

The 2026-09-05 proof run was faster; today's clean re-run sits next to
the original 2026-08-26 band. That is normal variance on one Windows
Docker laptop, not a regression in the checkout path.

## 5000-user SSE stress test

Not re-run as part of this file. Historical numbers (0 HTTP 503, 0 HTTP
500, peak live tokens 2160, 3460 open streams) are in
[load_test_results.md](load_test_results.md). Command:

```bash
docker compose up -d
docker run --rm -e LOADTEST_MODE=token_stress_sse -e PYTHONUNBUFFERED=1 \
  --network python-service_default python-service-locust \
  locust -f locustfile.py --host http://lb:80 \
  --headless --users 5000 --spawn-rate 50 --run-time 10m
```

The polling counterpart uses `LOADTEST_MODE=token_stress` with the same
user/spawn/run-time shape.

## Chaos tests (manual, not one command)

There is no Locust mode that kills infrastructure. Phase 5B started a
500-user, 2-minute run against `http://lb:80`, then killed one
component by hand about 8 seconds in and restored it after about
15-20 seconds. Recorded scenarios, from
[load_test_results.md](load_test_results.md):

1. Confirm three healthy replicas and note who is `admission_leader`.
2. Start Locust: `--users 500 --spawn-rate 25 --run-time 2m --host http://lb:80`.
3. About 8 seconds in, run **one** of:
   - `docker kill` the non-leader app container, then `docker start` it.
   - `docker kill` the current admission leader, then `docker start` it.
   - `docker kill` Redis, then start it again.
   - `docker kill` Postgres, then start it again.
4. After Locust stops, check Locust totals, `GET /health` leader id, and
   `psql` order count / distinct idempotency keys / stock.

Do not collapse those four kills into a single script and call it the
same evidence. Timing, which replica is leader, and whether join has
already finished all change the symptom.

## Historical runs without raw CSV

The 2026-08-26 baseline, the pool-exhaustion fix re-test, the 5000-user
SSE (and polling) stress runs, and the Phase 5B chaos runs are written
up in [ENGINEERING_JOURNAL.md](ENGINEERING_JOURNAL.md) and
[load_test_results.md](load_test_results.md) with method, product ids,
and tables. Those runs were **not** captured with Locust `--csv`, so
there are no committed stats/failures/history files for them. The
2026-09-16 clean baseline above is the first committed raw Locust CSV
set.

## Inspect the code that produced a finding

Checkout the SHA that recorded the work. Short SHAs as listed in the
journal appendix:

| SHA | What it records |
| --- | --- |
| `a512729` | Redis/Postgres pool exhaustion fix and mapped 503s |
| `3612c20` | Admission-rate × TTL token backlog stress (`token_stress`) |
| `c50b945` | SSE + Redis pub/sub replacing 1 Hz status polling |
| `a36e2a0` | Three replicas, Redis leader election, Caddy |
| `6090cfb` | Phase 5B chaos notes (Caddy 502s, failover, Redis ticket loss, Postgres 503s) |
| `da6ee3c` | Verified checkout / sweeper / SSE reconnect failure modes |
| `b4ef57c` | Architecture diagram and docs for the Phase 5A topology |

```bash
git show a512729
git checkout a36e2a0
```

The 2026-09-16 clean CSV re-run was taken at `1e5fc1c` (journal added;
no runtime change after `b4ef57c`).
