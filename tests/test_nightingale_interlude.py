import json
from pathlib import Path
import unittest

from src.strategy.laplace import LaplaceError
from src.strategy.nightingale_interlude import verify


class TestNightingaleCommandScreens(unittest.TestCase):
    def setUp(self):
        # A/B/C deck order. The fourth command screen showed only the central Saber.
        self.turns = [
            {'wave': 1, 'slots': [12419, 12761, 22979]},
            {'wave': 2, 'slots': [28863, 26593, 30847]},
            {'wave': 3, 'slots': [46768, 101646, 37119]},
            {'wave': 3, 'slots': [None, 130688, None]},
        ]
        source = Path(__file__).parent / 'fixtures/nightingale_unmatched_trace.json'
        self.raw = json.loads(source.read_bytes())

    def test_native_clear_with_wrong_turn_end_damage_fails(self):
        self.assertTrue(self.raw['steps'][-1]['cleared'])
        with self.assertRaisesRegex(LaplaceError, '130688 HP，原生结算为 130188'):
            verify(self.raw['steps'], self.turns, self.raw['trace'])

    def test_matching_second_bar_does_not_validate_spurious_opening_effects(self):
        trace = [e for e in self.raw['trace'] if e['type'] != 'nightingale_dot']
        next(e for e in trace if e['type'] == 'nightingale_shift')['buffs'] = []
        with self.assertRaisesRegex(LaplaceError, '第 1 回合开场'):
            verify(self.raw['steps'], self.turns, trace)
