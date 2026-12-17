# Bot/scalper detection at admission

Added **2026-12-17**. A second control at `POST /waiting-room/join`,
alongside (not instead of) the existing per-buyer/per-IP token-bucket rate
limiter in `app/rate_limit.py`.

## The gap this closes

`app/rate_limit.py` already rejects an identity that joins too *many* times
in a window (`JOIN_LIMIT_PER_IP_PER_MINUTE`, default 20/min). A scalper
script that paces itself just under that cap -- say, one join every 3.2
seconds -- never trips it. Measured by request count alone, that script is
indistinguishable from a human who happened to refresh about as many times
in about the same span. `tests/test_bot_detection.py::TestNaiveBaselineFailsOnPatientScalper`
proves this directly: the same count-only check the real rate limiter uses,
run against both a synthetic patient-scalper sequence and a human sequence
with the same count and span, passes both.

What count misses is **regularity**. A human's inter-arrival times carry
real jitter (network latency, think time, getting distracted, a second
tab). A scripted `sleep(N)` loop does not. `app/bot_detection.py` tracks a
short Redis sliding window of recent join timestamps per identity
(`BOT_TIMING_WINDOW_SECONDS`, default 120s) and scores the resulting
interval pattern -- mean interval, coefficient of variation (`std/mean`,
the actual regularity signal), count, and minimum interval -- with a small
logistic-regression classifier.

**Identity is `{ip}:{buyer_id}`, not the IP alone.** The first version of
this feature keyed on IP only and had a real, confirmed false-positive bug:
`tests/test_waiting_room.py::test_admission_admits_buyers_over_multiple_ticks`
joins 5 different buyers rapid-fire from one test-client IP, and scoring by
IP alone flagged them as a single bot -- exactly the shape of a real false
positive (an office or campus NAT, a mobile carrier) a from-IP-only signal
would produce in production. Keying on the `(ip, buyer_id)` pair instead
fixed it: distinct buyer_ids behind one IP are tracked separately, and a
script still has to reuse the same buyer_id from the same IP across
requests to be caught by this signal at all. A script that rotates either
field per request evades it -- a second, now-documented limitation on top
of the jittered-timing one below.

## How the model is trained and what it actually measures

`scripts/train_bot_detector.py` generates synthetic timing data for four
archetypes (human, a flooding "burst" bot, a "patient scalper" paced at the
existing rate limiter's own boundary, and a "jittered bot" that deliberately
randomizes its sleep to mimic human jitter), engineers the same four
features the live code computes, and trains a `StandardScaler` +
`LogisticRegression` (class-balanced, 70/30 train/test split, seed
`20261217`). The weights are written to `app/bot_model.json` as plain
numbers, not a pickle, so the model actually running in production can be
read like any other config file. **Real output from that script**, not a
rounded-up claim:

```
=== Overall test-set performance ===
              precision    recall  f1-score   support
       human      0.900     0.880     0.890       450
         bot      0.883     0.902     0.892       450
    accuracy                          0.891       900
ROC-AUC: 0.967

=== Threshold scan (optimizing for low human false-positive rate) ===
threshold=0.50  human_fpr=0.120  bot_recall=0.902
threshold=0.85  human_fpr=0.011  bot_recall=0.680  <- chosen (lowest threshold with human FPR <= 2%)
threshold=0.90  human_fpr=0.000  bot_recall=0.660

Chosen operating threshold: 0.85
  recall[burst_bot       ] = 1.000
  recall[patient_scalper ] = 1.000
  recall[jittered_bot    ] = 0.071
```

**Why 0.85, not the default 0.5 decision boundary:** at 0.5, 12% of
synthetic human sequences were flagged. In this app a false positive means
tightening a real buyer's rate limit during a flash sale -- a worse outcome
than letting one bot through -- so the threshold was chosen as the lowest
value whose measured human false-positive rate on the held-out test set is
still <=2%. That trade costs real recall: the deployed threshold catches
100% of the two bot archetypes the rate limiter can't see on its own
(flooding and patient-scalper pacing), at the cost of catching almost none
of the jittered-bot archetype.

## Known limitation (recorded honestly, not fixed here)

A bot author who deliberately randomizes `sleep()` to mimic human jitter is
**not** reliably caught by this signal -- measured recall ~0.07 at the
deployed threshold, because that archetype is built from the same jitter
distribution as the human archetype itself; there is no timing feature left
to separate them on. `tests/test_bot_detection.py::TestJitteredBotIsADocumentedBlindSpot`
asserts this directly: a jittered-bot sequence correctly scores *below* the
deployed threshold, documented as a miss, not asserted as a catch. This
module raises the bar past a default/lazy scalper script. It is not a
complete anti-bot system, and request-timing analysis alone never will be --
a sufficiently adversarial client can always add noise.

## What ships and where it hooks in

- `app/bot_detection.py` -- `record_join_attempt` (Redis sliding window per
  IP), `extract_timing_features`, `BotScorer` (loads `app/bot_model.json`,
  scores with plain-Python arithmetic -- no numpy/scikit-learn at runtime),
  `score_join_attempt` (the one call the route makes).
- `app/routes/waiting_room.py` -- `POST /waiting-room/join` calls
  `score_join_attempt` for the `{ip}:{buyer_id}` pair *after* the existing
  rate-limit check passes. Fewer than 4 recorded timestamps returns `None` ("not
  enough history"), which is never treated as a flag -- a buyer's first
  couple of joins of the sale are never scored as bots on no evidence. A
  score at or above the model's threshold is rejected the same way a
  rate-limited join is (HTTP 429), with a distinct rejection reason
  (`bot_suspected` vs. `rate_limited`) so the two are observable separately.
- `app/metrics.py` -- `flashbuy_bot_score_observed` (a histogram of every
  scored attempt's P(bot), not just flagged ones, so the live distribution
  can be watched and the threshold re-tuned against real traffic) and the
  existing `flashbuy_checkouts_rejected_total{reason="bot_suspected"}`.
- `scripts/train_bot_detector.py` -- regenerates `app/bot_model.json` from
  fresh synthetic data; needs `requirements-dev.txt` (numpy, scikit-learn),
  not part of the running app's dependencies.
- `tests/test_bot_detection.py` -- the adversarial proof (naive baseline vs.
  real classifier on the same scenario), the minimum-sample-size guard, the
  burst-bot catch, the documented jittered-bot miss, and a test pinned to
  the actual `JOIN_LIMIT_PER_IP_PER_MINUTE` constant so the "catches what the
  rate limiter can't" claim is tied to the real shipped config, not a
  made-up number. These run against the pure feature/scoring logic directly
  (no Redis/Postgres needed); `record_join_attempt`'s own Redis plumbing
  does not yet have a dedicated integration test and would follow the
  `redis_db` fixture pattern already used in `tests/test_waiting_room.py`.

## Not yet done

Load-testing this against `locustfile.py`'s bot-like traffic (a dedicated
Locust user class that joins on a fixed `sleep()`, not the existing jittered
`wait_time = between(0.9, 1.1)` human-like one) to confirm the classifier
behaves the same way under real concurrent Redis load as it does in the
unit tests above. Not run yet; recorded here so it is a known gap, not a
silent one.
