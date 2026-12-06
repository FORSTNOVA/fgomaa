import copy
import json
import os
from pathlib import Path
import ssl
from types import SimpleNamespace
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch
import urllib.request
from urllib.error import URLError

from src.parser.chaldea_parser import ChaldeaParser, CraftEssenceProfile, ServantProfile
from src.strategy.auto_team_builder import AutoTeamBuilder
from src.strategy.laplace import LaplaceError, LaplaceService, PublicData, recommendation_signature
from src.strategy.smart_engine import SmartEngine
from src.strategy.auto_party_assembler import AutoPartyAssembler
from src.strategy.battle_plans import TurnDirective, SkillAction, MasterSkillAction

ROOT = Path(__file__).resolve().parents[1]


def fixture():
    parser = ChaldeaParser()
    parser.servants = {
        404200: ServantProfile(svt_id=404200, name="哈贝特洛特", lv=80, np_lv=5, skill_lv2=10),
        504500: ServantProfile(svt_id=504500, name="阿尔托莉雅·卡斯特", lv=100,
                              skill_lv1=10, skill_lv2=10, skill_lv3=10),
        2800100: ServantProfile(svt_id=2800100, name="奥伯龙", lv=90,
                               skill_lv1=10, skill_lv2=10, skill_lv3=10),
    }
    parser.craft_essences = {9401380: CraftEssenceProfile(ce_id=9401380, name="毒蛇一艺", lv=13,
        is_mlb=True, card_buff_color="Arts", card_buff_rate=40)}
    return parser, AutoTeamBuilder(parser).recommend_for_quest("daily_qp_extreme")


class TestPublicDataDownload(unittest.TestCase):
    def test_tls_eof_retries_and_reports_the_failed_resource(self):
        eof = URLError(ssl.SSLEOFError(8, "UNEXPECTED_EOF_WHILE_READING"))
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("urllib.request.urlopen", side_effect=eof) as request,
            patch("src.strategy.laplace.time.sleep"),
        ):
            data = PublicData(directory)
            with self.assertRaisesRegex(LaplaceError, "CN/servant/800100.*尝试 3 次"):
                data.get("CN", "servant", 800100)
            self.assertEqual(request.call_count, 3)
            self.assertFalse((Path(directory) / "CN").exists())

    def test_tls_certificate_failure_does_not_retry(self):
        failure = URLError(ssl.SSLCertVerificationError(1, "CERTIFICATE_VERIFY_FAILED"))
        with patch("urllib.request.urlopen", side_effect=failure) as request:
            with self.assertRaisesRegex(LaplaceError, "CERTIFICATE_VERIFY_FAILED"):
                PublicData().download("CN/servant/800100")
            request.assert_called_once()


class TestLaplaceGates(unittest.TestCase):
    def test_four_batches_assign_koyanskaya_buster_to_the_harder_group(self):
        from src.strategy.low_hp_planner import four_batch_candidates

        for sid in (202000, 2300500):
            self.parser.servants[sid] = ServantProfile(svt_id=sid, name=str(sid), lv=90)
        self.parser.craft_essences[9400340] = CraftEssenceProfile(ce_id=9400340, name='万华镜', initial_np=80)
        self.parser.craft_essences[9400480] = CraftEssenceProfile(ce_id=9400480, name='黑杯', np_damage_up=80)
        for qid, expected in [(91502501, [(2,2),(1,1)]), (91502201, [(1,1),(2,2)])]:
            quest = PublicData().get('JP', 'quest', qid, 1)
            teams = four_batch_candidates(self.rec, self.parser, quest)
            targets = [(turn, skill.target) for team in teams for turn,directive in team.strategy.turns.items()
                       for skill in directive.skills if (skill.servant,skill.skill) == (3,3)]
            self.assertEqual(targets, expected)
            for team in teams:
                self.assertEqual(team.strategy.turns[2].master_skills[0].swap, [3,4])

    def test_hephaestion_charge_matches_each_skill_level_against_alter_ego(self):
        from src.strategy.auto_team_builder import SERVANT_TACTICAL_DB
        profile = ServantProfile(svt_id=2800200, lv=70, np_lv=5, skill_lv2=1)
        self.parser.servants[profile.svt_id] = profile
        builder = AutoTeamBuilder(self.parser)
        rec = builder.recommend_for_quest(quest_id='atlas_cn_91404701@phase=3', enemy_classes={'alterEgo': 2})
        self.assertEqual((rec.slot1_svt_id, rec.direction, rec.slot1_affinity), (2800200, 'Arts', 2))
        meta = SERVANT_TACTICAL_DB[profile.svt_id]
        for level, expected in enumerate([60, 66, 72, 78, 84, 90, 96, 102, 108, 120],1):
            profile.skill_lv2 = level
            self.assertEqual(builder._get_dps_actual_self_charge(profile, meta), expected)

    def test_constantine_reactions_match_the_stealth_route_and_final_boss(self):
        from src.strategy.laplace import UnsupportedGuestAI, check_guest_ai
        data = PublicData()
        quest = data.get('JP', 'quest', 91404701, 2)
        self.assertEqual(check_guest_ai(quest, None), [94098616, 94098617, 94098607])
        quest['stages'][0]['enemies'] *= 3
        with self.assertRaises(UnsupportedGuestAI):
            check_guest_ai(quest, None)
        quest = data.get('JP', 'quest', 91404701, 3)
        self.assertEqual(check_guest_ai(quest, None), [94098608, 94098613])
        quest['stages'][0]['enemies'][1]['ai']['aiId'] = 808770
        with self.assertRaises(UnsupportedGuestAI):
            check_guest_ai(quest, None)

    def test_taigong_reactions_require_both_boss_ai_ids_and_the_guest_allocation(self):
        from src.strategy.laplace import UnsupportedGuestAI, check_guest_ai
        guest = {'svt': {'id': 404300}}
        allocation = {'aiIds': [808980], 'individuality': {'id': 404300}, 'applySvtType': ['own', 'npc']}
        enemies = [dict(npcId=801211, deck='enemy', ai={'aiId': 808950}),
                   dict(npcId=801212, deck='shift', ai={'aiId': 808960})]
        quest = dict(id=91404301, phase=4, stages=[dict(enemies=enemies, aiAllocations=[allocation])])
        self.assertEqual(check_guest_ai(quest, guest), [94099117, 94099118, 94099119])
        enemies[1]['ai']['aiId'] = 808950
        with self.assertRaises(UnsupportedGuestAI):
            check_guest_ai(quest, guest)
        enemies[1]['ai']['aiId'] = 808960
        allocation['applySvtType'] = ['own']
        with self.assertRaises(UnsupportedGuestAI):
            check_guest_ai(quest, guest)

    def setUp(self):
        self.parser, self.rec = fixture()
        self.ctrl = MagicMock()
        self.ctrl.cancel_event = None
        self.engine = SmartEngine(self.ctrl, chaldea_parser=self.parser, log_callback=lambda _: None)
        self.engine.current_recommendation = self.rec
        self.engine.active_strategy = self.rec.strategy

    def test_oberon_in_backline_does_not_block_castoria_skill_three(self):
        self.assertFalse(self.engine._is_forbidden_skill(2, 3, False))
        self.assertFalse(self.engine._is_forbidden_skill(3, 3, False))
        self.assertTrue(self.engine._is_forbidden_skill(1, 3, False))

    def test_oberon_guard_follows_the_actor_after_order_change(self):
        self.engine.party_slot_to_screen_slot.update({2: 4, 4: 2})
        self.assertTrue(self.engine._is_forbidden_skill(2, 3, False))
        self.assertFalse(self.engine._is_forbidden_skill(2, 3, True))
        self.assertFalse(self.engine._is_forbidden_skill(3, 3, False))

    def test_skadi_guest_and_oberon_share_physical_slot_one_in_validated_replay(self):
        from src.strategy.auto_party_assembler import deployment_slots
        from src.strategy.first_clear_replay import FirstClearReplay
        rec = self.rec
        rec.party_servant_ids = {1:404200, 2:2300500, 3:503900, 4:2800100}
        rec.strategy.turns = {
            1: TurnDirective(skills=[dict(servant=s, skill=k, target=t) for s,k,t in (
                (3,2,1),(3,3,1),(1,2,1),(2,1,1),(4,1,2),(4,3,1))],
                master_skills=[dict(skill=3,swap=[3,4]),dict(skill=1)], np_servant=1),
            2: TurnDirective(np_servant=2),
            3: TurnDirective(np_servant=2,skills=[dict(servant=2,skill=2,target=2)]),
        }
        rec.laplace = dict(npc_support={'id':503900}, npc_support_only=False, passed=True,
                           engine='Chaldea Laplace', reinforcement=True,
                           steps=[dict(turn=i, attack_mode='np', np_servant=slot, cleared=(i==3))
                                  for i,slot in ((1,1),(2,2),(3,2))],
                           signature=recommendation_signature(rec,self.parser))
        self.engine.active_strategy = rec.strategy
        previous = None
        for reused in (False, True):
            self.engine.party_slot_to_screen_slot = deployment_slots(rec)
            replay = FirstClearReplay(previous)
            self.ctrl.first_clear_replay = replay
            turn = rec.strategy.turns[1]
            replay.begin_wave(1,1,turn,reused,self.engine.party_slot_to_screen_slot)
            self.assertEqual(replay.reference is not None, reused)
            self.assertTrue(self.engine._execute_turn_actions(turn,1))
            self.assertEqual([(a.actor,a.skill,a.target,a.swap) for a in replay.current.actions],
                             [(1,2,3,None),(1,3,3,None),(None,3,None,(1,4)),(3,2,3,None),
                              (2,1,3,None),(1,1,2,None),(1,3,3,None),(None,1,1,None)])
            self.assertEqual(self.engine.party_slot_to_screen_slot, {1:3,2:2,3:4,4:1,5:5,6:6})
            previous = replay.waves

        def forbidden(target=3):
            return self.engine._is_forbidden_skill(1,3,False,planned_turn=1,target_idx=target)
        self.assertTrue(forbidden(2))
        self.assertTrue(self.engine._is_forbidden_skill(1,3,False))
        self.assertTrue(self.engine._is_forbidden_skill(3,3,True))
        rec.laplace['passed'] = False
        self.assertTrue(forbidden())
        rec.laplace['passed'] = True
        rec.laplace['steps'][1]['np_servant'] = 1
        self.assertTrue(forbidden())
        rec.laplace['steps'][1]['np_servant'] = 2
        rec.strategy.turns[2].skills = [SkillAction(servant=1,skill=1)]
        rec.laplace['signature'] = recommendation_signature(rec,self.parser)
        self.assertTrue(forbidden())
        rec.strategy.turns[2].skills.clear()
        self.assertTrue(forbidden())  # 变更后的策略与证明签名不一致

    def test_caster_skadi_is_not_mistaken_for_castoria(self):
        self.assertEqual(AutoPartyAssembler.resolve_support_servant_id("斯卡哈·斯卡蒂(Caster)"), 503900)

    @patch.object(LaplaceService, "validate", return_value=False)
    def test_daily_failure_stops_before_any_game_click(self, validate):
        with patch("src.strategy.daily_quest_policy.normal_ap", return_value=40), \
             patch("src.strategy.daily_quest_policy.discount_status", return_value=True):
            self.assertIsNone(self.engine._select_daily_quest("daily_qp_extreme", [], (1300, 300), 1))
        self.ctrl.click.assert_not_called()
        self.ctrl.click_and_verify.assert_not_called()
        validate.assert_called_once()

    @patch.object(LaplaceService, "validate", return_value=False)
    def test_weekly_failure_stops_before_navigation(self, validate):
        self.engine.navigate_to_free_quest = MagicMock()
        plan = SimpleNamespace(runs=1, war="冬木", spot="X-A", name="宅邸残迹", quest_id="fuyuki_x_a")
        self.assertFalse(self.engine.run_reactive_weekly_plan(plan))
        self.engine.navigate_to_free_quest.assert_not_called()
        self.ctrl.click.assert_not_called()

    def test_verified_combat_reads_np_after_skills_instead_of_stale_before_skills(self):
        self.rec.laplace = {"passed": True}
        self.engine._get_current_np_and_ready_skills = MagicMock(return_value=({1: 100}, {}))
        self.assertEqual(self.engine._combat_np_after_actions(1, False, 1, {1: 0}), 100)
        self.ctrl.cast_servant_skill.assert_not_called()

    def test_low_or_unknown_np_cannot_trigger_attack(self):
        self.rec.laplace = {"passed": True}
        for np in ({1: 80}, {}):
            self.engine._get_current_np_and_ready_skills = MagicMock(return_value=(np, {}))
            self.assertIsNone(self.engine._combat_np_after_actions(1, False, 1, {1: 100}))
        self.ctrl.select_attack_and_np.assert_not_called()

    def test_failed_wave_is_not_automatically_repaired_with_unvalidated_facecards(self):
        self.rec.laplace = {"passed": True}
        self.assertIsNone(self.engine._combat_np_after_actions(1, True, 2))
        self.ctrl.cast_servant_skill.assert_not_called()

    def test_failed_skill_stops_the_remaining_sequence(self):
        self.ctrl.cast_servant_skill.return_value = False
        turn = TurnDirective(skills=[SkillAction(servant=2, skill=1), SkillAction(servant=3, skill=1)])
        self.assertFalse(self.engine._execute_turn_actions(turn, 1))
        self.assertEqual(self.ctrl.cast_servant_skill.call_count, 1)

    def test_validated_skill_cannot_be_silently_skipped_by_runtime_guard(self):
        self.rec.laplace = {"passed": True}
        turn = TurnDirective(skills=[SkillAction(servant=1, skill=3)])
        self.assertFalse(self.engine._execute_turn_actions(turn, 1))
        self.ctrl.cast_servant_skill.assert_not_called()

    def test_failed_order_change_does_not_change_actor_mapping(self):
        self.ctrl.cast_master_skill.return_value = False
        turn = TurnDirective(master_skills=[MasterSkillAction(skill=3, swap=[2, 4])])
        self.assertFalse(self.engine._execute_turn_actions(turn, 3))
        self.assertEqual(self.engine.party_slot_to_screen_slot[2], 2)
        self.assertEqual(self.engine.party_slot_to_screen_slot[4], 4)

    def test_account_or_strategy_change_invalidates_passed_binding(self):
        before = recommendation_signature(self.rec, self.parser)
        self.parser.servants[404200].np_lv = 1
        self.assertNotEqual(before, recommendation_signature(self.rec, self.parser))
        before = recommendation_signature(self.rec, self.parser)
        self.rec.strategy.turns[1].skills.clear()
        self.assertNotEqual(before, recommendation_signature(self.rec, self.parser))

    def test_missing_rotation_support_replans_and_validates_same_quest(self):
        old = self.rec.model_copy(deep=True)
        old.battle_mode = 'rotation'
        self.engine.current_recommendation = old
        with patch.object(self.engine.team_builder, 'recommend_for_quest', return_value=self.rec), \
             patch.object(LaplaceService, 'validate', return_value=True) as validate:
            self.assertTrue(self.engine._replace_unavailable_rotation_support())
        self.assertIs(self.engine.current_recommendation,self.rec)
        self.assertFalse(validate.call_args.kwargs['allow_rotation'])

    def test_missing_support_does_not_adopt_failed_or_different_quest(self):
        old = self.rec.model_copy(deep=True)
        old.battle_mode = 'rotation'
        self.engine.current_recommendation = old
        with patch.object(LaplaceService, 'validate', return_value=False):
            self.assertFalse(self.engine._replace_unavailable_rotation_support())
        self.assertIs(self.engine.current_recommendation,old)
        other = self.rec.model_copy(deep=True)
        other.target_quest_id = 'fuyuki_x_a'
        with patch.object(self.engine.team_builder, 'recommend_for_quest', return_value=other), \
             patch.object(LaplaceService, 'validate') as validate:
            self.assertFalse(self.engine._replace_unavailable_rotation_support())
            validate.assert_not_called()


class TestLaplaceProtocol(unittest.TestCase):
    def setUp(self):
        self.parser, self.rec = fixture()
        (ROOT / "scratch").mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=ROOT / "scratch")
        self.addCleanup(self.tmp.cleanup)
        self.service = LaplaceService(jobs=Path(self.tmp.name) / "jobs")
        LaplaceService._cache.clear()

    def test_constantine_field_slash_hits_each_incoming_group_member_before_turn_two(self):
        self.parser.craft_essences[9408260] = CraftEssenceProfile(
            ce_id=9408260, name='魔法少女希翁', lv=40, is_mlb=True, initial_np=50)
        rec = AutoTeamBuilder(self.parser).recommend_for_quest(
            quest_id='atlas_cn_91404701@phase=1', dps_id=404200, ce_id=9408260)
        self.assertTrue(self.service._validate_one(rec, self.parser), rec.laplace['message'])
        self.assertEqual(rec.laplace['field_target_cases'],3)
        first, second = rec.laplace['steps']
        self.assertEqual([e['hp'] for e in first['enemies']], [49276, 50498, 79905])
        self.assertEqual(sorted(second['enemy_hp_variants']), [[52076, 81703], [52076, 106915], [81703, 106915]])

    def test_missing_runtime_fails_without_fallback(self):
        self.service.runtime = Path(self.tmp.name) / "missing"
        with patch.object(self.service, "_validate_one", return_value=True) as simulate:
            self.assertFalse(self.service.validate(self.rec, self.parser))
            self.assertFalse(self.rec.laplace["passed"])
            self.assertIn("缺少 Laplace 计算组件", self.rec.laplace["message"])
            simulate.assert_not_called()

    def test_cancelled_calculation_never_runs_worker(self):
        event = threading.Event(); event.set()
        with patch.object(self.service, "status", return_value={"available": True}), patch.object(self.service, "_run_worker") as worker:
            self.assertFalse(self.service.validate(self.rec, self.parser, event))
            self.assertEqual(self.rec.laplace["status"], "cancelled")
            worker.assert_not_called()

    def test_unknown_target_is_not_replaced_with_qp_quest(self):
        self.rec.target_quest_id = "unknown_quest"
        with self.assertRaises(LaplaceError):
            self.service._prepare(self.rec, self.parser, None)

    def test_team_array_uses_game_slots_when_guest_was_bound_before_second_slot(self):
        self.rec.party_servant_ids = {1: 404200, 3: 504500, 2: 504500}
        payload, _ = self.service._prepare(self.rec, self.parser, None)
        team = payload['request']['team']
        self.assertEqual([row['party_slot'] for row in team], sorted(self.rec.party_servant_ids) + [4])
        self.assertEqual([row['is_friend'] for row in team], [False, False, True, False])

    def test_nikitich_loop_keeps_guest_dragon_buff_before_order_change(self):
        self.parser.craft_essences[9405300] = CraftEssenceProfile(
            ce_id=9405300, name="海上飞行者", initial_np=50, np_damage_up=15)
        for phase, attacker in ((3, 102000), (4, 602900)):
            with self.subTest(phase=phase):
                self.parser.servants[attacker] = ServantProfile(svt_id=attacker, lv=80)
                self.rec.target_quest_id = f'atlas_cn_91404401@phase={phase}'
                with patch.object(self.service, 'status', return_value=dict(available=True)), \
                     patch.object(self.service, '_validate_one', return_value=True) as validate:
                    self.assertTrue(self.service.validate(self.rec, self.parser, allow_rotation=False))
                candidate = validate.call_args_list[0].args[0]
                self.assertEqual(candidate.strategy.id, 'nikitich_dragon_loop')
                self.assertEqual(candidate.party_servant_ids, {1: attacker, 2: 504500, 3: 404400, 4: 2800100})
                first, second = candidate.strategy.turns.values()
                self.assertEqual([s.skill for s in first.skills if s.servant == 3], [3])
                self.assertEqual([s.skill for s in second.skills if s.servant == 3], [])
                self.assertEqual(second.master_skills[0].swap, [3, 4])
                self.assertEqual((first.np_servant, second.np_servant), (1, 1))
                charges = [s.skill for turn in (first, second) for s in turn.skills
                           if s.servant == 2 and s.skill in (1, 2)]
                self.assertEqual(charges, [2, 1] if phase == 3 else [1, 2])

    def test_chiyome_followups_prove_opening_curse_hp_without_counting_normal_damage(self):
        from src.strategy.interlude import required_npc
        from src.strategy.low_hp_planner import nikitich_dragon_loop_candidates
        self.parser.servants[602900] = ServantProfile(
            svt_id=602900, name='望月千代女', lv=80, ascension=4, np_lv=3,
            skill_lv1=1, skill_lv2=1, skill_lv3=1, skill_ids=[422352,416450,417550], np_id=602903)
        self.parser.craft_essences[9405300] = CraftEssenceProfile(
            ce_id=9405300, name='海上飞行者', lv=15, is_mlb=True, initial_np=50,
            card_buff_color='Arts', card_buff_rate=8, np_damage_up=15)
        self.rec.target_quest_id = 'atlas_cn_91404401@phase=4'
        npc = required_npc(self.service.data.get('CN','quest',91404401,4))
        rec = nikitich_dragon_loop_candidates(self.rec, self.parser, 4, npc)[0]
        self.assertTrue(self.service._validate_one(rec,self.parser,prove_gauge_followups=True),rec.laplace['message'])
        first, second = rec.laplace['steps']
        self.assertEqual(len(first['damage']), 1)
        self.assertEqual(first['np_after_turn'], 24.36)
        self.assertEqual(len(second['opening_hp_by_card_colors']), 9)
        self.assertIn(243530, second['opening_hp_by_card_colors']['1+1'])
        self.assertIn(245030, second['opening_hp_by_card_colors']['1+1'])
        self.assertLess(second['followup_pairs_proved'], 15 * 14)

    def test_locked_owned_skills_are_excluded_in_each_wave_but_friend_skills_remain_available(self):
        caster = self.parser.servants[504500]
        caster.ascension, caster.lv, caster.skill_ids = 0, 1, []
        payload, metadata = self.service._prepare(self.rec, self.parser, None)
        self.assertEqual(metadata['party_versions'][2]['skill_ids'][1:], [0, 0])
        for blocked in payload['request']['runtime_forbidden'].values():
            for skill in (2, 3):
                self.assertIn([2, skill], blocked)
                self.assertNotIn([3, skill], blocked)

    def test_no_swap_master_action_keeps_explicit_outfit_and_account_level(self):
        self.rec.strategy.turns[3].master_skills = [MasterSkillAction(skill=1)]
        self.rec.strategy.turns[3].skills = [s for s in self.rec.strategy.turns[3].skills if s.servant != 4]
        self.parser.mystic_codes_complete = True
        self.parser.mystic_codes = {20: 6}
        payload, metadata = self.service._prepare(self.rec, self.parser, None)
        self.assertEqual(payload["request"]["mystic_code_id"], 20)
        self.assertEqual(metadata["required_mystic_code_level"], 6)
        self.assertNotIn(4, metadata["party_servant_ids"])
        self.rec.strategy.mystic_code_id = None
        with self.assertRaisesRegex(LaplaceError, "未指定魔术礼装"):
            self.service._prepare(self.rec, self.parser, None)

    def test_expanded_search_tries_earlier_swap_and_owned_backline_support(self):
        self.parser.servants[501900] = ServantProfile(svt_id=501900, lv=90)
        self.rec.laplace = {"steps": [{"np_before_attack": 100}, {"np_before_attack": 97}]}
        variants = list(self.service._expanded_candidates(self.rec, self.parser, {}, [self.rec]))
        early = next(r for r in variants if r.direction_name == "奥伯龙第2波换人")
        self.assertEqual(early.strategy.turns[2].master_skills[0].swap, [2, 4])
        self.assertEqual([s.skill for s in early.strategy.turns[2].skills if s.servant == 4], [1, 2])
        self.assertIn(3, [s.skill for s in early.strategy.turns[3].skills if s.servant == 4])
        self.assertTrue(any(r.slot4_backline_support == "诸葛孔明" for r in variants))
        self.assertFalse(self.rec.strategy.turns[2].master_skills)

    def test_wave_two_np_shortfall_generates_both_oberon_timings_for_buster_and_quick(self):
        for direction, dps_id, support_id in (("Buster", 100900, 604200), ("Quick", 704400, 503900)):
            with self.subTest(direction=direction):
                for sid in (dps_id, support_id):
                    self.parser.servants[sid] = ServantProfile(
                        svt_id=sid, lv=90, skill_lv1=10, skill_lv2=10, skill_lv3=10)
                rec = AutoTeamBuilder(self.parser).recommend_for_quest("daily_qp_extreme", dps_id=dps_id)
                self.assertEqual((rec.direction, rec.battle_mode, rec.slot4_backline_support),
                                 (direction, "loop", "奥伯龙"))
                rec.laplace = {"steps": [{"wave": 1, "np_before_attack": 100},
                                        {"wave": 2, "np_before_attack": 80}]}
                variants = [v for v in self.service._expanded_candidates(rec, self.parser, {}, [rec])
                            if v.direction_name.startswith("奥伯龙第2波换人")]
                self.assertEqual([v.direction_name for v in variants],
                                 ["奥伯龙第2波换人，保留大充能", "奥伯龙第2波换人"])
                for variant, early, late in zip(variants, ([1], [1, 2]), ([2, 3], [3])):
                    turns = variant.strategy.turns
                    self.assertEqual([m.swap for m in turns[2].master_skills if m.swap], [[2, 4]])
                    self.assertFalse(any(m.swap for m in turns[3].master_skills))
                    self.assertEqual([s.skill for s in turns[2].skills if s.servant == 4], early)
                    self.assertEqual([s.skill for s in turns[3].skills if s.servant == 4], late)

    def test_expanded_two_wave_search_shortens_untried_dps_before_original(self):
        candidate = self.rec
        tried = candidate.model_copy(update={"slot1_svt_id": 704300})
        ranked = SimpleNamespace(candidate_dps_ranking=[
            {"svt_id": tried.slot1_svt_id}, {"svt_id": candidate.slot1_svt_id},
        ])
        turns = candidate.strategy.turns
        burst_skills = list(turns[3].skills)
        turns[3].skills.extend([turns[1].skills[0], turns[2].skills[0]])
        original = candidate.model_copy(deep=True)
        quest = {"stages": [{"enemies": [{"hp": 45000, "svt": {"className": "caster"}}]},
                            {"enemies": [{"hp": 50000, "svt": {"className": "berserker"}}]}]}
        with patch.object(AutoTeamBuilder, "recommend_for_quest", side_effect=[ranked, candidate]) as build:
            results = list(self.service._expanded_candidates(tried, self.parser, quest, [tried]))
        self.assertEqual(build.call_args.kwargs["dps_id"], candidate.slot1_svt_id)
        self.assertEqual(len(results), 2)
        variant, fallback = results
        self.assertIs(fallback, candidate)
        self.assertEqual(fallback, original)
        self.assertEqual(variant.strategy.name, f"{candidate.slot1_dps} · 第二波换人爆发")
        self.assertEqual(set(variant.strategy.turns), {1, 2})
        second = variant.strategy.turns[2]
        self.assertEqual(second.master_skills, turns[3].master_skills)
        self.assertEqual(second.master_skills[0].swap, [2, 4])
        self.assertEqual(variant.slot4_backline_support, "奥伯龙")
        self.assertEqual([s.skill for s in second.skills if s.servant == 4], [1, 2, 3])
        self.assertEqual(second.skills, turns[2].skills + burst_skills)

    def test_three_reinforcement_batches_keep_all_three_loop_turns(self):
        candidate = self.rec
        row = {"svt_id": candidate.slot1_svt_id, "affinity": 1.5, "score": 10,
               "direction": candidate.direction}
        enemy = {"hp": 50000, "svt": {"className": "berserker"},
                 "deck": "enemy", "enemyScript": {}}
        tried = candidate.model_copy(update={"slot1_svt_id": 704300})
        for groups in ((6, 1), (1, 4)):
            with self.subTest(groups=groups):
                quest = {"type": "friendship", "stages": [{"enemies": [enemy] * count} for count in groups]}
                ranked = SimpleNamespace(candidate_dps_ranking=[row])
                with patch.object(AutoTeamBuilder, "recommend_for_quest", return_value=ranked), \
                     patch.object(AutoTeamBuilder, "craft_essence_candidates", return_value=[]):
                    primary = self.service._loop_candidates(candidate, self.parser, quest)
                with patch.object(AutoTeamBuilder, "recommend_for_quest", side_effect=[ranked, candidate]):
                    expanded = list(self.service._expanded_candidates(tried, self.parser, quest, [tried]))
                self.assertEqual([set(plan.strategy.turns) for plan in primary], [{1, 2, 3}])
                self.assertEqual([set(plan.strategy.turns) for plan in expanded], [{1, 2, 3}])

    def test_unknown_target_does_not_try_a_different_quest_as_fallback(self):
        self.rec.target_quest_id = "unknown_quest"
        self.rec.candidate_dps_ranking = [{"svt_id": 404200}, {"svt_id": 704300}]
        with patch.object(self.service, "status", return_value={"available": True}), \
             patch.object(self.service, "_validate_one", return_value=True) as simulate:
            self.assertFalse(self.service.validate(self.rec, self.parser))
            simulate.assert_not_called()
        self.assertIn("unknown_quest", self.rec.laplace['message'])
        self.assertIn("尚未绑定", self.rec.laplace['message'])

    def test_invalid_planning_entry_does_not_validate_the_base_team_or_retain_old_proof(self):
        self.rec.laplace = {'passed': True, 'steps': ['old proof']}
        with patch.object(self.service, 'status', return_value={'available': True}), \
             patch.object(self.service, '_load_quest', return_value=({}, {}, 'JP')), \
             patch('src.strategy.low_hp_planner.rotation_candidates', return_value=[]), \
             patch.object(self.service, '_loop_candidates', return_value=[self.rec]), \
             patch.object(self.service, '_validate_one', return_value=True) as simulate, \
             self.assertRaisesRegex(LaplaceError, 'daily_qp_extreme.*KeyError.*id') as raised:
            self.service.validate(self.rec, self.parser)
        self.assertIsInstance(raised.exception.__cause__, KeyError)
        self.assertFalse(self.rec.laplace['passed'])
        self.assertNotIn('steps', self.rec.laplace)
        self.assertEqual(self.rec.laplace['status'], 'error')
        simulate.assert_not_called()

    def test_no_candidates_is_a_completed_search_with_zero_attempts(self):
        quest = json.loads((ROOT / "data/laplace/public/JP/quest/94061640_1.json").read_text("utf-8"))
        with patch.object(self.service, 'status', return_value={'available': True}), \
             patch.object(self.service, '_load_quest', return_value=({'id': 94061640, 'phase': 1}, quest, 'JP')), \
             patch.object(self.service, '_loop_candidates', return_value=[]), \
             patch.object(self.service, '_validate_one', return_value=True) as simulate:
            self.assertFalse(self.service.validate(self.rec, self.parser, allow_rotation=False))
        self.assertEqual(self.rec.laplace['attempts'], [])
        self.assertEqual(self.rec.laplace['message'], '没有可校验的编队方案')
        self.assertEqual(self.rec.laplace['status'], 'failed')
        simulate.assert_not_called()

    def test_unsupported_guest_stops_with_the_original_reason_before_a_trial(self):
        from src.strategy.interlude import SkippableQuestError
        quest = {'id': 42, 'phase': 1, 'type': 'friendship'}
        with patch.object(self.service, 'status', return_value={'available': True}), \
             patch.object(self.service, '_load_quest', return_value=({'id': 42, 'phase': 1}, quest, 'CN')), \
             patch('src.strategy.interlude.required_npc', side_effect=SkippableQuestError('需要专用模拟方案')), \
             patch.object(self.service, '_validate_one', return_value=True) as simulate:
            self.assertFalse(self.service.validate(self.rec, self.parser))
        self.assertEqual(self.rec.laplace['message'], '需要专用模拟方案')
        simulate.assert_not_called()

    def test_explicit_dps_must_be_owned_and_eligible(self):
        with self.assertRaises(ValueError):
            AutoTeamBuilder(self.parser).recommend_for_quest("daily_qp_extreme", dps_id=999999)

    def test_single_target_refund_attacker_requires_single_enemy_waves(self):
        self.parser.servants[703900] = ServantProfile(svt_id=703900, name="伽拉忒亚", lv=90, skill_lv1=1)
        builder = AutoTeamBuilder(self.parser)
        profile = {"id": "atlas_cn_fixture", "quest_name": "单敌", "enemy_class": "Caster",
                   "enemy_class_cn": "术", "enemy_classes": {"caster": 3}, "waves": [1, 1, 1]}
        with patch("src.strategy.quest_catalog.quest_profile", return_value=profile):
            rec = builder.recommend_for_quest(quest_id="atlas_cn_fixture", dps_id=703900)
            self.assertEqual(rec.candidate_dps_ranking[0]["self_charge"], 20)
            profile["waves"] = [1, 2, 1]
            with self.assertRaisesRegex(ValueError, "可用候选"):
                builder.recommend_for_quest(quest_id="atlas_cn_fixture", dps_id=703900)

    def test_lower_ranked_loop_is_used_only_after_validation(self):
        self.parser.servants[704300] = ServantProfile(svt_id=704300, lv=90, skill_lv1=10, skill_lv2=10, skill_lv3=10)
        rec = AutoTeamBuilder(self.parser).recommend_for_quest(quest_id="septem_massilia")
        quest = json.loads((ROOT / "data/laplace/public/JP/quest/93000205_3.json").read_text("utf-8"))
        entry = {"id": quest["id"], "phase": quest["phase"]}
        def validate(candidate, *_):
            passed = candidate.slot1_svt_id == 404200
            candidate.laplace = {"passed": passed, "message": "ok" if passed else "NP不足"}
            return passed
        with patch.object(self.service, "status", return_value={"available": True}), \
             patch("src.strategy.low_hp_planner.rotation_candidates", return_value=[]), \
             patch.object(self.service, "_load_quest", return_value=(entry, quest, "JP")), \
             patch.object(self.service, "_validate_one", side_effect=validate):
            self.assertTrue(self.service.validate(rec, self.parser))
        self.assertEqual(rec.slot1_svt_id, 404200)
        self.assertEqual([(a['dps_id'], a['passed']) for a in rec.laplace['attempts']],
                         [(704300, False), (404200, True)])

    def test_interlude_tries_refund_loop_before_rotation_and_requires_proof(self):
        entry = {'id': 91501001, 'phase': 2}
        quest = {**entry, 'type': 'friendship', 'stages': [
            {'enemies': [{'deck': 'enemy', 'enemyScript': {}, 'svt': {'className': cls}, 'hp': hp} for hp in hit_points]}
            for cls, hit_points in [('lancer', (28923, 28923)), ('caster', (149877, 112598))]]}
        for loop_passes, rotation_passes in [(True, True), (False, True), (False, False)]:
            with self.subTest(loop_passes=loop_passes, rotation_passes=rotation_passes):
                rec = self.rec.model_copy(update={'target_quest_id': 'atlas_cn_91501001@phase=2'}, deep=True)
                rotation = rec.model_copy(update={'battle_mode': 'rotation'}, deep=True)
                loop = rec.model_copy(update={'battle_mode': 'loop', 'direction': 'Arts'}, deep=True)
                tested = []
                def simulate(candidate, *_):
                    tested.append(candidate.battle_mode)
                    passed = rotation_passes if candidate is rotation else loop_passes
                    candidate.laplace = {'passed': passed, 'message': 'ok' if passed else 'NP不足'}
                    return passed
                with patch.object(self.service, 'status', return_value={'available': True}), \
                     patch.object(self.service, '_load_quest', return_value=(entry, quest, 'JP')), \
                     patch('src.strategy.low_hp_planner.single_target_buster_candidates', return_value=[]), \
                     patch('src.strategy.low_hp_planner.rotation_candidates', return_value=[rotation]), \
                     patch.object(self.service, '_loop_candidates', return_value=[loop]), \
                     patch.object(self.service, '_expanded_candidates', return_value=()), \
                     patch.object(self.service, '_candidate_affinity', return_value=(1, 1)), \
                     patch.object(self.service, '_validate_one', side_effect=simulate):
                    self.assertEqual(self.service.validate(rec, self.parser), loop_passes or rotation_passes)
                self.assertEqual(tested, ['loop'] if loop_passes else ['loop', 'rotation'])
                self.assertEqual([a['passed'] for a in rec.laplace['attempts']],
                                 [True] if loop_passes else [False, rotation_passes])
                if loop_passes or rotation_passes:
                    self.assertEqual(rec.battle_mode, 'loop' if loop_passes else 'rotation')
                else:
                    self.assertFalse(rec.laplace['passed'])

    def test_boss_damage_ce_keeps_early_oberon_option_for_wave_two(self):
        refund = self.rec.model_copy(deep=True)
        refund.laplace = {'steps':[{'wave':1,'damage':[{'damage':130000}]},
                                  {'wave':2},{'wave':3,'np_before_attack':100}]}
        black_grail = self.rec.model_copy(deep=True)
        black_grail.slot1_ce = '黑之圣杯'
        black_grail.laplace = {'steps':[{'wave':1,'damage':[{'damage':197663}]},
                                       {'wave':2,'np_before_attack':85.55}]}
        variants = list(self.service._expanded_candidates(self.rec,self.parser,{},[refund,black_grail]))
        plan = next(v for v in variants if v.slot1_ce=='黑之圣杯' and v.direction_name=='奥伯龙第2波换人，保留大充能')
        self.assertEqual(plan.strategy.turns[2].master_skills[0].swap,[2,4])
        self.assertEqual([s.skill for s in plan.strategy.turns[2].skills if s.servant==4],[1])
        self.assertEqual([s.skill for s in plan.strategy.turns[3].skills if s.servant==4],[2,3])

    def test_theoretical_ce_cannot_be_accepted_as_owned(self):
        self.rec.slot1_ce_detail["is_owned"] = False
        with self.assertRaises(LaplaceError):
            self.service._prepare(self.rec, self.parser, None)

    def test_stale_worker_output_is_rejected(self):
        def fake_process(command, **kwargs):
            job = Path(kwargs["env"]["FGOMAA_LAPLACE_JOB"])
            (job.parent / "result.json").write_text(json.dumps({"job_id": "old-job", "input_digest": "old-digest"}))
            return SimpleNamespace(poll=lambda: 0, returncode=0)
        with patch("src.strategy.laplace.subprocess.Popen", side_effect=fake_process):
            with self.assertRaisesRegex(LaplaceError, "不一致"):
                self.service._run_worker({"request": {}})

    def test_worker_timeout_terminates_its_process(self):
        process = MagicMock()
        process.poll.return_value = None
        with patch("src.strategy.laplace.subprocess.Popen", return_value=process), \
             patch("src.strategy.laplace.time.monotonic", side_effect=[0, 61]):
            with self.assertRaisesRegex(LaplaceError, "超时"):
                self.service._run_worker({"request": {}})
        process.terminate.assert_called_once()
        process.wait.assert_called_once_with(timeout=5)

    def test_worker_cancellation_terminates_its_process(self):
        process = MagicMock()
        process.poll.return_value = None
        event = threading.Event(); event.set()
        with patch("src.strategy.laplace.subprocess.Popen", return_value=process):
            with self.assertRaisesRegex(LaplaceError, "取消"):
                self.service._run_worker({"request": {}}, event)
        process.terminate.assert_called_once()


@unittest.skipUnless((ROOT / "runtime/laplace/manifest.json").exists(), "packaged Laplace runtime not built")
class TestRealLaplace(unittest.TestCase):
    def setUp(self):
        self.parser, self.rec = fixture()
        (ROOT / "scratch").mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=ROOT / "scratch")
        self.addCleanup(self.tmp.cleanup)
        self.service = LaplaceService(jobs=Path(self.tmp.name) / "jobs")
        LaplaceService._cache.clear()

    def test_real_engine_validates_and_rewrites_cooldown_and_np_schedule_without_sdk(self):
        with patch.dict(os.environ, {"PATH": os.environ.get("SystemRoot", "C:/Windows") + "/System32"}):
            self.assertTrue(self.service.validate(self.rec, self.parser), self.rec.laplace)
        self.assertEqual(self.rec.waves, [3, 3, 1])
        self.assertEqual([s["np_before_attack"] for s in self.rec.laplace["steps"]], [100, 174.41, 176.32])
        self.assertEqual([s["damage"][0]["damage"] for s in self.rec.laplace["steps"]], [108941, 122559, 251853])
        t1 = [(s.servant, s.skill) for s in self.rec.strategy.turns[1].skills]
        t2 = [(s.servant, s.skill) for s in self.rec.strategy.turns[2].skills]
        t3 = [(s.servant, s.skill) for s in self.rec.strategy.turns[3].skills]
        self.assertIn((3, 2), t1)
        self.assertEqual(t2, [(1, 2)])
        self.assertNotIn((1, 2), t3)

    def test_real_engine_rejects_enemy_hp_above_damage(self):
        original = self.service.data.get
        def high_hp(region, kind, identity, phase=None):
            value = copy.deepcopy(original(region, kind, identity, phase))
            if kind == "quest" and region == "JP":
                for stage in value["stages"]:
                    for enemy in stage["enemies"]:
                        enemy["hp"] = 100000000
            return value
        with patch.object(self.service.data, "get", side_effect=high_hp):
            self.assertFalse(self.service.validate(self.rec, self.parser))
        self.assertEqual(self.rec.laplace["status"], "failed")
        self.assertIn("伤害不足", self.rec.laplace["message"])

    def test_result_cache_uses_current_inputs(self):
        with patch.object(self.service, "_run_worker", wraps=self.service._run_worker) as worker:
            self.assertTrue(self.service.validate(self.rec, self.parser))
            _, fresh = fixture()
            self.assertTrue(self.service.validate(fresh, self.parser))
            self.assertEqual(worker.call_count, 1)
            self.parser.servants[404200].np_lv = 4
            fresh = AutoTeamBuilder(self.parser).recommend_for_quest("daily_qp_extreme")
            self.service.validate(fresh, self.parser)
            self.assertEqual(worker.call_count, 2)

    def test_account_change_during_calculation_cannot_be_stamped_as_current(self):
        original = self.service._run_worker
        def change_account(*args, **kwargs):
            result = original(*args, **kwargs)
            self.parser.servants[404200].np_lv = 1
            return result
        with patch.object(self.service, "_run_worker", side_effect=change_account):
            self.assertFalse(self.service.validate(self.rec, self.parser))
        self.assertIn("已变化", self.rec.laplace["message"])

    def test_missing_public_skill_is_reported_without_network_in_worker(self):
        payload, _ = self.service._prepare(self.rec, self.parser, None)
        payload["data"]["base_skills"] = []
        result = self.service._run_worker(payload)
        self.assertFalse(result["success"])
        self.assertTrue(result["missing_data"])
        self.assertTrue(all(url.startswith("https://api.atlasacademy.io/nice/JP/skill/") for url in result["missing_data"]))

    def test_service_resolves_missing_public_skill_and_restarts_with_new_input(self):
        original = self.service._prepare
        def without_cached_skills(*args, **kwargs):
            payload, metadata = original(*args, **kwargs)
            payload["data"]["base_skills"] = []
            return payload, metadata
        with patch.object(self.service, "_prepare", side_effect=without_cached_skills), \
             patch.object(self.service, "_run_worker", wraps=self.service._run_worker) as worker:
            self.assertTrue(self.service.validate(self.rec, self.parser), self.rec.laplace)
            self.assertEqual(worker.call_count, 2)

    def test_real_client_api_returns_laplace_result_and_executable_plan(self):
        from http.server import ThreadingHTTPServer
        from src.server.web_server import MAARequestHandler, state
        with patch.object(state, "chaldea_parser", self.parser):
            server = ThreadingHTTPServer(("127.0.0.1", 0), MAARequestHandler)
            thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
            try:
                address = f"http://127.0.0.1:{server.server_port}"
                with urllib.request.urlopen(address + "/api/laplace/status", timeout=5) as response:
                    self.assertTrue(json.load(response)["available"])
                with urllib.request.urlopen(address + "/api/auto_team?quest=daily_qp_extreme", timeout=30) as response:
                    result = json.load(response)["recommendation"]
                self.assertTrue(result["laplace"]["passed"])
                self.assertEqual(result["waves"], [3, 3, 1])
                self.assertEqual(result["strategy"]["turns"]["2"]["skills"], [{"servant": 1, "skill": 2, "target": 1}])
            finally:
                server.shutdown(); server.server_close(); thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
