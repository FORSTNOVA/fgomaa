import unittest

from src.strategy.avicebron_interlude import advise_turn
from src.strategy.interlude import SkippableQuestError, _check_party_rules


def turn(phase=1):
    bars = {1:[39572], 2:[31815,19139], 3:[50102]}[phase]
    return dict(quest_id=91503601, phase=phase, wave=1, servant_id=503600, guest_confirmed=True,
                guest_lv=50, guest_max_hp=8540, hp=8540, np=50, np_ready=False, ready_skills=[1,2,3],
                enemies=[dict(slot=i, hp=hp, max_hp=hp, charge=0, avoid_hits=0, avoid_turn=False)
                         for i, hp in enumerate(bars, 1)],
                hand=[dict(color=color, crit=crit) for color,crit in zip('AQAAB',[0,0,30,50,10])])


class AvicebronInterludeTests(unittest.TestCase):
    def test_opening_uses_observed_charge_and_rechecks_every_skill(self):
        for phase in (1, 2, 3):
            hud = turn(phase)
            self.assertEqual(advise_turn(hud), dict(kind='skill', actor=1, skill=1))
            hud['ready_skills'] = [2,3]
            self.assertEqual(advise_turn(hud), dict(kind='skill', actor=1, skill=2))
            hud.update(ready_skills=[3], np=117, np_ready=True)
            action = advise_turn(hud)
            self.assertEqual(action['enemy'], 2 if phase == 2 else 1)
            self.assertEqual(action['cards'], [dict(kind='np',actor=1), dict(kind='card',index=3),
                                                dict(kind='card',index=4)])

    def test_charged_or_low_hp_requires_manual_decision(self):
        hud = turn(3)
        hud.update(ready_skills=[3], np=110, np_ready=True)
        hud['enemies'][0]['charge'] = 5
        self.assertEqual(advise_turn(hud)['kind'], 'review')
        hud['enemies'][0]['charge'] = 3
        hud['hp'] = 1400
        self.assertEqual(advise_turn(hud)['kind'], 'review')

    def test_count_based_defense_consumes_individual_attacks(self):
        hud = turn()
        hud.update(ready_skills=[3], np=110, np_ready=True)
        for n in (1, 2, 3):
            hud['enemies'][0]['avoid_hits'] = n
            chain = [a['kind'] for a in advise_turn(hud)['cards']]
            self.assertEqual(chain, ['card']*n + (['np'] + ['card']*(2-n) if n < 3 else []))
        hud['enemies'][0].update(avoid_hits=0, avoid_turn=True)
        self.assertTrue(all(c['kind'] == 'card' for c in advise_turn(hud)['cards']))

    def test_with_no_np_uses_only_observed_three_arts(self):
        hud = turn()
        hud.update(ready_skills=[3], np=40, np_ready=False)
        self.assertEqual([c['index'] for c in advise_turn(hud)['cards']], [1,3,4])

    def test_own_servant_wrong_hand_and_wrong_stage_are_not_replaced(self):
        for field, value in (('guest_confirmed',False),('phase',2),('guest_lv',80),
                             ('hand',[dict(color='A',crit=0)]*5)):
            hud = turn()
            hud[field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                advise_turn(hud)

    def test_all_three_first_clear_entries_stop_for_live_play(self):
        for phase in (1,2,3):
            with self.assertRaisesRegex(ValueError, '限阿维斯布隆单骑') as caught:
                _check_party_rules({'id':91503601, 'phase':phase}, set())
            self.assertNotIsInstance(caught.exception, SkippableQuestError)
