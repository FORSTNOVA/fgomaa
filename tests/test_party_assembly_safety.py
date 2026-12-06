import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch

import numpy as np
from PIL import Image, ImageDraw

from src.core.controller import FGOController
from src.parser.chaldea_parser import ChaldeaParser
from src.strategy.auto_party_assembler import AutoPartyAssembler, deployment_slots, to_stage_image
from src.strategy.auto_team_builder import AutoTeamBuilder
from src.strategy.screen_detector import GameScreen, ScreenDetector
from src.strategy.smart_engine import SmartEngine


class TestRestrictedGuestTransition(unittest.TestCase):
    @staticmethod
    def token(x, y, text):
        return ([(x - 10, y - 8), (x + 10, y - 8), (x + 10, y + 8), (x - 10, y + 8)], text, .95)

    def setUp(self):
        t = self.token
        run_folder = tempfile.TemporaryDirectory()
        self.addCleanup(run_folder.cleanup)
        self.observations = Path(run_folder.name) / 'observations'
        self.guest = dict(name='多布雷尼亚·尼基季奇', lv=70, hp=9551, atk=8758,
                          restriction_text='请将尼基季奇设置为首发队员。')
        slot1 = [t(200, 530, '编队限制'), t(240, 289, '+助战'), t(115, 811, '70级'),
                 t(250, 842, '9,551'), t(250, 878, '8.758')]
        confirm = [t(1712, 59, '队伍确认'), t(1750, 1002, '开始任务'), t(332, 988, '变更')]
        editor = [t(1712, 59, '配置变更'), t(1750, 1002, '决定')]
        third, fifth = t(820, 289, '+助战'), t(1420, 289, '+助战')
        self.support = [t(1732, 50, '助战选择')]
        self.party3, self.party5 = confirm + slot1 + [third], confirm + slot1 + [fifth]
        self.edit3, self.edit5 = editor + slot1 + [third], editor + slot1 + [fifth]
        self.popup = [t(960, 140, '编制限制'), t(960, 373, '请将尼基季奇设置为首发队员。'),
                      t(960, 900, '关闭')]
        self.ctrl = MagicMock(cancel_event=None)
        self.ctrl.screencap.return_value = Image.new('RGB', (1920, 1080))

    def select(self, readings):
        rec = SimpleNamespace(laplace={'npc_support': self.guest})
        first_row = [self.token(75, 125, '从者'), self.token(360, 125, '瑟坦特')]
        with patch.object(ScreenDetector, 'run_ocr', side_effect=[self.support, first_row, *readings]), patch('time.sleep'):
            return AutoPartyAssembler().select_event_guests(self.ctrl, rec, None, self.observations)

    def test_kama_connecting_list_and_disconnect_after_single_save(self):
        fixture = Path(__file__).parent / 'fixtures'
        def labels(name, origin):
            with Image.open(fixture / (name + '.webp')) as part:
                return [([(x + origin[0], y + origin[1]) for x, y in box], text, score)
                        for box, text, score in ScreenDetector.run_ocr(part)]

        loading = self.support + labels('kama_support_connect', (1250, 975))
        self.assertIsNotNone(ScreenDetector.find_text_coordinate(loading, '连接中', (1200, 950, 1920, 1080)))
        row = labels('kama_support_loaded_row', (0, 0))
        name = ScreenDetector.find_text_coordinate(row, '斯卡哈')
        self.assertIsNotNone(name)
        disconnected = labels('kama_save_disconnect', (490, 345))
        screen, info = ScreenDetector.server_dialog(disconnected)
        self.assertEqual(screen, GameScreen.SERVER_RETRY)
        rec = SimpleNamespace(laplace={'npc_support': self.guest})
        sequence = [*([loading] * 7), self.support, row, self.edit5, *([self.edit5] * 14),
                    disconnected, [], self.party5]
        with patch.object(ScreenDetector, 'run_ocr', side_effect=sequence), patch('time.sleep'):
            self.assertTrue(AutoPartyAssembler().select_event_guests(self.ctrl, rec, None, self.observations))
        self.assertEqual([c.args for c in self.ctrl.click.call_args_list],
                         [(name[0] + 340, name[1] + 300), (1750, 1002), info['retry_coord']])

    def test_stuck_connecting_list_never_chooses_a_row(self):
        loading = self.support + [self.token(1456, 1036, '连接中.')]
        rec = SimpleNamespace(laplace={'npc_support': self.guest})
        with patch.object(ScreenDetector, 'run_ocr', return_value=loading), patch('time.sleep'), \
             self.assertRaisesRegex(ValueError, '连接等待超时'):
            AutoPartyAssembler().select_event_guests(self.ctrl, rec, None, self.observations)
        self.assertLessEqual(self.ctrl.screencap.call_count, 90)
        self.ctrl.click.assert_not_called()

    def test_last_capture_recognizes_the_real_setanta_row(self):
        stage = self.ctrl.screencap.return_value
        with Image.open(Path(__file__).parent/'fixtures/nikitich_support_first_row.png') as crop:
            stage.paste(crop, (340, 300))
        recognize = ScreenDetector.run_ocr
        delays = iter([True, True, True, True, False])
        after_click = iter([self.party5, self.party5])
        def read(img):
            if img.size == stage.size:
                return next(after_click) if self.ctrl.click.called else self.support
            return [] if next(delays) else recognize(img)
        rec = SimpleNamespace(laplace={'npc_support': self.guest})
        with patch.object(ScreenDetector, 'run_ocr', side_effect=read), patch('time.sleep'):
            self.assertTrue(AutoPartyAssembler().select_event_guests(self.ctrl, rec, None, self.observations))
        self.ctrl.click.assert_called_once()
        x, y = self.ctrl.click.call_args.args
        self.assertTrue(540 < x < 660 and 410 < y < 465)

    def test_skadi_restricted_slot_requires_same_slot_name_and_full_prompt(self):
        with Image.open(Path(__file__).parent/'fixtures/skadi_restricted_slot.png') as crop:
            labels = [([(x + 50, y + 400) for x, y in box], text, score)
                      for box, text, score in ScreenDetector.run_ocr(crop)]
        skadi = '斯卡哈·斯卡蒂'
        entry = AutoPartyAssembler.restricted_guest_entry
        point = entry(labels, skadi, skadi)
        self.assertTrue(185 < point[0] < 215 and 445 < point[1] < 480)
        self.assertIsNone(entry(labels + [self.token(800, 524, '库·丘林')], '库·丘林', '库·丘林'))
        self.assertIsNone(entry([row for row in labels if '选择编队' not in row[1]], skadi, skadi))
        rec = SimpleNamespace(laplace={'npc_support': {'name': skadi}, 'npc_support_only': False})
        self.assertEqual(deployment_slots(rec), {1:3, 2:2, 3:1, 4:4, 5:5, 6:6})

    def test_restricted_source_chooses_story_guest_then_moves_other_support(self):
        t = self.token
        self.guest.update(name='斯卡哈·斯卡蒂', lv=90, hp=14406, atk=10753,
                          restriction_text='限制对象从者不可作为候补队员出击')
        entry = [t(1712,59,'队伍确认'),t(200,464,'编队限制'),t(200,524,'斯卡哈·斯卡蒂'),t(200,584,'请从持有从者'),
                 t(200,615,'或者助战中'),t(192,644,'选择编队。')]
        dialog = [t(960,181,'选择编队来源'), t(954,456,'选择「斯卡哈：斯卡蒂」'),
                  t(679,700,'从持有从者中'),t(1241,719,'从助战中编队')]
        picker = [t(1732,50,'助战选择'),t(474,347,'客将从者'),t(665,436,'斯卡哈·斯卡蒂'),t(260,327,'等级90')]
        slot = [t(200,532,'编队限制'),t(248,293,'+助战'),t(115,811,'90级'),
                t(266,844,'14,406'),t(266,876,'10,753')]
        edit = [t(1735,53,'队伍编制'),t(1750,1004,'决定')] + slot
        third, fifth = t(847,294,'+助战'), t(1420,294,'+助战')
        saved = [t(1712,59,'队伍确认'),t(1750,1002,'战斗开始'),fifth] + slot
        self.assertTrue(self.select([entry, dialog, picker, edit + [third], edit + [fifth], saved]))
        self.assertEqual([c.args for c in self.ctrl.click.call_args_list],
                         [(700,425),(200,464),(1241,719),(700,436),(1750,1004)])
        self.ctrl.swipe.assert_called_once_with(795, 460, 1420, 460, duration_ms=750)
        self.ctrl.reset_mock()
        dialog[1] = t(954,456,'选择「库·丘林」')
        with self.assertRaisesRegex(ValueError, '未确认指定从者'):
            self.select([entry, dialog])
        self.assertEqual([c.args for c in self.ctrl.click.call_args_list],[(700,425),(200,464)])

    def test_story_guest_row_checks_its_own_level(self):
        t = self.token
        img = self.ctrl.screencap.return_value
        with Image.open(Path(__file__).parent/'fixtures/skadi_restricted_level.png') as level:
            img.paste(level, (205,300))
        npc = {'name':'斯卡哈·斯卡蒂','lv':90}
        labels = [t(474,347,'客将从者'),t(665,436,npc['name']),t(260,626,'等级70')]
        self.assertEqual(AutoPartyAssembler.restricted_guest_row(img, labels, npc), (700,436))
        self.assertIsNone(AutoPartyAssembler.restricted_guest_row(img, labels, {**npc,'lv':70}))
        labels[1] = t(665,735,npc['name'])
        self.assertIsNone(AutoPartyAssembler.restricted_guest_row(img, labels, npc))

    def test_hassan_only_guest_uses_upright_level_on_the_matching_row(self):
        image = self.ctrl.screencap.return_value
        with Image.open(Path(__file__).parent/'fixtures/hassan_story_guest_row.webp') as card:
            image.paste(card, (70, 289))
        npc = {'id': 600300, 'class': 'assassin', 'name': '百貌哈桑', 'lv': 60}
        rec = SimpleNamespace(laplace={'npc_support': npc, 'npc_support_only': True})
        point = AutoPartyAssembler().select_support_on_support_screen(self.ctrl, rec)
        self.assertEqual(point[0], 700)
        self.assertTrue(425 <= point[1] <= 450)
        self.ctrl.screencap.assert_called_once_with(force_fresh=True, require_capture=True)

    def test_transformed_hyde_matches_the_quest_instance_and_class(self):
        from src.strategy.laplace import guest_support_profile
        guest = {'name': '海德', 'svt': {'id': 600710, 'name': '亨利·杰基尔＆海德', 'className': 'berserker'},
                 'lv': 60, 'hp': 7302, 'atk': 6425, 'npcSvtFollowerId': 100409,
                 'skills': {'skillLv1': 8, 'skillLv2': 6, 'skillLv3': 8},
                 'noblePhantasm': {'noblePhantasm': {'id': 600711, 'name': '隐秘的罪之游戏'},
                                   'noblePhantasmLv': 5}}
        quest = {'stages': [{'enemies': [{'deck': 'enemy', 'svt': {'id': 600700}},
                                         {'deck': 'transform', 'svt': {'id': 600710}}]}]}
        npc = guest_support_profile(guest, quest)
        self.assertEqual((npc['id'], npc['name'], npc['class']), (600710, '海德', 'berserker'))
        self.assertEqual(npc['transformed_np'], {'name': '隐秘的罪之游戏', 'level': 5})
        self.assertEqual(npc['skill_levels'], [8, 6, 8])
        image = self.ctrl.screencap.return_value
        with Image.open(Path(__file__).parent/'fixtures/hyde_guest.webp') as crop:
            image.paste(crop, (66, 145))
        labels = ScreenDetector.run_ocr(image)
        match = AutoPartyAssembler.restricted_guest_row
        self.assertEqual(match(image, labels, npc), (700, 437))
        for change in ({'name': '杰基尔'}, {'name': '德'}, {'class': 'assassin'}, {'class': 'caster'},
                       {'transformed_np': {'name': '隐秘的罪之游戏', 'level': 1}}):
            with self.subTest(change=change):
                self.assertIsNone(match(image, labels, {**npc, **change}))

        with Image.open(Path(__file__).parent/'fixtures/hyde_party_slot3.webp') as crop:
            party = Image.new('RGB', (1920, 1080))
            party.paste(crop, (654, 197))
        party_labels = ScreenDetector.run_ocr(party)
        verify = AutoPartyAssembler().verify_transformed_party_guest
        verify(party, party_labels, 3, npc)
        for change in ({'class': 'assassin'}, {'hp': 7303}, {'atk': 6426}, {'lv': 61},
                       {'skill_levels': [8, 8, 8]}, {'transformed_np': {'level': 1}}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, '第3号位'):
                verify(party, party_labels, 3, {**npc, **change})
        with self.assertRaisesRegex(ValueError, '助战标记'):
            verify(party, [r for r in party_labels if '助战' not in r[1]], 3, npc)

    def test_restricted_front_uses_simulated_roles_before_saving(self):
        rec = SimpleNamespace(laplace={'npc_support': self.guest}, slot1_dps='哈贝特洛特',
                              slot2_support='Archetype：Earth', party_servant_ids={1:404200, 2:2300500})
        parser = SimpleNamespace(servants={404200: SimpleNamespace(lv=80), 2300500: SimpleNamespace(lv=90)})
        t = self.token
        readings = [self.support, [t(75,125,'从者'), t(360,125,'库·丘林')], self.edit3,
                    self.edit5 + [t(500,456,'选择'),t(800,456,'选择')],
                    self.edit5 + [t(800,456,'选择')], self.edit5, self.party5]
        assembler = AutoPartyAssembler()
        with patch.object(ScreenDetector, 'run_ocr', side_effect=readings), patch('time.sleep'), \
             patch.object(assembler, 'select_servant_in_picker', return_value=True) as picker:
            self.assertTrue(assembler.select_event_guests(self.ctrl, rec, parser, self.observations))
        self.assertEqual(picker.call_args_list, [
            call(self.ctrl, svt_id=2300500, svt_name='Archetype：Earth', target_lv=90),
            call(self.ctrl, svt_id=404200, svt_name='哈贝特洛特', target_lv=80)])
        self.assertEqual([c.args for c in self.ctrl.click.call_args_list],
                         [(700,425),(500,340),(805,340),(1750,1002)])

    def test_unconfirmed_support_row_saves_last_checked_frame_without_clicking(self):
        frames = [Image.new('RGB', (1920, 1080), (i, 0, 0)) for i in range(5)]
        self.ctrl.screencap.side_effect = frames
        partial = [self.token(75, 125, '从者')]
        wrong_row = [self.token(75, 46, '客将从者'), self.token(285, 135, '瑟坦特')]
        rec = SimpleNamespace(laplace={'npc_support': self.guest})
        with patch('time.sleep'), patch.object(
                ScreenDetector, 'run_ocr', side_effect=[labels for row in [partial, wrong_row, [], partial, wrong_row] for labels in (self.support, row)]):
            with self.assertRaisesRegex(ValueError, '未确认首行从者名与标签') as error:
                AutoPartyAssembler().select_event_guests(self.ctrl, rec, None, self.observations)
            [saved] = self.observations.glob('support_row_*.png')
            self.assertIn(str(saved), str(error.exception))
            with Image.open(saved) as img:
                self.assertEqual(img.getpixel((0, 0)), (4, 0, 0))
        self.ctrl.click.assert_not_called()

    def test_missing_run_folder_fails_before_reading_or_clicking(self):
        missing = self.observations.parent / 'missing-run' / 'observations'
        rec = SimpleNamespace(laplace={'npc_support': self.guest})
        with self.assertRaises(FileNotFoundError) as error:
            AutoPartyAssembler().select_event_guests(self.ctrl, rec, None, missing)
        self.assertEqual(Path(error.exception.filename), missing)
        self.ctrl.screencap.assert_not_called()
        self.ctrl.click.assert_not_called()

    def test_np_caption_confirms_name_when_servant_caption_is_unreadable(self):
        rec = SimpleNamespace(laplace={'npc_support': self.guest})
        row = [self.token(258, 136, '瑟坦特'), self.token(72, 198, '宝具')]
        with patch('time.sleep'), patch.object(ScreenDetector, 'run_ocr', side_effect=[self.support, row, self.party5, self.party5]):
            self.assertTrue(AutoPartyAssembler().select_event_guests(self.ctrl, rec, None, self.observations))
        self.ctrl.click.assert_called_once_with(598, 436, delay_after=1.25)

    def test_late_dialog_drag_and_save_each_receive_one_input(self):
        # The failed live frame read the dimmed party text and only the first three characters of the dialog title.
        partial = self.party3 + [self.token(959, 141, '编制限')]
        readings = [partial, self.popup, self.party3, self.edit3, self.edit3, self.edit5,
                    self.edit5, self.party5]
        self.assertTrue(self.select(readings))
        self.ctrl.swipe.assert_called_once_with(795, 460, 1420, 460, duration_ms=750)
        self.assertEqual([item.args for item in self.ctrl.click.call_args_list],
                         [(700, 425), (960, 900), (332, 988), (1750, 1002)])

    def test_unconfirmed_move_never_saves_or_drags_again(self):
        with self.assertRaisesRegex(ValueError, '未确认调位生效'):
            self.select([self.popup, self.party3, self.edit3, *([self.edit3] * 8)])
        self.ctrl.swipe.assert_called_once()
        self.assertNotIn((1750, 1002), [item.args for item in self.ctrl.click.call_args_list])


    def test_saved_page_requires_the_restricted_guest_stats(self):
        wrong = [(box, '8.759' if word == '8.758' else word, score) for box, word, score in self.party5]
        with self.assertRaisesRegex(ValueError, '未确认返回出击页'):
            self.select([self.popup, self.party3, self.edit3, self.edit5, *([wrong] * 12)])
        self.assertEqual([item.args for item in self.ctrl.click.call_args_list].count((1750, 1002)), 1)


class TestMandricardoFrontNotice(unittest.TestCase):
    def setUp(self):
        self.assembler = AutoPartyAssembler()
        self.npc = dict(id=403900, lv=80, hp=10733, atk=7548)
        self.ctrl = MagicMock(cancel_event=None, screen_width=1920, screen_height=1080)
        folder = Path(__file__).parent/'fixtures'
        with Image.open(folder/'mandricardo_notice.webp') as im:
            self.notice = im.convert('RGB')
        with Image.open(folder/'mandricardo_third_slot.webp') as im:
            self.party = im.convert('RGB')
        self.ctrl.wait_for_still.return_value = self.party

    def test_exact_notice_then_visible_guest_or_already_closed(self):
        returned = self.assembler.confirm_inheritance_front(self.ctrl, self.notice, self.npc)
        self.assertIs(returned, self.party)
        self.ctrl.click.assert_called_once()
        x, y = self.ctrl.click.call_args.args
        self.assertTrue(940 < x < 980 and 885 < y < 920)
        self.assembler.confirm_inheritance_front(self.ctrl, self.party, self.npc)
        self.ctrl.click.assert_called_once()

    def test_partial_notice_and_wrong_guest_do_not_advance(self):
        partial = self.notice.copy()
        partial.paste((0,0,0), (515,321,1400,424))
        with self.assertRaisesRegex(ValueError, '未完整确认'):
            self.assembler.confirm_inheritance_front(self.ctrl, partial, self.npc)
        self.ctrl.click.assert_not_called()
        with self.assertRaisesRegex(ValueError, '第三位未核实'):
            self.assembler.verify_inheritance_guest(self.party, {**self.npc,'hp':10734})
        with patch.object(ScreenDetector, 'get_ocr') as ocr:
            ocr.return_value.text_recognizer.return_value = ([('第三', .9)], None)
            with self.assertRaisesRegex(ValueError, '需五项读数，实读1项'):
                self.assembler.verify_inheritance_guest(self.party, self.npc)


class TestExcludedPartyMember(unittest.TestCase):
    def setUp(self):
        self.rec = SimpleNamespace(laplace={'excluded_servant_id': 600500,
                                   'party_servant_ids': {1: 703600, 2: 504500, 3: 504500, 4: 2800100}},
                                   party_servant_ids={})
        self.log = MagicMock()
        self.assembler = AutoPartyAssembler(log_callback=self.log)

    def test_real_party_checks_both_unplanned_reserves(self):
        with Image.open(Path(__file__).parent/'fixtures/sieg70_party.png') as img:
            labels = ScreenDetector.run_ocr(img)
            with patch.object(self.assembler, 'verify_slot_has_servant', return_value=(True, .95)) as planned:
                self.assembler.verify_excluded_servant(img, labels, self.rec)
                planned.assert_not_called()
            log = self.log.call_args.args[0]
            self.assertIn('狂战士 / 枪兵', log)
            # 第六槽替换为一位消耗16的暗匿者；包括读错消耗值首位也不能排除杰克。
            original = [r for r in labels if not (sum(p[0] for p in r[0])/4 > 1575
                        and 290 < sum(p[1] for p in r[0])/4 < 335)]
            token = TestRestrictedGuestTransition.token
            original.append(token(1625, 318, '暗匿者'))
            with Image.open(Path(__file__).parent/'fixtures/hassan_story_guest_row.webp') as card:
                img.paste(card.crop((4, 1, 75, 74)).resize((108, 110)), (1578, 207))
            for reported_cost in ('16+12', '6+12', '0'):
                tampered = [row for row in original if row[1] != '7+12'] + [token(1800, 908, reported_cost)]
                with self.subTest(cost=reported_cost), patch.object(self.assembler, 'verify_slot_has_servant',
                                                                     return_value=(True, .95)):
                    with self.assertRaisesRegex(ValueError, '第6号位'):
                        self.assembler.verify_excluded_servant(img, tampered, self.rec)

    def test_unknown_last_slot_cannot_prove_absence(self):
        token = TestRestrictedGuestTransition.token
        img = Image.new('RGB', (1920,1080))
        self.rec.laplace['party_servant_ids'] = {}
        slots = [token(1732, 53, '队伍确认'), token(1740, 1000, '战斗开始')]
        slots += [token(x, 456, '选择') for x in (195,500,805,1115,1425,1735)]
        for excluded, name in ((600500, '开膛手杰克'), (602100,'酒吞童子'), (603600, '李书文')):
            with self.subTest(excluded=excluded):
                self.rec.laplace.update(excluded_servant_id=excluded, party_servant_ids={})
                self.assembler.verify_excluded_servant(img, slots, self.rec)
                with self.assertRaisesRegex(ValueError, '第6号位.*' + name):
                    self.assembler.verify_excluded_servant(img, slots[:-1], self.rec)
                self.rec.laplace['party_servant_ids'][6] = excluded
                with self.assertRaisesRegex(ValueError, '推荐阵容包含.*' + name):
                    self.assembler.verify_excluded_servant(img, slots, self.rec)

    def test_real_jack_party_identifies_all_six_and_uses_validated_ids(self):
        token = TestRestrictedGuestTransition.token
        headings = [token(1732, 53, '队伍确认'), token(1740, 1000, '战斗开始')]
        frame = Image.new('RGB', (1920, 1080))
        with Image.open(Path(__file__).parent/'fixtures/jack_excluded_party_badges.webp') as strip:
            frame.paste(strip, (0, 196))
        with patch.object(self.assembler, 'verify_slot_has_servant') as face:
            self.assembler.verify_excluded_servant(frame, headings, self.rec)
            face.assert_not_called()
            self.assertIn('狂战士 / 魔术师 / 魔术师 / 身披角色者 / 剑士 / 复仇者', self.log.call_args.args[0])
            # 不依赖队列序号；把冠位剑徽与复仇者徽对调，同一判定应跟随实际徽记。
            fifth = frame.crop((1278, 222, 1386, 295))
            sixth = frame.crop((1578, 222, 1686, 295))
            frame.paste(sixth, (1278, 222))
            frame.paste(fifth, (1578, 222))
            self.assembler.verify_excluded_servant(frame, headings, self.rec)
            self.assertIn('复仇者 / 剑士', self.log.call_args.args[0])
            # 普通推荐的可选 party_servant_ids 可为空，真实原生结果中的角色身份仍须核验。
            frame.paste('black', (48, 217, 175, 304))
            face.return_value = (True, .96)
            self.assembler.verify_excluded_servant(frame, headings, self.rec)
            face.assert_called_once_with(frame, 1, 703600)

    def test_assassin_shuten_exclusion_allows_caster_id_in_a_verified_caster_slot(self):
        frame = Image.new('RGB',(1920,1080))
        with Image.open(Path(__file__).parent/'fixtures/jack_excluded_party_badges.webp') as badges:
            frame.paste(badges,(0,196))
        token = TestRestrictedGuestTransition.token
        self.rec.laplace.update(excluded_servant_id=602100,party_servant_ids={2:504000})
        self.assembler.verify_excluded_servant(frame,[token(1732,53,'队伍确认'),token(1740,1000,'战斗开始')],self.rec)
        message = self.log.call_args.args[0]
        self.assertIn('六格均已排除酒吞童子(暗匿者)',message)
        self.assertIn('狂战士 / 魔术师 / 魔术师 / 身披角色者 / 剑士 / 复仇者',message)


class TestMysticCodeMatching(unittest.TestCase):
    def test_combat_uniform_on_standard_and_ultrawide_frames(self):
        root = Path(__file__).resolve().parents[1]
        code = json.loads((root / "data/laplace/public/CN/MC/20.json").read_text(encoding="utf-8"))
        assembler = AutoPartyAssembler()
        wide = Image.new("RGB", (2640, 1216))
        self.assertFalse(assembler.matches_mystic_code(wide, code))
        with Image.open(root / "tests/fixtures/sieg70_party.png") as party:
            self.assertTrue(assembler.matches_mystic_code(party, code))
            field = party.resize((2162, 1216))
            wide.paste(field, (239, 0))
        self.assertEqual(assembler.verify_mystic_code(wide, 20), (True, code["name"]))
        # The equipment icon can straddle the left edge of the 16:9 stage.
        wide.paste(field.crop((0, 1042, 200, 1216)), (189, 1042))
        self.assertFalse(assembler.matches_mystic_code(to_stage_image(wide), code))
        self.assertTrue(assembler.matches_mystic_code(wide, code))


    base = "魔术礼装·迦勒底"
    combat = "魔术礼装·迦勒底战斗服"

    def run_switch(self, titles, *, wide=False, icon_after=True):
        parser = ChaldeaParser()
        parser.parse_file(Path(__file__).parent / "sample_chaldea.json")
        rec = AutoTeamBuilder(parser).recommend_for_quest("daily_qp_extreme")
        rec.laplace["required_mystic_code_id"] = 20
        assembler = AutoPartyAssembler()
        assembler.verify_slot_has_servant = MagicMock(return_value=(True, .96))
        assembler.verify_slot_level = MagicMock(return_value=True)
        ctrl = MagicMock()
        ctrl.cancel_event = None
        size = (2640, 1216) if wide else (1920, 1080)
        ctrl.width, ctrl.height = size
        ctrl.BASE_WIDTH = FGOController.BASE_WIDTH
        ctrl.centered_x = FGOController.centered_x.__get__(ctrl)

        def token(x, y, label):
            return ([[x-10, y-8], [x+10, y-8], [x+10, y+8], [x-10, y+8]], label, .99)

        entry = (113, 974) if wide else (205, 1002)
        party = [token(*entry, "御主装备"), token(1750, 1000, "开始任务")]
        frames = [Image.new("RGB", size)]
        readings = [party]
        for index, title in enumerate(titles, 1):
            frames.append(Image.new("RGB", size, (index, 0, 0)))
            readings.append([token(1737, 51, "御主装备"), token(162, 64, "关闭"),
                             token(1404, 240, title)])
            if title == titles[0]:
                readings[-1].append(token(1094, 244, "装备中"))
        with Image.open(Path(__file__).parent / "fixtures/sieg70_party.png") as fixture:
            after = Image.new("RGB", size)
            if icon_after:
                if wide:
                    after.paste(fixture.resize((2162, 1216)), (239, 0))
                else:
                    after.paste(fixture)
        marker = len(readings)
        after.paste((marker, 0, 0), (size[0]//2 - 10, 0, size[0]//2 + 10, 10))
        readings.append(party)
        ctrl.wait_for_still.side_effect = [*frames, after, after]

        def read(stage):
            self.assertEqual(stage.size, (1920, 1080))
            return readings[stage.getpixel((960, 2))[0]]

        with patch.object(ScreenDetector, "run_ocr", side_effect=read):
            result = assembler.assemble_party_on_confirm_screen(ctrl, rec, parser)
        return result, ctrl

    def test_switch_then_verify_combat_uniform(self):
        ok, ctrl = self.run_switch([self.base, self.combat])
        self.assertTrue(ok)
        self.assertEqual(ctrl.click.call_args_list, [call(205, 1002, delay_after=1.4),
                                                    call(162, 64, delay_after=1.2)])
        ctrl.swipe.assert_called_once_with(1600, 350, 1050, 350, duration_ms=300)

    def test_missing_uniform_at_both_ends_closes_without_departure(self):
        ok, ctrl = self.run_switch([self.base] * 5)
        self.assertFalse(ok)
        self.assertEqual(ctrl.swipe.call_args_list, [call(1600, 350, 1050, 350, duration_ms=300)] * 2
                         + [call(1050, 350, 1600, 350, duration_ms=300)] * 2)
        self.assertEqual(ctrl.click.call_args_list, [call(205, 1002, delay_after=1.4),
                                                    call(162, 64, delay_after=1.2)])

    def test_ultrawide_switch_maps_all_picker_inputs(self):
        ok, ctrl = self.run_switch([self.base, self.combat], wide=True)
        self.assertTrue(ok)
        self.assertEqual(ctrl.click.call_args_list, [call(266, 974, delay_after=1.4),
                                                    call(307, 64, delay_after=1.2)])
        ctrl.swipe.assert_called_once_with(1484, 350, 1034, 350, duration_ms=300)

    def test_initial_picker_match_still_requires_party_icon(self):
        ok, ctrl = self.run_switch([self.combat], icon_after=False)
        self.assertFalse(ok)
        ctrl.swipe.assert_not_called()
        self.assertEqual(ctrl.wait_for_still.call_count, 3)

    def test_swiped_match_requires_post_close_party_icon(self):
        ok, ctrl = self.run_switch([self.base, self.combat], icon_after=False)
        self.assertFalse(ok)
        ctrl.swipe.assert_called_once_with(1600, 350, 1050, 350, duration_ms=300)
        self.assertEqual(ctrl.wait_for_still.call_count, 4)


class TestPartyAssemblySafety(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.parser = ChaldeaParser()
        cls.parser.parse_file(Path(__file__).parent / "sample_chaldea.json")
        cls.recommendation = AutoTeamBuilder(cls.parser).recommend_for_quest("daily_qp_extreme")

    def setUp(self):
        self.rec = self.recommendation.model_copy(deep=True)
        self.before = self.rec.model_dump()
        self.ctrl = MagicMock()
        self.ctrl.cancel_event = None
        self.ctrl.wait_for_still.return_value = Image.new("RGB", (1920, 1080), (100, 100, 100))
        self.ctrl.screencap.return_value = self.ctrl.wait_for_still.return_value
        self.logs = []
        self.assembler = AutoPartyAssembler(log_callback=self.logs.append)
        self.assembler.verify_slot_has_servant = MagicMock(return_value=(True, 0.96))
        self.assembler.verify_mystic_code = MagicMock(return_value=(True, "迦勒底战斗服"))
        self.assembler.verify_slot_level = MagicMock(return_value=True)
        self.assembler.select_servant_in_picker = MagicMock(return_value=False)
        self.start_ocr = [([[1650, 970], [1850, 970], [1850, 1040], [1650, 1040]], "开始任务", 0.95)]
        ocr_patch = patch.object(ScreenDetector, "run_ocr", return_value=self.start_ocr)
        self.ocr = ocr_patch.start()
        self.addCleanup(ocr_patch.stop)

    def assemble(self):
        return self.assembler.assemble_party_on_confirm_screen(self.ctrl, self.rec, self.parser)

    def test_normal_party_checks_transformed_guest_before_and_after_assembly(self):
        npc = {'id': 600710, 'name': '海德', 'lv': 60, 'transformed_np': {'level': 5}}
        self.rec.laplace.update(npc_support=npc, npc_support_only=True)
        self.rec.party_servant_ids[3] = npc['id']
        self.rec.slot3_friend_support = '亨利·杰基尔＆海德'
        with patch.object(self.assembler, 'verify_transformed_party_guest') as verify:
            self.assertTrue(self.assemble())
        self.assertEqual([c.args[2:] for c in verify.call_args_list], [(3, npc), (3, npc)])
        self.assertNotIn(3, [c.args[1] for c in self.assembler.verify_slot_has_servant.call_args_list])
        self.rec.party_servant_ids[3] = 600700
        with self.assertRaisesRegex(ValueError, '变身形态'):
            self.assemble()

    def test_strategy_equipment_mismatch_requests_switch(self):
        self.rec.laplace.pop("required_mystic_code_id", None)
        self.rec.strategy.mystic_code_id = 20
        self.assembler.verify_mystic_code.return_value = False, "迦勒底战斗服"
        with patch.object(self.assembler, "select_mystic_code_on_confirm_screen", return_value=None) as switch:
            self.assertFalse(self.assemble())
        switch.assert_called_once_with(self.ctrl, 20, "迦勒底战斗服", initial_ocr=self.start_ocr)
        self.assembler.verify_mystic_code.assert_called_once_with(self.ctrl.wait_for_still.return_value, 20, cancel_event=None)
        self.ctrl.click.assert_not_called()
        self.assertIn("迦勒底战斗服 (ID:20)", self.logs[-1])

    def test_final_party_equipment_change_blocks_departure(self):
        self.rec.laplace["required_mystic_code_id"] = 20
        first, final = (Image.new("RGB", (2640, 1216)) for _ in range(2))
        self.ctrl.wait_for_still.side_effect = [first, final]
        self.assembler.verify_mystic_code.side_effect = [(True, "迦勒底战斗服"), (False, "迦勒底战斗服")]
        self.assertFalse(self.assemble())
        self.assertEqual([call.args for call in self.assembler.verify_mystic_code.call_args_list],
                         [(first, 20), (final, 20)])
        self.assertIn("停止出击", self.logs[-1])

    def prepare_party_save(self, retry_results, *, pending_frames=0):
        self.rec.laplace["required_mystic_code_id"] = 20
        size = (1920, 1080)
        first, edit, final = [Image.new("RGB", size, color) for color in ("red", "green", "blue")]
        probes = [Image.new("RGB", size, (i, 0, 0)) for i in range(len(retry_results))]
        self.ctrl.wait_for_still.side_effect = [first, edit, final]
        self.ctrl.screencap.side_effect = probes
        box, _, score = self.start_ocr[0]
        edit_ocr = [(box, "决定", score)]
        probe_ocr = self.start_ocr.copy()
        pending_ocr = [(box, "连接中…", score), *edit_ocr]
        self.ocr.side_effect = [self.start_ocr, edit_ocr, *([pending_ocr] * pending_frames),
                                self.start_ocr, *([probe_ocr] * len(probes))]
        if pending_frames:
            self.ctrl.screencap.side_effect = [final] * pending_frames + probes
        self.assembler.verify_slot_has_servant.side_effect = lambda img, slot, sid: (
            slot != 1 or img is not first, .96)
        self.assembler.select_servant_in_picker.return_value = True
        self.assembler.verify_mystic_code.side_effect = [
            (ok, "迦勒底战斗服") for ok in [True, False, *retry_results]]
        return first, final, probes, probe_ocr

    def test_saved_party_reaches_confirmation_on_fifth_frame(self):
        first, final, _, _ = self.prepare_party_save([], pending_frames=4)
        self.assembler.verify_mystic_code.side_effect = None
        with patch("src.strategy.auto_party_assembler.time.sleep") as sleep:
            self.assertTrue(self.assemble())
        self.assertEqual(sleep.call_args_list, [call(.5)] * 4)
        self.assertEqual(self.ctrl.screencap.call_args_list, [call(force_fresh=True)] * 4)
        self.assertEqual([c.args for c in self.ctrl.click.call_args_list].count((1750, 1005)), 1)
        self.assertEqual(self.assembler.verify_mystic_code.call_args_list,
                         [call(frame, 20, cancel_event=None) for frame in (first, final)])
        self.assertIs(self.assembler.verify_slot_has_servant.call_args.args[0], final)
        self.assertIs(self.assembler.verify_slot_level.call_args.args[0], final)

    def test_saved_party_stops_after_twenty_unconfirmed_frames(self):
        first, _, _, _ = self.prepare_party_save([], pending_frames=20)
        with patch("src.strategy.auto_party_assembler.time.sleep") as sleep:
            self.assertFalse(self.assemble())
        self.assertEqual(sleep.call_args_list, [call(.5)] * 19)
        self.assertEqual(self.ctrl.screencap.call_args_list, [call(force_fresh=True)] * 19)
        self.assertEqual([c.args for c in self.ctrl.click.call_args_list].count((1750, 1005)), 1)
        self.assembler.verify_mystic_code.assert_called_once_with(first, 20, cancel_event=None)
        self.assertIn("[编队失败] 未确认已返回出击确认页", self.logs[-1])

    def test_saved_party_verifies_slots_on_settled_equipment_frame(self):
        first, final, probes, probe_ocr = self.prepare_party_save([True])
        with patch("src.strategy.auto_party_assembler.time.sleep") as sleep:
            self.assertTrue(self.assemble())
        sleep.assert_called_once_with(.35)
        self.ctrl.click.assert_called_with(1750, 1005, delay_after=2.2)
        self.ctrl.screencap.assert_called_once_with(force_fresh=True)
        self.assertEqual(self.assembler.verify_mystic_code.call_args_list,
                         [call(frame, 20, cancel_event=None) for frame in [first, final, *probes]])
        self.assertIs(self.assembler.verify_slot_has_servant.call_args.args[0], probes[0])
        self.assertIs(self.assembler.verify_slot_level.call_args.args[0], probes[0])
        self.assertIs(self.assembler.verify_slot_level.call_args.args[3], probe_ocr)

    def test_saved_party_equipment_mismatch_stops_after_three_retries(self):
        first, final, probes, _ = self.prepare_party_save([False] * 3)
        with patch("src.strategy.auto_party_assembler.time.sleep") as sleep:
            self.assertFalse(self.assemble())
        self.ctrl.click.assert_called_with(1750, 1005, delay_after=2.2)
        self.assertEqual(sleep.call_args_list, [call(.35)] * 3)
        self.assertEqual(self.ctrl.screencap.call_args_list, [call(force_fresh=True)] * 3)
        self.assertEqual(self.assembler.verify_mystic_code.call_args_list,
                         [call(frame, 20, cancel_event=None) for frame in [first, final, *probes]])
        self.assertIn("[编队失败]", self.logs[-1])
        self.assertIn("停止出击", self.logs[-1])

    def test_ultrawide_slot_preserves_circular_template(self):
        template = Image.new("RGB", (40, 40))
        draw = ImageDraw.Draw(template)
        for inset in (1, 6, 11, 16):
            draw.ellipse((inset, inset, 39 - inset, 39 - inset), outline="white", width=2)
        stage = Image.new("RGB", (1920, 1080))
        stage.paste(template.resize((84, 84)), (810 - 42, 360 - 42))
        raw = Image.new("RGB", (2640, 1216))
        raw.paste(stage.resize((2162, 1216)), (239, 0))
        normalized = to_stage_image(raw)
        squashed = raw.resize(stage.size)

        def bounds(image):
            return image.convert("L").point(lambda value: 255 if value >= 128 else 0).getbbox()

        left, top, right, bottom = bounds(normalized)
        self.assertEqual((left + right, top + bottom), (1620, 720))
        self.assertEqual(right - left, bottom - top)
        left, top, right, bottom = bounds(squashed)
        self.assertLess(right - left, bottom - top)
        assembler = AutoPartyAssembler()
        with patch.object(assembler, "_get_servant_face_crops", return_value=[np.asarray(template)]):
            self.assertTrue(assembler.verify_slot_has_servant(raw, 3, 604200)[0])
            self.assertFalse(assembler.verify_slot_has_servant(squashed, 3, 604200)[0])

    def test_ultrawide_level_at_stage_y_769(self):
        raw = Image.new("RGB", (2640, 1216))
        self.ocr.return_value = [([[80, 749], [140, 749], [140, 789], [80, 789]], "100级", .99)]
        self.assertTrue(AutoPartyAssembler.verify_slot_level(raw, 1, 100))
        self.assertEqual(self.ocr.call_args.args[0].size, (1920, 1080))

    def test_ultrawide_assembly_clicks_centered_slot_one(self):
        self.ctrl.width, self.ctrl.height = 2640, 1216
        self.ctrl.BASE_WIDTH = FGOController.BASE_WIDTH
        self.ctrl.centered_x = FGOController.centered_x.__get__(self.ctrl)
        self.ctrl.wait_for_still.return_value = Image.new("RGB", (2640, 1216))
        self.assembler.verify_slot_has_servant.side_effect = lambda img, slot, sid: (slot != 1, 0.1)
        self.assertFalse(self.assemble())
        self.ctrl.click.assert_called_once_with(334, 340, delay_after=2.2)
        self.assertEqual(self.ocr.call_args.args[0].size, (1920, 1080))

    def test_unrecognized_dps_is_not_preserved_or_renamed(self):
        self.assembler.verify_slot_has_servant.side_effect = lambda img, slot, sid: (slot != 1, 0.1)
        self.ocr.return_value = []  # 旧代码会将空 OCR 转成“打手从者”并返回成功。
        self.assertFalse(self.assemble())
        self.assertEqual(self.rec.model_dump(), self.before)
        self.assembler.select_servant_in_picker.assert_called_once()
        self.assertEqual(self.assembler.select_servant_in_picker.call_args.kwargs["svt_name"], self.rec.slot1_dps)
        self.assertFalse(any("score=0.85" in text for text in self.logs))

    def test_other_top_dps_is_not_preserved_with_old_strategy(self):
        def verify(img, slot, sid):
            return (slot != 1 or sid == 704300, 0.96)
        self.assembler.verify_slot_has_servant.side_effect = verify
        self.assertFalse(self.assemble())
        self.assertEqual(self.rec.model_dump(), self.before)
        self.assertFalse(any(c.args[2] == 704300 for c in self.assembler.verify_slot_has_servant.call_args_list))

    def test_picker_success_without_actual_replacement_is_failure(self):
        self.assembler.verify_slot_has_servant.side_effect = lambda img, slot, sid: (slot != 1, 0.1)
        self.assembler.select_servant_in_picker.return_value = True
        self.assertFalse(self.assemble())
        self.assertEqual(self.rec.model_dump(), self.before)

    def test_verified_replacement_succeeds_without_changing_strategy(self):
        dps_checks = 0
        def verify(img, slot, sid):
            nonlocal dps_checks
            if slot == 1:
                dps_checks += 1
                return (dps_checks > 1, 0.96)
            return True, 0.96
        self.assembler.verify_slot_has_servant.side_effect = verify
        self.assembler.select_servant_in_picker.return_value = True
        self.assertTrue(self.assemble())
        self.assertEqual(self.rec.model_dump(), self.before)
        self.assembler.select_servant_in_picker.assert_called_once()

    def test_already_correct_party_needs_no_replacement(self):
        self.assertTrue(self.assemble())
        self.ctrl.click.assert_not_called()
        self.assembler.select_servant_in_picker.assert_not_called()
        self.assertEqual(self.rec.model_dump(), self.before)

    def test_each_auxiliary_replacement_failure_stops_assembly(self):
        for bad_slot in (2, 4):
            with self.subTest(slot=bad_slot):
                self.assembler.select_servant_in_picker.reset_mock()
                self.assembler.verify_slot_has_servant.side_effect = lambda img, slot, sid: (slot != bad_slot, 0.1)
                self.assertFalse(self.assemble())
                self.assembler.select_servant_in_picker.assert_called_once()

    def test_auxiliary_picker_success_still_requires_slot_verification(self):
        self.assembler.select_servant_in_picker.return_value = True
        self.assembler.verify_slot_has_servant.side_effect = lambda img, slot, sid: (slot != 2, 0.1)
        self.assertFalse(self.assemble())

    def test_wrong_support_is_not_accepted(self):
        self.assembler.verify_slot_has_servant.side_effect = lambda img, slot, sid: (slot != 3, 0.1)
        self.assertFalse(self.assemble())
        self.ctrl.click.assert_not_called()

    def test_final_verification_catches_displaced_servant(self):
        checks = {}
        def verify(img, slot, sid):
            checks[slot] = checks.get(slot, 0) + 1
            return (not (slot == 2 and checks[slot] > 1), 0.96)
        self.assembler.verify_slot_has_servant.side_effect = verify
        self.assertFalse(self.assemble())

    def test_missing_dps_id_fails_before_clicking(self):
        self.rec.slot1_dps = "打手从者"
        self.assertFalse(self.assemble())
        self.ctrl.click.assert_not_called()
        self.assembler.verify_slot_has_servant.assert_not_called()

    def test_ambiguous_recommendation_is_not_silently_resolved(self):
        self.rec.slot3_friend_support = "助战 阿尔托莉雅·Caster / 光之高扬斯卡娅"
        self.assertFalse(self.assemble())
        self.ctrl.click.assert_not_called()

    def test_candidate_ranking_does_not_override_recommended_name(self):
        self.rec.candidate_dps_ranking.insert(0, {"name": "摩根", "svt_id": 704000, "lv": 90})
        self.assertTrue(self.assemble())
        self.assertEqual(self.assembler.verify_slot_has_servant.call_args_list[0].args[2], 404200)

    def test_not_back_at_party_confirmation_is_failure(self):
        self.ocr.return_value = []
        self.assertFalse(self.assemble())

    def engine(self):
        engine = SmartEngine(self.ctrl, log_callback=self.logs.append)
        engine._ensure_laplace = MagicMock(return_value=True)
        engine.current_recommendation = self.rec
        engine.active_strategy = self.rec.strategy
        engine.navigate_to_free_quest = MagicMock(return_value=True)
        engine.get_current_screen = MagicMock(return_value=(GameScreen.PARTY_CONFIRM, {}))
        engine.party_assembler.assemble_party_on_confirm_screen = MagicMock(return_value=False)
        engine.detector = MagicMock()
        return engine

    def test_daily_does_not_start_battle_after_failed_assembly(self):
        engine = self.engine()
        engine.get_current_screen.side_effect = [(GameScreen.CHALDEA_GATE, {}), (GameScreen.PARTY_CONFIRM, {})]
        engine._select_daily_quest = MagicMock(return_value="daily")
        with patch.object(ScreenDetector, "find_target_quest_coordinate", return_value=(1300, 300)):
            self.assertFalse(engine.run_reactive_daily(options={"enable_story_summon": False,
                "enable_fp": False, "enable_reward": False}, repeat_runs=1))
        self.ctrl.click.assert_not_called()
        self.ctrl.click_and_verify.assert_not_called()
        engine.detector.identify_party_from_screen.assert_not_called()
        self.assertIsNone(engine.active_strategy)

    def test_daily_manual_party_still_requires_plan_equipment(self):
        engine = self.engine()
        engine.get_current_screen.side_effect = [(GameScreen.CHALDEA_GATE, {}), (GameScreen.PARTY_CONFIRM, {})]
        engine._select_daily_quest = MagicMock(return_value="daily")
        self.rec.laplace["required_mystic_code_id"] = 20
        engine.party_assembler.verify_mystic_code = MagicMock(return_value=(False, "迦勒底战斗服"))
        with patch.object(ScreenDetector, "find_target_quest_coordinate", return_value=(1300, 300)):
            self.assertFalse(engine.run_reactive_daily(options={"enable_story_summon": False,
                "enable_fp": False, "enable_reward": False, "enable_auto_party_build": False}, repeat_runs=1))
        engine.party_assembler.verify_mystic_code.assert_called_once()
        engine.party_assembler.assemble_party_on_confirm_screen.assert_not_called()
        self.ctrl.click.assert_not_called()
        self.ctrl.click_and_verify.assert_not_called()

    def test_weekly_does_not_start_battle_after_failed_assembly(self):
        engine = self.engine()
        plan = SimpleNamespace(runs=1, spot="test", war="test", name="test")
        self.assertFalse(engine.run_reactive_weekly_plan(plan))
        self.ctrl.click.assert_not_called()
        self.ctrl.click_and_verify.assert_not_called()
        engine.detector.identify_party_from_screen.assert_not_called()
        self.assertIsNone(engine.active_strategy)


if __name__ == "__main__":
    unittest.main()
