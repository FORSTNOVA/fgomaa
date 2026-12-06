import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, call, patch

from PIL import Image

from src.workflows.jp_combat import JapaneseCombat
from src.workflows.jp_arts_loop import JapaneseArtsLoop
from src.workflows.jp_campaign import JapaneseCampaign, normalize_title, title_matches
from src.workflows.jp_manual_battle import JapaneseManualBattle
from src.strategy.manual_simulation import ManualPlan
from src.strategy.anchor_verifier import AnchorVerifier
from src.strategy.battle_plans import TurnDirective


class JapaneseCombatTests(unittest.TestCase):
    def test_arts_loop_edits_current_formation_without_swiping_presets(self):
        loop = JapaneseArtsLoop(self.combat)
        account = Mock()
        plan = Mock(laplace={'required_ce_id':9406580})
        frame = Image.new('RGB',(1920,1080))
        with (patch.object(loop,'wait',return_value=frame),
              patch.object(loop,'formation_ready',return_value=False),
              patch.object(loop,'swipe_stage') as swipe,
              patch('src.strategy.auto_party_assembler.AutoPartyAssembler') as assembler,
              patch('src.strategy.craft_essence_picker.CraftEssencePicker') as equips):
            loop.select_formation(plan,account)
        assembler.return_value.assemble_party_on_confirm_screen.assert_called_once_with(self.controller,plan,account)
        equips.return_value.ensure.assert_called_once_with(plan,account)
        swipe.assert_not_called()

    def setUp(self):
        self.controller = Mock(adb_path="adb", device_serial="chosen")
        self.combat = JapaneseCombat(self.controller)

    def test_capture_uses_explicit_device_and_focused_jp_window(self):
        self.controller._run_cmd.return_value.stdout = (
            "mCurrentFocus=Window{abcd u0 com.aniplex.fategrandorder/jp.Game}"
        )
        self.controller.screencap.return_value = Image.new("RGB", (960, 540))
        self.assertEqual(self.combat.frame().size, (1920, 1080))
        self.assertEqual(self.controller._run_cmd.call_args.args[0][:3], ["adb", "-s", "chosen"])

    def test_ultrawide_stage_crop_click_and_swipe(self):
        self.controller._run_cmd.return_value.stdout = "mCurrentFocus=Window{x com.aniplex.fategrandorder/Game}"
        raw = Image.new("RGB", (2640, 1216), "red")
        raw.paste("blue", (239, 0, 2401, 1216))
        self.controller.screencap.return_value = raw
        self.assertEqual(self.combat.frame().getpixel((0, 540)), (0, 0, 255))
        self.controller.centered_x.side_effect = lambda fraction: round(200 + 1500 * fraction)
        self.combat.click_stage(960, 500)
        self.combat.swipe_stage(0, 123, 1920, 456, 550)
        self.controller.click.assert_called_once_with(950, 500, delay_after=.5)
        self.controller.swipe.assert_called_once_with(200, 123, 1700, 456, 550)

    def test_master_skill_selects_target_once_and_requires_cooldown(self):
        battle = JapaneseManualBattle(self.combat)
        self.combat.frame = Mock(side_effect=['closed','ready','target','target','closed','cooldown'])
        self.combat.command_ready = lambda f: f != 'target'
        self.combat.matches = lambda f, name: f == 'target' and name == 'skill_target'
        with patch.object(AnchorVerifier, 'is_master_skill_panel_open', side_effect=lambda f: f in ('ready','cooldown')), \
             patch.object(AnchorVerifier, 'is_master_skill_ready', side_effect=lambda f, skill: f == 'ready'):
            battle.cast_master_skill(2, 3)
        self.assertEqual(self.controller.click.call_args_list, [
            call(1790,470,delay_after=.4), call(1490,470,delay_after=.4),
            call(1428,555,delay_after=.4), call(1790,470,delay_after=.4)])

    def test_facecards_choose_arts_then_buster(self):
        battle = JapaneseManualBattle(self.combat)
        battle.wait = Mock()
        with patch.object(AnchorVerifier, 'detect_command_card_colors',
                          return_value=['Quick','Buster','Arts','Quick','Arts']):
            battle.attack_facecards()
        self.assertEqual(self.controller.click.call_args_list, [
            call(1690,906,delay_after=.8), call(960,742,delay_after=.35),
            call(1725,742,delay_after=.35), call(578,742,delay_after=.35)])

    def duo_plan(self, turns):
        return ManualPlan.model_validate(dict(quest_id='atlas_jp_94151210@phase=1',
            party=[{'svt_id':1},{'svt_id':2}], turns=[{'actions':actions} for actions in turns]))

    def test_execute_duo_orders_skills_chain_and_facecards(self):
        plan = self.duo_plan([[{'kind':'skill','skill':1,'actor':2},
                               {'kind':'np','actor':2},{'kind':'np','actor':1}], [{'kind':'facecards'}]])
        battle = JapaneseManualBattle(self.combat)
        battle.prepare = Mock(return_value=[{'wave':1,'turn':1},{'wave':2,'turn':2}])
        actions = Mock()
        battle.apply_action = actions.apply
        battle.attack = actions.attack
        battle.attack_facecards = actions.cards
        battle.wait = battle.wait_for_wave = Mock()
        battle.execute(plan, 'account', 'formation', strict_simulation=False)
        battle.prepare.assert_called_once_with(plan, 'account', 'formation', strict_simulation=False)
        self.assertEqual(actions.mock_calls, [call.apply(plan,[1,2],plan.turns[0].actions[0]),
                                             call.attack(2,1),call.cards()])

    def test_duo_damage_exception_requires_complete_final_wave_and_occupied_slots(self):
        plan = self.duo_plan([[{'kind':'np','actor':1}]])
        battle = JapaneseManualBattle(self.combat)
        reference = Image.new('RGB', (1920,1080))
        live = reference.copy()
        live.paste('white', (665,326,914,598))
        self.combat.matches = Mock(return_value=True)
        battle.wait = lambda check, message, seconds: self.assertTrue(check(live), message)
        step = {'turn':1,'wave':1,'wave_after':1}
        result = dict(passed=False, failure=None, battle_errors=[], steps=[step], wave_count=1,
                      remaining_enemies=[{'hp':1}], message='仍有敌人存活')
        account = Mock(region='JP')
        with patch('src.workflows.jp_manual_battle.ManualSimulation.run') as run:
            run.return_value = result
            with self.assertRaises(RuntimeError):
                battle.prepare(plan,account,reference)
            for change in [dict(battle_errors=['error']), dict(failure={'turn':1}), dict(steps=[]),
                           dict(wave_count=2), dict(steps=[{**step,'turn':2}])]:
                run.return_value = {**result, **change}
                with self.subTest(change=change), self.assertRaises((RuntimeError, ValueError)):
                    battle.prepare(plan,account,reference,strict_simulation=False)
            self.controller.click.assert_not_called()
            run.return_value = result
            self.assertEqual(battle.prepare(plan,account,reference,strict_simulation=False), [step])
            run.assert_called_with(plan, account)
        self.controller.click.assert_called_once_with(1750,1005,delay_after=1)

    def test_settle_stops_at_verified_loot_or_list(self):
        battle = JapaneseManualBattle(self.combat)
        for anchors in [{'quest_list_close'}, {'loot','next'}]:
            self.combat.frame = Mock(return_value=anchors)
            self.combat.matches = lambda frame, name: name in frame
            self.combat.navigation = Mock()
            battle.settle()
            self.combat.navigation.assert_not_called()
        self.controller.click.assert_called_once_with(1650,960,delay_after=2)

    def test_background_jp_activity_does_not_authorize_input(self):
        self.controller._run_cmd.return_value.stdout = (
            "mFocusedApp=ActivityRecord{abcd u0 com.aniplex.fategrandorder/jp.Game}\n"
            "mCurrentFocus=Window{bbbb u0 com.android.launcher/Launcher}"
        )
        with self.assertRaisesRegex(RuntimeError, "前台"):
            self.combat.play(rank_up=True, gold_apples=True)
        self.controller.screencap.assert_not_called()
        self.controller.click.assert_not_called()

    def test_capture_reports_game_retry_popup_before_mutating_the_battle(self):
        self.controller._run_cmd.return_value.stdout = (
            "mCurrentFocus=Window{abcd u0 com.aniplex.fategrandorder/jp.Game}"
        )
        frame = Image.new("RGB", (1920, 1080))
        with Image.open(Path(__file__).with_name("fixtures") / "jp_network_retry_dialog.png") as dialog:
            frame.paste(dialog, (700, 410))
        self.controller.screencap.return_value = frame
        with self.assertRaisesRegex(RuntimeError, "服务器通信断开.*chosen"):
            self.combat.frame()
        self.controller.click.assert_not_called()

    def test_campaign_does_not_enter_quest_when_simulation_fails(self):
        campaign = JapaneseCampaign.__new__(JapaneseCampaign)
        campaign.combat = MagicMock()
        campaign.ctrl = campaign.combat.ctrl
        campaign.mode = "rank"
        campaign.gold_apples = False
        campaign.account = object()
        campaign.data = Mock()
        campaign.data.get.return_value = {"stages": [{}]}
        campaign.loop = Mock()
        campaign.loop.plan.side_effect = RuntimeError("模拟未通过")
        campaign.read_row = Mock(return_value=("atlas_jp_94149702@phase=2", {
            "id": 94149702, "name": "強化クエスト 山南敬助"
        }, 313))
        campaign.combat.navigation.return_value = ("rank_list", 1390, 313)
        campaign.combat.frame.return_value = Image.new("RGB", (1920, 1080))
        campaign.combat.matches.side_effect = lambda frame, name: name == "rank_title"
        campaign.combat.command_ready.return_value = False
        campaign.combat.card_screen.return_value = False
        with self.assertRaisesRegex(RuntimeError, "模拟未通过"):
            campaign.run()
        campaign.loop.plan.assert_called_once_with("atlas_jp_94149702@phase=2", campaign.account)
        campaign.ctrl.click.assert_not_called()

    def test_skill_order_matches_simulator_before_and_after_swap(self):
        combat = Mock()
        loop = JapaneseArtsLoop(combat)
        loop.swap = combat.swap
        turn = TurnDirective(
            skills=[{"servant": 2, "skill": 3, "target": 1}, {"servant": 4, "skill": 1, "target": 1}],
            master_skills=[{"skill": 3, "swap": [2, 4]}, {"skill": 1}],
        )
        record = Mock()
        loop.use_turn_skills(turn, swapped=False, on_swap=record)
        self.assertEqual(combat.mock_calls, [
            call.use_servant_skill(2, 3, 1), call.swap(record),
            call.use_servant_skill(2, 1, 1), call.cast_master_buff(1, None),
        ])

    def test_three_nps_fill_all_cards_in_simulated_order(self):
        combat = Mock()
        battle = JapaneseManualBattle(combat)
        battle.wait_for_charges = Mock(return_value={1: 130, 2: 100, 3: 105})
        battle.wait = Mock()
        battle.attack(1, 3, 2)

        battle.wait_for_charges.assert_called_once_with(1, 3, 2)
        self.assertEqual(combat.ctrl.click.call_args_list, [
            call(1690, 906, delay_after=.8),
            call(610, 314, delay_after=.35),
            call(1310, 314, delay_after=.35),
            call(960, 314, delay_after=.35),
        ])

    def test_support_retries_same_tab_when_first_click_does_not_select_it(self):
        combat = Mock()
        combat.frame.side_effect = ["loading", "saber", "saber", "caster", "caster"]
        combat.matches.side_effect = lambda frame, anchor: (
            anchor == "support_title" or anchor == "support_refresh" and frame != "loading"
            or anchor == "support_caster_selected" and frame == "caster"
        )
        loop = JapaneseArtsLoop(combat)
        loop.support_row = Mock(return_value=430)
        loop.select_support()
        self.assertEqual(combat.ctrl.click.call_args_list, [
            call(652, 190, delay_after=1.2), call(652, 190, delay_after=1.2),
            call(720, 430, delay_after=1),
        ])

    def test_caster_selection_requires_blue_highlight(self):
        neutral = Image.new("RGB", (1920, 1080), (155, 155, 155))
        selected = neutral.copy()
        selected.paste((57, 145, 227), (630, 225, 663, 240))
        self.assertFalse(self.combat.matches(neutral, "support_caster_selected"))
        self.assertTrue(self.combat.matches(selected, "support_caster_selected"))

    def test_jp_quest_title_matches_ocr_with_omitted_numeral(self):
        self.assertTrue(title_matches("我が神はここにありて", "我が神はここにありて Ⅱ"))
        self.assertFalse(title_matches("我が神はここにありてI", "我が神はここにありて Ⅱ"))
        self.assertTrue(title_matches(normalize_title("強化クエスト 諸葛孔明（エルメロイI世]"),
                                      "強化クエスト 諸葛孔明〔エルメロイⅡ世〕"))

    def test_kagetora_title_matches_observed_ocr(self):
        self.assertTrue(title_matches(normalize_title("強化クエスト 長尾景尻"), "強化クエスト 長尾景虎"))

    def test_santa_title_normalizes_ocr_brackets(self):
        observed = normalize_title("強化クエストアルトリア・ペンドラゴン「サンタオルタ]")
        self.assertTrue(title_matches(observed, "強化クエスト アルトリア・ペンドラゴン〔サンタオルタ〕"))

    def test_rank_row_includes_number_at_right_of_long_title(self):
        frame = Image.new("RGB", (1920, 1080))
        with Image.open(Path(__file__).with_name("fixtures") / "jp_halloween_rank_2_row.png") as row:
            frame.paste(row, (1164, 245))
        campaign = JapaneseCampaign(self.combat, None, "rank", False)
        self.assertEqual(campaign.read_row(frame)[0], "atlas_jp_94084803@phase=1")

    def test_same_name_rank_rows_use_recommended_level(self):
        frame = Image.new("RGB", (1920, 1080))
        with Image.open(Path(__file__).with_name("fixtures") / "jp_ishtar_rank_row.png") as row:
            frame.paste(row, (1164, 157))
        campaign = JapaneseCampaign(self.combat, None, "rank", False)
        self.assertEqual(campaign.read_row(frame)[0], "atlas_jp_94100303@phase=1")

    def test_rank_row_accepts_five_arrows_with_distorted_left_edge(self):
        frame = Image.new("RGB", (1920, 1080))
        with Image.open(Path(__file__).with_name("fixtures") / "jp_matahari_five_phases.png") as row:
            frame.paste(row, (1164, 510))
        campaign = JapaneseCampaign(self.combat, None, "rank", False)
        self.assertEqual(campaign.read_row(frame)[0], "atlas_jp_94005006@phase=1")

    def test_interlude_row_reads_the_fixed_title_crop(self):
        frame = Image.new("RGB", (1920, 1080))
        with Image.open(Path(__file__).with_name("fixtures") / "jp_kiyohime_interlude_row.png") as row:
            frame.paste(row, (1164, 235))
        campaign = JapaneseCampaign(self.combat, None, "interlude", False)
        self.assertEqual(campaign.read_row(frame)[0], "atlas_jp_91701301@phase=1")

    def test_interlude_row_requires_two_matching_reads_for_faint_title(self):
        frame = Image.new("RGB", (1920, 1080))
        with Image.open(Path(__file__).with_name("fixtures") / "jp_waver_interlude_row.png") as row:
            frame.paste(row, (1164, 235))
        campaign = JapaneseCampaign(self.combat, None, "interlude", False)
        self.assertEqual(campaign.read_row(frame)[0], "atlas_jp_91501901@phase=1")
        campaign.ocr.text_recognizer = Mock(return_value=([("英霊憑依", .65), ("英霊憑依2", .67)], 0))
        with self.assertRaisesRegex(RuntimeError, "置信度不足"):
            campaign.read_row(frame)

    def test_nezha_title_templates_distinguish_both_rank_ups(self):
        campaign = JapaneseCampaign(self.combat, None, "rank", False)
        for filename, quest in (("jp_nezha_rank_row.png", "atlas_jp_94052289@phase=1"),
                                ("jp_nezha_rank_2_row.png", "atlas_jp_94075902@phase=1")):
            with self.subTest(quest=quest):
                frame = Image.new("RGB", (1920, 1080))
                with Image.open(Path(__file__).with_name("fixtures") / filename) as row:
                    frame.paste(row, (1164, 165))
                self.assertEqual(campaign.read_row(frame)[0], quest)

    def test_two_np_readings_must_come_from_same_frame(self):
        combat = Mock()
        combat.frame.side_effect = ["partial2", "partial3", "both"]
        battle = JapaneseManualBattle(combat)
        with patch("src.workflows.jp_manual_battle.ScreenDetector.read_servant_np_percentages",
                   side_effect=[{2: 160}, {3: 130}, {2: 160, 3: 130}]) as read:
            self.assertEqual(battle.wait_for_charges(2, 3), {2: 160, 3: 130})
        self.assertEqual(read.call_args_list, [call(frame, slots=(2, 3))
                                               for frame in ("partial2", "partial3", "both")])

    def test_reinforcement_turn_requires_matching_japanese_hud_readings(self):
        frame = Image.new("RGB", (1920, 1080))
        ocr = Mock()
        ocr.text_recognizer.side_effect = [
            ([('3ターン', .8), ('3タ一ン', .8)], None),
            ([('3ターン', .8), ('4ターン', .8)], None),
        ]
        self.assertEqual(JapaneseManualBattle.read_turn(frame, ocr), 3)
        self.assertIsNone(JapaneseManualBattle.read_turn(frame, ocr))
