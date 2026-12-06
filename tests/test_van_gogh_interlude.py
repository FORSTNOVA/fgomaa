import copy
import json
from pathlib import Path
import unittest

from src.strategy.laplace import LaplaceError, UnsupportedGuestAI, check_guest_ai
from src.strategy.van_gogh_interlude import OPENING_HP, check_phase, verify


PUBLIC = Path(__file__).resolve().parents[1] / 'data/laplace/public'


def quest(region):
    return json.loads((PUBLIC / region / 'quest/912500602_2.json').read_bytes())


def proof():
    row = dict(id=301140, idx=1, actNum='reactionEnemyturnStart', cond='none', condNegative=False,
               vals=[], probability=100, aiAct={'type': 'battleEnd', 'script': {}})
    data = {'quest': quest('JP'), 'ai_data': {'collections': {
        'svt:808400': {'mainAis': [{'id': 808400, 'avals': [808402, 0]}], 'relatedAis': []},
        'svt:301140': {'mainAis': [row]}}}}
    step = dict(turn=1, wave=1, attack_mode='np', np_before_attack=130, enemy_slots=[None, OPENING_HP, None],
                damage=[{'hp': OPENING_HP, 'damage': 1128741}], cleared=True, instant_death_clear=False)
    event = dict(type='outcome', wave=1, turn=1, timing='enemy_start', actor='マルタ', node='301140:1', result='won')
    return {'data': data}, [step], [event]


class VanGoghInterludeTests(unittest.TestCase):
    def test_last_phase_requires_observed_enemy_actions(self):
        sample = json.loads((PUBLIC / 'JP/quest/912500602_5.json').read_bytes())
        with self.assertRaisesRegex(UnsupportedGuestAI, '22638 HP复活'):
            check_guest_ai(sample, None)
        self.assertIsNone(check_guest_ai(quest('JP'), None))

    def test_regional_binding_and_minimum_damage_outcome(self):
        check_phase(quest('CN'), quest('JP'))
        verify(*proof())

    def test_altered_phase_and_same_hp_shift_cannot_be_substituted(self):
        cn, jp = quest('CN'), quest('JP')
        altered = copy.deepcopy(cn)
        altered['supportServants'] = []
        with self.assertRaisesRegex(LaplaceError, '关卡绑定'):
            check_phase(altered, jp)
        jp['stages'][0]['enemies'][0]['enemyScript']['shift'].reverse()
        with self.assertRaisesRegex(LaplaceError, '换条顺序'):
            check_phase(cn, jp)

    def test_only_real_second_form_enemy_start_victory_counts(self):
        for changes in [dict(node='808403:1'), dict(timing='shift_after'), dict(result='lost'),
                        dict(actor='別の敵'), dict(turn=2)]:
            with self.subTest(changes=changes):
                payload, steps, trace = proof()
                trace[0].update(changes)
                with self.assertRaisesRegex(LaplaceError, '301140:1'):
                    verify(payload, steps, trace)

    def test_missing_outcome_or_nonlethal_hit_cannot_clear(self):
        payload, steps, trace = proof()
        with self.assertRaisesRegex(LaplaceError, '301140:1'):
            verify(payload, steps, [])
        steps[0]['damage'][0]['damage'] = OPENING_HP - 1
        with self.assertRaisesRegex(LaplaceError, '最低宝具伤害'):
            verify(payload, steps, trace)

    def test_first_form_cannot_jump_to_second_form_ai(self):
        payload, steps, trace = proof()
        payload['data']['ai_data']['collections']['svt:808400']['mainAis'][0]['avals'][0] = 301140
        with self.assertRaisesRegex(LaplaceError, '跨形态'):
            verify(payload, steps, trace)

    def test_scripted_victory_cannot_be_assumed_when_conditional(self):
        payload, steps, trace = proof()
        payload['data']['ai_data']['collections']['svt:301140']['mainAis'][0]['probability'] = 99
        with self.assertRaisesRegex(LaplaceError, '无条件'):
            verify(payload, steps, trace)
