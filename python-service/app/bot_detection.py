"""Bot/scalper detection: timing-regularity scoring at the waiting-room admission stage.

Why timing, not request count
------------------------------
The per-IP and per-buyer token buckets in rate_limit.py already cap how MANY
times an identity can call POST /waiting-room/join in a window. A patient
scalper script beats that cleanly: it paces itself to stay under the cap
(e.g. one join every ~3-4s against the default 20/min per-IP limit), which a
human mashing refresh a few times can also produce by chance. Count alone
cannot tell them apart -- see docs/bot_detection.md for the measured numbers.

What count alone misses is regularity. A human's inter-arrival times carry
real jitter (network latency, think time, getting distracted); a scripted
sleep(N) loop does not. This module tracks each identity's (IP's) recent join
timestamps in a short Redis sliding window and scores the resulting interval
pattern with a small logistic-regression classifier. The weights are trained
offline on synthetic timing data (scripts/train_bot_detector.py) and shipped
as plain JSON (app/bot_model.json) -- not pickled -- so the model actually
running in production can be read and audited like any other config file.

Known limitation: a bot author who deliberately randomizes sleep() to mimic
human jitter is not reliably caught by this signal (measured recall ~0.07 at
the deployed threshold on synthetic "jittered bot" data -- see
scripts/train_bot_detector.py's own printed output and
tests/test_bot_detection.py::TestJitteredBotIsADocumentedBlindSpot). This
module raises the bar past a default/lazy bot script; it is not a complete
anti-bot system, and is not the only control -- it sits alongside, not
instead of, the existing rate limiter.
"""

from __future__ import annotations

import json
import math
import os
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from redis.asyncio import Redis

from app.redis_client import redis_key

# How far back we look for a given identity's join attempts.
TIMING_WINDOW_SECONDS = int(os.getenv("BOT_TIMING_WINDOW_SECONDS", "120"))
# Bounds Redis memory and the feature computation; a real scalper burst is
# dense, not thousands-deep, inside a two-minute window.
MAX_TRACKED_EVENTS = 20
# Need at least this many intervals (so this many+1 timestamps) before the
# model says anything. Too few samples -> "unknown", never a guess -- a
# buyer's very first join of the sale must never be flagged on no evidence.
MIN_INTERVALS_FOR_SCORE = 3

_MODEL_PATH = Path(__file__).resolve().parent / "bot_model.json"


def _identity_key(identity: str) -> str:
    return redis_key("bot", "timing", identity)


async def record_join_attempt(
    redis: Redis, identity: str, now: float | None = None
) -> list[float]:
    """Record one join attempt for `identity` and return its recent
    timestamps, oldest first, trimmed to the sliding window.

    `identity` is the caller's choice. app/routes/waiting_room.py passes
    "{ip}:{buyer_id}" -- not the IP alone -- because scoring by IP alone
    conflates distinct real buyers behind a shared address (office/campus
    NAT, a mobile carrier) with a single script. Keying on the pair means a
    script has to reuse the same buyer_id from the same IP across requests
    to be tracked at all; one that rotates either per request evades this
    signal entirely (a real, undocumented-elsewhere limitation, recorded
    here and in docs/bot_detection.md).

    A Redis sorted set scored by the timestamp itself: ZADD to record (member
    is timestamp+a random suffix so same-millisecond joins from a flooding
    bot don't collide and silently overwrite each other), ZREMRANGEBYSCORE to
    drop anything older than the window, ZRANGE to read back what remains.
    """
    now = now if now is not None else time.time()
    key = _identity_key(identity)
    member = f"{now}:{uuid.uuid4().hex}"
    pipe = redis.pipeline()
    pipe.zadd(key, {member: now})
    pipe.zremrangebyscore(key, 0, now - TIMING_WINDOW_SECONDS)
    pipe.zrange(key, -MAX_TRACKED_EVENTS, -1, withscores=True)
    pipe.expire(key, TIMING_WINDOW_SECONDS)
    results = await pipe.execute()
    members_with_scores = results[2]
    return sorted(score for _member, score in members_with_scores)


@dataclass(frozen=True)
class TimingFeatures:
    count: int
    mean_interval: float
    cv_interval: float  # std / mean of intervals. Low = suspiciously regular.
    min_interval: float


def extract_timing_features(timestamps: list[float]) -> TimingFeatures | None:
    """Turn a sorted list of join timestamps into the four features the model
    scores. Returns None when there isn't enough history to say anything --
    the caller must treat that as "unknown", not "human"."""
    if len(timestamps) < MIN_INTERVALS_FOR_SCORE + 1:
        return None
    intervals = [b - a for a, b in zip(timestamps, timestamps[1:])]
    intervals = [max(i, 1e-6) for i in intervals]  # guard a same-millisecond tie
    n = len(intervals)
    mean = sum(intervals) / n
    variance = sum((x - mean) ** 2 for x in intervals) / n
    std = math.sqrt(variance)
    cv = (std / mean) if mean > 0 else 0.0
    return TimingFeatures(
        count=len(timestamps),
        mean_interval=mean,
        cv_interval=cv,
        min_interval=min(intervals),
    )


class BotScorer:
    """Logistic-regression classifier over timing features, loaded from a
    plain-JSON weight file so the running model is auditable, not a pickle."""

    def __init__(self, model_path: Path = _MODEL_PATH):
        with open(model_path) as f:
            spec = json.load(f)
        self.feature_order: list[str] = spec["feature_order"]
        self.mean: list[float] = spec["scaler_mean"]
        self.scale: list[float] = spec["scaler_scale"]
        self.weights: list[float] = spec["weights"]
        self.bias: float = spec["bias"]
        self.threshold: float = spec.get("threshold", 0.5)

    def _vector(self, features: TimingFeatures) -> list[float]:
        raw = {
            "mean_interval": features.mean_interval,
            "cv_interval": features.cv_interval,
            "count": float(features.count),
            "min_interval": features.min_interval,
        }
        return [raw[name] for name in self.feature_order]

    def score(self, features: TimingFeatures) -> float:
        """Return P(bot) in [0, 1]."""
        x = self._vector(features)
        z = self.bias
        for xi, mu, sigma, w in zip(x, self.mean, self.scale, self.weights):
            scaled = (xi - mu) / sigma if sigma else 0.0
            z += w * scaled
        return 1.0 / (1.0 + math.exp(-z))

    def is_bot(self, features: TimingFeatures) -> bool:
        return self.score(features) >= self.threshold


_scorer: BotScorer | None = None


def get_scorer() -> BotScorer:
    global _scorer
    if _scorer is None:
        _scorer = BotScorer()
    return _scorer


async def score_join_attempt(redis: Redis, identity: str, now: float | None = None) -> float | None:
    """Record this join attempt and return P(bot) for `identity`, or None if
    there isn't enough history yet to say anything."""
    timestamps = await record_join_attempt(redis, identity, now)
    features = extract_timing_features(timestamps)
    if features is None:
        return None
    return get_scorer().score(features)
