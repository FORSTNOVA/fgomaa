import copy
import unittest

from src.strategy.laplace import (
    LaplaceError, UnsupportedGuestAI, check_guest_ai, jekyll_first_turn_quest,
    verify_cleopatra_field_trace, verify_jekyll_first_turn,
)
from src.strategy.quest_catalog import wave_enemy_counts


class JekyllTests(unittest.TestCase):
    def test_transform_stays_in_native_quest_but_not_candidate_roster(self):
        rows = [('enemy',1,9933500,52676), ('enemy',2,9933500,52676),
                ('enemy',3,600700,246160), ('transform',0,600710,246160)]
        quest = {'stages':[{'enemies':[dict(deck=d, deckId=i, svt={'id':s}, hp=h) for d,i,s,h in rows]}]}
        guest = {'svt':{'id':600710}}
        plan = jekyll_first_turn_quest(quest, guest)
        self.assertEqual(len(quest['stages'][0]['enemies']), 4)
        self.assertEqual(len(plan['stages'][0]['enemies']), 3)
        self.assertEqual(wave_enemy_counts(quest), [3])
        with self.assertRaises(LaplaceError):
            jekyll_first_turn_quest(quest, {'svt':{'id':600700}})
        quest['stages'][0]['enemies'][-1]['deck'] = 'enemy'
        with self.assertRaises(LaplaceError):
            jekyll_first_turn_quest(quest, guest)

    def test_requires_one_np_before_enemy_transformation(self):
        hp = [52676,52676,246160]
        step = dict(turn=1,wave=1,attack_mode='np',enemies=[dict(hp=h) for h in hp],
                    damage=[dict(hp=h,damage=h) for h in hp])
        verify_jekyll_first_turn([step])
        for change in ({'turn':2},{'attack_mode':'facecards'}, {'damage':step['damage'][:2]},
                       {'damage':[step['damage'][0],step['damage'][1],dict(hp=246160,damage=246159)]}):
            with self.assertRaises(LaplaceError):
                verify_jekyll_first_turn([{**step,**change}])


class CleopatraTests(unittest.TestCase):
    def test_gate_freezes_conditional_skill_for_this_stage(self):
        stage = {'fieldAis':[dict(day=0,id=802030)]}
        quest = dict(id=91600802,phase=4,stages=[stage])
        self.assertEqual(check_guest_ai(quest,None),[962058])
        stage['fieldAis'] = []
        with self.assertRaises(UnsupportedGuestAI):
            check_guest_ai(quest,None)

    def test_checks_frontline_marker_and_actual_beneficiaries_at_both_timings(self):
        def event(turn, timing, front, marked, slots, recipients):
            return dict(turn=turn, wave=1, timing=timing, type='cleopatra_field', front_present=front,
                        front_marked=marked, cleopatra_slots=slots, applied_slots=recipients)
        steps = [{'turn':1},{'turn':2}]
        # 第一回合艳后在后备，第二回合替补上场时生效；同回合第二个检查点防止重复施放。
        trace = [event(1,'field:turnStart',False,False,[4],[]), event(1,'player_start',False,False,[4],[]),
                 event(2,'field:turnStart',True,False,[4],[4]),event(2,'player_start',True,True,[4],[])]
        verify_cleopatra_field_trace(steps, trace)
        no_cleo = [{**row, 'front_present':False, 'front_marked':False,
                    'cleopatra_slots':[], 'applied_slots':[]} for row in trace]
        verify_cleopatra_field_trace(steps, no_cleo)
        for position, slots in [(0,[4]), (2,[]), (2,[1]), (3,[4])]:
            wrong = copy.deepcopy(trace)
            wrong[position]['applied_slots'] = slots
            with self.assertRaises(LaplaceError):
                verify_cleopatra_field_trace(steps, wrong)
        with self.assertRaises(LaplaceError):
            verify_cleopatra_field_trace(steps, trace[1:])
        with self.assertRaises(LaplaceError):
            verify_cleopatra_field_trace(steps, trace + [trace[-1]])
