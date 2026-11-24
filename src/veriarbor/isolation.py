"""Computable isolation metrics over observed change-impact sets.

This module turns a change's *expected* impact set (from frozen contracts,
real dependencies and independent tests) and its *actual* impact set (observed
after the change) into the metrics defined in the isolation review:

- MissRate   = weighted(E - A) / weighted(E)          (漏失效, safety)
- SpillRate  = weighted(A - E) / weighted(universe - E) (过度失效, efficiency)
- CrossTalkRate = unnecessary handoffs / total handoffs
- RestartRate   = unnecessary restarts / total restarts
- IsolationScore = 100 * (1 - spill*w_spill - crosstalk*w_cross - restart*w_restart)

It is a pure audit/test-side computation: no state, no database, no graph
scan. Denominators of zero yield N/A (``None``), never a fabricated full score.
Missed failures and explicit hard violations are a safety gate that no high
IsolationScore can override.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite


# Default engineering weights (Section 4.3). These are initial calibration
# constants: they may be calibrated before freezing the evaluation rule, but
# must not be changed after observing results to manufacture a higher score.
DEFAULT_WEIGHTS = {'spill': 0.60, 'crosstalk': 0.25, 'restart': 0.15}


def _validated_weights(spill, crosstalk, restart):
    for name, value in (('spill', spill), ('crosstalk', crosstalk), ('restart', restart)):
        if not isfinite(value) or not 0.0 <= value <= 1.0:
            raise ValueError(f'{name} weight must be in [0, 1]')
    return spill, crosstalk, restart


def _weighted(ids, weights):
    weights = weights or {}
    total = 0.0
    for item in ids:
        value = weights.get(item, 1.0)
        if not isfinite(value) or value < 0:
            raise ValueError('isolation weights must be finite and non-negative')
        total += value
    return total


def _rate(numerator, denominator):
    return None if denominator <= 0 else numerator / denominator


@dataclass(frozen=True)
class IsolationResult:
    change_id: str
    miss_rate: float | None
    spill_rate: float | None
    crosstalk_rate: float | None
    restart_rate: float | None
    isolation_score: float | None
    missed: tuple[str, ...]
    spilled: tuple[str, ...]
    safety_violations: tuple[str, ...]
    safety_pass: bool
    unmeasured: tuple[str, ...]
    expected_count: int
    actual_count: int

    def as_dict(self):
        from dataclasses import asdict
        return asdict(self)


def compute_isolation(
    change_id,
    *,
    expected,
    actual,
    universe=None,
    weights=None,
    unnecessary_handoffs=0,
    total_handoffs=0,
    unnecessary_restarts=0,
    total_restarts=0,
    hard_violations=(),
    spill_weight=DEFAULT_WEIGHTS['spill'],
    crosstalk_weight=DEFAULT_WEIGHTS['crosstalk'],
    restart_weight=DEFAULT_WEIGHTS['restart'],
) -> IsolationResult:
    """Compute isolation metrics for one controlled change ``c``.

    ``expected`` is E(c): what *should* be affected. ``actual`` is A(c): what
    was *actually* invalidated/blocked/revalidated. ``universe`` is the set of
    candidate nodes/modules against which "should not be affected" is judged;
    it defaults to the union of expected and actual, so a caller that measures
    a wider candidate set should always pass ``universe`` explicitly.
    ``weights`` optionally maps ids to non-negative weights for weighted rates.

    ``hard_violations`` carries explicit safety failures (e.g. stale PASS
    inherited, permission bypass, wrong UNKNOWN handling, business false
    positive). A missed expected node also fails safety.
    """
    spill_weight, crosstalk_weight, restart_weight = _validated_weights(
        spill_weight, crosstalk_weight, restart_weight)
    expected = set(expected)
    actual = set(actual)
    universe = set(universe) if universe is not None else (expected | actual)
    if not expected <= universe or not actual <= universe:
        raise ValueError('expected and actual sets must be within universe')

    missed = expected - actual
    spilled = actual - expected
    not_expected = universe - expected

    miss_rate = _rate(_weighted(missed, weights), _weighted(expected, weights))
    spill_rate = _rate(_weighted(spilled, weights), _weighted(not_expected, weights))
    crosstalk_rate = _rate(float(unnecessary_handoffs), float(total_handoffs))
    restart_rate = _rate(float(unnecessary_restarts), float(total_restarts))
    for name, value in (('unnecessary_handoffs', unnecessary_handoffs),
                        ('total_handoffs', total_handoffs),
                        ('unnecessary_restarts', unnecessary_restarts),
                        ('total_restarts', total_restarts)):
        if not isfinite(value) or value < 0:
            raise ValueError(f'{name} must be finite and non-negative')
    if unnecessary_handoffs > total_handoffs or unnecessary_restarts > total_restarts:
        raise ValueError('unnecessary counts cannot exceed totals')

    unmeasured = tuple(name for name, rate in (
        ('spill', spill_rate), ('crosstalk', crosstalk_rate), ('restart', restart_rate))
        if rate is None)

    isolation_score = None
    if not unmeasured:
        isolation_score = 100.0 * (1.0 - spill_weight * spill_rate
                                   - crosstalk_weight * crosstalk_rate
                                   - restart_weight * restart_rate)

    safety_violations = tuple(hard_violations)
    if missed:
        safety_violations = ('MISSED_FAILURE',) + safety_violations
    safety_pass = not missed and not safety_violations

    return IsolationResult(
        change_id=change_id,
        miss_rate=miss_rate,
        spill_rate=spill_rate,
        crosstalk_rate=crosstalk_rate,
        restart_rate=restart_rate,
        isolation_score=isolation_score,
        missed=tuple(sorted(missed)),
        spilled=tuple(sorted(spilled)),
        safety_violations=safety_violations,
        safety_pass=safety_pass,
        unmeasured=unmeasured,
        expected_count=len(expected),
        actual_count=len(actual),
    )


def summarize(results):
    """Aggregate a sequence of IsolationResult into a distribution.

    Reports the worst-scenario score, the count of safety failures, and per-rate
    ranges so a single pretty aggregate cannot hide a bad scenario.
    """
    results = tuple(results)
    scores = [r.isolation_score for r in results if r.isolation_score is not None]
    miss = [r.miss_rate for r in results if r.miss_rate is not None]
    spill = [r.spill_rate for r in results if r.spill_rate is not None]
    crosstalk = [r.crosstalk_rate for r in results if r.crosstalk_rate is not None]
    restart = [r.restart_rate for r in results if r.restart_rate is not None]

    def span(values):
        return None if not values else (min(values), max(values))

    return {
        'changes': len(results),
        'safety_failures': sum(1 for r in results if not r.safety_pass),
        'scored': len(scores),
        'unscored': len(results) - len(scores),
        'worst_score': min(scores) if scores else None,
        'mean_score': (sum(scores) / len(scores)) if scores else None,
        'miss_rate_span': span(miss),
        'spill_rate_span': span(spill),
        'crosstalk_rate_span': span(crosstalk),
        'restart_rate_span': span(restart),
    }
