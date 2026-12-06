import json
import unittest
from pathlib import Path

from src.strategy.mixed_enemy_gauges import mixed_gauge_turns


def public_phase(phase):
    path = Path(__file__).resolve().parents[1] / 'data/laplace/public/JP/quest' / f'91702002_{phase}.json'
    return json.loads(path.read_bytes())


class MixedEnemyGaugeTests(unittest.TestCase):
    def test_all_three_phases_keep_physical_slots(self):
        layouts = {
            1: [(1,[17473,36243,17473]), (2,[None,66989,None]),
                (3,[64728,63288,None]), (3,[86304,None,None])],
            2: [(1,[21647,21647,27760]), (2,[None,71831,None]),
                (3,[53440,63105,None]), (3,[64128,75726,None])],
            3: [(1,[45096,23444,23444]), (2,[172880,81123,None]), (2,[None,104301,None])],
        }
        for phase, expected in layouts.items():
            quest = public_phase(phase)
            # 原素材中，换条编号1既可由右槽也可由中槽引用，敌方列表顺序不代表位置。
            for stage in quest['stages']:
                stage['enemies'].reverse()
            with self.subTest(phase=phase):
                self.assertEqual(mixed_gauge_turns(quest),
                                 [dict(wave=wave, slots=slots) for wave, slots in expected])

    def test_rejects_dangling_shared_ambiguous_and_unassigned_shifts(self):
        for problem in ('missing', 'shared', 'ambiguous', 'not referenced', 'duplicate shift slot', 'same front slot'):
            quest = public_phase(2)
            first, second, shifted, other = quest['stages'][2]['enemies']
            if problem in ('missing', 'shared', 'not referenced'):
                refs = {'missing': [999999], 'shared': first['enemyScript']['shift'], 'not referenced': []}[problem]
                second['enemyScript']['shift'] = second['originalEnemyScript']['shift'] = refs
            elif problem == 'ambiguous':
                other['npcId'] = shifted['npcId']
            elif problem == 'duplicate shift slot':
                other['deckId'] = shifted['deckId']
            else:
                second['deckId'] = first['deckId']
            with self.subTest(problem=problem), self.assertRaisesRegex(ValueError, '第3波'):
                mixed_gauge_turns(quest)

    def test_rejects_reinforcements_and_unverified_script_effects(self):
        for problem in ('reserve', 'other deck', 'field', 'on death', 'raw only', 'clear buffs'):
            quest = public_phase(1)
            stage = quest['stages'][2]
            enemy = stage['enemies'][-1]
            if problem == 'reserve':
                stage['enemies'][0]['deckId'] = 4
            elif problem == 'other deck':
                enemy['deck'] = 'transform'
            elif problem == 'field':
                stage['fieldAis'] = [{'id': 1}]
            elif problem == 'on death':
                enemy['enemyScript']['deathType'] = 'revive'
            elif problem == 'raw only':
                enemy['originalEnemyScript']['onDead'] = 20
            else:
                enemy['enemyScript']['shiftClear'] = ['positive']
            with self.subTest(problem=problem), self.assertRaisesRegex(ValueError, '第3波'):
                mixed_gauge_turns(quest)
