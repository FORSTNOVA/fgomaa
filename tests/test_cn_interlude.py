import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from PIL import Image
from src.strategy import interlude, rank_up
from src.strategy.screen_detector import GameScreen
from src.workflows.first_clear_runner import FirstClearOptions, FirstClearRunner
from tests.test_rank_up import word


def entry(**changes):
    return dict(id=123, name='战斗的理由', kind='friendship', war_id=100, war='冬木', spot='X-A',
                phases=[1, 2], phase=2, flags=[], after_clear='close', consume_type='ap', ap=10, **changes)


def view(*words):
    return dict(ocr_results=list(words))


def observed(phase):
    return dict(quest_id=123, next_phase=phase, completed=phase is None,
                completed_phases=2 if phase is None else phase-1, card_ap=0, available_ap=10)


class RelaxedInterludeAPTests(unittest.TestCase):
    first = dict(id=91101401, name='美丽错觉', kind='friendship', phases=[1, 2, 3], ap=17)

    @classmethod
    def setUpClass(cls):
        with Image.open(Path(__file__).parent/'fixtures/interlude_ap0_relaxed.png') as frame:
            cls.frame = frame.convert('RGB')
        cls.ocr = rank_up.ScreenDetector.detect(cls.frame)[2]['ocr_results']

    def test_full_and_clipped_banners(self):
        third = {**self.first, 'id': 91104101, 'name': '新月之下，兴奋喜悦的林林总总', 'ap': 20}
        for quest in (self.first, third):
            with self.subTest(quest=quest['name']):
                result = rank_up.progress(self.frame, self.ocr, quest)
                self.assertEqual((result['next_phase'], result['card_ap']), (1, 0))

    def test_local_ocr_alone_reads_apo(self):
        ocr = [item for item in self.ocr if rank_up.clean(item[1]) != 'APO']
        result = rank_up.progress(self.frame, ocr, self.first)
        self.assertEqual((result['next_phase'], result['card_ap']), (1, 0))

    def test_limited_time_zero_ap_banner(self):
        ocr = [(box, '限时消耗AP0!举办期间19日' if rank_up.clean(t).startswith('开放条件缓和中') else t, score)
               for box,t,score in self.ocr]
        self.assertEqual(rank_up.progress(self.frame, ocr, self.first)['card_ap'], 0)

    def test_apo_requires_same_row_banner_and_friendship_kind(self):
        missing_banner = [item for item in self.ocr
                          if not (rank_up.clean(item[1]).startswith('开放条件缓和中') and item[0][0][1] < 450)]
        event_ocr = [(box, '强化任务' if text == '幕间物语' else text, score) for box, text, score in self.ocr]
        for kind, ocr in [('friendship', missing_banner), ('event', event_ocr)]:
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, '^强化关卡的阶段栏或 AP 未通过核对$'):
                rank_up.progress(self.frame, ocr, {**self.first, 'kind': kind})

    def test_banner_alone_cannot_establish_cost(self):
        frame = self.frame.copy()
        frame.paste('black', (1150, 305, 1290, 365))
        ocr = [item for item in self.ocr if rank_up.clean(item[1]) != 'APO']
        with self.assertRaisesRegex(ValueError, '^强化关卡的阶段栏或 AP 未通过核对$'):
            rank_up.progress(frame, ocr, self.first)


class ConstantineEnemyHUDTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.engine = SimpleNamespace(first_clear_observation_dir=Path(tmp.name)/'observations', log=Mock())
        self.steps = [dict(turn=1, wave=1, enemies=[dict(hp=v) for v in (49276, 50498, 79905)]),
                      dict(turn=2, wave=1, enemies=[dict(hp=v) for v in (81703, 52076, 106915)],
                           enemy_hp_variants=[[52076,81703], [52076,106915], [81703,106915]])]

    def load_turn(self, turn):
        with Image.open(Path(__file__).parent/f'fixtures/constantine_turn{turn}_enemy_hud.png') as hud:
            self.engine._last_screen_image = hud.convert('RGB')

    def test_real_wave_and_remaining_reinforcements_match_all_live_slots(self):
        for turn in (1, 2):
            self.load_turn(turn)
            interlude.verify_reinforcements(self.steps, turn, 1, turn, [], engine=self.engine, constantine_phase=1)
        self.assertEqual(len(list(self.engine.first_clear_observation_dir.glob('*.png'))), 2)

    def test_three_enemies_cannot_match_a_single_enemy_with_shared_hp(self):
        self.load_turn(1)
        steps = [dict(turn=1, wave=1, enemies=[dict(hp=49276)])]
        with self.assertRaisesRegex(ValueError, r'预期 HP \[49276\]，实读 \[49276, 50498, 79905\]') as err:
            interlude.verify_constantine_hud(self.engine, steps, 2, 1, 1, 1)
        [saved] = self.engine.first_clear_observation_dir.glob('*.png')
        self.assertIn(str(saved), str(err.exception))

    def test_occupied_slot_with_obscured_hp_cannot_pass_as_empty(self):
        self.load_turn(2)
        self.engine._last_screen_image.paste('black', (184,56,343,100))
        with self.assertRaisesRegex(ValueError, '敌方血条未完整识别'):
            interlude.verify_reinforcements(self.steps, 2, 1, 2, [], engine=self.engine, constantine_phase=1)

    def test_single_enemy_requires_both_simulated_hp_and_remaining_unit_count(self):
        fixtures = Path(__file__).parent/'fixtures'
        with Image.open(fixtures/'constantine_phase2_enemy_hud.png') as hud:
            self.engine._last_screen_image = hud.convert('RGB')
        steps = [dict(turn=1, wave=1, enemies=[dict(hp=17837)])]
        interlude.verify_constantine_hud(self.engine, steps, 2, 1, 1, 1)
        wrong = [dict(turn=1, wave=1, enemies=[dict(hp=17838)])]
        with self.assertRaisesRegex(ValueError, '敌方与模拟不符'):
            interlude.verify_constantine_hud(self.engine, wrong, 2, 1, 1, 1)
        # 仍保留完整 17,837 血条，仅将单位数替换为前阶段实际的「还剩6名」。
        with Image.open(fixtures/'constantine_turn1_enemy_hud.png') as other:
            counter = (1314, 54, 1458, 118)
            self.engine._last_screen_image.paste(other.crop(counter), counter)
        with self.assertRaisesRegex(ValueError, '还剩6名'):
            interlude.verify_constantine_hud(self.engine, steps, 2, 1, 1, 1)


class MixedGaugeHudTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.engine = SimpleNamespace(first_clear_observation_dir=Path(folder.name), log=Mock())

    def load(self, name):
        with Image.open(Path(__file__).parent/'fixtures'/name) as image:
            return image.convert('RGB')

    def check(self, image, schedule, expected_turn, wave, turn):
        self.engine._last_screen_image = image
        interlude.verify_mixed_gauge_turn(self.engine, schedule, expected_turn, wave, turn, 91601901, 2)

    def test_real_three_and_two_enemy_huds_preserve_empty_physical_slots(self):
        three = self.load('constantine_turn1_enemy_hud.png')
        two = self.load('constantine_turn2_enemy_hud.png')
        schedule = [{'wave': 1, 'slots': [49276, 50498, 79905]},
                    {'wave': 2, 'slots': [None, 52076, 106915]}]
        self.check(three, schedule, 1, 1, 1)
        self.check(two, schedule, 2, 2, 2)
        with self.assertRaisesRegex(ValueError, '模拟进度不符'):
            self.check(two, schedule, 1, 2, 2)
        with self.assertRaisesRegex(ValueError, '模拟进度不符'):
            self.check(two, schedule, 2, 1, 2)
        # 抹去有敌人的HP时，即使观测到其职阶/等级，也不能将它算作读全。
        three.paste('black', (750+159, 57, 750+336, 101))
        with self.assertRaisesRegex(ValueError, '右中左'):
            self.check(three, schedule, 1, 1, 1)

    def test_third_command_requires_the_middle_slot_after_the_break(self):
        # 段藏 P2 实战 T3 的原始 HUD 裁片；将同一条 220,050 HP 平移至右槽只作反例。
        middle = self.load('danzo_phase2_middle_hp.webp')
        right = middle.copy()
        right.paste(middle.crop((375, 0, 750, 118)), (750, 0))
        right.paste(middle.crop((750, 0, 1125, 118)), (375, 0))
        schedule = [{'wave': 1, 'slots': [50120, 58797, 50120]},
                    {'wave': 2, 'slots': [68011, 86895, 68011]},
                    {'wave': 2, 'slots': [None, 220050, None]}]
        with self.assertRaisesRegex(ValueError, '右中左'):
            self.check(right, schedule, 3, 2, 3)
        self.check(middle, schedule, 3, 2, 3)
        middle.paste('black', (1314, 54, 1458, 118))
        with self.assertRaisesRegex(ValueError, '敌方单位'):
            self.check(middle, schedule, 3, 2, 3)
        self.assertEqual(len(list(self.engine.first_clear_observation_dir.glob('*.png'))), 3)

    def test_night_forest_background_does_not_leak_digits_into_enemy_hp(self):
        frame = Image.new('RGB',(1920,1080))
        frame.paste(self.load('raikou_second_enemy_hud.webp'),(0,0))
        self.check(frame,[{'wave':1,'slots':[14332,14734,15136]}],1,1,1)
        with self.assertRaisesRegex(ValueError,'右中左'):
            self.check(frame,[{'wave':1,'slots':[14332,14735,15136]}],1,1,1)

    def test_single_enemy_form_uses_the_middle_bars_actual_class_not_just_its_hp(self):
        # 真实段藏国服样本检验同槽的 HP、职阶区和姓名区。此图不是燕青 P3。
        self.engine._last_screen_image = self.load('danzo_phase2_middle_hp.webp')
        self.engine.current_combat_turn = 2
        forms = [dict(hp=100,class_name='berserker'),dict(hp=220050,class_name='assassin')]
        interlude.verify_enemy_form(self.engine,forms,1,2,91601901,2)
        self.assertIn('暗匿者，HP 220050，屏幕姓名「加藤段藏」',self.engine.log.call_args.args[0])
        forms[1]['class_name'] = 'rider'
        with self.assertRaisesRegex(ValueError,'预期骑兵.*暗匿者'):
            interlude.verify_enemy_form(self.engine,forms,1,2,91601901,2)

    def test_yan_qing_middle_glyph_for_each_live_form_and_wrong_icon_with_same_hp(self):
        forms = [dict(hp=hp, class_name=cls) for hp, cls in
                 ((106672, 'berserker'), (231624, 'assassin'), (109112, 'rider'))]
        images = [self.load(f'yan_qing_p3_turn{t}_hud.webp') for t in (1, 2, 3)]
        for i, image in enumerate(images):
            self.engine.current_combat_turn = turn = i + 1
            self.engine._last_screen_image = image
            interlude.verify_enemy_form(self.engine, forms, 1, turn, 91602601, 3)
            box = (407, 31, 476, 100)
            for other in (images[(i+1)%3].crop(box), Image.new('RGB', (69,69))):
                wrong = image.copy()
                wrong.paste(other, box)
                self.engine._last_screen_image = wrong
                with self.subTest(turn=turn), self.assertRaisesRegex(ValueError, '图标最接近'):
                    interlude.verify_enemy_form(self.engine, forms, 1, turn, 91602601, 3)
        conflicting = images[1].copy()
        class_label = (383, 99, 501, 138)
        conflicting.paste(images[0].crop(class_label), class_label)
        self.engine._last_screen_image = conflicting
        self.engine.current_combat_turn = 2
        with self.assertRaisesRegex(ValueError, "文字'狂战士'"):
            interlude.verify_enemy_form(self.engine, forms, 1, 2, 91602601, 3)


class MixedGaugeFrontlineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from src.core.controller import FGOController
        # 已留存的「小恶魔的馈赠」实际武藏/双术呆战斗，不冒充段藏 T3。
        with Image.open(Path(__file__).parent/'fixtures/little_devil_musashi_castorias_command.jpg') as image:
            cls.frame = image.convert('RGB')
        cls.ocr = rank_up.ScreenDetector.run_ocr(cls.frame)
        cls.read_name = staticmethod(FGOController._swap_name)

    def setUp(self):
        self.ctrl = SimpleNamespace(_swap_name=Mock(wraps=self.read_name))
        self.engine = SimpleNamespace(ctrl=self.ctrl, _last_screen_image=self.frame, log=Mock(),
                                      party_slot_to_screen_slot={i:i for i in range(1,7)})
        self.labels = {'1':('宫本武藏','berserker'), '2':('阿尔托莉雅','caster'), '3':('阿尔托莉雅','caster')}

    def test_real_names_and_classes_bind_skill_target_np_and_outgoing_but_not_reserve(self):
        from src.strategy.battle_plans import TurnDirective
        directive = TurnDirective(np_servant=1, skills=[dict(servant=4, skill=1, target=3)],
                                  master_skills=[dict(skill=3, swap=[2,4])])
        interlude.verify_mixed_gauge_front(self.engine, directive, self.labels, self.ocr, 'actual.png')
        self.assertEqual([c.args[1] for c in self.ctrl._swap_name.call_args_list], [1,2,3])

    def test_saved_danzo_third_turn_only_checks_musashi_and_the_outgoing_castoria(self):
        from src.strategy.battle_plans import TurnDirective
        directive = TurnDirective(np_servant=1, skills=[
            dict(servant=4,skill=1),dict(servant=4,skill=2,target=1),dict(servant=4,skill=3,target=1)],
            master_skills=[dict(skill=3,swap=[2,4]),dict(skill=1)])
        interlude.verify_mixed_gauge_front(self.engine, directive, self.labels, self.ocr, 'actual.png')
        self.assertEqual([c.args[1] for c in self.ctrl._swap_name.call_args_list], [1,2])

    def test_swap_dialog_receives_both_names_from_the_current_physical_mapping(self):
        from src.strategy.recorded_battle import RecordedAction
        from src.strategy.smart_engine import SmartEngine
        proof = {'mixed_gauge_turns':[1,2,2], 'party_hud_labels':
                 {**self.labels,'4':('奥伯龙','pretender')}}
        self.engine.current_recommendation = SimpleNamespace(laplace=proof)
        self.engine.party_slot_to_screen_slot.update({2:1,1:2})
        self.ctrl.cast_master_skill = Mock(return_value=True)
        self.assertTrue(SmartEngine._cast_planned_action(self.engine, RecordedAction('master',3,swap=(1,4))))
        self.ctrl.cast_master_skill.assert_called_once_with(3,swap=[1,4],expected_swap_names=('阿尔托莉雅','奥伯龙'))

    def test_only_required_mapped_slots_read_and_wrong_class_or_name_stops(self):
        from src.strategy.battle_plans import TurnDirective
        directive = TurnDirective(np_servant=3, skills=[dict(servant=2, skill=1, target=3)])
        self.engine.party_slot_to_screen_slot.update({3:1, 1:3})
        labels = {'3':self.labels['1'], '2':self.labels['2']}
        interlude.verify_mixed_gauge_front(self.engine, directive, labels, self.ocr, 'actual.png')
        self.assertEqual([c.args[1] for c in self.ctrl._swap_name.call_args_list], [2,1])
        for different in [('阿尔托莉雅','berserker'), ('宫本武藏','saber')]:
            with self.subTest(identity=different), self.assertRaisesRegex(ValueError, '1号位.*请人工接管.*actual.png'):
                interlude.verify_mixed_gauge_front(self.engine, directive, {**labels,'3':different}, self.ocr, 'actual.png')

    def test_archetype_hud_punctuation_and_local_class_are_verified(self):
        from src.strategy.battle_plans import TurnDirective
        self.ctrl._swap_name = Mock(return_value='Archetype;Earth')
        directive = TurnDirective(np_servant=2)
        labels = {'2':('Archetype：Earth','moonCancer')}
        recognize = Mock(return_value=([('月之癌',.574)],None))
        with patch.object(rank_up.ScreenDetector,'get_ocr',return_value=SimpleNamespace(text_recognizer=recognize)):
            interlude.verify_mixed_gauge_front(self.engine,directive,labels,[],'actual.png')
            with self.assertRaisesRegex(ValueError, '2号位.*请人工接管'):
                interlude.verify_mixed_gauge_front(self.engine,directive,labels,[word('魔术师',575,1061)],'actual.png')
        self.assertEqual(recognize.call_args.args[0][0].shape,(120,450,3))

    def test_grand_archer_crest_verifies_class_when_text_is_unreadable(self):
        from src.strategy.battle_plans import TurnDirective
        frame = Image.new('RGB',(1920,1080))
        with Image.open(Path(__file__).parent/'fixtures/raikou_p2_grand_archer_hud.webp') as hud:
            frame.paste(hud,(0,943))
        self.engine._last_screen_image = frame
        directive = TurnDirective(np_servant=1)
        labels = {'1':('伊什塔尔','archer')}
        interlude.verify_mixed_gauge_front(self.engine,directive,labels,[],'actual.png')
        frame.paste('black',(25,943,170,1080))
        with self.assertRaisesRegex(ValueError,'1号位.*请人工接管'):
            interlude.verify_mixed_gauge_front(self.engine,directive,labels,[],'actual.png')


class StoryChoiceFrameTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with Image.open(Path(__file__).parent/'fixtures/interlude_long_single_choice.jpg') as image:
            cls.frame = image.convert('RGB')
        cls.details = view(*rank_up.ScreenDetector.run_ocr(cls.frame))

    def test_long_single_choice_reaches_the_narrative_click(self):
        engine = SimpleNamespace(_last_screen_image=self.frame, first_clear_observation_dir=None,
                                 ctrl=Mock(), is_cancelled=lambda:False, log=Mock())
        plan = SimpleNamespace(game_id=91501001, phase=1)
        self.assertTrue(interlude.handle_narrative(engine, self.details, plan, allow_reward=False))
        engine.ctrl.click.assert_called_once_with(960, 409, delay_after=1.2)

    def test_blue_background_does_not_merge_with_choice_button_bottoms(self):
        from PIL import ImageDraw
        image = Image.new('RGB', (1920, 1080), (25, 70, 175))
        draw = ImageDraw.Draw(image)
        for top in (249, 437):
            draw.rectangle((230, top, 1690, top+135), fill=(7, 8, 9))
            draw.rectangle((230, top, 1690, top+6), fill=(175, 232, 250))
            draw.rectangle((230, top+129, 1690, top+135), fill=(81, 110, 175))
        details = view(word('跳过',1787,60), word('这里究竟是',854,324), word('SE.RA.PH的底部',932,511))
        self.assertEqual(interlude.narrative_action(details, image=image, route=(911000101,1)),
                         ('story', (960,317)))

    def test_background_border_cannot_duplicate_the_only_story_choice(self):
        from PIL import ImageDraw
        image = Image.new('RGB', (1920, 1080), (30, 120, 160))
        draw = ImageDraw.Draw(image)
        cyan, blue = (175, 232, 250), (81, 110, 175)
        draw.rectangle((0, 334, 1919, 340), fill=cyan)
        draw.rectangle((230, 342, 1690, 478), fill=(7, 8, 9))
        draw.rectangle((230, 342, 1690, 348), fill=cyan)
        draw.rectangle((230, 472, 1690, 478), fill=blue)
        details = view(word('跳过',1787,60), word('于是，我们向着出口进发',932,418))
        self.assertEqual(interlude.narrative_action(details, image=image, route=(911000101,3)),
                         ('story', (960,410)))

    def test_story_controls_confirm_skip_when_full_ocr_misses_it(self):
        frame = Image.new('RGB',(1920,1080))
        with Image.open(Path(__file__).parent/'fixtures/mhxx_story_controls.webp') as controls:
            frame.paste(controls.crop((0,0,230,106)),(1690,0))
            frame.paste(controls.crop((0,106,230,275)),(1690,819))
        record, body, auto = (word('记录',1836,856), word('【行星群玉】',857,904), word('自动',1838,950))
        details = view((record[0],record[1],.62),body,(auto[0],auto[1],.61))
        self.assertEqual(interlude.narrative_action(details,image=frame,route=(91702401,2)),('story',(1786,60)))
        frame.paste('black',(1690,0,1920,106))
        self.assertIsNone(interlude.narrative_action(details,image=frame,route=(91702401,2)))

    def test_quote_intro_uses_its_own_story_controls(self):
        with Image.open(Path(__file__).parent/'fixtures/jack_quote_story.webp') as saved:
            image = saved.convert('RGB')
        screen, _, details = rank_up.ScreenDetector.detect(image)
        self.assertEqual(screen, GameScreen.UNKNOWN)
        engine = SimpleNamespace(_last_screen_image=image, first_clear_observation_dir=None,
                                 ctrl=Mock(), is_cancelled=lambda: False, log=Mock())
        plan = SimpleNamespace(game_id=91600502, phase=1)
        self.assertTrue(interlude.handle_narrative(engine, details, plan, allow_reward=False))
        engine.ctrl.click.assert_called_once_with(1786, 61, delay_after=1.2)
        image.paste('black', (1770, 936, 1900, 1055))
        self.assertIsNone(interlude.narrative_action(details, image=image))
        black = Image.new('RGB', image.size)
        self.assertIsNone(interlude.narrative_action(view(), image=black))
        with Image.open(Path(__file__).parent/'fixtures/jack_quote_story.webp') as saved:
            self.assertIsNone(interlude.narrative_action(view(word('跳过', 1786, 61)), image=saved))

    def test_single_edge_or_missing_text_is_not_an_option(self):
        damaged = self.frame.copy()
        damaged.paste('black', (230,468,1695,483))
        self.assertIsNone(interlude.narrative_action(self.details,image=damaged))
        self.assertIsNone(interlude.narrative_action(view(word('跳过',1787,60)),image=self.frame))

    def test_constantine_two_unreadable_route_names_never_select_a_generic_choice(self):
        double = Image.new('RGB', self.frame.size)
        button = self.frame.crop((0,335,1920,485))
        for y in (242,430):
            double.paste(button,(0,y))
        labels = view(word('跳过',1787,60),word('选项一',960,317),word('选项二',960,504))
        with self.assertRaisesRegex(ValueError, '分支选项未与潜入路线核对'):
            interlude.narrative_action(labels,image=double,route=(91404701,2))


class InterludeTests(unittest.TestCase):
    def test_kama_second_interlude_stops_only_at_the_fixed_two_guest_battle(self):
        from src.strategy.laplace import PublicData
        data = PublicData()
        for phase in (1, 2):
            story = data.get('CN', 'quest', 91603702, phase)
            self.assertIn('noBattle', story['flags'])
            self.assertIsNone(interlude.required_npc(story))
        for region in ('CN', 'JP'):
            battle = data.get(region, 'quest', 91603702, 3)
            with self.assertRaisesRegex(ValueError, '按实机手牌') as stopped:
                interlude._check_party_rules(battle, set())
            self.assertNotIsInstance(stopped.exception, interlude.SkippableQuestError)
            battle['supportServants'] = battle['supportServants'][:1]
            with self.assertRaisesRegex(ValueError, '编成已变化'):
                interlude.required_npc(battle)

    def test_yan_qing_uses_current_actor_model_skills_and_passives_for_every_bar(self):
        from copy import deepcopy
        from src.strategy.laplace import LaplaceError, PublicData, verify_yan_qing_forms
        store = PublicData()
        first = store.get('JP','quest',91602601,1)
        self.assertEqual(interlude.gauge_hit_points(first),[81444,88231])
        self.assertEqual({e['svt']['id'] for e in first['stages'][0]['enemies']},{9938810})
        forms = interlude.yan_qing_forms(store.get('JP','quest',91602601,3))
        self.assertEqual([f['class_name'] for f in forms],['berserker','assassin','rider'])
        buffs = [[],[[144,60,-1,-1,[]],[100,50,-1,-1,[]],[142,50,-1,-1,[]]],
                 [[855,0,-1,-1,[3047]]]]
        steps = [dict(turn=t,wave=1,cleared=t==3,gauge_broken=t<3,attack_mode='np',
                      damage=[dict(hp=f['hp'],damage=f['hp'])],
                      enemy_form=dict(f,model_id=f['svt_id'],passives=state))
                 for t,(f,state) in enumerate(zip(forms,buffs),1)]
        verify_yan_qing_forms(steps,forms)
        for t,key,value in [(1,'model_id',9938850),(1,'active_skills',[960565,960566,0]),
                            (1,'passives',buffs[1]+[[117,60,-1,-1,[]]]),
                            (2,'passives',buffs[1]),(2,'class_id',6),(2,'passives',[[855,0,-1,-1,[]]])]:
            bad = deepcopy(steps)
            bad[t]['enemy_form'][key] = value
            with self.subTest(t=t,key=key), self.assertRaisesRegex(LaplaceError,'实际个体'):
                verify_yan_qing_forms(bad,forms)

    def test_empress_four_batches_offer_ishtar_only_with_the_matching_phase_and_equipment(self):
        from src.parser.chaldea_parser import ChaldeaParser, CraftEssenceProfile, ServantProfile
        from src.strategy.auto_team_builder import AutoTeamBuilder
        from src.strategy.laplace import PublicData
        from src.strategy.low_hp_planner import four_batch_candidates
        parser = ChaldeaParser()
        parser.servants = {sid: ServantProfile(svt_id=sid, name=str(sid), lv=90, np_lv=1)
                           for sid in (1001600, 1100900, 2800100)}
        parser.craft_essences = {sid: CraftEssenceProfile(ce_id=sid, name=str(sid), initial_np=np, np_damage_up=dmg)
                                 for sid, np, dmg in ((9400340, 80, 0), (9404940, 50, 20))}
        q = PublicData().get('JP', 'quest', 91602701, 4)
        base = AutoTeamBuilder(parser).recommend_for_quest(quest_id='atlas_cn_91602701@phase=4',
                                                          enemy_classes={'assassin':10, 'caster':1})
        plan, = four_batch_candidates(base, parser, q)
        self.assertEqual([t.np_servant for t in plan.strategy.turns.values()], [1, 2, 2, 1])
        self.assertEqual(plan.slot1_ce_detail['ce_id'], 9404940)
        self.assertEqual(four_batch_candidates(base, parser, {**q, 'phase':3}), [])
        del parser.craft_essences[9404940]
        self.assertEqual(four_batch_candidates(base, parser, q), [])

    def test_kama_two_core_sends_yu_in_before_party_charge(self):
        from src.parser.chaldea_parser import ChaldeaParser, CraftEssenceProfile, ServantProfile
        from src.strategy.kama_interlude import final_candidate
        from src.strategy.laplace import PublicData
        parser = ChaldeaParser()
        parser.servants = {sid:ServantProfile(svt_id=sid,name=name,lv=80,np_lv=1) for sid,name in
                           ((1100900,'太空伊什塔尔'),(504500,'术呆'),(304400,'雏罂'))}
        parser.craft_essences = {sid:CraftEssenceProfile(ce_id=sid,name=name,initial_np=charge)
                                 for sid,name,charge in ((9400280,'虚数魔术',75),(9400340,'万华镜',80))}
        store = PublicData()
        quest = store.get('JP','quest',91603701,3)
        npc = interlude.required_npc(quest)
        base = SimpleNamespace(target_quest_id='atlas_cn_91603701@phase=3')
        rec, = final_candidate(base,parser,quest,npc)
        turns = rec.strategy.turns
        self.assertEqual([t.np_servant for t in turns.values()],[1,1,4])
        self.assertEqual(turns[2].master_skills[0].swap,[3,4])
        self.assertIn((2,1),[(a.servant,a.skill) for a in turns[2].skills])
        self.assertEqual(rec.party_servant_ids[4],304400)
        self.assertEqual([rec.party_ce_details[i]['ce_id'] for i in (1,4)],[9400340,9400280])
        del parser.craft_essences[9400280]
        self.assertEqual(final_candidate(base,parser,quest,npc),[])

    def test_kama_casts_and_quest_guests_match_each_phase(self):
        from src.strategy.laplace import PublicData, check_guest_ai
        store = PublicData()
        expected = ([964705],[964706],[964707,964731,964732,964733])
        for phase in range(1,4):
            quest = store.get('JP','quest',91603701,phase)
            npc = interlude.required_npc(store.get('CN','quest',91603701,phase))
            self.assertEqual(check_guest_ai(quest,npc),expected[phase-1])
            with self.assertRaisesRegex(ValueError,'形态'):
                check_guest_ai(quest,{**npc,'npcSvtFollowerId':0})

    def test_kama_death_effects_reach_reserves_and_cd_changes_match_actual_slots(self):
        from src.strategy.kama_interlude import verify_triggers
        from src.strategy.laplace import LaplaceError, PublicData
        from copy import deepcopy
        store = PublicData()
        for phase in (1,2):
            quest = store.get('JP','quest',91603701,phase)
            debuffs = [(148,300,-1,-1)] if phase==1 else [(148,200,-1,-1),(127,100,-1,-1)]
            deaths = {800922:964724,800923:964726,800924:964728,800925:964730}
            trace = [dict(type='kama_end_turn',turn=1,slots=[3]),
                     dict(type='kama_trigger',trigger='functionSelfturnend',turn=1,actor_slot=3,actor_id=603700,
                          skill_id=964744,cd_before=[0,2,5],cd_after=[0,1,4])]
            for enemy in quest['stages'][0]['enemies']:
                slot,npc = enemy['deckId'],enemy['npcId']
                turn = (slot-1)//3+1
                trace.extend([dict(type='kama_defeat',npc=npc,slot=slot,wave=1,turn=turn),
                              dict(type='kama_trigger',actor_npc=npc,actor_slot=slot,skill_id=deaths[npc],
                                   turn=turn,trigger='functionDead',actors=[
                                       dict(side='enemy',slot=i,hp=1 if i>3*turn else 0,
                                            buffs=debuffs if i>3*turn else []) for i in range(slot,7)])])
            verify_triggers(quest,trace)
            for kind in ('missing','wrong_reserve','cooldown'):
                bad = deepcopy(trace)
                if kind=='missing': bad.pop()
                if kind=='wrong_reserve': bad[3]['actors'][-1]['buffs'] = []
                if kind=='cooldown': bad[1]['cd_after'][1] = 2
                with self.subTest(phase=phase,kind=kind),self.assertRaises(LaplaceError):
                    verify_triggers(quest,bad)

    def test_inheritance_requires_story_rider_in_front_and_excludes_assassin_li(self):
        from src.strategy.laplace import PublicData, check_guest_ai
        data = PublicData()
        for region in ('CN', 'JP'):
            for phase in range(1, 6):
                with self.subTest(region=region, phase=phase):
                    quest = data.get(region, 'quest', 91603602, phase)
                    interlude._check_party_rules(quest, {603600})
                    npc = interlude.required_npc(quest)
                    self.assertEqual((npc['svt']['id'], npc['npcSvtFollowerId']), (403900, 800173))
                    self.assertEqual((npc['lv'], npc['hp'], npc['atk']), (80, 10733, 7548))
                    self.assertEqual(npc['equips'][0]['equip']['id'], 9200010)
                    self.assertEqual(interlude.excluded_servant(quest), 603600)
                    if region == 'CN':
                        with self.assertRaisesRegex(ValueError, '实际参战快照'):
                            check_guest_ai(quest, npc)
                    else:
                        expected = ([965276], [965250,965277], [965260,965278],
                                    [965261,965279], [965262,965281])
                        self.assertEqual(check_guest_ai(quest, npc), expected[phase-1])
        for changed in (dict(isNpcOnly=False), dict(restrictions=quest['restrictions'][:1]),
                        dict(flags=['supportOnlyBattle']), dict(supportServants=[])):
            with self.subTest(changed=tuple(changed)), self.assertRaisesRegex(ValueError, '前排限制'):
                interlude.required_npc({**quest, **changed})

    def test_inheritance_opening_checks_guest_reserves_and_enemy_charge(self):
        from copy import deepcopy
        from src.strategy.inheritance import verify_opening
        from src.strategy.laplace import PublicData, LaplaceError
        store = PublicData()
        team = [dict(svt_id=sid, party_slot=i, is_npc=i==3) for i,sid in enumerate((403900,200100,403900),1)]
        for phase, rows in (
            (2, [(965250,804000,[(3279,300,-1,-1),(3241,300,-1,-1),(504,500,-1,-1)]),
                 (965277,803925,[(211,1000,-1,-1),(3138,500,-1,-1),(100,500,-1,-1)])]),
            (5, [(965262,803745,[(3131,700,-1,-1),(3133,500,-1,-1)]),
                 (965281,803955,[(211,1300,-1,-1),(3138,800,-1,-1),(119,3000,3,-1),(138,500,-1,-1)])]),
        ):
            quest = store.get('JP','quest',91603602,phase)
            data = dict(quest=quest,base_skills=[store.get('CN','skill',sid) for sid,_,_ in rows])
            trace = []
            for index, (sid, node, buffs) in enumerate(rows):
                boss = sid == 965262
                event = dict(skill_id=sid,node=f'{node}:1',wave=1,turn=0 if boss else 1,
                             timing='wave_start' if boss else 'field:turnStart')
                actors = [dict(side='player',slot=i,svt_id=row['svt_id'],has_marker=i==3,
                               buffs=buffs if index==1 and i==3 else []) for i,row in enumerate(team,1)]
                actors += [dict(side='enemy',slot=e['deckId'],svt_id=e['svt']['id'],has_marker=False,
                                buffs=buffs if index==0 else []) for e in quest['stages'][0]['enemies']]
                trace += [dict(event,type='inheritance_effect',participants=actors,source_slot=2 if boss else None,
                               source_npc=800990 if boss else None,charge_before=0 if boss else None,
                               charge_after=3 if boss else None),dict(event,type='skill',activated=True)]
            verify_opening(data,team,trace)
            for kind in ('no_reserve','same_id','multiple','timing','caster','effect','charge' if phase==5 else 'recipient'):
                bad = deepcopy(trace)
                if kind == 'no_reserve': bad[0]['participants'].pop()
                if kind == 'same_id': bad[2]['participants'][0]['has_marker'] = True
                if kind == 'multiple': bad += bad[:2]
                if kind == 'timing': bad[0]['turn'] += 1
                if kind == 'caster': bad[0]['source_npc'] = 1234
                if kind == 'effect': bad[2]['participants'][2]['buffs'] = []
                if kind == 'charge': bad[0]['charge_after'] = 2
                if kind == 'recipient': bad[0]['participants'][-1]['buffs'] = []
                with self.subTest(phase=phase,kind=kind), self.assertRaises(LaplaceError):
                    verify_opening(data,team,bad)

    def test_danzo_middle_break_and_both_attack_buffs(self):
        from src.strategy.laplace import PublicData, LaplaceError, check_guest_ai, verify_danzo_shift
        quest = PublicData().get('JP','quest',91601901,2)
        self.assertEqual(check_guest_ai(quest,None), [961240])
        turns = interlude.danzo_gauge_turns(quest)
        steps = [dict(turn=i,wave=t['wave'],enemy_slots=t['slots'],attack_mode='np',gauge_broken=i==2,
                      damage=[{'hp':hp,'damage':hp} for hp in t['slots'] if hp is not None],
                      pierces_invincible=i==3, cleared=i!=2) for i,t in enumerate(turns,1)]
        event = dict(node='801050:1',wave=2,turn=2,timing='shift_after')
        trace = [dict(event,type='danzo_attack_up',npc_id=800305,enemy_slot=2,player_slots=[1,2,3]),
                 dict(event,type='skill',skill_id=961240,activated=True)]
        verify_danzo_shift(steps,turns,trace)
        for bad in (dict(enemy_slot=1),dict(timing='shift_before'),dict(player_slots=[1,2])):
            with self.assertRaises(LaplaceError):
                verify_danzo_shift(steps,turns,[{**trace[0],**bad},trace[1]])
        for bad in (dict(enemy_slots=[220050,None,None]),dict(pierces_invincible=False)):
            with self.assertRaises(LaplaceError):
                verify_danzo_shift(steps[:2]+[{**steps[-1],**bad}],turns,trace)
        quest['stages'][1]['enemies'][1]['enemyScript']['shift'] = [800303]
        with self.assertRaisesRegex(ValueError,'中位破条'):
            interlude.danzo_gauge_turns(quest)

    def test_empress_escape_animation_requires_lethal_hits_and_a_fresh_second_wave_batch(self):
        from src.strategy.battle_ai_data import BattleAIData
        from src.strategy.laplace import LaplaceError, PublicData, verify_escape_reinforcement_ai

        data = PublicData()
        quest = data.get('JP', 'quest', 91602701, 4)
        nitocris = quest['stages'][2]['enemies'][1]
        self.assertEqual(nitocris['enemyScript'], {'appear': True, 'deathType': 'escape'})
        store = BattleAIData(data, 'JP')
        verify_escape_reinforcement_ai(quest, store)
        batches = interlude.reinforcement_batches(quest)
        self.assertEqual([(b['wave'], b['hp']) for b in batches], [
            (1, [12878, 13253, 27055]), (2, [13629, 14204, 14790]),
            (2, [15386, 41789]), (3, [42996, 49114, 106594]),
        ])
        steps = [dict(wave=b['wave'], wave_after=w, attack_mode='np',
                      cleared=i != 1, reinforcements_arrived=i == 1,
                      enemies=[dict(hp=hp) for hp in b['hp']],
                      damage=[dict(hp=hp, damage=hp) for hp in b['hp']])
                 for i, (b, w) in enumerate(zip(batches, [2, 2, 3, 3]))]
        self.assertTrue(interlude.cleared_reinforcement_batches(steps, batches))
        hits = steps[-1]['damage']
        for last_hit in (dict(hp=106594, damage=106593), hits[0]):
            escaped = dict(steps[-1], damage=[*hits[:2], last_hit])
            self.assertFalse(interlude.cleared_reinforcement_batches([*steps[:3], escaped], batches))
        steps[1]['reinforcements_arrived'] = False
        self.assertFalse(interlude.cleared_reinforcement_batches(steps, batches))

        # 斯芬克斯是真正的死亡时强制结算；同样的退场表现不得掩盖这种 AI。
        nitocris['ai']['aiId'] = 801060
        with self.assertRaisesRegex(LaplaceError, '801060.*reactionDead.*battleEnd'):
            verify_escape_reinforcement_ai(quest, store)
        nitocris['enemyScript']['shift'] = [800549]
        self.assertEqual(interlude.reinforcement_batches(quest), [])

    def test_four_groups_in_the_same_wave_require_three_reinforcement_arrivals(self):
        from src.strategy.laplace import PublicData
        quest = PublicData().get('JP', 'quest', 91600901, 1)
        batches = interlude.reinforcement_batches(quest)
        self.assertEqual([(b['wave'], b['hp']) for b in batches], [
            (1,[19570,20109,21660]), (1,[26786,26924,28250]),
            (1,[29512,46393,47901]), (1,[57918,59270,64691]),
        ])
        steps = [dict(wave=1, wave_after=1, enemies=[dict(hp=v) for v in b['hp']],
                      damage=[dict(hp=v, damage=v) for v in b['hp']], attack_mode='np',
                      reinforcements_arrived=i < 3, cleared=i == 3) for i,b in enumerate(batches)]
        self.assertTrue(interlude.cleared_reinforcement_batches(steps,batches))
        for i in range(3):
            changed = [dict(s) for s in steps]
            changed[i]['reinforcements_arrived'] = False
            self.assertFalse(interlude.cleared_reinforcement_batches(changed,batches))
        quest['stages'][0]['enemies'][3]['deck'] = 'shift'
        self.assertEqual(interlude.reinforcement_batches(quest), [])

    def test_four_batch_route_requires_each_fresh_group_and_exact_live_hp(self):
        from src.strategy.laplace import PublicData
        quest = PublicData().get('JP', 'quest', 91502201, 1)
        batches = interlude.reinforcement_batches(quest)
        self.assertEqual([(b['wave'], b['hp']) for b in batches], [
            (1, [39760,136743]), (2, [39760,42861,57704]),
            (2, [39760,42861,64768]), (3, [70726,344839]),
        ])
        steps = [dict(wave=b['wave'], enemies=[dict(hp=v) for v in b['hp']],
                      damage=[dict(hp=v, damage=v) for v in b['hp']], attack_mode='np',
                      wave_after=w, reinforcements_arrived=i == 1, cleared=i == 3)
                 for i,(b,w) in enumerate(zip(batches, [2,2,3,3]))]
        self.assertTrue(interlude.cleared_reinforcement_batches(steps,batches))
        for bad in (dict(reinforcements_arrived=False), dict(wave_after=3),
                    dict(enemies=steps[2]['enemies']), dict(damage=steps[1]['damage'][:2])):
            with self.subTest(bad=bad):
                self.assertFalse(interlude.cleared_reinforcement_batches(
                    [steps[0], {**steps[1], **bad}, *steps[2:]], batches))
        def bars(values):
            return [word(str(v),x,78) for x,v in zip((270,650,1025),values)]
        interlude.verify_reinforcements(steps, 3, 2, 3, bars([64768,39760,42861]), exact_batch=True)
        for turn,wave,values in [(3,2,[39760,42861,57704]), (3,2,[39760,64768]), (1,1,[39760,136743,5000])]:
            with self.subTest(turn=turn, values=values), self.assertRaisesRegex(ValueError, '增援敌人'):
                interlude.verify_reinforcements(steps, turn, wave, turn, bars(values), exact_batch=True)
        quest['stages'][1]['fieldAis'] = [{'id': 1}]
        self.assertEqual(interlude.reinforcement_batches(quest), [])

    def test_lobo_second_phase_requires_its_exact_wave_start_field(self):
        from copy import deepcopy
        from src.strategy.laplace import PublicData, UnsupportedGuestAI, check_guest_ai
        quest = PublicData().get('JP', 'quest', 911100501, 2)
        self.assertEqual([(batch['wave'], batch['hp']) for batch in interlude.reinforcement_batches(quest)], [
            (1, [24748, 25347, 25347]), (1, [25949, 26607, 27205]),
            (1, [27804, 29001, 30796]), (2, [160125]),
        ])
        self.assertEqual(check_guest_ai(quest, None), [962468])
        for fields in ([], [{'day': 0, 'id': 802181}],
                       [{'day': 0, 'id': 802180}, {'day': 0, 'id': 1}]):
            with self.subTest(fields=fields):
                changed = deepcopy(quest)
                changed['stages'][0]['fieldAis'] = fields
                changed['stages'][0]['originalScript'] = {'aiFieldIds': fields}
                self.assertEqual(interlude.reinforcement_batches(changed), [])
                with self.assertRaises(UnsupportedGuestAI):
                    check_guest_ai(changed, None)

    def test_generic_reinforcements_recover_missing_fullscreen_hp_from_real_slot_images(self):
        fixtures = Path(__file__).parent/'fixtures'
        for name, values in [('little_devil_phase2_turn1_hud.png', [60479,63755,204807]),
                             ('constantine_turn1_enemy_hud.png', [49276,50498,79905])]:
            with self.subTest(name=name), Image.open(fixtures/name) as frame:
                engine = SimpleNamespace(_last_screen_image=frame, get_current_screen=Mock())
                step = dict(wave=1, enemies=[dict(hp=v) for v in values])
                interlude.verify_reinforcements([step],1,1,1,[],engine=engine)
                engine.get_current_screen.assert_not_called()

    def test_hp_grouping_multiplicity_and_bounds_in_command_hud(self):
        step = dict(wave=1, enemies=[dict(hp=v) for v in (60479,63755,204807)])
        bars = [word('204807',275,78), word('60.479',1025,78), word('63，755',650,78)]
        unrelated = [word('等级20',920,15),word('60479',1440,78),word('63,755',650,165)]
        interlude.verify_reinforcements([step],1,1,1,bars+unrelated)
        repeated = dict(wave=1, enemies=[dict(hp=60479),dict(hp=60479)])
        with self.assertRaisesRegex(ValueError, '增援敌人'):
            interlude.verify_reinforcements([repeated],1,1,1,bars)
        for invalid in ([*bars[:2], word('63.75',650,78)], [*bars[:2], word('6,37.55',650,78)],
                        [*bars[:2], word('等级63755',650,78)], bars[:2]+unrelated,
                        [bars[0],bars[1],word('60,479',650,78)]):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, '增援敌人'):
                interlude.verify_reinforcements([step],1,1,1,invalid)

    def test_support_only_battles_cannot_borrow_a_guest_for_a_normal_frontline(self):
        for flag in ('supportOnlyBattle', 'supportOnlyForceBattle'):
            with self.subTest(flag=flag), self.assertRaisesRegex(interlude.SkippableQuestError, '仅限关卡助战'):
                interlude.required_npc(dict(flags=[flag], isNpcOnly=True, restrictions=[]))

    def test_visible_guest_choice_is_stable_across_region_order_and_requires_distinct_names(self):
        def guest(sid, name):
            return dict(svt=dict(id=sid, name=name), flags=[], passiveSkills=[], equips=[], releaseConditions=[])
        emiya, jaguar = guest(200100, '卫宫'), guest(302800, '豹人')
        quest = dict(isNpcOnly=True, restrictions=[], flags=[], supportServants=[jaguar, emiya])
        self.assertEqual(interlude.required_npc(quest), emiya)
        quest['supportServants'].reverse()
        self.assertEqual(interlude.required_npc(quest), emiya)
        jaguar['svt']['name'] = '卫宫'
        self.assertIsNone(interlude.required_npc(quest))

    def test_hidden_choice_requires_a_unique_gold_frame(self):
        from src.strategy.auto_party_assembler import AutoPartyAssembler
        gold, bronze = [dict(svt=dict(rarity=r), flags=['hideSupport'], equips=[], releaseConditions=[])
                        for r in (5, 2)]
        quest = dict(isNpcOnly=True, restrictions=[], flags=[], supportServants=[bronze, gold])
        self.assertIs(interlude.required_npc(quest), gold)
        bronze['svt']['rarity'] = 4
        self.assertIsNone(interlude.required_npc(quest))
        with Image.open(Path(__file__).parent/'fixtures/hidden_guest_borders.webp') as cropped:
            stage = Image.new('RGB', (340, 875))
            stage.paste(cropped, (65, 280))
            self.assertTrue(AutoPartyAssembler.gold_guest_border(stage, 347))
            self.assertFalse(AutoPartyAssembler.gold_guest_border(stage, 647))

    def test_mixed_guest_list_uses_a_named_guest(self):
        guests = [dict(svt=dict(id=i,name=n,rarity=r),flags=f,equips=[],releaseConditions=[])
                  for i,n,r,f in [(102900,'亚瑟',5,['hideSupport']),(501200,'尼托克丽丝',4,[]),(201300,'阿拉什',1,[])]]
        quest = dict(isNpcOnly=True,restrictions=[],flags=[],supportServants=guests)
        self.assertIs(interlude.required_npc(quest), guests[1])

    def test_quartz_reward_with_faded_title_requires_the_reward_in_its_panel(self):
        prompt = word('请点击游戏界面', 960, 972)
        reward = word('获得 圣晶石 × 2！', 964, 789)
        self.assertEqual(interlude.narrative_action(view(reward, prompt)), ('reward', (960, 972)))
        self.assertIsNone(interlude.narrative_action(view(reward, prompt), allow_reward=False))
        self.assertIsNone(interlude.narrative_action(view(word('获得圣晶石×2!', 500, 100), prompt)))

    def test_reinforcements_require_expected_turn_and_all_health_bars(self):
        steps = [{'turn':1,'wave':1,'enemies':[{'hp':123442}]},
                 {'turn':2,'wave':1,'enemies':[{'hp':37414},{'hp':260046}]}]
        bars = [word('37,414',680,78),word('260,046',1040,78)]
        interlude.verify_reinforcements(steps,2,1,2,bars)
        for evidence in (bars[:1], bars[1:], []):
            with self.assertRaises(ValueError):
                interlude.verify_reinforcements(steps,2,1,2,evidence)

    def test_random_field_kill_accepts_only_a_proven_remaining_pair(self):
        hp = [52076, 81703, 106915]
        step = dict(wave=1, enemies=[dict(hp=v) for v in hp[:2]],
                    enemy_hp_variants=[[hp[0],hp[1]], [hp[0],hp[2]], [hp[1],hp[2]]])
        for remaining in step['enemy_hp_variants']:
            ocr = [word(f'{v:,}', x, 78) for v,x in zip(remaining, [685, 1035])]
            interlude.verify_reinforcements([step],1,1,1,ocr)
            for wrong in (ocr[:1], ocr + [word('49,276', 285, 78)], [ocr[0],word('49,276', 1035, 78)]):
                with self.assertRaisesRegex(ValueError,'增援敌人'):
                    interlude.verify_reinforcements([step],1,1,1,wrong)

    def test_opening_sniper_damage_applies_only_to_front_target(self):
        steps = [dict(wave=1, enemies=[dict(hp=200838), dict(hp=27285), dict(hp=26412)],
                      opening_shot_damage=[2700, 3300])]
        def bars(a, b, c):
            return [word(f'{hp:,}', x, 78) for hp,x in zip((a,b,c),(1000,630,260))]
        for a in (200838, 198138, 198096, 197538):
            interlude.verify_reinforcements(steps, 1, 1, 1, bars(a,27285,26412))
        for evidence in (bars(198139,27285,26412), bars(197537,27285,26412),
                         bars(198096,26412,27285), bars(200838,24543,26412)):
            with self.assertRaisesRegex(ValueError, '未从实机血条核对'):
                interlude.verify_reinforcements(steps, 1, 1, 1, evidence)

    def test_mixed_wave_allows_extra_damage_only_on_surviving_boss(self):
        step = dict(wave=1,enemies=[dict(hp=119174),dict(hp=12699),dict(hp=13087)])
        def verify(a,b,c):
            bars = [word(str(hp),x,78) for hp,x in zip((a,b,c),(1000,630,260))]
            interlude.verify_reinforcements([step],1,1,1,bars,first_hp_is_upper_bound=True)
        verify(96125,12699,13087)
        for hp in [(234872,12699,13087),(0,12699,13087),(96125,13087,12699)]:
            with self.assertRaises(ValueError):
                verify(*hp)

    def test_shift_hp_order_and_live_turn_match(self):
        quest = {'stages': [{'enemies': [
            {'npcId': 4, 'deck': 'shift', 'hp': 419250},
            {'npcId': 3, 'deck': 'enemy', 'hp': 181675, 'enemyScript': {'shift': [4]}},
        ]}]}
        bars = interlude.gauge_hit_points(quest)
        self.assertEqual(bars, [181675, 419250])
        hp = [word('419,250', 385, 100)]
        interlude.verify_gauge_turn(bars, 2, 1, 2, hp)
        for wave, turn, evidence in ((2, 2, hp), (1, 1, hp), (1, 2, [])):
            with self.subTest(wave=wave, turn=turn), self.assertRaises(ValueError):
                interlude.verify_gauge_turn(bars, 2, wave, turn, evidence)

    def test_opening_curse_hp_must_match_the_selected_card_colors(self):
        gauges = [227163, 245030]
        choices = {'1+1': [243530, 245030], '3+2': [245030]}
        hp = [word('243,530', 985, 80)]
        interlude.verify_gauge_turn(gauges, 2, 1, 2, hp, followup_hp=choices, card_colors=('Arts', 'Arts'))
        for colors in [(), ('Quick', 'Buster')]:
            with self.assertRaises(ValueError):
                interlude.verify_gauge_turn(gauges, 2, 1, 2, hp, followup_hp=choices, card_colors=colors)

    def test_black_transition_has_ocr_evidence_for_interlude(self):
        frame = Image.new('RGB', (1920, 1080), 'black')
        screen, _, details = rank_up.ScreenDetector.detect(frame)
        self.assertEqual(screen, GameScreen.LOADING)
        self.assertIsNone(interlude.narrative_action(details))

    def test_single_boss_local_hp_read_must_match_the_entire_bar(self):
        frame = Image.new('RGB', (1920, 1080))
        with patch.object(rank_up.ScreenDetector, 'get_ocr') as get_ocr:
            recognize = get_ocr.return_value.text_recognizer
            recognize.return_value = ([('315,483', .82)], None)
            interlude.verify_gauge_turn([315483], 1, 1, 1, [], image=frame)
            for reading in [('315,48', .95), ('315,483', .61), ('31.5483', .95)]:
                recognize.return_value = ([reading], None)
                with self.assertRaisesRegex(ValueError, '未从敌方血条核对'):
                    interlude.verify_gauge_turn([315483], 1, 1, 1, [], image=frame)

    def test_boss_in_rightmost_hud_slot(self):
        frame = Image.new('RGB', (1920, 1080))
        frame.paste('white', (918, 56, 1098, 103))
        with patch.object(rank_up.ScreenDetector, 'get_ocr') as get_ocr:
            recognize = get_ocr.return_value.text_recognizer
            recognize.side_effect = lambda crop: ([('299.962', .79)] if crop.min() == 255 else [], None)
            interlude.verify_gauge_turn([299962], 1, 1, 1, [], image=frame)

    def test_scope_and_all_wars(self):
        self.assertEqual(FirstClearOptions(war_ids=[1003]).war_ids, [1003])
        with self.assertRaises(ValueError):
            FirstClearOptions(war_ids=[1001,1003])
        cards=interlude.public_cards({'one':entry(), 'two':{**entry(), 'id':124, 'war_id':1003}})
        self.assertEqual([x['game_id'] for x in cards], [123,124])

    def test_branch_not_silently_accepted(self):
        for change in (dict(flags=['branch']),dict(phases=[2]),dict(consume_type='apAndItem')):
            self.assertFalse(interlude.supported({**entry(), **change}))

    def test_constantine_story_route_shares_the_main_list_card(self):
        main = {**entry(), 'name': '致不灭之物', 'id': 91404701, 'phases': [1, 2, 3], 'phase': 3}
        route = {**main, 'id': 91404791, 'flags': ['branch'], 'phases': [2], 'phase': 2}
        bindings = {'main': main, 'route': route}
        cards = interlude.public_cards(bindings)
        self.assertEqual([(c['game_id'], c['supported']) for c in cards], [(main['id'], True)])
        with patch('src.strategy.quest_catalog.quest_bindings', return_value=bindings):
            self.assertNotIn(main['name'], rank_up._duplicate_titles.__wrapped__('constantine'))

    def test_kama_second_interlude_lists_only_the_parent_of_the_final_phase_routes(self):
        main = {**entry(), 'name': '爱神大人不工作', 'id': 91603702, 'phases': [1, 2, 3], 'phase': 3}
        bindings = {
            'main': main,
            'branch_91': {**main, 'id': 91603791, 'flags': ['branch'], 'phases': [3]},
            'branch_92': {**main, 'id': 91603792, 'flags': ['branch'], 'phases': [3]},
        }
        self.assertEqual([card['game_id'] for card in interlude.public_cards(bindings)], [91603702])
        with patch('src.strategy.quest_catalog.quest_bindings', return_value=bindings):
            self.assertNotIn(main['name'], rank_up._duplicate_titles.__wrapped__('kama'))

    def test_constantine_branch_notice_then_party_notice(self):
        engine = Mock()
        engine.is_cancelled.return_value = False
        engine.first_clear_observation_dir = None
        engine._last_screen_image = Image.new('RGB', (1920, 1080))
        engine.ctrl.screencap.return_value = engine._last_screen_image
        question = word('是否开始关卡？', 950, 550)
        branch = view(word('本关卡的战斗内容会随着', 950, 380),
                      word('对话时的剧情选择而发生变化。', 950, 445), question)
        party = view(word('将在战斗前进行编队。', 950, 445), question)
        engine.get_current_screen.side_effect = [(GameScreen.CHALDEA_GATE, details)
                                                for details in (branch, branch, party)]
        observed_card = observed(2)
        with patch.object(rank_up, 'find_card'), patch.object(rank_up, '_entry_y', return_value=276), \
             patch.object(rank_up, 'progress', return_value=observed_card), \
             patch.object(rank_up.ScreenDetector, 'run_ocr', return_value=[]), \
             patch.object(rank_up.ScreenDetector, 'get_ocr') as ocr, patch.object(rank_up.time, 'sleep'):
            ocr.return_value.text_recognizer.side_effect = [([(label, .99)], 0)
                                                            for label in ('取消', '开始', '取消', '开始')]
            result = rank_up.inspect(engine, {**entry(), 'id': 91404701}, enter_phase=2, expected_cost=0)
        self.assertEqual(result, observed_card)
        self.assertEqual(engine.ctrl.click.call_args_list, [
            call(1460, 276, delay_after=1.5), call(1259, 845, delay_after=1), call(1259, 845, delay_after=1)])

    def test_constantine_stealth_choice_requires_both_labels(self):
        route = (91404701, 2)
        stealth = word('悄悄隐匿潜入。', 947, 320)
        assault = word('堂堂正正突击。', 947, 507)
        self.assertEqual(interlude.narrative_action(view(assault, stealth), route=route), ('story', (947, 320)))
        with self.assertRaisesRegex(ValueError, '未读全'):
            interlude.narrative_action(view(assault), route=route)

    def test_navigation_reads_current_screen_before_gate_entry(self):
        engine=Mock();engine.is_cancelled.return_value=False
        engine.get_current_screen.side_effect=[
            (GameScreen.MAIN_MENU, view(word('迦勒底之门',1300,600))),
            (GameScreen.CHALDEA_GATE,view(word('迦勒底之门',1700,50),word('幕间物语',1300,800))),
            (GameScreen.CHALDEA_GATE,view(word('幕间物语',1700,50),word('关闭',150,60)))]
        rank_up.open_list(engine, '幕间物语')
        self.assertEqual([call.args[:2] for call in engine.ctrl.click.call_args_list],[(1300,600),(1300,800)])

    def test_navigation_preserves_battle(self):
        engine=Mock();engine.is_cancelled.return_value=False
        engine.get_current_screen.return_value=GameScreen.BATTLE_COMBAT,view()
        with self.assertRaises(ValueError): rank_up.open_list(engine,'幕间物语')
        engine.ctrl.click.assert_not_called()

    def test_story_requires_explicit_noncombat_data(self):
        data=Mock()
        quest=dict(flags=['noBattle'],restrictions=[],isNpcOnly=False,stages=[],className=[],scripts=[{'scriptId':'1'}])
        data.get.return_value=quest
        self.assertTrue(interlude.phase_is_story(entry(),1,data))
        data.get.return_value={**quest,'stages':[{'enemies':[{'hp':100}]}]}
        self.assertFalse(interlude.phase_is_story(entry(),1,data))
        for change in (dict(flags=[]),dict(stages=[{'enemies':[]}]),dict(scripts=[]),dict(className=['saber']),dict(isNpcOnly=True)):
            data.get.return_value={**quest,**change}
            with self.assertRaises(ValueError): interlude.phase_is_story(entry(),1,data)

    def test_story_uses_matching_phase_script_when_quest_shares_battle_classes(self):
        scripts = [{'scriptId':'9170230210'}]
        quest = dict(flags=['noBattle'], restrictions=[], isNpcOnly=False, stages=[],
                     className=['assassin','saber'], scripts=scripts,
                     phaseScripts=[{'phase':1,'scripts':scripts}, {'phase':2,'scripts':[{'scriptId':'9170230220'}]}])
        data = Mock()
        data.get.return_value = quest
        route = {**entry(), 'id':91702302}
        self.assertTrue(interlude.phase_is_story(route,1,data))
        data.get.return_value = {**quest,'phaseScripts':quest['phaseScripts'][1:]}
        with self.assertRaisesRegex(ValueError,'未确认纯剧情'):
            interlude.phase_is_story(route,1,data)

    def test_missing_cn_enemies_uses_jp_battle(self):
        data = Mock()
        data.get.side_effect = [
            {'stages': [{'enemies': []}]},
            {'stages': [{'enemies': [{'hp': 100}]}]},
        ]
        self.assertIs(interlude.phase_is_story(entry(), 1, data), False)
        self.assertEqual(data.get.call_args_list, [call('CN', 'quest', 123, 1), call('JP', 'quest', 123, 1)])

    def test_jp_fallback_rejects_special_party(self):
        for restriction in ({'restrictions': [{'id': 1}]}, {'isNpcOnly': True}):
            with self.subTest(restriction=restriction):
                data = Mock()
                data.get.side_effect = [{'stages': [{'enemies': []}]}, restriction]
                with self.assertRaisesRegex(interlude.SkippableQuestError, '^幕间阶段存在特殊编队限制，需要专用模拟方案$'):
                    interlude.phase_is_story(entry(), 1, data)

    def test_individual_exclusions_match_both_rule_and_servant(self):
        for rule_id, sid in [(91000031, 403200), (91000145, 404300)]:
            rule = dict(id=rule_id, type='individuality', rangeType='notEqual', targetVals=[sid], targetVals2=[])
            quest = {'restrictions': [{'restriction': rule}]}
            self.assertEqual(interlude.excluded_servant(quest), sid)
            interlude._check_party_rules(quest, {})
            with self.assertRaises(interlude.SkippableQuestError):
                interlude._check_party_rules(quest, {sid})
            rule['targetVals'] = [123]
            self.assertIsNone(interlude.excluded_servant(quest))

    def test_shuten_ordinary_support_and_bodyguard_buffs(self):
        from src.strategy.laplace import LaplaceError, PublicData, check_guest_ai, verify_shuten_friend
        data = PublicData()
        for phase, node, skill, boss, fields in [
                (1, 803575, 964736, 800943, [[803395], [803385, 803395]]),
                (3, 803585, 964737, 800944, [[803385, 803405, 803415]])]:
            for region in ('CN', 'JP'):
                q = data.get(region, 'quest', 91602102, phase)
                interlude._check_party_rules(q, {602100})
                self.assertIsNone(interlude.required_npc(q))
                self.assertEqual(interlude.excluded_servant(q), 602100)
                q['restrictions'][0]['restriction']['targetVals'] = [600500]
                with self.assertRaisesRegex(ValueError, '酒吞幕间'):
                    interlude._check_party_rules(q, {602100})
            q = data.get('JP', 'quest', 91602102, phase)
            self.assertEqual(check_guest_ai(q, None), [skill])
            steps = [dict(wave=i, turn=i) for i in range(1, len(fields)+1)]
            trace = [dict(type='shuten_field', wave=i, turn=i, field_id=f, marked_slots=[], timing='field:turnStart')
                     for i, group in enumerate(fields, 1) for f in group]
            start = dict(wave=len(fields), turn=len(fields)-1, node=f'{node}:1', timing='wave_start', skill_id=skill)
            players = [dict(side='player', slot=i, buffs=[]) for i in range(1, 5)]
            guard = dict(side='enemy', slot=3, buffs=[[126, 200, -1, -1], [144, 200, -1, -1]])
            trace.extend([dict(start, type='skill', activated=True),
                          dict(start, type='shuten_effect', source_slot=1, source_npc=boss,
                               participants=players+[dict(side='enemy', slot=1, buffs=[]), guard])])
            team = [dict(party_slot=i) for i in range(1, 5)]
            verify_shuten_friend(phase, team, steps, trace)
            trace[0]['marked_slots'] = [3]
            with self.assertRaisesRegex(LaplaceError, '剧情场地'):
                verify_shuten_friend(phase, team, steps, trace)
            trace[0]['marked_slots'] = []
            players[-1]['buffs'], guard['buffs'] = guard['buffs'], []
            with self.assertRaisesRegex(LaplaceError, '枪阶随从'):
                verify_shuten_friend(phase, team, steps, trace)
        story = data.get('CN', 'quest', 91602102, 2)
        self.assertIn('noBattle', story['flags'])
        self.assertEqual(story['stages'], [])

    def test_jack_dream_excludes_deployment_even_if_jack_is_owned(self):
        from src.strategy.laplace import PublicData, verify_jack_dream_opening, LaplaceError
        data = PublicData()
        for phase in (1,2):
            for region in ('CN','JP'):
                q = data.get(region,'quest',91600502,phase)
                self.assertEqual(interlude.excluded_servant(q),600500)
                interlude._check_party_rules(q,{600500})
                q['restrictions'][0]['restriction']['targetVals'] = [900200]
                with self.assertRaisesRegex(ValueError,'杰克禁用规则已变化'):
                    interlude._check_party_rules(q,{600500})
        for phase,hp in ((2,[198685,198685,202469]),(3,[406147])):
            step = dict(turn=1,wave=1,cleared=True,attack_mode='np',enemies=[{'hp':n} for n in hp],
                        damage=[{'hp':n,'damage':n} for n in hp])
            verify_jack_dream_opening(phase,[step])
            for changed in (dict(cleared=False),dict(turn=2),dict(damage=step['damage'][:-1])):
                with self.assertRaises(LaplaceError):
                    verify_jack_dream_opening(phase,[{**step,**changed}])
            step['damage'][0]['damage'] -= 1
            with self.assertRaises(LaplaceError):
                verify_jack_dream_opening(phase,[step])

    def test_jp_fallback_requires_enemies_in_every_stage(self):
        for stages in ([], [{'enemies': [{'hp': 100}]}, {'enemies': []}]):
            with self.subTest(stages=stages):
                data = Mock()
                data.get.side_effect = [{'stages': [{'enemies': []}]}, {'stages': stages}]
                with self.assertRaisesRegex(ValueError, '^幕间战斗敌方数据不完整$'):
                    interlude.phase_is_story(entry(), 1, data)

    def test_story_buttons_are_read_from_frame(self):
        self.assertEqual(interlude.narrative_action(view(word('跳过',1800,70),word('自动',1500,70))),('story',(1800,70)))
        self.assertEqual(interlude.narrative_action(view(word('是否跳过剧情',900,450),word('确定',1250,800))),('story',(1250,800)))
        self.assertIsNone(interlude.narrative_action(view(word('跳过',1800,70))))
        with self.assertRaises(ValueError):
            interlude.narrative_action(view(word('是否跳过剧情',900,450)))

    def test_clear_banner_is_not_consumed_before_battle_counting(self):
        details=view(word('QUEST CLEAR',900,400),word('下一步',1600,950))
        self.assertIsNone(interlude.narrative_action(details,allow_reward=False))
        self.assertEqual(interlude.narrative_action(details),('reward',(1600,950)))

    def test_bond_level_profile_unlock_is_not_an_interlude_completion_receipt(self):
        details = view(word('从者的资料已更新', 1150, 660), word('从者币×5获得', 1320, 820),
                       word('请点击游戏界面', 960, 966))
        self.assertIsNone(interlude.narrative_action(details))

    def test_list_scan_is_top_first_and_unknown_bright_card_stops(self):
        from tests.test_rank_up import RankUpTests
        helper=RankUpTests()
        page,ocr=helper.card_page([(250,True,'战斗的理由'),(535,True,'另一幕间')])
        header=[word('幕间物语',1700,50),word('关闭',150,60)]
        engine=Mock();engine.is_cancelled.return_value=False
        engine.ctrl.screencap.return_value=page
        cards=interlude.public_cards({'q':entry()})
        with patch.object(rank_up,'open_list') as nav, patch.object(rank_up.time,'sleep'), \
             patch.object(rank_up.ScreenDetector,'detect',return_value=(GameScreen.CHALDEA_GATE,.99,view(*(header+ocr)))):
            self.assertEqual(interlude.top_open_card(engine,cards)['game_id'],123)
            nav.assert_called_once_with(engine,'幕间物语')
            with self.assertRaises(ValueError):
                interlude.top_open_card(engine,[])

    def test_final_card_must_disappear_twice(self):
        with patch.object(rank_up,'top_open_card',return_value=None) as scan:
            self.assertTrue(interlude.verify_after(Mock(),entry(),2,[])['completed'])
            self.assertEqual(scan.call_count,2)
        with patch.object(rank_up,'top_open_card',side_effect=[None,dict(game_id=123)]):
            with self.assertRaises(ValueError): interlude.verify_after(Mock(),entry(),2,[])

    def test_intermediate_phase_must_advance_exactly(self):
        with patch.object(rank_up,'inspect',return_value=observed(1)):
            with self.assertRaises(ValueError): interlude.verify_after(Mock(),entry(),1,[])

    def test_pure_story_cannot_enter_combat(self):
        engine=Mock();engine.is_cancelled.return_value=False
        engine.get_current_screen.return_value=GameScreen.SUPPORT_SELECT,view()
        with patch.object(rank_up,'inspect'):
            with self.assertRaisesRegex(ValueError,'不一致'):
                interlude.run_story(engine,entry(),SimpleNamespace(phase=1,ap_per_run=0))
        engine.ctrl.click.assert_not_called()

    def test_list_return_without_story_does_not_count(self):
        engine=Mock();engine.is_cancelled.return_value=False
        engine.get_current_screen.return_value=GameScreen.CHALDEA_GATE,view(word('幕间物语',1700,50),word('关闭',150,60))
        with patch.object(rank_up,'inspect'):
            with self.assertRaisesRegex(ValueError,'不能记录'):
                interlude.run_story(engine,entry(),SimpleNamespace(phase=1,ap_per_run=0))

    def test_story_then_battle_accounting_without_account_unlock_records(self):
        with tempfile.TemporaryDirectory() as temp:
            engine=Mock(current_recommendation=None,last_quest_clears=0)
            engine.is_cancelled.return_value=False
            parser=SimpleNamespace(servants={},quest_records_complete=False,quest_records={})
            devices=Mock(adb_path='adb');devices.select_device.return_value=SimpleNamespace(serial='explicit')
            runner=FirstClearRunner(parser,devices,report_root=Path(temp)/'runs',progress_root=Path(temp)/'progress')
            cards=interlude.public_cards({'q':entry()})
            def story(*args): engine.last_quest_started=True
            def battle(*args,**kwargs):
                engine.last_quest_clears=1;engine.last_quest_started=True
                return True
            engine.run_quest.side_effect=battle
            prefix='src.workflows.first_clear_runner.'
            with patch(prefix+'FGOController'),patch(prefix+'SmartEngine',return_value=engine), \
                 patch(prefix+'quest_bindings',return_value={'q':entry()}),patch(prefix+'quest_binding',return_value=entry()), \
                 patch(prefix+'inspect_free_quest',return_value=observed(1)), \
                 patch.object(interlude,'top_open_card',return_value=cards[0]), \
                 patch.object(interlude,'phase_is_story',side_effect=[True,False]), \
                 patch.object(interlude,'run_story',side_effect=story) as narrative, \
                 patch.object(interlude,'verify_after',side_effect=[observed(2),observed(None)]):
                result=runner.run(FirstClearOptions(war_ids=[1003],max_quests=1),device_serial='explicit')
            self.assertTrue(result.success,result.error)
            self.assertEqual((result.confirmed_quests,result.confirmed_phases,result.confirmed_clears),(1,2,1))
            narrative.assert_called_once();engine.run_quest.assert_called_once()
            self.assertEqual(engine.run_quest.call_args.args[0].kind,'friendship')

    def test_branch_and_skipped_cards_are_bypassed_while_unknown_still_blocks(self):
        from tests.test_rank_up import RankUpTests
        helper = RankUpTests()
        branch = {**entry(), 'id': 991, 'name': '没有质量，没有形体，但存在之物', 'flags': ['branch']}
        main_peer = {**entry(), 'id': 990, 'name': '没有质量，没有形体，但存在之物', 'phases': [1, 2, 3], 'phase': 3}
        single_branch = {**entry(), 'id': 992, 'name': '单分支幕间', 'flags': ['branch']}
        restricted = {**entry(), 'id': 993, 'name': '限制幕间'}
        playable = {**entry(), 'id': 994, 'name': '可推幕间'}
        bindings = {
            'b1': main_peer, 'b2': branch,
            'sb': single_branch, 'r': restricted, 'ok': playable,
        }
        cards = interlude.public_cards(bindings)
        page1 = helper.card_page([
            (250, True, '没有质量，没有形体，但存在之物'),
            (535, True, '单分支幕间'),
        ])
        page2 = helper.card_page([
            (250, True, '限制幕间'),
            (535, True, '可推幕间'),
        ])
        header = [word('幕间物语', 1700, 50), word('关闭', 150, 60)]
        engine = Mock(); engine.is_cancelled.return_value = False
        engine.ctrl.screencap.side_effect = [page1[0], page1[0], page1[0], page2[0], page2[0]]
        results = [
            (GameScreen.CHALDEA_GATE, .99, view(*(header + page1[1]))),
            (GameScreen.CHALDEA_GATE, .99, view(*(header + page1[1]))),
            (GameScreen.CHALDEA_GATE, .99, view(*(header + page1[1]))),
            (GameScreen.CHALDEA_GATE, .99, view(*(header + page2[1]))),
            (GameScreen.CHALDEA_GATE, .99, view(*(header + page2[1]))),
        ]
        with patch.object(rank_up, 'open_list'), \
             patch.object(rank_up.ScreenDetector, 'detect', side_effect=results), \
             patch.object(rank_up.time, 'sleep'):
            chosen = interlude.top_open_card(engine, cards, skip_ids={993})
        self.assertEqual(chosen['game_id'], 994)

        # 如果列表中剩余的亮卡全都是跳过的卡片且已经到底，则正常返回 None。
        bottom_locked = helper.card_page([(250, False, '牵绊Lv.5后开放')])
        engine2 = Mock(); engine2.is_cancelled.return_value = False
        engine2.ctrl.screencap.side_effect = [page2[0]] * 3 + [bottom_locked[0]] * 3
        results2 = (
            [(GameScreen.CHALDEA_GATE, .99, view(*(header + page2[1])))] * 3
            + [(GameScreen.CHALDEA_GATE, .99, view(*(header + bottom_locked[1])))] * 3
        )
        with patch.object(rank_up, 'open_list'), \
             patch.object(rank_up.ScreenDetector, 'detect', side_effect=results2), \
             patch.object(rank_up.time, 'sleep'), \
             patch.object(rank_up, '_thumb_bounds', side_effect=[(147, 300)] * 3 + [(700, 900)] * 3):
            self.assertIsNone(interlude.top_open_card(engine2, cards, skip_ids={993, 994}))

    def test_unlimited_run_stops_at_first_unsupported_open_interlude(self):
        restricted = {**entry(), 'id': 91600502, 'name': '浅眠梦幻曲', 'phases': [1, 2, 3], 'phase': 1}
        cards = interlude.public_cards({'jack': restricted})
        observation = dict(quest_id=91600502, next_phase=1, completed=False,
                           completed_phases=0, card_ap=0, available_ap=50)
        parser = SimpleNamespace(servants={}, quest_records_complete=False, quest_records={})
        devices = Mock(adb_path='adb')
        devices.select_device.return_value = SimpleNamespace(serial='explicit')
        engine = Mock(current_recommendation=None, last_quest_started=False)
        prefix = 'src.workflows.first_clear_runner.'
        with tempfile.TemporaryDirectory() as temp, \
                patch(prefix + 'FGOController'), patch(prefix + 'SmartEngine', return_value=engine), \
                patch(prefix + 'quest_bindings', return_value={'jack': restricted}), \
                patch(prefix + 'quest_binding', return_value=restricted), \
                patch(prefix + 'inspect_free_quest', return_value=observation), \
                patch.object(rank_up, 'top_open_card', return_value=cards[0]) as scan, \
                patch.object(interlude, 'phase_is_story', side_effect=interlude.SkippableQuestError('未适配编队')):
            runner = FirstClearRunner(parser, devices, report_root=Path(temp)/'runs', progress_root=Path(temp)/'progress')
            result = runner.run(FirstClearOptions(war_ids=[1003], max_quests=None), device_serial='explicit')
        scan.assert_called_once_with(engine, cards, label=interlude.LABEL, skip_ids=(), skip_unsupported=False)
        self.assertEqual(result.status, 'failed')
        self.assertIn('【浅眠梦幻曲】第 1 阶段需要接管：未适配编队', result.error)
        self.assertEqual((result.confirmed_quests, result.confirmed_phases), (0, 0))
        engine.run_quest.assert_not_called()

    def test_runner_skips_restricted_interlude_and_continues_to_next(self):
        restricted = {**entry(), 'id': 201, 'name': '限制幕间', 'phases': [1], 'phase': 1}
        playable = {**entry(), 'id': 202, 'name': '可推幕间', 'phases': [1], 'phase': 1}
        bindings = {'q1': restricted, 'q2': playable}
        cards = interlude.public_cards(bindings)
        seen_skips = []

        def fake_top(engine, entries, *, skip_ids=()):
            seen_skips.append(set(skip_ids))
            for c in cards:
                if c['game_id'] not in skip_ids:
                    return c
            return None

        def fake_phase_story(item, phase, data, *, owned_ids):
            if item['id'] == 201:
                raise interlude.SkippableQuestError('幕间阶段存在特殊编队限制，需要专用模拟方案')
            return True

        with tempfile.TemporaryDirectory() as temp:
            engine = Mock(current_recommendation=None, last_quest_clears=0, last_quest_started=False)
            engine.is_cancelled.return_value = False
            parser = SimpleNamespace(servants={}, quest_records_complete=False, quest_records={})
            devices = Mock(adb_path='adb')
            devices.select_device.return_value = SimpleNamespace(serial='explicit')
            runner = FirstClearRunner(parser, devices, report_root=Path(temp)/'runs', progress_root=Path(temp)/'progress')
            prefix = 'src.workflows.first_clear_runner.'
            with patch(prefix + 'FGOController'), \
                 patch(prefix + 'SmartEngine', return_value=engine), \
                 patch(prefix + 'quest_bindings', return_value=bindings), \
                 patch(prefix + 'quest_binding', side_effect=lambda k: bindings[k]), \
                 patch(prefix + 'inspect_free_quest', side_effect=[
                     dict(quest_id=201, next_phase=1, completed=False, completed_phases=0, card_ap=10, available_ap=50),
                     dict(quest_id=202, next_phase=1, completed=False, completed_phases=0, card_ap=10, available_ap=50),
                 ]), \
                 patch.object(interlude, 'top_open_card', side_effect=fake_top), \
                 patch.object(interlude, 'phase_is_story', side_effect=fake_phase_story), \
                 patch.object(interlude, 'run_story', side_effect=lambda *_: setattr(engine, 'last_quest_started', True)), \
                 patch.object(interlude, 'verify_after', return_value=dict(quest_id=202, next_phase=None, completed=True, completed_phases=1)):
                result = runner.run(FirstClearOptions(war_ids=[1003], max_quests=1), device_serial='explicit')
        self.assertTrue(result.success, result.error)
        self.assertEqual(seen_skips, [set(), {201}])
        self.assertEqual([s['status'] for s in result.stations], ['skipped', 'completed'])
        self.assertIn('特殊编队限制', result.stations[0]['skip_reason'])
        self.assertEqual((result.confirmed_quests, result.confirmed_phases), (1, 1))
        engine.run_quest.assert_not_called()


if __name__=='__main__': unittest.main()
