import copy
import unittest
from unittest.mock import Mock
from types import SimpleNamespace

from src.strategy.interlude import phase_is_story, required_npc
from src.strategy.laplace import LaplaceError, UnsupportedGuestAI, check_guest_ai, verify_skadi_field_trace
from src.strategy.low_hp_planner import skadi_field_candidates
from src.parser.chaldea_parser import CraftEssenceProfile, ServantProfile


def quest(phase):
    profile = {'id':91503901, 'phase':phase, 'flags':['supportSelectAfterScript', 'userEventDeck'],
               'restrictions':[{'restriction':{'type':'mySvtOrNpc', 'rangeType':'equal',
                                                'targetVals':[503900], 'targetVals2':[1]}}],
               'supportServants':[{'svt':{'id':sid}, 'followerFlags':flags, 'releaseConditions':[], 'equips':[]}
                                  for sid,flags in ((300100,[]), (300700,[]), (503900,['isMySvtOrNpc']))]}
    fields, enemies = {
        1: ([(0,807970)], [(801094,1000000)]*2 + [(801091,807960)] + [(801095,1000000)]*4),
        2: ([(1,807970),(2,807980)], [(801092,1000000),(801093,105250),(801091,807960)]),
    }[phase]
    profile['stages'] = [{'fieldAis':[dict(day=day,id=i) for day,i in fields],
                          'enemies':[dict(npcId=n, deck='enemy', ai={'aiId':i}) for n,i in enemies]}]
    return profile


class SkadiFieldTests(unittest.TestCase):
    def test_opening_burst_then_two_independent_moon_cancer_nps(self):
        servants = {sid:ServantProfile(svt_id=sid, name=str(sid)) for sid in (404200,2300500,2800100,202000,604200)}
        bg = CraftEssenceProfile(ce_id=9400480,name='黑之圣杯',np_damage_up=80)
        kale = CraftEssenceProfile(ce_id=9400340,name='万华镜',initial_np=80)
        parser = SimpleNamespace(servants=servants,craft_essences={ce.ce_id:ce for ce in (bg,kale)})
        base = Mock()
        base.model_copy.side_effect = lambda **kwargs: SimpleNamespace()
        npc = {'svt':{'id':503900, 'name':'斯卡哈·斯卡蒂'}}
        p1, = skadi_field_candidates(base,parser,1,npc)
        self.assertEqual(p1.party_servant_ids,{1:404200,2:2300500,3:503900,4:2800100})
        self.assertEqual([d.np_servant for d in p1.strategy.turns.values()],[1,2,2])
        self.assertEqual([v['ce_id'] for v in p1.party_ce_details.values()],[bg.ce_id,kale.ce_id])
        self.assertEqual([(a.skill,a.target) for a in p1.strategy.turns[1].skills if a.servant==4],[(1,2),(3,1)])
        self.assertEqual(p1.strategy.turns[1].master_skills[0].swap,[3,4])
        p2, = skadi_field_candidates(base,parser,2,npc)
        self.assertEqual(p2.party_servant_ids,{1:202000,2:604200,3:503900})
        self.assertEqual([m.skill for m in p2.strategy.turns[1].master_skills],[1])
        del parser.craft_essences[kale.ce_id]
        self.assertEqual(skadi_field_candidates(base,parser,1,npc),[])

    def test_frontline_story_guest_and_field_skills(self):
        for phase, expected in [(1,[967423]), (2,[967423,967424])]:
            data = quest(phase)
            npc = required_npc(data)
            self.assertEqual(npc['svt']['id'], 503900)
            self.assertEqual(check_guest_ai(data, npc), expected)
            data['stages'][0]['fieldAis'][0]['id'] = 807980
            with self.assertRaises(UnsupportedGuestAI):
                check_guest_ai(data, npc)

    def test_incorrect_guests_missing_reinforcements_and_additional_ai(self):
        data = quest(1)
        with self.assertRaises(UnsupportedGuestAI):
            check_guest_ai(data, data['supportServants'][0])
        for mutation in ('enemy','allocation'):
            changed = copy.deepcopy(data)
            stage = changed['stages'][0]
            if mutation == 'enemy':
                stage['enemies'].pop()
            else:
                stage['aiAllocations'] = [{'aiIds':[807980]}]
            with self.assertRaises(UnsupportedGuestAI):
                check_guest_ai(changed, required_npc(changed))

    def test_field_activation_once_at_wave_start_then_turn_one(self):
        wave = dict(type='skill', skill_id=967423, node='807970:1', timing='field:waveStart', turn=0, wave=1, activated=True)
        turn = dict(type='skill', skill_id=967424, node='807980:1', timing='field:turnStart', turn=1, wave=1, activated=True)
        verify_skadi_field_trace(1, [wave])
        verify_skadi_field_trace(2, [wave, turn])
        for wrong in (None, [wave], [turn,wave], [wave,turn,turn], [wave,{**turn,'turn':2}], [wave,{**turn,'activated':False}]):
            with self.assertRaises(LaplaceError):
                verify_skadi_field_trace(2,wrong)

    def test_cn_third_phase_story_requires_no_battle_flag_and_script(self):
        record = dict(id=91503901, phase=3, isNpcOnly=False, restrictions=[], stages=[], flags=['noBattle'],
                      className=[], scripts=[{'scriptId':'9150390130'}])
        entry = dict(id=91503901, kind='friendship', after_clear='close', consume_type='ap', phases=[1,2,3], flags=[])
        data = Mock()
        data.get.return_value = record
        self.assertTrue(phase_is_story(entry,3,data))
        record['flags'] = []
        with self.assertRaises(ValueError):
            phase_is_story(entry,3,data)
