from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

from PIL import Image

from src.strategy.first_clear_progress import refine_quest_titles, read_card_progress, inspect_free_quest
from src.strategy.screen_detector import ScreenDetector, GameScreen
from src.strategy.smart_engine import SmartEngine


class TestQuestTitleRecheck(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.image = Image.open(Path(__file__).parent/'fixtures/traum_title_misread.png')
        cls.ocr = ScreenDetector.run_ocr(cls.image)

    @classmethod
    def tearDownClass(cls):
        cls.image.close()

    def test_actual_failed_card_recovers_exact_title_and_stage(self):
        engine = SmartEngine(MagicMock(), log_callback=lambda _: None)
        self.assertIsNone(engine._named_free_quest_card(self.ocr,'遍历之都',check_ap=False))
        fixed = refine_quest_titles(self.image,self.ocr,['遍历之都'])
        self.assertEqual(engine._named_free_quest_card(fixed,'遍历之都',check_ap=False),(1450,207))
        value = read_card_progress(self.image,fixed,{'id':123,'name':'遍历之都','phases':[1,2,3]})
        self.assertEqual((value['next_phase'],value['card_ap'],value['available_ap']),(1,21,3))
        self.assertFalse(value['completed'])
        self.assertTrue(any(text=='追历之都' for _,text,_ in self.ocr))

    def test_navigation_and_two_frame_inspection_do_not_scroll_visible_card(self):
        ctrl = MagicMock()
        ctrl.screencap.return_value = self.image
        engine = SmartEngine(ctrl,log_callback=lambda _: None)
        engine._last_screen_image = self.image
        engine.get_current_screen = MagicMock(return_value=(GameScreen.REGIONAL_MAP,{
            'ocr_results':self.ocr,'current_map':'死想显现界域 Traum','map_name':'Traum'}))
        entry = {'id':123,'name':'遍历之都','phases':[1,2,3], 'kind':'free',
                 'war':'死想显现界域 Traum','spot':'王道界域据点'}
        with patch('src.strategy.event_navigation.resolve_spot',return_value=entry):
            value = inspect_free_quest(engine,'q',entry)
        self.assertEqual(value['next_phase'],1)
        ctrl.click.assert_not_called()
        ctrl.swipe.assert_not_called()
        self.assertEqual(engine.get_current_screen.call_count,1)

    def test_extra_leading_character_requires_exact_crop_reread(self):
        engine = SmartEngine(MagicMock(), log_callback=lambda _: None)
        name = '遍历之都'
        words = [(box, '追遍历之都' if text == '追历之都' else text, score)
                 for box, text, score in self.ocr]
        self.assertIsNone(engine._named_free_quest_card(words, name, check_ap=False))
        fixed = refine_quest_titles(self.image, words, [name])
        self.assertEqual(engine._named_free_quest_card(fixed, name, check_ap=False), (1450, 207))

    def test_disagreement_low_confidence_or_wrong_title_cannot_authorize(self):
        for readings in ([('遍历之都',.9),('追历之都',.9)],
                         [('遍历之都',.9),('遍历之都',.4)],
                         [('追历之都',.9)]*2):
            ocr = MagicMock()
            ocr.text_recognizer.return_value = (readings,0)
            with patch.object(ScreenDetector,'get_ocr',return_value=ocr):
                self.assertEqual(refine_quest_titles(self.image,self.ocr,['遍历之都']),self.ocr)

    def test_no_free_card_context_cannot_repair_title(self):
        words = [row for row in self.ocr if row[1]!='自由关卡']
        with patch.object(ScreenDetector,'get_ocr') as ocr:
            self.assertEqual(refine_quest_titles(self.image,words,['遍历之都']),words)
        ocr.assert_not_called()

    def test_exact_title_does_not_add_ocr(self):
        words = [(box,'遍历之都' if text=='追历之都' else text,score) for box,text,score in self.ocr]
        with patch.object(ScreenDetector,'get_ocr') as ocr:
            self.assertEqual(refine_quest_titles(self.image,words,['遍历之都']),words)
        ocr.assert_not_called()
