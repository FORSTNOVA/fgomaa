import unittest
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from PIL import Image
from src.strategy.auto_party_assembler import AutoPartyAssembler, support_scroll_thumb, support_update_prompt
from src.strategy.screen_detector import GameScreen, ScreenDetector


class TestFriendListUpdate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.image = Image.new('RGB', (1920, 1080))
        with Image.open(Path(__file__).parent/'fixtures/cn_support_update_header.jpg') as header:
            cls.image.paste(header, (570, 0))
        cls.header = ScreenDetector.run_ocr(cls.image)
        with Image.open(Path(__file__).parent/'fixtures/support_server_retry.webp') as image:
            cls.disconnected = image.convert('RGB')
        cls.retry_labels = ScreenDetector.run_ocr(cls.disconnected)

    def test_real_scroll_track_positions_and_false_white_strip(self):
        with Image.open(Path(__file__).parent/'fixtures/support_scroll_track.png') as strips:
            for i, expected in enumerate([(261,359), (355,453), (949,1060)]):
                frame = self.image.copy()
                frame.paste(strips.crop((28*i,0,28*(i+1),809)), (1868,256))
                self.assertEqual(support_scroll_thumb(frame), expected)
        frame.paste('white', (1868,256,1896,1065))
        self.assertIsNone(support_scroll_thumb(frame))

    def test_stationary_midpage_and_jittering_top_use_the_actual_scroll_thumb(self):
        def word(t,x,y):
            return ([(x-5,y-5),(x+5,y-5),(x+5,y+5),(x-5,y+5)],t,.98)

        pages = []
        with Image.open(Path(__file__).parent/'fixtures/support_scroll_track.png') as strips:
            for i in (0,1):
                image = self.image.copy()
                image.paste(strips.crop((i*28,0,(i+1)*28,809)),(1868,256))
                pages.append(image)
        state = dict(up=0, down=0, top_reads=0)
        ctrl = MagicMock(cancel_event=Event())
        def frame(**kwargs):
            return pages[0] if state['up']==4 and state['down']==0 else pages[1]
        def labels(img):
            rows = self.header + [word('从者',410,446), word('宝具',410,496)]
            if img is pages[0]:
                state['top_reads'] += 1
                rows.append(word('通灵·伊吹大明神缘起',810,490+state['top_reads']*6))
            if state['down']:
                rows.append(word('斯卡哈·斯卡蒂',760,446))
            return rows
        def swipe(x1,y1,x2,y2,**kwargs):
            if y2>y1:
                self.assertLess(state['up'],4, '滑块已置顶仍不断下拉')
                state['up'] += 1
            else:
                self.assertEqual(state['up'],4,'误把停在中途的相同名单当作顶部')
                self.assertGreaterEqual(state['top_reads'],2)
                state['down'] += 1
        ctrl.wait_for_still.side_effect = frame
        ctrl.swipe.side_effect = swipe
        assembler = AutoPartyAssembler(log_callback=lambda _:None)
        assembler.match_servant_in_region = MagicMock(return_value=(False,0,None))
        rec = SimpleNamespace(direction_name='Quick',party_servant_ids={3:503900},laplace={},slot3_friend_support='术斯卡蒂')
        with patch.object(ScreenDetector,'run_ocr',side_effect=labels), patch('src.strategy.auto_party_assembler.time.sleep'):
            self.assertEqual(assembler.select_support_on_support_screen(ctrl,rec,self.header),(700,446))
        ctrl.click.assert_not_called()

    def test_semiramis_rebound_missing_np_box_is_read_in_place(self):
        def word(t,x,y):
            return ([(x-4,y-4),(x+4,y-4),(x+4,y+4),(x-4,y+4)],t,.66)
        images = []
        with Image.open(Path(__file__).parent/'fixtures/semiramis_support_rebound.png') as regions:
            for i in range(4):
                frame = self.image.copy()
                frame.paste(regions.crop((i*126,0,i*126+28,809)),(1868,256))
                frame.paste(regions.crop((i*126+28,0,i*126+126,130)),(359,410))
                images.append(frame)
        self.assertEqual([support_scroll_thumb(im) for im in images],[(261,361)]*3+[(313,412)])
        missing = self.header+[word('西行者',598,437),word('从者',412,449)]
        target = self.header+[word('斯卡哈·斯卡蒂',700,396),word('从者',410,396),word('宝具',411,450)]
        rec = SimpleNamespace(direction_name='Quick',party_servant_ids={3:503900},laplace={},slot3_friend_support='术斯卡蒂')
        assembler = AutoPartyAssembler(log_callback=lambda _:None)
        assembler.match_servant_in_region = MagicMock(return_value=(False,0,None))
        ctrl = MagicMock(cancel_event=Event())
        ctrl.wait_for_still.side_effect = images
        with patch.object(ScreenDetector,'run_ocr',side_effect=[missing,missing,missing+[word('宝具',412,498)],target]), \
             patch('src.strategy.auto_party_assembler.time.sleep'):
            self.assertEqual(assembler.select_support_on_support_screen(ctrl,rec,self.header),(700,396))
        self.assertEqual([(c.args[1],c.args[3]) for c in ctrl.swipe.call_args_list],[(820,350)])
        # 滑块虽已抵顶，局部却没有宝具标签。静止复核后明确停止。
        blank = images[0].copy()
        blank.paste('black',(360,480,458,521))
        ctrl = MagicMock(cancel_event=Event())
        ctrl.wait_for_still.return_value = blank
        with patch.object(ScreenDetector,'run_ocr',return_value=missing), \
             self.assertRaisesRegex(ValueError,'连续六帧未核实'):
            assembler.select_support_on_support_screen(ctrl,rec,self.header)
        ctrl.swipe.assert_not_called()
        ctrl.click.assert_not_called()

    def search(self, mode, dialog_frame=None, dialog_labels=None):
        self.ctrl = MagicMock(cancel_event=Event())
        self.taps = []
        yes_position = (1260,844) if dialog_frame is not None else (1260,840)
        state = dict(page=1, generation=0, dialog=False, offline=False)
        def word(text, x, y):
            return ([[x-4,y-4],[x+4,y-4],[x+4,y+4],[x-4,y+4]], text, .95)
        def labels(_):
            if state['offline']:
                return self.retry_labels
            if state['dialog']:
                if dialog_labels is not None:
                    return dialog_labels
                body = '将更新「助战选择」界面的成员列表。'
                if mode == 'cooldown':
                    body = '列表更新后请等待30秒。'
                if mode == 'wrong':
                    body = '是否要退出本关卡？'
                return [word('列表更新',960,202), word(body,960,455), word('是否确认执行？',960,530),
                        word('否',660,840), word('是',1260,840)]
            name = '斯卡哈·斯卡蒂' if state['generation'] and state['page'] == 2 and mode in ('success','retry_update') else '其他'
            player = '玩家斯卡蒂' if state['generation'] else '玩家'
            return [*self.header, word('从者',410,440), word(name,720,440),
                    word(f"{player}{state['generation']}_{state['page']}",700,365)]
        def swipe(x1,y1,x2,y2,**kwargs):
            self.assertFalse(state['dialog'])
            state['page'] = max(0,state['page']-1) if y2>y1 else min(2,state['page']+1)
        def click(x,y,**kwargs):
            self.taps.append((x,y))
            if (x,y) == ScreenDetector.server_dialog(self.retry_labels)[1]['retry_coord']:
                self.assertTrue(state['offline'])
                state['offline'] = False
            elif (x,y) == (1397,179):
                self.assertEqual((state['page'],state['generation']), (2,0))
                state['dialog'] = True
                state['offline'] = mode == 'retry_update'
                if mode == 'cancel':
                    self.ctrl.cancel_event.set()
            elif (x,y) == yes_position:
                self.assertTrue(state['dialog'])
                state.update(page=0,generation=1,dialog=False)
            else:
                self.fail(f'未预期的点击 {x,y}')
        self.ctrl.click.side_effect = click
        self.ctrl.swipe.side_effect = swipe
        self.ctrl.wait_for_still.return_value = self.image
        wrong_class = Image.new('RGB', (1920, 1080))
        self.ctrl.screencap.side_effect = lambda **_: dialog_frame if dialog_frame is not None and state['dialog'] else (
            wrong_class if mode == 'other_class' and state['generation'] else self.image)
        assembler = AutoPartyAssembler(log_callback=lambda _:None)
        assembler.match_servant_in_region = MagicMock(return_value=(False,0,None))
        rec = SimpleNamespace(direction_name='Quick', party_servant_ids={3:503900},
                              laplace={}, slot3_friend_support='助战 斯卡哈·斯卡蒂(Caster)')
        with patch.object(ScreenDetector,'run_ocr',side_effect=labels), patch('src.strategy.auto_party_assembler.time.sleep'):
            return assembler.select_support_on_support_screen(self.ctrl, rec, self.header)

    def test_exhaust_current_class_confirm_update_and_find_same_servant_on_new_list(self):
        self.assertEqual(self.search('success'), (700,440))
        self.assertEqual(self.taps, [(1397,179), (1260,840)])

    def test_real_circus_refresh_requires_same_modal_text_and_both_button_glyphs(self):
        frame = self.image.copy()
        with Image.open(Path(__file__).parent/'fixtures/support_update_dialog.webp') as source:
            for a,b,y in [(0,75,160),(75,180,460),(180,285,795)]:
                frame.paste(source.crop((0,a,1050,b)),(435,y))
        rows = ScreenDetector.run_ocr(frame)
        self.assertTrue(support_update_prompt(rows))
        # 完整原帧扫描漏掉了两枚单字，不把实图裁切后偶然检出的单字当作测试输入。
        rows = [r for r in rows if r[1].strip() not in ('否','是')]
        self.assertEqual(self.search('success',frame,rows),(700,440))
        self.assertEqual(self.taps,[(1397,179),(1260,844)])
        wrong = frame.copy()
        wrong.paste(frame.crop((570,795,750,895)),(1170,795))
        for image,labels in [(wrong,rows),(frame,[r for r in rows if '是否确认执行' not in r[1]]),
                             (frame,[r for r in rows if r[1].strip() != '列表更新'])]:
            with self.assertRaisesRegex(ValueError,'未确认助战列表更新正文'):
                self.search('success',image,labels)
            self.assertEqual(self.taps,[(1397,179)])

    def test_cooldown_wrong_confirmation_and_cancellation_do_not_tap_yes(self):
        for mode, reason in [('cooldown','更新受限'), ('wrong','未确认助战列表更新正文'), ('cancel','已取消')]:
            with self.subTest(mode=mode), self.assertRaisesRegex((ValueError,RuntimeError),reason):
                self.search(mode)
            self.assertEqual(self.taps, [(1397,179)])

    def test_missing_target_after_update_never_updates_twice_or_replaces_target(self):
        with self.assertRaisesRegex(ValueError,'再次到底.*503900'):
            self.search('missing')
        self.assertEqual(self.taps, [(1397,179), (1260,840)])

    def test_updated_roster_without_original_class_highlight_stops(self):
        with self.assertRaisesRegex(ValueError, '未核对到 Caster 职阶的新名单'):
            self.search('other_class')
        self.assertEqual(self.taps, [(1397,179), (1260,840)])

    def test_connection_lost_during_update_resumes_pending_confirmation_only(self):
        self.assertEqual(self.search('retry_update'),(700,440))
        self.assertEqual(self.taps,[(1397,179),ScreenDetector.server_dialog(self.retry_labels)[1]['retry_coord'],(1260,840)])

    def test_real_retry_over_support_returns_to_same_caster_and_uses_its_named_row(self):
        screen, info = ScreenDetector.server_dialog(self.retry_labels)
        self.assertEqual(screen,GameScreen.SERVER_RETRY)
        self.assertTrue(1245 <= info['retry_coord'][0] <= 1270)
        ctrl = MagicMock(cancel_event=Event())
        ctrl.wait_for_still.return_value = self.disconnected
        ctrl.screencap.return_value = self.image
        ctrl.centered_x.side_effect = lambda ratio: round(1920*ratio)
        def word(text,x,y):
            return ([(x-3,y-3),(x+3,y-3),(x+3,y+3),(x-3,y+3)],text,.95)
        page = self.header + [word('玩家斯卡蒂',700,365),word('从者',410,440),word('斯卡哈·斯卡蒂',720,440)]
        rec = SimpleNamespace(direction_name='Quick',party_servant_ids={3:503900},laplace={},slot3_friend_support='术斯卡蒂')
        with patch.object(ScreenDetector,'run_ocr',side_effect=lambda img:self.retry_labels if img is self.disconnected else page), \
             patch('src.strategy.auto_party_assembler.time.sleep'):
            point = AutoPartyAssembler().select_support_on_support_screen(ctrl,rec,self.header)
        self.assertEqual(point,(700,440))
        ctrl.click.assert_called_once_with(*info['retry_coord'], delay_after=.6)
        ctrl.swipe.assert_not_called()

    def test_incomplete_or_maintenance_never_taps_and_persistent_retry_stops_at_two(self):
        def token(t):
            return ([(900,418),(990,418),(990,438),(900,438)],t,.99)
        incomplete = [r for r in self.retry_labels if r[1] != '退出']
        rec = SimpleNamespace(direction_name='Quick',party_servant_ids={3:503900},laplace={},slot3_friend_support='术斯卡蒂')
        for rows, reason, taps in [(incomplete,'未完整确认',0),([token('服务器维护中'),token('预计开放时间')],'维护中',0),
                                   (self.retry_labels,'重试连接两次',2)]:
            ctrl = MagicMock(cancel_event=Event())
            ctrl.wait_for_still.return_value = ctrl.screencap.return_value = self.disconnected
            with self.subTest(reason=reason), patch.object(ScreenDetector,'run_ocr',return_value=rows), \
                 patch('src.strategy.auto_party_assembler.time.sleep'), self.assertRaisesRegex((ValueError,RuntimeError),reason):
                AutoPartyAssembler().select_support_on_support_screen(ctrl,rec,self.header)
            self.assertEqual(ctrl.click.call_count,taps)
            self.assertTrue(all(c.args == ScreenDetector.server_dialog(self.retry_labels)[1]['retry_coord']
                                for c in ctrl.click.call_args_list))
            ctrl.swipe.assert_not_called()

    def test_reconnect_during_class_change_rechecks_the_active_border_before_choosing(self):
        ctrl = MagicMock(cancel_event=Event())
        other = Image.new('RGB',(1920,1080))
        ctrl.wait_for_still.return_value = other
        state = {'phase':'wrong'}
        def tap(x,y,**kwargs):
            if (x,y) == (643,192):
                state['phase'] = 'right' if state['phase']=='restored' else 'offline'
            elif (x,y) == ScreenDetector.server_dialog(self.retry_labels)[1]['retry_coord']:
                state['phase'] = 'restored'
            else:
                self.fail(f'意外输入 {(x,y)}')
        def frame(**kwargs):
            return {'offline':self.disconnected,'restored':other,'right':self.image}[state['phase']]
        ctrl.click.side_effect = tap
        ctrl.screencap.side_effect = frame
        def rows(img):
            if img is self.disconnected:
                return self.retry_labels
            y = 435 if img is self.image else 700
            box = lambda x: [(x-5,y-5),(x+5,y-5),(x+5,y+5),(x-5,y+5)]
            return [*self.header,(box(410),'从者',.99),(box(710),'斯卡哈·斯卡蒂',.99)]
        rec = SimpleNamespace(direction_name='Quick',party_servant_ids={3:503900},laplace={},slot3_friend_support='术斯卡蒂')
        with patch.object(ScreenDetector,'run_ocr',side_effect=rows),patch('src.strategy.auto_party_assembler.time.sleep'):
            point = AutoPartyAssembler(log_callback=lambda _: None).select_support_on_support_screen(ctrl,rec,self.header)
        self.assertEqual(point,(700,435))
        self.assertEqual([c.args for c in ctrl.click.call_args_list],
                         [(643,192),ScreenDetector.server_dialog(self.retry_labels)[1]['retry_coord'],(643,192)])


class TestSupportSearch(unittest.TestCase):
    def run_search(self, target_page, rotation=True):
        state = {'page': 2}
        ctrl = MagicMock(cancel_event=None)
        def word(text, y):
            return ([[650,y-10],[750,y-10],[750,y+10],[650,y+10]], text, .95)
        def frame(**kwargs):
            img = Image.new('RGB', (1920,1080))
            img.info['ocr'] = [word('玩家' + str(state['page']), 350)]
            if state['page'] == target_page:
                img.info['ocr'].append(word('Archetype：Earth', 500))
            return img
        def swipe(x1,y1,x2,y2,**kwargs):
            state['page'] = max(0,state['page']-1) if y2>y1 else min(6,state['page']+1)
        ctrl.screencap.side_effect = frame
        ctrl.wait_for_still.side_effect = frame
        ctrl.swipe.side_effect = swipe
        assembler = AutoPartyAssembler(log_callback=lambda _:None)
        assembler.match_servant_in_region = MagicMock(return_value=(False,0,None))
        rec = SimpleNamespace(direction='MultiDPS' if rotation else 'Arts',
                              direction_name='test', laplace={}, slot3_friend_support='助战 阿尔托莉雅·Caster', party_servant_ids={3:2300500} if rotation else {})
        with patch('src.strategy.auto_party_assembler.ScreenDetector.run_ocr', side_effect=lambda img:img.info['ocr']), \
             patch('src.strategy.auto_party_assembler.time.sleep'):
            result = assembler.select_support_on_support_screen(ctrl,rec)
        return result, ctrl

    def test_target_below_three_pages_is_found_after_returning_to_top(self):
        result, ctrl = self.run_search(5)
        self.assertEqual(result,(700,500))
        self.assertGreater(ctrl.swipe.call_count,5)

    def test_reaches_bottom_and_stops_without_arbitrary_support(self):
        for rotation in (True,False):
            result,ctrl = self.run_search(100,rotation)
            self.assertIsNone(result)
            self.assertLess(ctrl.swipe.call_count,25)

    def test_same_name_in_other_class_is_not_selected_before_filtering(self):
        def word(text, y):
            return ([[650,y-10],[750,y-10],[750,y+10],[650,y+10]], text, .95)
        ctrl = MagicMock(cancel_event=None)
        image = Image.new('RGB', (1920,1080))
        ctrl.wait_for_still.return_value = image
        assembler = AutoPartyAssembler(log_callback=lambda _:None)
        assembler.match_servant_in_region = MagicMock(return_value=(False,0,None))
        rec = SimpleNamespace(direction='Arts', direction_name='test', laplace={}, slot3_friend_support='助战 阿尔托莉雅·Caster', party_servant_ids={})
        stale_berserker = [word('阿尔托莉雅',763)]
        with patch('src.strategy.auto_party_assembler.ScreenDetector.run_ocr', return_value=[word('阿尔托莉雅',470)]):
            result = assembler.select_support_on_support_screen(ctrl,rec,initial_ocr=stale_berserker)
        self.assertEqual(result,(700,470))
        ctrl.click.assert_called_once_with(605,180,delay_after=1.5)

    def test_quick_plan_uses_the_recommended_caster_skadi_tab(self):
        ctrl = MagicMock(cancel_event=None)
        ctrl.wait_for_still.return_value = Image.new('RGB',(1920,1080))
        rec = SimpleNamespace(direction='Quick', direction_name='test', party_servant_ids={},
                              laplace={}, slot3_friend_support='助战 斯卡哈·斯卡蒂(Caster)')
        word = ([[650,480],[750,480],[750,500],[650,500]], '斯卡哈·斯卡蒂', .98)
        assembler = AutoPartyAssembler(log_callback=lambda _:None)
        with patch('src.strategy.auto_party_assembler.ScreenDetector.run_ocr', return_value=[word]):
            self.assertEqual(assembler.select_support_on_support_screen(ctrl, rec, initial_ocr=[]), (700,490))
        ctrl.click.assert_called_once_with(605,180,delay_after=1.5)

    def test_no_target_in_requested_class_does_not_reuse_other_class_name(self):
        ctrl = MagicMock(cancel_event=None)
        ctrl.wait_for_still.return_value = Image.new('RGB',(1920,1080))
        assembler = AutoPartyAssembler(log_callback=lambda _:None)
        assembler.match_servant_in_region = MagicMock(return_value=(False,0,None))
        rec = SimpleNamespace(direction='Arts', direction_name='test', laplace={}, slot3_friend_support='助战 阿尔托莉雅·Caster', party_servant_ids={})
        box = [[650,750],[750,750],[750,770],[650,770]]
        with patch('src.strategy.auto_party_assembler.ScreenDetector.run_ocr',return_value=[]):
            # A stable row is needed to detect both ends of the list.
            with patch('src.strategy.auto_party_assembler.ScreenDetector.run_ocr',return_value=[(box,'其他术阶',.95)]):
                self.assertIsNone(assembler.select_support_on_support_screen(ctrl,rec,initial_ocr=[(box,'阿尔托莉雅',.95)]))


if __name__ == '__main__':
    unittest.main()
