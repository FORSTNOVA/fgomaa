import unittest

from src.strategy.interlude import SkippableQuestError, _check_party_rules
from src.strategy.sheba_interlude import DAVID, SHEBA, advise_turn


def frame():
    return dict(quest_id=91503402, phase=1, wave=2,
                allies=[dict(id=DAVID, slot=1, hp=7345, np=110, np_ready=True, ready_skills=[]),
                        dict(id=SHEBA, slot=2, hp=10486, np=115, np_ready=True, ready_skills=[])],
                enemies=[dict(slot=1, hp=15690, max_hp=20255, charge=1),
                         dict(slot=2, hp=42000, max_hp=52658, charge=1)],
                hand=[dict(owner=sid, color=color, crit=10) for sid, color in
                      ((DAVID, 'A'), (SHEBA, 'B'), (SHEBA, 'A'), (SHEBA, 'Q'), (DAVID, 'A'))])


class ShebaInterludeTests(unittest.TestCase):
    def test_second_attempt_wave_one_turn_two_uses_sheba_and_davids_visible_arts(self):
        hud = frame()
        hud.update(wave=1,
                   enemies=[dict(slot=2, hp=2260, max_hp=14135, charge=1),
                            dict(slot=3, hp=16522, max_hp=16522, charge=1)],
                   hand=[dict(owner=sid, color=color, crit=crit) for sid,color,crit in (
                       (SHEBA,'B',10), (DAVID,'B',10), (DAVID,'A',60), (SHEBA,'A',20), (SHEBA,'A',0))])
        david, sheba = hud['allies']
        david.update(slot=2, np=92, np_ready=False, hp=7345)
        sheba.update(slot=1, np=104, hp=9883)
        self.assertEqual(advise_turn(hud), dict(kind='attack', enemy=3, cards=[
            dict(kind='np', actor=1), dict(kind='card', index=3), dict(kind='card', index=4)]))
        for obj, key, value in [(david,'np',79), (hud['enemies'][0],'hp',2261),
                                (hud['hand'][2],'color','Q'), (hud['hand'][3],'crit',0)]:
            original = obj[key]
            obj[key] = value
            with self.subTest(key=key):
                self.assertTrue(all(c['kind'] == 'card' for c in advise_turn(hud)['cards']))
            obj[key] = original

    def test_first_wave_turn_two_david_can_use_full_heal_and_defence(self):
        hud = frame()
        hud.update(wave=1, enemies=[dict(slot=i, hp=hp, max_hp=hp, charge=1, can_act=True)
                                   for i, hp in ((2, 14135), (3, 16522))])
        david, sheba = hud['allies']
        david.update(hp=5559, np=59, np_ready=False, ready_skills=[1], evade_active=False)
        sheba.update(np=84, np_ready=False)
        self.assertEqual(advise_turn(hud), dict(kind='skill', actor=1, skill=1))
        for field, value in [('can_act',False), ('can_act',None)]:
            hud['enemies'][1][field] = value
            self.assertEqual(advise_turn(hud)['kind'], 'attack')
        hud['enemies'][1]['can_act'] = True
        david['evade_active'] = True
        self.assertEqual(advise_turn(hud)['kind'], 'attack')
        david.update(hp=5646, evade_active=False)
        self.assertEqual(advise_turn(hud)['kind'], 'attack')

    def test_first_wave_dual_np_live_turn_three(self):
        hud = frame()
        hud.update(wave=1, enemies=[dict(slot=2, hp=2244, max_hp=14135, charge=2),
                                    dict(slot=3, hp=16522, max_hp=16522, charge=2)])
        hud['allies'][0].update(np=121, hp=4560)
        hud['allies'][1]['np'] = 143
        plan = advise_turn(hud)
        self.assertEqual(plan['enemy'], 3)
        self.assertEqual(plan['cards'][0], dict(kind='np', actor=2))
        self.assertTrue(all(c['kind'] == 'card' for c in plan['cards'][1:]))
        self.assertEqual({c['index'] for c in plan['cards'][1:]}, {1,5})

    def test_two_nps_treat_waves_differently_and_use_observed_slots(self):
        hud = frame()
        action = advise_turn(hud)
        assert action['enemy'] == 2
        assert action['cards'][0] == {'kind':'np', 'actor':1}
        assert [c['kind'] for c in action['cards']] == ['np', 'card', 'card']
        hud.update(wave=3, enemies=[dict(slot=1, hp=95000, max_hp=99390, charge=3)])
        assert advise_turn(hud)['cards'][:2] == [{'kind':'np', 'actor':2}, {'kind':'np', 'actor':1}]


    def test_full_charge_protection_precedes_attack_and_skills_require_resampling(self):
        hud = frame()
        hud['enemies'][0]['charge'] = 3
        hud['allies'][0]['ready_skills'] = [2, 3]
        assert advise_turn(hud) == dict(kind='skill', actor=1, skill=2)
        hud['allies'][0]['ready_skills'] = [3]
        assert advise_turn(hud) == dict(kind='skill', actor=1, skill=3)


    def test_uses_actual_arts_chain_from_live_five_cards_when_nps_unavailable(self):
        hud = frame()
        for player in hud['allies']:
            player.update(np=50, np_ready=False)
        action = advise_turn(hud)
        assert action['enemy'] == 1
        assert {c['index'] for c in action['cards']} == {1, 3, 5}


    def test_only_this_stage_and_its_own_bars(self):
        for field, value in [('quest_id', 91503601), ('phase', 2), ('wave', 1)]:
            hud = frame()
            hud[field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                advise_turn(hud)


    def test_rejected_impossible_five_card_reading(self):
        hud = frame()
        hud['hand'] = [dict(owner=DAVID, color='A', crit=10)] * 5
        with self.assertRaisesRegex(ValueError, '配卡'):
            advise_turn(hud)


    def test_first_clear_stops_instead_of_marking_manual_stage_skippable(self):
        with self.assertRaisesRegex(ValueError, '按实机手牌') as caught:
            _check_party_rules({'id':91503402, 'phase':1}, set())
        assert not isinstance(caught.exception, SkippableQuestError)
