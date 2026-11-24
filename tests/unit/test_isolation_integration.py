"""Ground the isolation metric in the library's own impact planner.

This proves the metric composes with `plan_impact` (the Capability-domain
change-scope authority): E(c) comes from real Port-contract comparison, not a
declared set, and the metric then detects over/under invalidation.
"""
import unittest

from veriarbor.block import Block
from veriarbor.contract import Contract
from veriarbor.effects import EffectContract
from veriarbor.impact import plan_impact
from veriarbor.isolation import compute_isolation
from veriarbor.port import Port
from veriarbor.variant import Variant


def contract(fields, semantic='meaning'):
    return Contract.create({'type': 'object',
                            'properties': {f: {'type': 'string'} for f in fields},
                            'required': list(fields), 'additionalProperties': False}, semantic)


def out_port(fields=('value',), semantic='meaning'):
    return Port('out', '1', 'output', contract(fields, semantic))


def make_block(artifact='old', *, output=None):
    return Block('b', 'cap', (), (output or out_port(),), EffectContract(),
                 (Variant('v', (('api', artifact),)),), 'v')


def affected_nodes(plan):
    return {node.node_id for node in plan.impacted}


class IsolationIntegrationTests(unittest.TestCase):
    def test_internal_change_keeps_unrelated_evidence_valid(self):
        # Consumer c1 reads the output port; c2 is an unrelated node.
        old = make_block('old')
        new = make_block('new')
        plan = plan_impact('b', old, new, consumers={'c1': ('out',)})
        # The interface is unchanged: only the changed block must re-run.
        expected = affected_nodes(plan)
        self.assertEqual(expected, {'b'})
        self.assertIn('c1', plan.unaffected)

        # A host that re-ran only the changed block (preserving c1 evidence)
        # scores full isolation with no miss or spill.
        result = compute_isolation('internal_change', expected=expected,
                                   actual={'b'}, universe={'b', 'c1', 'c2'},
                                   unnecessary_handoffs=0, total_handoffs=1,
                                   unnecessary_restarts=0, total_restarts=1)
        self.assertEqual(result.miss_rate, 0.0)
        self.assertEqual(result.spill_rate, 0.0)
        self.assertEqual(result.isolation_score, 100.0)
        self.assertTrue(result.safety_pass)

    def test_port_change_identifies_consumer_and_detects_spill(self):
        old = make_block('old')
        # Output port semantics change -> a real Port behavior change.
        new = make_block('new', output=out_port(('value',), semantic='changed meaning'))
        plan = plan_impact('b', old, new, consumers={'c1': ('out',)})
        expected = affected_nodes(plan)
        self.assertEqual(expected, {'b', 'c1'})

        # Correct migration revalidates b and c1 only.
        correct = compute_isolation('port_change', expected=expected,
                                    actual={'b', 'c1'}, universe={'b', 'c1', 'c2'},
                                    unnecessary_handoffs=0, total_handoffs=1,
                                    unnecessary_restarts=0, total_restarts=1)
        self.assertEqual(correct.spill_rate, 0.0)

        # Over-invalidation also re-ran unrelated c2 -> spill, lower score.
        spilled = compute_isolation('port_change_spill', expected=expected,
                                    actual={'b', 'c1', 'c2'}, universe={'b', 'c1', 'c2'},
                                    unnecessary_handoffs=0, total_handoffs=1,
                                    unnecessary_restarts=0, total_restarts=1)
        self.assertEqual(spilled.spilled, ('c2',))
        self.assertLess(spilled.isolation_score, 100.0)
        self.assertTrue(spilled.safety_pass)  # spill is efficiency, not safety


if __name__ == '__main__':
    unittest.main()
