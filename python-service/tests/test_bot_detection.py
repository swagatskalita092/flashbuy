"""Adversarial tests for app/bot_detection.py.

Same discipline as the rest of this repo's test suite ("prove it, don't
assert it") applied to the specific claim a timing-based bot detector makes:
that interval *regularity*, not request count, is what separates a scalper
script from a human. That claim needs a deliberately broken baseline that
fails on exactly the case the real signal should catch, plus an honest test
of where the real signal itself gives up.

These tests exercise the pure feature-extraction and scoring logic directly
(no Redis/Postgres needed) -- the sliding-window recording in
record_join_attempt() is a thin, separately-reviewable wrapper around a
sorted set; it is not given its own Redis-backed test here, matching the
scope of this change (see docs/bot_detection.md), and would follow the same
redis_db-fixture pattern as test_waiting_room.py if/when it needs one.
"""

from __future__ import annotations

import pytest

from app.bot_detection import TimingFeatures, extract_timing_features, get_scorer


def _timestamps(intervals: list[float], t0: float = 1_700_000_000.0) -> list[float]:
    ts = [t0]
    for interval in intervals:
        ts.append(ts[-1] + interval)
    return ts


def _naive_count_only_detector(timestamps: list[float], window_seconds: float, limit: int) -> bool:
    """The broken baseline: flags an identity purely on how many joins it made
    in the window. This is the same shape as the per-IP token bucket already
    in app/rate_limit.py (JOIN_LIMIT_PER_IP_PER_MINUTE) -- it is a real,
    already-shipped control, not a strawman, and this test exists to show
    exactly where it stops being enough on its own.
    """
    span = timestamps[-1] - timestamps[0]
    return span <= window_seconds and len(timestamps) >= limit


class TestNaiveBaselineFailsOnPatientScalper:
    """The adversarial proof: build the naive, count-only detector and show it
    cannot tell a scalper paced under the rate limit apart from a human who
    made the same number of requests in the same window."""

    def test_patient_scalper_stays_under_the_count_cap(self):
        # Paced at ~3.2s/request: 8 requests span ~22s, well inside a 60s
        # window and under JOIN_LIMIT_PER_IP_PER_MINUTE=20 -- a real scalper
        # script tuned to this app's own published limit.
        scalper_ts = _timestamps([3.1, 3.2, 3.15, 3.25, 3.2, 3.18, 3.22])
        assert _naive_count_only_detector(scalper_ts, window_seconds=60, limit=20) is False

    def test_human_with_the_same_count_and_span_also_passes_naive_check(self):
        # A human who refreshed about as many times, in about the same span.
        # Same count, similar span -- the naive detector treats them
        # identically, which is the point: count alone is not the signal.
        human_ts = _timestamps([1.5, 6.2, 2.8, 9.0, 4.1, 2.0, 1.4])
        assert _naive_count_only_detector(human_ts, window_seconds=60, limit=20) is False

    def test_real_classifier_separates_the_pair_the_naive_check_could_not(self):
        """Same two sequences as above, through the real feature+model path.
        This is the actual discriminating proof the naive test can't give."""
        scorer = get_scorer()

        scalper_ts = _timestamps([3.1, 3.2, 3.15, 3.25, 3.2, 3.18, 3.22])
        scalper_features = extract_timing_features(scalper_ts)
        assert scorer.is_bot(scalper_features) is True

        human_ts = _timestamps([1.5, 6.2, 2.8, 9.0, 4.1, 2.0, 1.4])
        human_features = extract_timing_features(human_ts)
        assert scorer.is_bot(human_features) is False


class TestInsufficientHistoryIsUnknownNotBot:
    def test_too_few_events_returns_none(self):
        """A buyer's first couple of joins must never be scored as a guess --
        extract_timing_features has to say 'not enough evidence', not flag or
        clear them on a sample of one or two."""
        assert extract_timing_features([1000.0]) is None
        assert extract_timing_features([1000.0, 1003.0]) is None
        assert extract_timing_features([1000.0, 1003.0, 1006.0]) is None

    def test_minimum_sample_size_produces_a_score(self):
        ts = _timestamps([3.0, 3.1, 3.05, 2.95])
        features = extract_timing_features(ts)
        assert features is not None
        assert isinstance(features, TimingFeatures)


class TestBurstBotIsCaught:
    def test_flooding_pattern_is_flagged(self):
        burst_ts = _timestamps([0.08, 0.11, 0.09, 0.10, 0.12])
        features = extract_timing_features(burst_ts)
        assert get_scorer().is_bot(features) is True


class TestJitteredBotIsADocumentedBlindSpot:
    """Known limitation, captured as a real result, not hidden: a scalper that
    deliberately randomizes its sleep() to mimic human-style jitter produces
    the same kind of interval pattern a real human does, because it is built
    from the same jitter model (see _gen_jittered_bot in
    scripts/train_bot_detector.py). Measured recall on this archetype at the
    deployed threshold is ~0.07 (scripts/train_bot_detector.py's own printed
    output) -- i.e. this signal catches it only rarely. This test documents
    that honestly with one concrete instance rather than asserting the
    opposite of what the training run actually measured.
    """

    def test_jittered_bot_with_human_like_variance_is_not_reliably_flagged(self):
        # Built with the same jitter shape as a real human sequence -- this is
        # exactly why the signal struggles here, not an unfair example.
        jittered_bot_ts = _timestamps([1.8, 5.5, 3.2, 8.1, 4.4, 2.6, 6.0])
        features = extract_timing_features(jittered_bot_ts)
        score = get_scorer().score(features)
        # Documented as a miss at the deployed threshold -- this is the honest
        # result, not a claim the detector is bot-proof.
        assert get_scorer().is_bot(features) is False
        assert score < get_scorer().threshold


class TestKnownRateLimiterPacingIsTheMotivatingCase:
    """JOIN_LIMIT_PER_IP_PER_MINUTE defaults to 20 (app/rate_limit.py); a
    scalper that paces at 60/20 = 3s/request never trips that bucket. This
    test fixes the scenario to that exact real constant so the claim in
    docs/bot_detection.md ('this catches what the existing limiter can't')
    is pinned to the actual shipped config, not a made-up number."""

    def test_scalper_paced_exactly_at_the_existing_rate_limit_is_still_flagged(self):
        from app.rate_limit import JOIN_LIMIT_PER_IP_PER_MINUTE

        pace = 60.0 / JOIN_LIMIT_PER_IP_PER_MINUTE
        scalper_ts = _timestamps([pace + 0.02, pace - 0.03, pace + 0.01, pace, pace - 0.01, pace + 0.02])
        features = extract_timing_features(scalper_ts)
        assert get_scorer().is_bot(features) is True
