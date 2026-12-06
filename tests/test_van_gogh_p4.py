import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from src.strategy import van_gogh_p4 as p4
from src.strategy.laplace import LaplaceError


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / 'tests/fixtures/van_gogh_p4_minimum.json'


def quest(region):
    return json.loads((ROOT / f'data/laplace/public/{region}/quest/912500602_4.json').read_bytes())


class VanGoghFourthTests(unittest.TestCase):
    def test_frozen_native_job_9d532_and_regional_stages(self):
        p4.check_phase(quest('CN'), quest('JP'))
        payload = json.loads(FIXTURE.read_bytes())
        p4.verify(payload, payload['result'])

    def test_changed_field_monster_or_enemy_slot_stops(self):
        cn = quest('CN')
        for mutation in (
                lambda q: q['stages'][0]['fieldAis'].clear(),
                lambda q: q['stages'][2]['enemies'].reverse(),
                lambda q: q['stages'][1]['enemies'][0]['enemyScript'].update(shift=[999]),
                lambda q: q['stages'][0]['enemies'][0]['traits'].append({'id':2500600})):
            sample = quest('JP')
            mutation(sample)
            with self.assertRaises(LaplaceError):
                p4.check_phase(cn, sample)

    def test_candidate_uses_frozen_timing_and_owned_equipment(self):
        account = SimpleNamespace(servants={s: SimpleNamespace(in_storage=False) for s in p4.PARTY},
                                  craft_essences={p4.BLACK_GRAIL: SimpleNamespace(is_mlb=True)})
        base = SimpleNamespace(target_quest_id='atlas_cn_912500602@phase=4')
        with patch.object(p4, 'AutoTeamBuilder') as builder:
            builder.return_value.recommend_for_quest.return_value = SimpleNamespace(slot1_ce_detail={},slot1_dps='武藏')
            rec = p4.candidate(base, account)
        self.assertEqual(list(rec.party_servant_ids.values()),list(p4.PARTY))
        p4.check_turns(rec.strategy.model_dump()['turns'])
        account.craft_essences.clear()
        with self.assertRaises(LaplaceError):
            p4.candidate(base,account)

    def test_gogh_swap_wrong_field_skill_enemy_survival_or_short_refund_stops(self):
        changes = (
            lambda p,v: p['request']['team'][1].update(svt_id=2500600),
            lambda p,v: p['result']['compiled_strategy']['turns']['3']['master_skills'].append({'swap':[2,4]}),
            lambda p,v: p['data']['ai_data']['collections'].pop('svt:808410'),
            lambda p,v: p['data']['ai_data']['collections']['field:808440']['mainAis'][0].update(vals=[2500000]),
            lambda p,v: p['data']['ai_data']['collections']['svt:808410']['mainAis'][0].update(actNum='reactionDead'),
            lambda p,v: p['data']['ai_data']['collections']['svt:808410']['relatedAis'].pop(1),
            lambda p,v: p['data']['base_skills'][0]['functions'][1].update(funcTargetType='ptFull'),
            lambda p,v: v['reaction_trace'][0].update(node='808441:1'),
            lambda p,v: v['reaction_trace'][1].update(activated=False),
            lambda p,v: v.update(random=1000),
            lambda p,v: v['steps'][1]['damage'][2].update(np_gain=25.85),
            lambda p,v: v['steps'][2]['damage'][2].update(damage=113850),
            lambda p,v: v['steps'][2].update(cleared=False),
        )
        for mutation in changes:
            with self.subTest(mutation=mutation):
                proof = json.loads(FIXTURE.read_bytes())
                mutation(proof,proof['result']['validation'])
                with self.assertRaises(LaplaceError):
                    p4.verify(proof,proof['result'])
