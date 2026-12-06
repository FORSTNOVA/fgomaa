import json
import unittest
from copy import deepcopy
from pathlib import Path

from src.strategy import raikou_second_interlude as raikou
from src.strategy.laplace import LaplaceError
from src.strategy.mixed_enemy_gauges import mixed_gauge_turns


class RaikouSecondTests(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1]/'data/laplace/public/JP/quest/91702302_2.json'
        self.quest = json.loads(path.read_bytes())
        self.turns = raikou.schedule(self.quest)
        # v2 严格回放中逐槽的目标与最低伤害。
        rows = [
            [('忌霊 Ａ',16083),('忌霊 Ｂ',16083),('忌霊 Ｃ',16083)],
            [('忌霊 Ａ',28950),('黒武者',28950),('忌霊 Ｂ',28950)],
            [('黒武者 Ａ',306142),('ケガレガミ',168479),('黒武者 Ｂ',306142)],
            [('ケガレガミ',255507)],
        ]
        self.steps = []
        for i,(turn, hits) in enumerate(zip(self.turns,rows,strict=True)):
            hps = [hp for hp in turn['slots'] if hp is not None]
            enemies = [dict(name=name,hp=hp) for (name,_),hp in zip(hits,hps,strict=True)]
            damage = [dict(target=name,hp=hp,damage=d) for (name,d),hp in zip(hits,hps,strict=True)]
            self.steps.append(dict(turn=i+1,wave=turn['wave'],enemy_slots=turn['slots'],enemies=enemies,
                                   damage=damage,wave_after=(2,3,3,3)[i],cleared=(i!=2),instant_death_clear=False,
                                   np_before_attack=(100,100,160,100)[i],np_servant=(2,2,1,1)[i],attack_mode='np'))
        self.event = dict(type='skill',wave=1,turn=1,timing='field:turnStart',node='802310:1',
                          skill_id=962647,target='忌霊 Ｃ',activated=True)

    def test_strict_four_np_and_one_field_trigger(self):
        raikou.verify(self.steps,self.turns,[self.event])
        for trace in ([],[self.event,self.event],[dict(self.event,activated=False)],[dict(self.event,node='802311:1')],
                      [dict(self.event,turn=2)],[dict(self.event,target='黒武者')],[dict(self.event,skill_id=962648)]):
            with self.subTest(trace=trace), self.assertRaises(LaplaceError):
                raikou.verify(self.steps,self.turns,trace)
        self.steps[2]['damage'][1]['damage'] = 104891
        with self.assertRaises(LaplaceError):
            raikou.verify(self.steps,self.turns,[self.event])

    def test_field_permission_does_not_extend_to_other_nodes_or_passives(self):
        with self.assertRaises(ValueError):
            mixed_gauge_turns(self.quest)
        for change in ('missing field','wrong field','extra wave field','extra AI','extra passive','guts','forced guest'):
            quest = deepcopy(self.quest)
            first,second,last = quest['stages']
            if change == 'missing field':
                first['fieldAis'].clear()
            elif change == 'wrong field':
                first['fieldAis'][0]['id'] += 1
            elif change == 'extra wave field':
                second['fieldAis'] = first['fieldAis']
            elif change == 'extra AI':
                last['enemies'][1]['ai']['aiId'] += 1
            elif change == 'extra passive':
                first['enemies'][0]['classPassive']['addPassive'] = last['enemies'][1]['classPassive']['addPassive']
            elif change == 'guts':
                last['enemies'][1]['classPassive']['addPassive'][0]['functions'][0]['buffs'][0]['type'] = 'gutsRatio'
            else:
                quest['isNpcOnly'] = True
            with self.subTest(change=change), self.assertRaises(ValueError):
                raikou.schedule(quest)
