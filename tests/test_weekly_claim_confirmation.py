import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from PIL import Image, ImageDraw
from src.core.controller import FGOController
from src.strategy.screen_detector import GameScreen, ScreenDetector
from src.strategy.weekly_missions import WeeklyMissions, WeeklySnapshot

def word(text,x,y):
    return ([[x-20,y-10],[x+20,y-10],[x+20,y+10],[x-20,y+10]],text,.95)

class TestClaimConfirmation(unittest.TestCase):
    def test_claimed_label_on_reward_icon_is_not_just_a_completion_stamp(self):
        cards=WeeklyMissions.extract_cards([word('击败20个敌人',1200,450),
            word('20/20',960,570),word('已获取',1740,515)])
        self.assertTrue(cards[0]['claimed'])

    def test_live_seven_slash_seven_is_recovered_when_ocr_reads_717(self):
        frame=Image.new('RGB',(1920,1080),(100,100,100))
        frame.paste(Image.open(Path(__file__).parent/'fixtures/weekly_claimed_counter.png'),(1270,280))
        ImageDraw.Draw(frame).rectangle((1070,185,1250,245),fill=(40,170,240))
        full=[word('周常',1160,215),word('717',1340,320)]
        recognize=ScreenDetector.run_ocr
        def ocr(img):
            return list(full) if img.size==(1920,1080) else recognize(img)
        ctrl=MagicMock()
        ctrl.wait_for_still.return_value=frame
        scanner=WeeklyMissions(SimpleNamespace(ctrl=ctrl,log=MagicMock()))
        with patch.object(ScreenDetector,'run_ocr',side_effect=ocr):
            _,words=scanner.read()
        self.assertEqual(scanner.summary(words),(7,7))
        hud=Image.open(Path(__file__).parent/'fixtures/weekly_claimed_counter.png').convert('RGB')
        draw=ImageDraw.Draw(hud)
        draw.rectangle((67,20,78,65),fill=(0,0,0))
        draw.rectangle((71,27,74,60),fill=(255,255,255))
        self.assertEqual(scanner.restore_counter_separator(hud,'717'),'717')

    def test_live_button_missing_from_fullscreen_ocr_is_read_from_crop(self):
        frame=Image.new('RGB',(1920,1080),(100,100,100))
        frame.paste(Image.open(Path(__file__).parent/'fixtures/weekly_claim_button.png'),(1000,880))
        words=[word('领取确认',960,70),word('是否领取全部报酬？',960,820)]
        button=WeeklyMissions.claim_confirmation_button(frame,words)
        self.assertIsNotNone(button)
        self.assertTrue(1200<=button[0]<=1300 and 900<=button[1]<=970)
        # 即使图片有领取按钮，没有确认标题和问题时也不提交。
        self.assertIsNone(WeeklyMissions.claim_confirmation_button(frame,words[:1]))
        self.assertIsNone(WeeklyMissions.claim_confirmation_button(frame,words[1:]))

    def test_split_local_prompt_and_low_score_button_require_both_dialog_anchors(self):
        frame = Image.new("RGB", (1920, 1080))
        crops = [[word("领取确认", 500, 100)],
                 [word("送至礼物盒", 500, 90), word("部分道具被", 280, 90)], []]
        with patch.object(ScreenDetector, "run_ocr", side_effect=crops), patch.object(ScreenDetector, "get_ocr") as engine:
            engine.return_value.text_recognizer.return_value = ([("领 取", .511)], 0)
            self.assertEqual(WeeklyMissions.claim_confirmation_button(frame, []), (1260, 937))

    def test_claim_waits_for_dialog_and_retries_result_close_before_rescan(self):
        frame = Image.new("RGB", (1920, 1080))
        ImageDraw.Draw(frame).rectangle((1070, 185, 1250, 245), fill=(40, 170, 240))
        weekly = [word("周常", 1160, 215), word("全部领取", 1720, 320)]
        confirm = [word("领取确认", 960, 80), word("每次最多可以领取", 960, 830), word("领取", 1250, 930)]
        result = [word("领取结果", 960, 230)]
        engine = MagicMock()
        engine.is_cancelled.return_value = False
        engine.navigate_to_main_menu.return_value = True
        scanner = WeeklyMissions(engine)
        frames = [weekly, weekly, confirm, result, result, weekly]
        scanner.read = MagicMock(side_effect=[(frame, words) for words in frames])
        checkpoints = []
        def scan(leave):
            checkpoints.append(scanner.read.call_count)
            return WeeklySnapshot(success=True, objectives_complete=True, all_claimed=len(checkpoints) == 2)

        scanner.scan = scan
        close_reads = iter([[], [word("关闭", 920, 500)]])
        def local(crop):
            return next(close_reads) if crop.size == (1840, 660) else []

        with patch.object(ScreenDetector, "run_ocr", side_effect=local), patch("src.strategy.weekly_missions.time.sleep"):
            self.assertTrue(scanner.claim())
        self.assertEqual(checkpoints, [0, 6])
        self.assertEqual([c.args for c in engine.ctrl.click.call_args_list], [(1720, 320), (1250, 930), (960, 930)])

    def test_ultrawide_enter_reads_center_stage_and_maps_tab_click(self):
        ctrl = object.__new__(FGOController)
        ctrl.width, ctrl.height = 2640, 1216
        ctrl.click = MagicMock()
        wide = Image.new("RGB", (2640, 1216), "red")
        wide.paste("blue", (239, 0, 2401, 1216))
        ctrl.wait_for_still = MagicMock(return_value=wide)
        words = [word("周常", 1160, 215), word("全部", 1530, 320), word("7/7", 1340, 320)]
        engine = SimpleNamespace(ctrl=ctrl, log=MagicMock(), is_cancelled=lambda: False,
                                 get_current_screen=lambda: (GameScreen.MASTER_MISSIONS, {"ocr_results": words}))
        with patch.object(ScreenDetector, "run_ocr", return_value=words) as read:
            self.assertTrue(WeeklyMissions(engine).enter())
        stage = read.call_args.args[0]
        self.assertEqual(stage.size, (1920, 1080))
        self.assertEqual(stage.getpixel((0, 540)), (0, 0, 255))
        ctrl.click.assert_called_once_with(1124, 215, delay_after=0.8)

if __name__=='__main__':
    unittest.main()
