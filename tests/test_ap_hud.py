import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

from src.strategy.ap_recovery import AppleRecovery, current_ap
from src.strategy.first_clear_progress import inspect_free_quest, read_card_progress
from src.strategy.screen_detector import ScreenDetector
from tests.test_ap_recovery import word
from tests.test_first_clear_mode import entry, observation


class TestHudAP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.image = Image.new('RGB', (1920, 1080))
        with Image.open(Path(__file__).parent / 'fixtures/ap_hud_missing_slash.png') as crop:
            cls.image.paste(crop, (250, 980))

    def test_missing_slash_is_recovered_from_actual_pixels_without_fixed_max_ap(self):
        words = [word('行动力37144', 364, 1012)]
        with self.assertRaises(ValueError):
            current_ap(words)
        self.assertEqual(current_ap(words, self.image), (37, 144))

    def test_scaled_capture_can_recover_the_same_hud(self):
        small = self.image.resize((1280, 720))
        self.assertEqual(current_ap([], small), (37, 144))

    def test_london_map_97_ap_is_read_from_the_hud_with_missing_full_frame_slash(self):
        image = Image.new('RGB', (1920, 1080))
        with Image.open(Path(__file__).parent / 'fixtures/ap_hud_london.png') as crop:
            image.paste(crop, (250, 980))
        rows = [word('行动力97143', 363, 1012), word('AP0', 1250, 450)]
        self.assertEqual(current_ap(rows, image), (97, 143))

    def test_complete_full_frame_read_has_no_extra_ocr(self):
        with patch.object(ScreenDetector, 'get_ocr') as get_ocr:
            self.assertEqual(current_ap([word('行动力37/144', 364, 1012)], self.image), (37, 144))
        get_ocr.assert_not_called()

    def test_full_width_numbers_and_slash_are_normalized(self):
        self.assertEqual(current_ap([word('行动力３７／１４４', 364, 1012)]), (37, 144))

    def test_duplicate_hud_or_prediction_is_never_chosen_by_guessing(self):
        for words in [[word('行动力37/144', 364, 1012), word('行动力38/144', 364, 1014)],
                      [word('行动力37/144', 960, 600)],
                      [word('回复后行动力181/144', 364, 1012)],
                      [word('等级159/190', 438, 942)]]:
            with self.subTest(words=words), self.assertRaises(ValueError):
                current_ap(words)
        with patch.object(ScreenDetector, 'get_ocr') as get_ocr, self.assertRaises(ValueError):
            current_ap([word('行动力37/144', 364, 1012)] * 2, self.image)
        get_ocr.assert_not_called()

    def local_read(self, texts, scores=None):
        engine = MagicMock()
        engine.text_recognizer.side_effect = [([(text, score)], None)
            for text, score in zip(texts, scores or [.9] * len(texts))]
        return patch.object(ScreenDetector, 'get_ocr', return_value=engine)

    def test_label_and_digits_must_agree_to_reject_false_leading_one(self):
        with self.local_read(['行动力37/144', '行动力37/144', '137/144', '137/144']):
            with self.assertRaisesRegex(ValueError, '不一致'):
                current_ap([], self.image)

    def test_scale_disagreement_or_low_confidence_is_rejected(self):
        for texts, scores in [(['行动力37/144', '行动力38/144', '37/144', '37/144'], None),
                              (['行动力37/144'], [.64]),
                              (['行动力37144'], None),
                              (['37/144'], None)]:
            with self.subTest(texts=texts), self.local_read(texts, scores), self.assertRaises(ValueError):
                current_ap([], self.image)

    def test_overflow_and_different_max_ap_remain_valid(self):
        for value in [(161, 144), (37, 160), (0, 160)]:
            ap, cap = value
            self.assertEqual(current_ap([word(f'行动力{ap}/{cap}', 364, 1012)]), value)
            with self.local_read([f'行动力{ap}/{cap}'] * 2 + [f'{ap}/{cap}'] * 2):
                self.assertEqual(current_ap([], self.image), value)
        with self.assertRaises(ValueError):
            current_ap([word('行动力37/0', 364, 1012)])

    def test_unreadable_pixels_do_not_split_concatenated_digits_or_reuse_old_ap(self):
        image = Image.new('RGB', (1920, 1080))
        with self.assertRaises(ValueError):
            current_ap([word('行动力37144', 364, 1012)], image)

    def test_recovered_37_ap_does_not_consume_an_apple_for_a_22_ap_quest(self):
        controller = MagicMock()
        recovery = AppleRecovery(controller)
        recovery.frame = MagicMock(return_value=(self.image, [word('行动力37144', 364, 1012)]))
        submit = MagicMock()
        self.assertIsNone(recovery.restore_once('bronze', 22, submit))
        controller.click.assert_not_called()
        submit.assert_not_called()


class TestCardHudIntegration(unittest.TestCase):
    def test_card_progress_uses_local_hud_fallback(self):
        with Image.open(Path(__file__).parent / 'fixtures/free_phase2.png') as image:
            rows = ScreenDetector.run_ocr(image)
            broken = [(box, text.replace('/', '') if text.startswith('行动力') else text, score)
                      for box, text, score in rows]
            value = read_card_progress(image, broken, entry(93040402))
        self.assertEqual((value['next_phase'], value['available_ap']), (2, 60))

    def inspect(self, values):
        engine = MagicMock()
        engine.is_cancelled.return_value = False
        engine.first_clear_observation_dir = None
        engine._inspected_quest_frame = None
        engine.ctrl.screencap.return_value = Image.new('RGB', (1920, 1080))
        with (patch.object(ScreenDetector, 'run_ocr', return_value=[]),
              patch.object(ScreenDetector, 'identify_regional_map', return_value=('map', 'war')),
              patch('src.strategy.first_clear_progress.read_card_progress',
                    side_effect=[observation(available=value) for value in values])):
            return inspect_free_quest(engine, 'q', entry())

    def test_ap_natural_recovery_by_one_is_allowed(self):
        self.assertEqual(self.inspect([37, 38])['available_ap'], 38)

    def test_disagreeing_ap_frames_stop_instead_of_accepting_false_137(self):
        for values in [[37, 137], [38, 37]]:
            with self.subTest(values=values), self.assertRaisesRegex(ValueError, '当前体力不一致'):
                self.inspect(values)

    def test_unknown_last_frame_does_not_use_first_frame_value(self):
        self.assertIsNone(self.inspect([37, None])['available_ap'])


if __name__ == '__main__':
    unittest.main()
