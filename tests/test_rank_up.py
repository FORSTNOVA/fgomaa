import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from PIL import Image

from src.strategy import rank_up
from src.workflows.first_clear_runner import FirstClearOptions


def word(text, x, y):
    return ([[x-4,y-4],[x+4,y-4],[x+4,y+4],[x-4,y+4]],text,.99)


class InterludeSealRowTests(unittest.TestCase):
    seal = dict(name='灵基解放关卡 奥伯龙', game_id=912800101, war_id=1003, kind='friendship', supported=True)
    story = dict(name='红梅与牡丹', game_id=912500401, war_id=1003, kind='friendship', supported=True)

    @classmethod
    def setUpClass(cls):
        # 发布版 9a2992.../observations/future_sky_p1_returned.png 的三张卡片原尺寸标题及进度底板。
        with Image.open(Path(__file__).parent/'fixtures/interlude_oberon_seal_rows.webp') as image:
            cls.bands = [image.crop((0, i*170, 500, (i+1)*170)).convert('RGB') for i in range(3)]

    def scan(self, bands, titles, *, extra=(), absent=None):
        frame = Image.new('RGB', (1920, 1080))
        rows = [word('关闭', 160, 55), word('幕间物语', 1700, 55), *extra]
        for i, (band, title) in enumerate(zip(bands, titles)):
            y = 215 + 281*i
            frame.paste(band, (1160, y-24))
            rows.append(word(title, 1290, y))
        self.assertEqual(rank_up._visual_rows(frame), [(215+281*i,True) for i in range(len(bands))])
        engine = Mock()
        engine.ctrl.screencap.return_value = frame
        engine.is_cancelled.return_value = False
        with (patch.object(rank_up, 'open_list'), patch.object(rank_up.time, 'sleep'),
              patch.object(rank_up.ScreenDetector, 'detect', return_value=(None,.97,dict(ocr_results=rows))),
              patch.object(rank_up, '_thumb_bounds', return_value=(147,900))):
            selected = rank_up.top_open_card(engine, [self.seal,self.story], label='幕间物语', absent_id=absent)
        engine.ctrl.click.assert_not_called()
        return selected, engine

    def test_gold_row_is_passed_to_select_a_real_interlude(self):
        selected, _ = self.scan([self.bands[2],self.bands[0]], [self.seal['name'],self.story['name']])
        self.assertEqual(selected,self.story)

    def test_gold_only_bottom_for_both_scan_modes(self):
        for target in (None,self.story['game_id']):
            with self.subTest(target=target):
                selected, engine = self.scan([self.bands[2]], [self.seal['name']], absent=target)
                self.assertIsNone(selected)
                self.assertGreaterEqual(engine.ctrl.screencap.call_count,5)
                self.assertTrue(any('灵基解放关卡，继续查找' in str(c) for c in engine.log.call_args_list))

    def test_incomplete_or_contradictory_row_never_counts_as_other_type(self):
        for ordinary_band in self.bands[:2]:
            with self.assertRaisesRegex(ValueError,'副标题'):
                self.scan([ordinary_band], [self.seal['name']], absent=self.story['game_id'])
        obscured = self.bands[2].copy()
        obscured.paste((0,0,0),(240,45,380,83))  # 只遮住 seal，保留 Break the。
        with self.assertRaisesRegex(ValueError,'副标题'):
            self.scan([obscured], [self.seal['name']])
        with self.assertRaisesRegex(ValueError,'标题'):
            self.scan([self.bands[2]], ['灵基解放关卡 奥伯'], absent=self.story['game_id'])
        with self.assertRaisesRegex(ValueError,'目录标题'):
            self.scan([self.bands[2]], [self.story['name']], extra=[word('Break',1250,255)])
        with self.assertRaisesRegex(ValueError,'不属于幕间'):
            self.scan([self.bands[2]], [self.seal['name']], absent=self.seal['game_id'])


class DantesNightmareTitleTests(unittest.TestCase):
    def test_visible_first_glyph_resolves_the_exact_catalog_title(self):
        frame = Image.new('RGB',(1920,1080))
        with Image.open(Path(__file__).parent/'fixtures/dantes_nightmare_card.webp') as card:
            frame.paste(card,(916,170))
        items = [(1323.5,224,'梦,亦或是恩仇的呼声')]
        title = '噩梦，亦或是恩仇的呼声'
        self.assertEqual(rank_up.card_y(items,title,frame),224)
        frame.paste('black',(1168,207,1199,241))
        with patch.object(rank_up.ScreenDetector,'get_ocr') as ocr:
            ocr.return_value.text_recognizer.return_value=([('墨梦，亦或是恩仇的呼声',.95)],None)
            self.assertIsNone(rank_up.card_y(items,title,frame))


class InterludeQuickLinkTests(unittest.TestCase):
    entry = dict(kind='friendship', name='熔毁爱人', id=91601401, spot='马赛', phases=[1,2,3], ap=10)

    @classmethod
    def setUpClass(cls):
        with Image.open(Path(__file__).parent/'fixtures/melt_lover_quick_link.webp') as image:
            cls.frame = image.convert('RGB')
        cls.screen, _, details = rank_up.ScreenDetector.detect(cls.frame)
        cls.ocr = details['ocr_results']
        cls.missing = [row for row in cls.ocr if row[1] != '前往故事的舞台']
        with Image.open(Path(__file__).parent/'fixtures/melt_lover_marseille_phase1.webp') as image:
            cls.map = image.convert('RGB')
        cls.map_screen, _, map_details = rank_up.ScreenDetector.detect(cls.map)
        cls.map_ocr = map_details['ocr_results']

    def test_first_card_has_quick_link_while_following_card_has_phase_panel(self):
        items = rank_up.words(self.missing)
        self.assertEqual(rank_up._quick_text_centers(items), [])
        self.assertEqual(rank_up._quick_rows(self.frame, items), [(224, True)])
        self.assertEqual(rank_up._quick_link(self.frame, items, 225), (1380,327))
        self.assertIsNone(rank_up._quick_link(self.frame, items, 505))
        engine = Mock()
        engine.is_cancelled.return_value = False
        engine.ctrl.screencap.return_value = self.frame
        card = dict(game_id=91601401, name='熔毁爱人', supported=True)
        with (patch.object(rank_up,'open_list'), patch.object(rank_up.time,'sleep'),
              patch.object(rank_up.ScreenDetector,'detect',return_value=(self.screen,.97,dict(ocr_results=self.missing)))):
            self.assertEqual(rank_up.top_open_card(engine,[card],label='幕间物语'),card)

    def test_equal_spot_and_title_on_one_shortcut_card_do_not_block_the_top_card(self):
        first = dict(game_id=91700201, name='骑士不徒手而亡', supported=True)
        second = dict(game_id=91700301, name='虎狼', supported=True)
        labels = [word('幕间物语', 1750, 44), word('关闭', 90, 55),
                  word(first['name'], 1260, 215), word('前往故事的舞台', 1385, 319),
                  word(second['name'], 1198, 497), word(second['name'], 1199, 550),
                  word('前往故事的舞台', 1386, 600)]
        self.assertEqual(rank_up.card_y(rank_up.words(labels), '虎狼'), 497)
        distant = [*labels, word('虎狼', 1198, 776)]
        self.assertIsNone(rank_up.card_y(rank_up.words(distant), '虎狼'))
        engine = Mock()
        engine.is_cancelled.return_value = False
        frame = Image.new('RGB', (1920, 1080))
        skin = self.frame.resize((1920,1080)).crop((1155,197,1770,374))
        for y in (215,497):
            frame.paste(skin,(1155,y-27))
        engine.ctrl.screencap.return_value = frame
        with (patch.object(rank_up, 'open_list'), patch.object(rank_up.time, 'sleep'),
              patch.object(rank_up.ScreenDetector, 'detect',
                           return_value=(self.screen, .97, {'ocr_results': labels}))):
            self.assertEqual(rank_up.top_open_card(engine, [first, second], label='幕间物语'), first)
            labels.pop(4)
            with self.assertRaisesRegex(ValueError, '虎狼'):
                rank_up.top_open_card(engine, [first, second], label='幕间物语')

    def test_locked_shortcut_requires_same_row_conditions_and_real_bottom(self):
        # 安哥拉曼纽卡的真实标题、快捷文字、底板与奖励框原样裁切；分别放在顶部帧和滚到底的帧。
        with Image.open(Path(__file__).parent/'fixtures/angra_locked_shortcut.webp') as crop:
            locked = crop.convert('RGB')
        condition = '第六特异点通关&灵基再临第3阶段&牵LV.10后开放'
        card = dict(game_id=1, name='未发现的幕间', supported=True)
        header = [word('关闭', 160, 55), word('幕间物语', 1700, 55)]
        def page(y):
            frame = Image.new('RGB',(1920,1080))
            frame.paste(locked,(1155,y-28))
            ocr = header + [word(condition,1410,y),word('安哥拉曼纽',1240,y+53),word('前往故事的舞台',1386,y+104)]
            return frame, ocr
        top, bottom = page(506), page(330)
        self.assertEqual(rank_up._quick_rows(top[0],rank_up.words(top[1])),[(506,False)])
        for target in (None,card['game_id']):
            pages = [top]*3+[bottom]*3
            engine = Mock()
            engine.is_cancelled.return_value = False
            engine.ctrl.screencap.side_effect = [img for img,_ in pages]
            with (patch.object(rank_up,'open_list'),patch.object(rank_up.time,'sleep'),
                  patch.object(rank_up.ScreenDetector,'detect',side_effect=[
                      (None,.97,dict(ocr_results=ocr)) for _,ocr in pages]),
                  patch.object(rank_up,'_thumb_bounds',side_effect=[(152,746)]*3+[(277,871)]*3)):
                self.assertIsNone(rank_up.top_open_card(engine,[card],label='幕间物语',absent_id=target))
            self.assertEqual(engine.ctrl.screencap.call_count,6)
            engine.ctrl.click.assert_not_called()
        for title in ('安哥拉曼纽','开放条件缓和中','以后开放'):
            with self.assertRaisesRegex(ValueError,'未读到同行的开放条件'):
                rank_up._quick_rows(top[0],rank_up.words(header + [
                    word(title,1410,506),word(condition,1410,559),word('前往故事的舞台',1386,610)]))
        altered = top[0].copy()
        altered.paste('black',(1490,548,1510,565))
        with self.assertRaisesRegex(ValueError,'底板亮度未确认'):
            rank_up._quick_rows(altered,rank_up.words(top[1]))

    def test_bright_shortcut_with_unknown_title_stops_in_both_scan_modes(self):
        engine = Mock()
        engine.is_cancelled.return_value = False
        engine.ctrl.screencap.return_value = self.frame
        card = dict(game_id=1,name='未发现的幕间',supported=True)
        for target in (None,card['game_id']):
            with (patch.object(rank_up,'open_list'),patch.object(rank_up.time,'sleep'),
                  patch.object(rank_up.ScreenDetector,'detect',return_value=(self.screen,.97,{'ocr_results':self.missing})),
                  self.assertRaisesRegex(ValueError,'未唯一匹配')):
                rank_up.top_open_card(engine,[card],label='幕间物语',absent_id=target)
            engine.ctrl.click.assert_not_called()

    def test_link_clicked_once_and_no_stage_handoff_while_still_on_overview(self):
        engine = Mock()
        engine.is_cancelled.return_value = False
        engine.ctrl.screencap.return_value = self.frame
        with (patch.object(rank_up,'open_list'), patch.object(rank_up.time,'sleep'),
              patch.object(rank_up.ScreenDetector,'detect',return_value=(self.screen,.97,dict(ocr_results=self.missing))),
              self.assertRaisesRegex(ValueError,'未确认马赛的实际关卡')):
            rank_up.find_card(engine,[self.entry])
        engine.ctrl.click.assert_called_once()
        x,y = engine.ctrl.click.call_args.args
        self.assertTrue(1378 <= x <= 1387 and 324 <= y <= 330)
        engine.ctrl.swipe.assert_not_called()

    def test_real_marseille_phase_one_requires_two_map_progress_frames(self):
        self.assertTrue(rank_up._selected_map_spot(self.map,self.map_ocr,'马赛'))
        self.assertFalse(rank_up._selected_map_spot(self.map,self.map_ocr,'里昂'))
        engine = Mock()
        engine.first_clear_observation_dir = None
        engine.is_cancelled.return_value = False
        engine.ctrl.screencap.side_effect = [self.frame, self.map, self.map, self.map]
        views = [(self.screen,.97,dict(ocr_results=self.missing)), (self.map_screen,.98,dict(ocr_results=self.map_ocr))]
        with (patch.object(rank_up,'open_list'), patch.object(rank_up.time,'sleep'),
              patch.object(rank_up.ScreenDetector,'detect',side_effect=views)):
            observed = rank_up.inspect(engine,self.entry)
        self.assertEqual((observed['next_phase'],observed['card_ap'],observed['available_ap']),(1,0,143))
        self.assertEqual(engine.ctrl.screencap.call_count,4)
        self.assertEqual(engine.ctrl.click.call_count,1)


class DanzoQuickMapTests(unittest.TestCase):
    entry = dict(kind='friendship',name='以刃断其心',id=91601901,spot='后山',phases=[1,2],ap=21)

    @classmethod
    def setUpClass(cls):
        directory = Path(__file__).parent/'fixtures'
        with Image.open(directory/'danzo_mountain_map_fade.webp') as image:
            cls.fade = image.convert('RGB')
        with Image.open(directory/'danzo_mountain_map_p1.webp') as image:
            cls.clear = image.convert('RGB')
        cls.screen, _, cls.details = rank_up.ScreenDetector.detect(cls.clear)

    def test_actual_white_fade_can_last_over_twelve_polls_before_exact_card(self):
        self.assertTrue(rank_up._map_fade(self.fade))
        self.assertFalse(rank_up._map_fade(self.clear))
        engine = Mock()
        engine.is_cancelled.return_value = False
        engine.ctrl.screencap.side_effect = [self.fade]*14 + [self.clear,self.clear]
        with patch.object(rank_up.time,'sleep'), patch.object(rank_up.ScreenDetector,'detect',
                side_effect=[(rank_up.GameScreen.UNKNOWN,.5,dict(ocr_results=[])),
                             (self.screen,.98,self.details)]) as detect:
            self.assertEqual(rank_up._wait_for_linked_card(engine,self.entry),self.entry)
        self.assertEqual(detect.call_args_list,[call(self.clear),call(self.clear)])
        engine.ctrl.click.assert_not_called()
        result = rank_up.progress(self.clear,self.details['ocr_results'],self.entry)
        self.assertEqual((result['next_phase'],result['card_ap']),(1,0))

    def test_real_weak_node_needs_exact_local_read_and_same_physical_position(self):
        rows = self.details['ocr_results']
        self.assertTrue(rank_up._selected_map_spot(self.clear,rows,'后山'))
        node = ([(495,713),(562,713),(562,749),(495,749)],'后山',.538)
        self.assertTrue(rank_up._selected_map_spot(self.clear,[node],'后山'))
        fake = [(node[0],'马赛',.53)]
        self.assertFalse(rank_up._selected_map_spot(self.clear,fake,'马赛'))
        self.assertFalse(rank_up._selected_map_spot(self.clear,[word('马赛',810,731)],'马赛'))
        half = self.clear.resize((960,540))
        _, _, details = rank_up.ScreenDetector.detect(half)
        self.assertTrue(rank_up._selected_map_spot(half,details['ocr_results'],'后山'))

    def test_permanent_fade_stops_at_deadline_without_tapping_or_repeated_full_ocr(self):
        engine = Mock()
        engine.is_cancelled.return_value = False
        engine.ctrl.screencap.return_value = self.fade
        with (patch.object(rank_up.time,'sleep'),patch.object(rank_up.time,'monotonic',side_effect=[0,1,4,35]),
              patch.object(rank_up.ScreenDetector,'detect') as detect,self.assertRaisesRegex(ValueError,'未确认后山')):
            rank_up._wait_for_linked_card(engine,self.entry)
        self.assertEqual(engine.ctrl.screencap.call_count,2)
        detect.assert_not_called()
        engine.ctrl.click.assert_not_called()


class ShutenInterludeTitleTests(unittest.TestCase):
    title = '醉为我，狂为我，激昂嗤笑亦为我'
    missed = '醉为我,狂为我,激昂笑亦为我'

    def setUp(self):
        self.image = Image.new('RGB',(1920,1080))
        with Image.open(Path(__file__).parent/'fixtures/shuten_second_interlude_title.webp') as card:
            self.image.paste(card,(1155,183))

    def test_bound_title_and_ordinary_first_open_card(self):
        token = word(self.missed,1381,226)
        items = rank_up.words([token])
        self.assertEqual(rank_up.card_y(items,self.title,self.image),224)
        card = dict(game_id=91602102,name=self.title,supported=True)
        engine = Mock()
        engine.is_cancelled.return_value = False
        engine.ctrl.screencap.return_value = self.image
        rows = [word('关闭',160,55),word('幕间物语',1700,55),token]
        with (patch.object(rank_up,'open_list'),patch.object(rank_up.time,'sleep'),
              patch.object(rank_up.ScreenDetector,'detect',return_value=(rank_up.GameScreen.CHALDEA_GATE,.97,dict(ocr_results=rows)))):
            self.assertEqual(rank_up.top_open_card(engine,[card],label='幕间物语'),card)

    def test_erasing_or_substituting_the_disputed_glyph_cannot_authorize_a_card(self):
        box = (1451,208,1480,239)
        other = self.image.crop((1481,208,1510,239))
        for replacement in ['black',other]:
            image = self.image.copy()
            image.paste(replacement,box)
            self.assertIsNone(rank_up.card_y([(1381,226,self.missed)],self.title,image))

    def test_real_story_modal_needs_its_title_glyph_body_and_start_button(self):
        frame = Image.new('RGB',(1920,1080))
        with Image.open(Path(__file__).parent/'fixtures/shuten_story_modal.webp') as source:
            for a,b,top in ((0,76,163),(76,146,440),(146,230,808)):
                frame.paste(source.crop((0,a,892,b)),(516,top))
        labels = rank_up.words(rank_up.ScreenDetector.run_ocr(frame))
        x,y = rank_up._story_start_point(frame,labels,self.title)
        self.assertTrue(1230 < x < 1280 and 820 < y < 875)
        with self.assertRaisesRegex(ValueError,'当前幕间不符'):
            rank_up._story_start_point(frame,labels,'某位侠客之死')
        for label in ('任务开始','该任务没有战斗'):
            with self.subTest(missing=label), self.assertRaisesRegex(ValueError,'当前幕间不符'):
                rank_up._story_start_point(frame,[(x,y,t) for x,y,t in labels if t!=label],self.title)
        self.assertTrue(any('激昂笑亦为我' in t for x,y,t in labels))
        frame.paste(frame.crop((1156,166,1230,238)),(1096,166))
        with self.assertRaisesRegex(ValueError,'当前幕间不符'):
            rank_up._story_start_point(frame,labels,self.title)


class RobotContestTitleTests(unittest.TestCase):
    title = '吱吱嘎嘎第一届史上最强机器人大赛'
    full = '岐岐嘎嘎第一届史上最强机器人大赛'
    robot = dict(name=title, game_id=91503601, supported=True)
    previous = dict(name='能做到吗？', game_id=91502501, supported=True)

    def setUp(self):
        self.frame = Image.new('RGB', (1920, 1080))
        with Image.open(Path(__file__).parent / 'fixtures/interlude_robot_contest_card.png') as crop:
            self.frame.paste(crop, (1155, 762))

    def scan(self, text, cards, target=None):
        engine = Mock()
        engine.is_cancelled.return_value = False
        engine.ctrl.screencap.return_value = self.frame
        rows = [word('关闭', 160, 55), word('幕间物语', 1700, 55), word(text, 1395, 788)]
        with (patch.object(rank_up, 'open_list'), patch.object(rank_up.time, 'sleep'),
              patch.object(rank_up.ScreenDetector, 'detect',
                           return_value=(rank_up.GameScreen.CHALDEA_GATE, .99, dict(ocr_results=rows)))):
            return rank_up.top_open_card(engine, cards, label='幕间物语', absent_id=target)

    def test_actual_robot_card_is_recognized_in_selection_and_targeted_scan(self):
        cards = [self.previous, self.robot]
        self.assertEqual(self.scan(self.full, cards), self.robot)
        self.assertEqual(self.scan(self.full, cards, self.robot['game_id']), self.robot)
        self.assertIsNone(self.scan(self.full, cards, self.previous['game_id']))
        self.assertEqual(rank_up.card_y([(1395, 788, self.full)], self.title, self.frame), 787)

    def test_exact_catalog_title_is_enough_when_focused_ocr_is_empty(self):
        other = dict(name='熔毁爱人', game_id=91600000, supported=True)
        with patch.object(rank_up, '_focused_row_title', return_value='') as focused:
            self.assertIsNone(self.scan(other['name'], [self.previous, other], self.previous['game_id']))
            focused.assert_not_called()

    def test_unknown_catalog_or_incomplete_title_cannot_prove_absence(self):
        for full, cards in [(self.full, [self.previous]), (self.full[:-1], [self.previous, self.robot])]:
            with self.subTest(full=full), self.assertRaisesRegex(ValueError, '未唯一匹配'):
                self.scan(full, cards, self.previous['game_id'])
        self.frame.paste('black', (1171, 776, 1181, 782))
        with self.assertRaisesRegex(ValueError, '未唯一匹配'):
            self.scan(self.full, [self.previous, self.robot], self.previous['game_id'])

    def test_matching_title_with_unresolved_duplicate_identity_cannot_prove_absence(self):
        cards = [self.robot, dict(self.robot, game_id=23)]
        with (patch.object(rank_up, '_duplicate_titles', return_value={}),
              patch.object(rank_up, '_identify_row', return_value=None),
              self.assertRaisesRegex(ValueError, '未唯一匹配')):
            self.scan(self.full, cards, self.robot['game_id'])


class TargetedCatalogScanTests(unittest.TestCase):
    family = ['11月寂寥之夜的往事Ⅰ', '11月寂寥之夜的往事Ⅱ']
    target = '能做到吗？'

    @classmethod
    def setUpClass(cls):
        cls.frame = Image.new('RGB', (1920, 1080))
        with Image.open(Path(__file__).parent / 'fixtures/interlude_november_shortcut.png') as crop:
            cls.frame.paste(crop, (1155, 540))
        cls.rows = rank_up.ScreenDetector.run_ocr(cls.frame)
        cls.full = next(text for _, _, text in rank_up.words(cls.rows) if text.startswith('11月'))
        cls.focused = rank_up._row_title(cls.frame, 567)

    def scan(self, names, absent_id):
        cards = [dict(name=name, game_id=i+1, supported=True) for i, name in enumerate(names)]
        engine = Mock()
        engine.is_cancelled.return_value = False
        engine.ctrl.screencap.return_value = self.frame
        rows = [word('关闭', 160, 55), word('幕间物语', 1700, 55), *self.rows]
        with (patch.object(rank_up, 'open_list'), patch.object(rank_up.time, 'sleep'),
              patch.object(rank_up.ScreenDetector, 'detect',
                           return_value=(rank_up.GameScreen.CHALDEA_GATE, .99, dict(ocr_results=rows)))):
            return rank_up.top_open_card(engine, cards, label='幕间物语', absent_id=absent_id)

    def test_real_roman_card_selects_first_and_excludes_the_sequel(self):
        self.assertEqual((self.full, self.focused), ('11月寂寒之夜的往事1', '11月寂骞之夜的往事!'))
        names = [self.target, *self.family]
        self.assertIsNone(self.scan(names, 1))
        for target in (None, 2):
            self.assertEqual(self.scan(names, target)['name'], self.family[0])
        self.assertIsNone(self.scan(names, 3))

    def test_latest_fran_shortcut_with_rotating_button_and_wrong_number(self):
        self.frame = Image.new('RGB',(1920,1080))
        with Image.open(Path(__file__).parent/'fixtures/fran_november_first_row.webp') as source:
            self.frame.paste(source,(1155,197))
        self.rows = [word('11月寂寒之夜的往事1',1308,225)]
        self.assertEqual(self.scan(self.family,None)['game_id'],1)
        self.assertEqual(self.scan(self.family,1)['game_id'],1)
        items = rank_up.words(self.rows)
        self.assertEqual(rank_up.card_y(items,self.family[0],self.frame),225)
        self.assertIsNone(rank_up.card_y(items,self.family[1],self.frame))
        # 即使整行OCR错给精确的目录标题Ⅱ，实物上仍然只有一根笔画。
        self.assertIsNone(rank_up.card_y([(1308,225,rank_up.clean(self.family[1]))],self.family[1],self.frame))
        for replace in ('double', 'broken', 'other character'):
            wrong = self.frame.copy()
            if replace == 'double':
                wrong.paste(wrong.crop((1436,212,1441,238)),(1444,212))
            elif replace == 'broken':
                wrong.paste('black',(1436,223,1442,231))
            else:
                wrong.paste(wrong.crop((1284,210,1314,239)),(1255,210))
            with self.subTest(replace=replace):
                self.assertIsNone(rank_up.card_y(items,self.family[0],wrong))

    def test_clerkenwell_map_title_uses_actual_ordinal_despite_ocr_trailing_mark(self):
        frame = Image.new('RGB',(1920,1080))
        with Image.open(Path(__file__).parent/'fixtures/fran_clerkenwell_title.webp') as source:
            frame.paste(source,(1155,185))
        items = rank_up.words(rank_up.ScreenDetector.run_ocr(frame))
        x,y,t = next(row for row in items if row[2].startswith('11月'))
        self.assertEqual(t, '11月寂寒之夜的往事1')
        self.assertEqual(rank_up._row_title(frame,215), '11月寂寒之夜的往事丨')
        self.assertEqual(rank_up._row_title(frame,216), '11月寂寒之夜的往事丨~')
        self.assertEqual(rank_up.card_y(items,self.family[0],frame),round(y))
        self.assertIsNone(rank_up.card_y(items,self.family[1],frame))
        # 若名字末尾真的有额外笔画，或整行识别声称为Ⅱ，不能用局部「丨~」放行。
        self.assertIsNone(rank_up.card_y([(x,y,rank_up.clean(self.family[1]))],self.family[1],frame))
        frame.paste(frame.crop((1436,202,1441,231)),(1444,202))
        self.assertIsNone(rank_up.card_y(items,self.family[0],frame))

    def test_actual_fran_second_uses_both_bars_when_local_ocr_loses_ordinal(self):
        self.frame = Image.new('RGB',(1920,1080))
        with Image.open(Path(__file__).parent/'fixtures/fran_november_second_row.webp') as source:
            self.frame.paste(source,(1155,197))
        self.assertEqual(rank_up._row_title(self.frame,225), '11月寂寒之夜的往事')
        for ending in ('Ⅱ', 'Ⅲ'):
            # 本轮的停机帧与稍后截图分别把同两根笔画读作Ⅱ、III。
            self.rows = [word('11月寂寒之夜的往事'+ending,1310,225)]
            with self.subTest(ending=ending):
                self.assertEqual(self.scan(self.family,None)['game_id'],2)
                self.assertEqual(self.scan(self.family,2)['game_id'],2)
                items = rank_up.words(self.rows)
                self.assertEqual(rank_up.card_y(items,self.family[1],self.frame),225)
                self.assertIsNone(rank_up.card_y(items,self.family[0],self.frame))
        for bad in ('missing','third','misplaced'):
            damaged = self.frame.copy()
            right = (1440,210,1445,240)
            if bad != 'third':
                damaged.paste('black', right)
            if bad != 'missing':
                damaged.paste(self.frame.crop(right), (1448,210))
            with self.subTest(bad=bad):
                self.assertIsNone(rank_up.card_y(items,self.family[1],damaged))

    def test_southwark_map_has_two_bars_even_when_the_full_line_reads_one(self):
        frame = Image.new('RGB',(1920,1080))
        with Image.open(Path(__file__).parent/'fixtures/fran_southwark_title.webp') as source:
            frame.paste(source,(1155,185))
        # 原图全屏 OCR 合并为 I；同一行独立精读仍能看清 II。
        items = [(1310,215.5,'11月寂寒之夜的往事I')]
        self.assertEqual(rank_up._row_title(frame,216),'11月寂寒之夜的往事II')
        self.assertEqual(rank_up.card_y(items,self.family[1],frame),216)
        self.assertIsNone(rank_up.card_y(items,self.family[0],frame))
        with patch.object(rank_up, '_row_title', return_value=items[0][2]):
            self.assertIsNone(rank_up.card_y(items,self.family[1],frame))

    def test_independent_reads_can_share_one_wrong_body_glyph_on_the_numbered_card(self):
        frame = Image.new('RGB', (1920, 1080))
        with Image.open(Path(__file__).parent / 'fixtures/interlude_november_exclamation.png') as crop:
            frame.paste(crop, (1155, 894))
        items = rank_up.words(rank_up.ScreenDetector.run_ocr(frame))
        full = next(t for _, _, t in items if t.startswith('11月'))
        focused = rank_up._row_title(frame, 921)
        self.assertEqual((full, focused), ('11月寂寒之夜的往事1', '11月寂寒之夜的往事!'))
        names = [rank_up.clean(n) for n in self.family]
        by_name = {name: [name] for name in names}
        for target in [self.target, '炎之摔角手死亡竞赛三轮胜负']:
            self.assertEqual(rank_up._other_catalog_family(full, focused, target, by_name), names)
        for target in names:
            self.assertEqual(rank_up._other_catalog_family(full, focused, target, by_name), [])

    def test_real_nightmare_suffix_is_negative_evidence_only(self):
        self.frame = Image.new('RGB', (1920, 1080))
        with Image.open(Path(__file__).parent / 'fixtures/interlude_nightmare_title.png') as crop:
            self.frame.paste(crop, (1155, 700))
        # 原始整屏检测框，与下方从同帧无损裁片重新识别的独立读数。
        self.rows = [([[1170,714],[1477,712],[1477,740],[1170,743]], '垩梦，亦或是恩仇的呼声', .7965)]
        full = next(t for _, _, t in rank_up.words(self.rows) if '恩仇' in t)
        focused = rank_up._row_title(self.frame, 727)
        self.assertEqual((full, focused), ('垩梦,亦或是恩仇的呼声', '墨梦,亦或是恩仇的呼声'))
        title = '噩梦，亦或是恩仇的呼声'
        similar = '梦之终结，亦或是恩仇的尽头'
        names = [self.target, title, similar]
        self.assertIsNone(self.scan(names, 1))
        for target in [None, 2, 3]:
            with self.subTest(target=target), self.assertRaisesRegex(ValueError, '未唯一匹配'):
                self.scan(names, target)
        by_name = {rank_up.clean(title): [title]}
        for a, b in [(full[1:], focused[1:]), (full.replace('呼', '叹'), focused)]:
            with self.subTest(a=a, b=b):
                self.assertEqual(rank_up._other_catalog_family(a, b, self.target, by_name), [])

    def test_complete_long_prefix_can_exclude_an_unrelated_target_when_last_glyph_differs(self):
        name = '前往遥远海岸寻找遗落的书卷'
        by_name = {name: [name]}
        a, b = name[:-1] + '券', name[:-1] + '眷'
        self.assertEqual(rank_up._other_catalog_family(a, b, self.target, by_name), [name])
        self.assertEqual(rank_up._other_catalog_family(a, b, name, by_name), [])

    def test_truncation_unknown_page_and_ambiguous_family_cannot_prove_absence(self):
        by_name = {rank_up.clean(name): [name] for name in self.family}
        for a, b, target, names in [
            (self.full[:-2], self.focused[:-2], self.target, by_name),
            (self.full, '', self.target, by_name),
            (self.full, self.focused, self.target, {}),
            (self.full, self.focused, '异闻11月寂寥之夜的往事后篇', by_name),
            (self.full, self.focused, self.target, {**by_name, '11月寂静之夜的往事I': ['third']}),
            (self.full, self.focused, self.target, {**by_name, rank_up.clean(self.family[0]): ['A', 'B']}),
            ('11月寂寒之夜的往事1', '11月寂寒之夜的往事1', self.target, by_name),
            ('11月寂寒之夜的往事', '11月寂寒之夜的往事', self.target, by_name),
        ]:
            with self.subTest(a=a, b=b, target=target, names=names):
                self.assertEqual(rank_up._other_catalog_family(a, b, target, names), [])


class RankUpTests(unittest.TestCase):
    def test_fragments_on_one_card_identify_one_row_and_a_second_card_remains_ambiguous(self):
        title = '夜间巡逻！ 豹村老师！'
        card = [(1245, 224, '夜间巡逻!'), (1377, 226, '豹村老师!')]
        self.assertEqual(rank_up.card_y(card, title), 225)
        self.assertIsNone(rank_up.card_y(card + [(x, y+281, t) for x,y,t in card], title))

    def test_title_matches_the_same_trailing_ellipsis_from_the_game_list(self):
        self.assertEqual(rank_up.clean('某日,森林中...·'), rank_up.clean('某日，森林中……'))
        self.assertNotEqual(rank_up.clean('某日,森林中...·'), rank_up.clean('某日，森林中'))

    def test_gold_banner_ellipsis_is_recovered_only_when_visible(self):
        frame = Image.new('RGB', (1920, 1080))
        with Image.open(Path(__file__).parent/'fixtures/boudica_interlude_title.png') as banner:
            frame.paste(banner, (1155, 172))
        ocr = Mock()
        ocr.text_recognizer.return_value = ([('某日,森林中', .99)], None)
        with patch.object(rank_up.ScreenDetector, 'get_ocr', return_value=ocr):
            self.assertEqual(rank_up._row_title(frame, 226), '某日,森林中…')
            frame.paste('black', (1340, 218, 1401, 232))
            self.assertEqual(rank_up._row_title(frame, 226), '某日,森林中')

    def test_cn_quest_title_ocr_keeps_rank_number(self):
        for observed, catalog in [('膜生院祈荒', '瞑生院祈荒'), ('阿斯克勒底俄斯', '阿斯克勒庇俄斯')]:
            with self.subTest(observed=observed):
                self.assertEqual(rank_up.clean('强化关卡' + observed + '4'), rank_up.clean('强化关卡 ' + catalog + ' 4'))
                self.assertNotEqual(rank_up.clean(observed + '4'), rank_up.clean(catalog + '3'))

    def scan(self, frames, cards):
        engine = Mock()
        engine.is_cancelled.return_value = False
        engine.ctrl.screencap.side_effect = [f for f, _ in frames]
        header = [word('强化任务',1746,51),word('关闭',163,64)]
        results = [(rank_up.GameScreen.CHALDEA_GATE, .99, dict(ocr_results=header+w)) for _,w in frames]
        with patch.object(rank_up, 'open_list'), patch.object(rank_up.ScreenDetector, 'detect', side_effect=results), patch.object(rank_up.time,'sleep'):
            return rank_up.top_open_card(engine,cards)

    def test_gate_entry_below_fold_is_found_before_scanning_quest_cards(self):
        engine = Mock()
        engine.is_cancelled.return_value = False
        header = [word('迦勒底之门',1708,48),word('关闭',164,64)]
        views = [
            header+[word('每日任务',1506,577),word('幕间物语',1300,858)],
            header+[word('每日任务',1506,210),word('幕间物语',1300,491),word('强化任务',1320,772)],
            [word('强化任务',1746,51),word('关闭',163,64)]]
        engine.get_current_screen.side_effect = [(rank_up.GameScreen.CHALDEA_GATE,dict(ocr_results=v)) for v in views]
        with patch.object(rank_up,'_page_key',side_effect=AssertionError('入口导航不能等待动态背景静止')):
            rank_up.open_list(engine)
        engine.ctrl.swipe.assert_called_once_with(1450,790,1450,350,duration_ms=650)
        engine.ctrl.click.assert_called_once_with(1320,772,delay_after=1.2)
        self.assertIn('已确认进入强化任务列表',engine.log.call_args.args[0])

    def test_title_reconnect_reaches_interlude_list(self):
        screen = rank_up.GameScreen
        with Image.open(Path(__file__).parent/'fixtures/title_reconnecting.png') as frame:
            reconnect, _, details = rank_up.ScreenDetector.detect(frame)
        self.assertEqual(reconnect, screen.UNKNOWN)
        self.assertIn('重连中', ''.join(details['all_texts']))

        def view(state, *items):
            return state, dict(ocr_results=items, all_texts=[text for _, text, _ in items])

        welcome = view(screen.UNKNOWN, word('欢迎回来', 960, 200), word('ICP备案', 960, 990))
        title = view(screen.UNKNOWN, word('清除缓存', 150, 80), word('区服选择', 1700, 80),
                     word('点击屏幕', 960, 840))
        destination = [
            view(screen.MAIN_MENU, word('迦勒底之门', 1300, 600)),
            view(screen.CHALDEA_GATE, word('迦勒底之门', 1708, 48), word('幕间物语', 1300, 858)),
            view(screen.CHALDEA_GATE, word('幕间物语', 1746, 51), word('关闭', 163, 64)),
        ]
        for reconnect_frames in (6, 28):
            with self.subTest(reconnect_frames=reconnect_frames):
                engine = Mock()
                engine.is_cancelled.return_value = False
                engine.get_current_screen.side_effect = (
                    [welcome]*11 + [title] + [(reconnect, details)]*reconnect_frames + destination
                )
                with patch.object(rank_up.time, 'sleep'):
                    rank_up.open_list(engine, '幕间物语')
                self.assertEqual(engine.ctrl.click.call_args_list, [
                    call(960, 840, delay_after=3), call(1300, 600, delay_after=1.2),
                    call(1300, 858, delay_after=1.2)])
                engine.log.assert_called_with('[任务导航] 已确认进入幕间物语列表。')

    def test_unrecognized_screen_fails_on_thirteenth_frame(self):
        engine = Mock()
        engine.is_cancelled.return_value = False
        engine.get_current_screen.side_effect = [(rank_up.GameScreen.UNKNOWN, dict(ocr_results=[]))]*13
        with patch.object(rank_up.time, 'sleep'), self.assertRaisesRegex(
                ValueError, '^任务导航未能确认当前界面，已保留现场$'):
            rank_up.open_list(engine, '幕间物语')
        self.assertEqual(engine.get_current_screen.call_count, 13)
        engine.ctrl.click.assert_not_called()

    def test_connecting_and_black_frames_then_servant_tip_have_separate_progress(self):
        screen = rank_up.GameScreen
        with Image.open(Path(__file__).parent/'fixtures/servant_loading_mary.webp') as image:
            state, _, details = rank_up.ScreenDetector.detect(image)
            self.assertEqual((state, details['loading_phase']), (screen.LOADING, 'servant_intro'))
            # 日志的最后一帧已读到从者资料，但“加载中”未检出。
            without_footer = [row for row in details['ocr_results'] if '加载中' not in row[1]]
            with patch.object(rank_up.ScreenDetector, 'run_ocr', return_value=without_footer):
                state, _, bio = rank_up.ScreenDetector.detect(image)
            self.assertEqual((state, bio['loading_phase']), (screen.LOADING, 'servant_intro'))
            popup = without_footer + [word('退出', 680, 835), word('重试', 1240, 835)]
            with patch.object(rank_up.ScreenDetector, 'run_ocr', return_value=popup):
                self.assertEqual(rank_up.ScreenDetector.detect(image)[0], screen.POPUP_DIALOG)

        connecting = screen.UNKNOWN, dict(ocr_results=[word('连接中.', 1480, 1030)], all_texts=['连接中.'])
        black = screen.LOADING, dict(ocr_results=[], all_texts=[])
        ready_tip = dict(bio, ocr_results=[*without_footer, word('请点击游戏界面', 960, 990)])
        destination = screen.CHALDEA_GATE, dict(ocr_results=[word('幕间物语', 1746, 51), word('关闭', 163, 64)])
        engine = Mock()
        engine.is_cancelled.return_value = False
        engine.get_current_screen.side_effect = [connecting, black]*12 + [black] + [(state, bio)]*25 + [
            (state, ready_tip), destination]
        with patch.object(rank_up.time, 'sleep'):
            rank_up.open_list(engine, '幕间物语')
        engine.ctrl.click.assert_called_once_with(960, 990, delay_after=2)

    def test_relogin_black_transition_does_not_use_the_connection_stall_budget(self):
        screen = rank_up.GameScreen
        connecting = screen.UNKNOWN, dict(ocr_results=[word('连接中', 1480, 1030)], all_texts=['连接中'])
        black = screen.LOADING, dict(ocr_results=[])
        ready_tip = screen.LOADING, dict(loading_phase='servant_intro',
                                         ocr_results=[word('请点击游戏界面', 960, 990)])
        destination = screen.CHALDEA_GATE, dict(ocr_results=[word('幕间物语', 1746, 51), word('关闭', 163, 64)])
        engine = Mock()
        engine.is_cancelled.return_value = False
        engine.get_current_screen.side_effect = [connecting]*26 + [black]*3 + [ready_tip, destination]
        with patch.object(rank_up.time, 'sleep'):
            rank_up.open_list(engine, '幕间物语')
        engine.ctrl.click.assert_called_once_with(960, 990, delay_after=2)

    def test_loading_stall_and_repeated_phase_changes_are_bounded(self):
        screen = rank_up.GameScreen
        blank = screen.LOADING, dict(ocr_results=[])
        tip = screen.LOADING, dict(ocr_results=[], loading_phase='servant_intro')
        for frames, count in (([tip]*29, 29), ([blank, tip]*43, 85)):
            engine = Mock()
            engine.is_cancelled.return_value = False
            engine.get_current_screen.side_effect = frames
            with patch.object(rank_up.time, 'sleep'), self.assertRaisesRegex(ValueError, '加载停滞'):
                rank_up.open_list(engine)
            self.assertEqual(engine.get_current_screen.call_count, count)
            engine.ctrl.click.assert_not_called()
        engine = Mock()
        engine.is_cancelled.return_value = False
        engine.get_current_screen.side_effect = [tip, (screen.SERVER_RETRY, dict(ocr_results=[]))]
        with patch.object(rank_up.time, 'sleep'), self.assertRaisesRegex(ValueError, 'server_retry'):
            rank_up.open_list(engine)
        engine.ctrl.click.assert_not_called()

    def test_navigation_preserves_battle_and_waits_for_destination(self):
        for screen in (rank_up.GameScreen.BATTLE_COMBAT,rank_up.GameScreen.BATTLE_CARD_SELECT):
            engine = Mock()
            engine.is_cancelled.return_value = False
            engine.get_current_screen.return_value = screen,dict(ocr_results=[])
            with self.assertRaisesRegex(ValueError,'战斗'):
                rank_up.open_list(engine)
            engine.ctrl.click.assert_not_called()
            engine.ctrl.swipe.assert_not_called()
        engine.get_current_screen.side_effect = [
            (rank_up.GameScreen.MAIN_MENU,dict(ocr_results=[word('迦勒底之门',1300,600)])),
            (rank_up.GameScreen.SUPPORT_SELECT,dict(ocr_results=[]))]
        with self.assertRaisesRegex(ValueError,'出击'):
            rank_up.open_list(engine)
        engine.ctrl.click.assert_called_once_with(1300,600,delay_after=1.2)

    def card_page(self, rows):
        frame = Image.new('RGB',(1920,1080))
        ocr = []
        for y,opened,title in rows:
            frame.paste((206,190,165) if opened else (103,95,83), (1525,y+58,1625,y+145))
            ocr.append(word(title,1350,y))
        return frame,ocr

    def test_top_first_after_scroll_and_locked_pages(self):
        locked = self.card_page([(250,False,'达到再临第4阶段开放')])
        bright = self.card_page([(250,True,'强化关卡甲'),(535,True,'强化关卡乙')])
        cards = [dict(name='强化关卡乙',supported=True),dict(name='强化关卡甲',supported=True)]
        self.assertEqual(self.scan([bright,locked,locked,locked,bright],cards), cards[1])
        self.assertIsNone(self.scan([locked]*5,cards))

    def test_empty_message_required_and_unknown_bright_card_blocks(self):
        blank = self.card_page([])
        empty = (blank[0],[word('没有可进行的任务',1430,520)])
        self.assertIsNone(self.scan([empty,empty],[]))
        with self.assertRaisesRegex(ValueError,'不能判定'):
            self.scan([blank],[])
        page = self.card_page([(235,True,'强化关卡未知'),(520,True,'强化关卡乙')])
        with self.assertRaisesRegex(ValueError,'顶部亮色'):
            self.scan([page]*3,[dict(name='强化关卡乙',supported=True)])

    def test_clipped_dark_top_card_allows_scan_to_reach_bottom(self):
        condition = '达到灵基再临第4阶段 开放'
        endpoint = self.card_page([(250, False, condition)])
        with Image.open(Path(__file__).parent/'fixtures/rankup_dark_top_clipped.png') as frame:
            self.assertEqual(rank_up._visual_rows(frame), [(147, False), (429, False), (710, False)])
            middle = (frame, [word(condition, 1350, y) for y in (429, 710)])
            self.assertIsNone(self.scan([endpoint]*3 + [middle] + [endpoint]*3, []))

    def test_complete_dark_card_requires_unlock_keyword(self):
        condition = '达到灵基再临第4阶段 开放'
        top = self.card_page([(250, False, condition)])
        with Image.open(Path(__file__).parent/'fixtures/rankup_dark_top_clipped.png') as frame:
            ocr = [word(condition, 1350, 147), word('达到灵基再临第4阶段', 1350, 429),
                   word(condition, 1350, 710)]
            with self.assertRaisesRegex(ValueError, '^暗色强化卡未读到解锁条件，保留现场$'):
                self.scan([top]*3 + [(frame, ocr)], [])

    def setUp(self):
        self.entry = dict(id=12,war_id=1001,kind='event',name='强化关卡 伊丽莎白·巴托里 4',
                          after_clear='close',consume_type='ap',ap=21,phases=[1,2,3],
                          opened_at=0,closed_at=0,release_conditions=[])
        self.frame = Image.new('RGB',(1920,1080))
        with Image.open(Path(__file__).parent/'fixtures/rank_up_arrows.png') as crop:
            self.frame.paste(crop,(1200,280))
        self.ocr = [word('强化任务',1746,51),word('关闭',163,64),word(self.entry['name'],1357,216),
                    word('任务进行度',1447,283),word('AP 21',1221,327)]
        self.parser = SimpleNamespace(quest_records_complete=True,servants={},quest_records={})

    def test_real_three_arrows_and_ambiguous_layout(self):
        with patch.object(rank_up,'current_ap',return_value=(83,144)):
            self.assertEqual(rank_up.progress(self.frame,self.ocr,self.entry)['next_phase'],1)
            with self.assertRaises(ValueError):
                rank_up.progress(self.frame,self.ocr,{**self.entry,'phases':[1,2,3,4,5]})

    def test_completed_arrow_advances_exactly_one_stage(self):
        with Image.open(Path(__file__).parent/'fixtures/rank_up_second_phase.png') as crop:
            self.frame.paste(crop,(1200,280))
        with patch.object(rank_up,'current_ap',return_value=(64,144)):
            self.assertEqual(rank_up.progress(self.frame,self.ocr,self.entry)['next_phase'],2)

    def test_identical_titles_and_phase_counts_use_the_grade_on_the_same_row(self):
        peers=[{**self.entry,'id':1,'recommend_lv':90,'ap':23},
               {**self.entry,'id':2,'recommend_lv':80,'ap':21}]
        ocr=self.ocr+[word('等级80',1725,222),word('等级90',1725,504)]
        with patch.object(rank_up,'current_ap',return_value=(14,144)), \
             patch.object(rank_up,'_duplicate_titles',return_value={rank_up.clean(self.entry['name']):peers}):
            self.assertEqual(rank_up.progress(self.frame,ocr,peers[1])['quest_id'],2)
            with self.assertRaises(ValueError):
                rank_up.progress(self.frame,ocr,peers[0])

    def test_title_suffix_and_gate_header_required(self):
        self.assertIsNone(rank_up.card_y(rank_up.words(self.ocr),self.entry['name'][:-2]))
        with self.assertRaises(ValueError):
            rank_up.progress(self.frame,self.ocr[1:],self.entry)
        with self.assertRaises(ValueError):
            rank_up.progress(self.frame,self.ocr+[word('AP 10',1200,327)],self.entry)

    def test_highlighted_last_played_card_duplicate_bracket(self):
        items = rank_up.words([word('强化关卡伊丽莎白·巴托里［万圣节]］3',1410,216)])
        title = '强化关卡 伊丽莎白·巴托里〔万圣节〕 '
        self.assertEqual(rank_up.card_y(items, title+'3'), 216)
        self.assertIsNone(rank_up.card_y(items, title+'2'))

    def test_mecha_roman_numeral_ocr_keeps_unit_and_quest_number(self):
        for unit in ('Ⅱ号机','号机','1号机'):
            items=rank_up.words([word('强化关卡机械伊丽亲'+unit+'2',1351,226)])
            self.assertEqual(rank_up.card_y(items,'强化关卡 机械伊丽亲Ⅱ号机 2'),226)
            self.assertIsNone(rank_up.card_y(items,'强化关卡 机械伊丽亲 2'))
            self.assertIsNone(rank_up.card_y(items,'强化关卡 机械伊丽亲Ⅱ号机'))

    def test_only_regular_closed_rank_quest(self):
        self.assertTrue(rank_up.is_rank(self.entry))
        for field,value in [('war_id',401),('consume_type','apAndItem'),('phases',[1,3]),('after_clear','repeatLast')]:
            self.assertFalse(rank_up.is_rank({**self.entry,field:value}))

    def test_accounts_and_ambiguous_names(self):
        counts=rank_up.title_counts([self.entry])
        self.assertTrue(rank_up.unavailable(self.entry,self.parser,rank_up.title_counts([self.entry]*2)))
        e={**self.entry,'release_conditions':[{'type':'svtLimit','targetId':100,'value':4},
                                             {'type':'questClear','targetId':11,'value':0}]}
        self.assertTrue(rank_up.unavailable(e,self.parser,counts))
        self.parser.servants[100]=SimpleNamespace(ascension=4)
        self.assertTrue(rank_up.unavailable(e,self.parser,counts))
        self.parser.quest_records[11]={'clearNum':1}
        self.assertFalse(rank_up.unavailable(e,self.parser,counts))
        self.parser.quest_records[12]={'clearNum':1}
        self.assertTrue(rank_up.unavailable(e,self.parser,counts))

    def test_rank_only_scope(self):
        self.assertEqual(FirstClearOptions(war_ids=[1001]).war_ids,[1001])
        with self.assertRaises(ValueError):
            FirstClearOptions(war_ids=[1001,403])

    def test_catalog_binds_each_phase_but_never_repeats_it(self):
        from src.workflows.battle_runner import simulation_catalog, resolve_battle_request
        self.parser.servants[1]=SimpleNamespace(ascension=4)
        entries={'atlas_cn_12':self.entry}
        row=dict(quest_id='atlas_cn_12',game_id=12,phase=3,name=self.entry['name'],kind='event',
                 war_id=1001,war='强化关卡',spot='强化任务',ap_per_run=21,supported=False,reason='普通周回不支持')
        with patch('src.workflows.battle_runner.quest_catalog',return_value=[row]), \
             patch('src.workflows.battle_runner.quest_bindings',return_value=entries):
            rows=simulation_catalog(self.parser)
            self.assertEqual([(r['quest_id'],r['phase']) for r in rows],
                             [(f'atlas_cn_12@phase={n}',n) for n in (1,2,3)])
            body=dict(quest_id=rows[0]['quest_id'],auto_battle=True,device_serial='selected')
            self.assertEqual(resolve_battle_request(body,self.parser)[1].phase,1)
            with self.assertRaisesRegex(ValueError,'最多完成'):
                resolve_battle_request({**body,'options':{'max_quests':None}},self.parser)
            self.parser.quest_records[12]={'clearNum':1}
            self.assertTrue(all(r['simulation_supported'] and not r['supported'] for r in simulation_catalog(self.parser)))
