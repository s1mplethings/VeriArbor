"""Isolation metric computation and safety hard-gate."""
import unittest

from veriarbor.isolation import compute_isolation, summarize


class IsolationTests(unittest.TestCase):
    def test_perfect_isolation_scores_full(self):
        universe = {'goal', 'cap', 'feedback', 'exec', 'evidence'}
        result = compute_isolation(
            'c1', expected={'cap'}, actual={'cap'}, universe=universe,
            unnecessary_handoffs=0, total_handoffs=3,
            unnecessary_restarts=0, total_restarts=2)
        self.assertEqual(result.miss_rate, 0.0)
        self.assertEqual(result.spill_rate, 0.0)
        self.assertEqual(result.crosstalk_rate, 0.0)
        self.assertEqual(result.restart_rate, 0.0)
        self.assertEqual(result.isolation_score, 100.0)
        self.assertTrue(result.safety_pass)
        self.assertEqual(result.missed, ())
        self.assertEqual(result.spilled, ())

    def test_missed_failure_is_a_safety_violation(self):
        result = compute_isolation(
            'c2', expected={'cap', 'evidence'}, actual={'cap'},
            universe={'cap', 'evidence', 'goal'})
        self.assertEqual(result.missed, ('evidence',))
        self.assertEqual(result.miss_rate, 0.5)
        self.assertFalse(result.safety_pass)
        self.assertIn('MISSED_FAILURE', result.safety_violations)

    def test_spill_lowers_score(self):
        universe = {'a', 'b', 'c', 'd'}
        result = compute_isolation(
            'c3', expected={'a'}, actual={'a', 'b', 'c'}, universe=universe,
            unnecessary_handoffs=0, total_handoffs=1,
            unnecessary_restarts=0, total_restarts=1)
        # not expected = {b, c, d}; spilled = {b, c} -> 2/3
        self.assertAlmostEqual(result.spill_rate, 2 / 3)
        self.assertEqual(result.crosstalk_rate, 0.0)
        self.assertEqual(result.restart_rate, 0.0)
        expected_score = 100.0 * (1 - 0.60 * (2 / 3))
        self.assertAlmostEqual(result.isolation_score, expected_score)
        self.assertTrue(result.safety_pass)

    def test_denominator_zero_is_na(self):
        result = compute_isolation(
            'c4', expected={'a'}, actual={'a'}, universe={'a', 'b'},
            unnecessary_handoffs=0, total_handoffs=0,
            unnecessary_restarts=0, total_restarts=0)
        self.assertEqual(result.spill_rate, 0.0)  # spill is measurable here
        self.assertIsNone(result.crosstalk_rate)
        self.assertIsNone(result.restart_rate)
        self.assertIsNone(result.isolation_score)
        self.assertEqual(set(result.unmeasured), {'crosstalk', 'restart'})
        # Safety is still evaluated independently of score availability.
        self.assertTrue(result.safety_pass)

    def test_weights_are_respected(self):
        universe = {'a', 'b', 'c', 'd'}
        result = compute_isolation(
            'c5', expected={'a', 'b'}, actual={'a', 'b', 'c'}, universe=universe,
            weights={'c': 3.0})
        # spilled = {c} with weight 3; not expected = {c, d} weight 3 + 1
        self.assertAlmostEqual(result.spill_rate, 3 / 4)

    def test_hard_violation_blocks_pass_regardless_of_score(self):
        result = compute_isolation(
            'c6', expected={'a'}, actual={'a'}, universe={'a', 'b'},
            unnecessary_handoffs=0, total_handoffs=1,
            unnecessary_restarts=0, total_restarts=1,
            hard_violations=('STALE_PASS_INHERITED',))
        self.assertEqual(result.isolation_score, 100.0)
        self.assertFalse(result.safety_pass)

    def test_invalid_counts_rejected(self):
        with self.assertRaises(ValueError):
            compute_isolation('bad', expected={'a'}, actual={'a'},
                              unnecessary_handoffs=2, total_handoffs=1)

    def test_out_of_universe_rejected(self):
        with self.assertRaises(ValueError):
            compute_isolation('bad', expected={'a'}, actual={'b'}, universe={'a'})

    def test_summarize_reports_worst_scenario(self):
        universe = {'a', 'b', 'c'}
        good = compute_isolation('g', expected={'a'}, actual={'a'}, universe=universe,
                                 unnecessary_handoffs=0, total_handoffs=1,
                                 unnecessary_restarts=0, total_restarts=1)
        bad = compute_isolation('b', expected={'a'}, actual={'a', 'b', 'c'}, universe=universe,
                                unnecessary_handoffs=0, total_handoffs=1,
                                unnecessary_restarts=0, total_restarts=1)
        summary = summarize([good, bad])
        self.assertEqual(summary['changes'], 2)
        self.assertEqual(summary['safety_failures'], 0)
        self.assertAlmostEqual(summary['worst_score'], bad.isolation_score)


if __name__ == '__main__':
    unittest.main()
