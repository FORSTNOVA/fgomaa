import json
from pathlib import Path
from types import SimpleNamespace
import unittest

from src.parser.chaldea_parser import ChaldeaParser, CraftEssenceProfile, ServantProfile
from src.strategy.laplace import LaplaceError
from src.strategy.van_gogh_batches import checked_batches, preferred_loop


PUBLIC = Path(__file__).resolve().parents[1] / 'data/laplace/public'


def quest(region, phase):
    return json.loads((PUBLIC / region / 'quest' / f'912500602_{phase}.json').read_bytes())


class VanGoghBatchTests(unittest.TestCase):
    def test_each_phase_requires_its_own_second_batch_in_wave_one(self):
        for phase, second in [(1, [47241, 51089, 90566]), (3, [57226, 62808, 108042])]:
            with self.subTest(phase=phase):
                sample = quest('JP', phase)
                regional = quest('CN', phase)
                batches = checked_batches(regional, sample)
                self.assertEqual([b['wave'] for b in batches], [1, 1])
                self.assertEqual(batches[1]['hp'], second)
                sample['stages'][0]['enemies'][3]['hp'] += 1
                with self.assertRaisesRegex(LaplaceError, '血量'):
                    checked_batches(regional, sample)

    def test_second_batch_class_and_friend_support_are_bound(self):
        regional, sample = quest('CN', 3), quest('JP', 3)
        sample['stages'][0]['enemies'][5]['svt']['className'] = 'assassin'
        with self.assertRaisesRegex(LaplaceError, '职阶'):
            checked_batches(regional, sample)
        regional['isNpcOnly'] = True
        with self.assertRaisesRegex(LaplaceError, '助战'):
            checked_batches(regional, quest('JP', 3))

    def test_owned_musashi_prefers_two_arts_nps_and_second_turn_oberon(self):
        parser = ChaldeaParser()
        for sid, name in [(703600, '宫本武藏'), (504500, '阿尔托莉雅·Caster'), (2800100, '奥伯龙')]:
            parser.servants[sid] = ServantProfile(
                svt_id=sid, name=name, lv=90, skill_lv1=10, skill_lv2=10, skill_lv3=10)
        parser.craft_essences[9400480] = CraftEssenceProfile(
            ce_id=9400480, name='黑之圣杯', lv=71, is_mlb=True, np_damage_up=80)
        base = SimpleNamespace(target_quest_id='atlas_cn_912500602@phase=1')
        rec = preferred_loop(base, parser, quest('JP', 1))
        self.assertEqual((rec.slot1_svt_id, rec.slot1_ce_detail['ce_id']), (703600, 9400480))
        self.assertEqual(rec.slot2_support, '阿尔托莉雅·Caster')
        self.assertEqual(rec.slot3_friend_support, '助战 阿尔托莉雅·Caster')
        self.assertEqual(rec.slot4_backline_support, '奥伯龙')
        self.assertEqual([(turn, row.np_servant) for turn, row in rec.strategy.turns.items()], [(1, 1), (2, 1)])
        self.assertEqual([m.swap for m in rec.strategy.turns[2].master_skills if m.swap], [[2, 4]])
        parser.servants[2800100].in_storage = True
        self.assertIsNone(preferred_loop(base, parser, quest('JP', 1)))
