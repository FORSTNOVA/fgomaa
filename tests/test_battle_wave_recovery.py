import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from PIL import Image

from src.strategy.screen_detector import ScreenDetector, GameScreen
from src.strategy.anchor_verifier import AnchorVerifier


class TestBattleWaveRecovery(unittest.TestCase):
    def test_empress_single_wave_requires_two_live_ready_frames_and_all_three_glyphs(self):
        from src.strategy.smart_engine import SmartEngine
        from src.strategy.screen_detector import _wave_masks
        fixtures = Path(__file__).parent/'fixtures'
        with Image.open(fixtures/'combat_ready_traum.jpg') as ready:
            frame = ready.convert('RGB')
        with Image.open(fixtures/'empress_plus_final_wave_11.png') as independent:
            frame.paste(independent,(1310,12))
        self.assertEqual(ScreenDetector.read_battle_counter(frame),(1,1))
        wide = Image.new('RGB',(2400,1080))
        wide.paste(frame,(240,0))
        wrong = frame.copy()
        wrong.paste(Image.fromarray(_wave_masks()[1,2].astype('uint8')*255),(1323,23))
        no_slash = frame.copy()
        no_slash.paste('black',(1352,23,1367,54))
        self.assertIsNone(ScreenDetector.read_battle_counter(no_slash))
        loading = Image.new('RGB',(1920,1080))
        turn = SimpleNamespace(master_skills=[],skills=[])
        for images, result in [([loading,frame,wide],True),([frame,wrong],False),
                               ([frame,loading,wide,loading],False)]:
            engine = Mock(current_recommendation=SimpleNamespace(laplace={'passed':True,'waves':[1]}))
            engine.is_cancelled.return_value = False
            engine.ctrl.screencap.side_effect = images
            with self.subTest(result=result), patch('src.strategy.smart_engine.time.sleep'):
                self.assertEqual(SmartEngine._execute_turn_actions(engine,turn,1),result)
            self.assertEqual(engine.ctrl.screencap.call_count,len(images))

    def test_night_final_wave_counter_with_slash_shadow(self):
        frame = Image.new('RGB', (1920,1080))
        frame.paste(Image.open(Path(__file__).parent/'fixtures/rank_night_wave_22.png'),(1305,5))
        self.assertEqual(ScreenDetector.read_battle_counter(frame), (2,2))

    def test_japanese_night_counter_reads_both_final_wave_layouts(self):
        for name, count in [('jp_emiya_wave_two.png', 2), ('jp_emiya_wave_three.png', 3)]:
            with self.subTest(count=count):
                frame = Image.new('RGB', (1920, 1080))
                with Image.open(Path(__file__).parent / 'fixtures' / name) as hud:
                    frame.paste(hud, (1310, 12))
                self.assertEqual(ScreenDetector.read_battle_counter(frame), (count, count))

    def test_visual_counter_requires_both_digits_and_the_actual_slash(self):
        from src.strategy.screen_detector import _wave_masks
        frame = Image.new('RGB',(1920,1080))
        glyphs = _wave_masks()[1,2]
        frame.paste(Image.fromarray(glyphs.astype('uint8')*255).convert('RGB'), (1323,23))
        with patch.object(ScreenDetector,'get_ocr') as mock:
            mock.return_value.text_recognizer.return_value = ([],None)
            self.assertEqual(ScreenDetector.read_battle_counter(frame),(1,2))
            frame.paste((0,0,0),(1352,23,1367,54))
            self.assertIsNone(ScreenDetector.read_battle_counter(frame))

    def test_live_hud_recovers_second_wave_when_fullscreen_ocr_misses_it(self):
        image = Image.new('RGB',(1920,1080),(100,100,100))
        image.paste(Image.open(Path(__file__).parent/'fixtures/battle_wave_two.png'),(1150,0))
        real_ocr = ScreenDetector.run_ocr
        def recognize(frame):
            return [] if frame.size == (1920,1080) else real_ocr(frame)
        with patch.object(ScreenDetector,'run_ocr',side_effect=recognize), \
             patch('src.strategy.screen_detector.AnchorVerifier.is_attack_button_ready',return_value=True), \
             patch('src.strategy.screen_detector.AnchorVerifier.is_card_select_back_button_present',return_value=False):
            screen, _, details = ScreenDetector.detect(image)
        self.assertEqual(screen,GameScreen.BATTLE_COMBAT)
        self.assertEqual(details['wave'],2)
        self.assertEqual(details['turn'],2)

    def test_missing_wave_never_returns_actionable_combat(self):
        with patch.object(ScreenDetector,'run_ocr',return_value=[]), \
             patch('src.strategy.screen_detector.AnchorVerifier.is_attack_button_ready',return_value=True), \
             patch('src.strategy.screen_detector.AnchorVerifier.is_card_select_back_button_present',return_value=False):
            screen, _, details = ScreenDetector.detect(Image.new('RGB',(1920,1080),(100,100,100)))
        self.assertEqual(screen,GameScreen.UNKNOWN)
        self.assertNotIn('wave',details)

    def test_joined_digits_cannot_match_a_suffix_as_wave_one(self):
        box=[[1320,20],[1410,20],[1410,60],[1320,60]]
        for text in ('21/3','321/3','2/31','BATTLE 21/3'):
            with self.subTest(text=text):
                self.assertIsNone(AnchorVerifier.extract_battle_wave([(box,text,.99)]))

    def test_actual_joined_digit_hud_is_recovered_by_crop(self):
        image=Image.new('RGB',(1920,1080),(100,100,100))
        image.paste(Image.open(Path(__file__).parent/'fixtures/battle_wave_two_joined_digits.png'),(1150,0))
        box=[[1320,20],[1410,20],[1410,60],[1320,60]]
        real_ocr=ScreenDetector.run_ocr
        def recognize(frame):
            return [(box,'21/3',.99)] if frame.size==(1920,1080) else real_ocr(frame)
        with patch.object(ScreenDetector,'run_ocr',side_effect=recognize), \
             patch('src.strategy.screen_detector.AnchorVerifier.is_attack_button_ready',return_value=True), \
             patch('src.strategy.screen_detector.AnchorVerifier.is_card_select_back_button_present',return_value=False):
            screen,_,details=ScreenDetector.detect(image)
        self.assertEqual(screen,GameScreen.BATTLE_COMBAT)
        self.assertEqual(details['wave'],2)
        self.assertIn('battle_counter_ocr',details)


if __name__ == '__main__':
    unittest.main()
