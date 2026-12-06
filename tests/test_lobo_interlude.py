import json
from pathlib import Path
import unittest

from src.strategy.laplace import LaplaceError, UnsupportedGuestAI, check_guest_ai
from src.strategy.lobo_interlude import verify


class LoboGandrProofTests(unittest.TestCase):
    def setUp(self):
        folder = Path(__file__).parent
        native = json.loads((folder / 'fixtures/lobo_gandr_trace.json').read_text('utf8'))
        self.steps, self.trace = native['steps'], native['trace']
        self.quest = native['quest']

    def test_verified_bar_and_field(self):
        self.assertEqual(check_guest_ai(self.quest, None), [])
        verify(self.steps, self.trace)

    def test_changed_second_actor_is_rejected(self):
        self.quest['stages'][0]['enemies'][1]['ai']['aiId'] = 802110
        with self.assertRaises(UnsupportedGuestAI):
            check_guest_ai(self.quest, None)

    def test_two_np_clears_without_stun_evidence_are_rejected(self):
        del self.steps[0]['break_gandr']
        with self.assertRaisesRegex(LaplaceError, '不能行动'):
            verify(self.steps, self.trace)

    def test_second_bar_must_retain_that_stun_and_be_immobilized(self):
        for key,value in [('can_attack',True),('skill_id',980006),('buff_id',179),('npc_id',800726),('slot',1)]:
            with self.subTest(key=key), self.assertRaisesRegex(LaplaceError, '不能行动'):
                step = dict(self.steps[0],break_gandr={**self.steps[0]['break_gandr'],key:value})
                verify([step,self.steps[1]],self.trace)

    def test_field_or_damage_changes_do_not_pass(self):
        self.trace[1]['node'] = '802190:1'
        with self.assertRaisesRegex(LaplaceError,'场地'):
            verify(self.steps,self.trace)
        self.trace[1]['node'] = '802190:2'
        self.steps[1]['damage'][0]['damage'] = 203839
        with self.assertRaisesRegex(LaplaceError,'击破'):
            verify(self.steps,self.trace)
