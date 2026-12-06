import unittest
from pathlib import Path
from unittest.mock import MagicMock,patch
from PIL import Image
import numpy as np
from src.core.controller import FGOController
from src.strategy.anchor_verifier import AnchorVerifier


class TestCardFrameFreshness(unittest.TestCase):
    def setUp(self):
        self.ctrl=object.__new__(FGOController)
        self.ctrl.cancel_event=None
        self.ctrl.log=MagicMock()
        self.ctrl.click=MagicMock()
        self.ctrl._safe_sleep=MagicMock()
        self.enterContext(patch("src.core.controller.AnchorVerifier.is_attack_button_ready",return_value=True))
        self.ctrl._read_skill_dialog=MagicMock(return_value=[])
        self.opening=Image.new('RGB',(1920,1080),'red')
        self.addCleanup(self.opening.close)
        self.settled=Image.open(Path(__file__).parent/'fixtures/command_cards_percival.png')
        self.addCleanup(self.settled.close)
        self.ctrl.screencap=MagicMock(side_effect=[self.settled,self.opening,self.settled])

    def test_normal_attack_uses_current_card_faces_after_tray_opening(self):
        with patch('src.core.controller.AnchorVerifier.is_card_select_back_button_present',return_value=True):
            self.assertTrue(self.ctrl.select_attack_and_np(None,preferred_color='Arts'))
        self.assertEqual([c.args[:2] for c in self.ctrl.click.call_args_list],
                         [(1725,900),(225,750),(562,750),(1350,750)])

    def test_np_followup_uses_current_card_faces_after_np_selected(self):
        with patch('src.core.controller.AnchorVerifier.is_card_select_back_button_present',return_value=True):
            self.assertTrue(self.ctrl.select_attack_and_np(1,preferred_color='Quick'))
        self.assertEqual([c.args[:2] for c in self.ctrl.click.call_args_list],
                         [(1725,900),(700,320),(1762,750),(225,750)])
        self.assertEqual(self.ctrl.last_np_followup_colors, ('Quick', 'Arts'))
        self.ctrl.open_command_cards=MagicMock(return_value=None)
        self.assertFalse(self.ctrl.select_attack_and_np(1,preferred_color='Arts'))
        self.assertEqual(self.ctrl.last_np_followup_colors, ())

    def test_recorded_chain_keeps_np_order_and_chooses_normal_card_from_live_hand(self):
        with patch('src.core.controller.AnchorVerifier.is_card_select_back_button_present', return_value=True):
            self.assertTrue(self.ctrl.play_recorded_cards((3, None, 1), ('Quick', 'Buster', 'Arts')))
        self.assertEqual([c.args[:2] for c in self.ctrl.click.call_args_list],
                         [(1725, 900), (1220, 320), (1762, 750), (700, 320)])

    def test_unconfirmed_first_np_stops_without_adding_any_regular_cards(self):
        self.ctrl.open_command_cards=MagicMock(return_value=self.settled)
        self.ctrl.screencap=MagicMock(return_value=self.settled)
        with patch('src.core.controller.AnchorVerifier.is_card_select_back_button_present',return_value=True):
            self.assertFalse(self.ctrl.select_attack_and_np(1,first_np_region='CN'))
        self.assertEqual([c.args for c in self.ctrl.click.call_args_list],[(700,320)])
        self.assertEqual(self.ctrl.screencap.call_count,7)

    def test_first_marker_must_appear_at_the_selected_np_before_followups(self):
        self.ctrl.open_command_cards=MagicMock(return_value=self.settled)
        self.ctrl.screencap=MagicMock(return_value=self.settled)
        with (patch('src.core.controller.AnchorVerifier.is_card_select_back_button_present',return_value=True),
              patch('src.core.controller.AnchorVerifier.first_np_marked',side_effect=[False,False,True]) as first):
            self.assertTrue(self.ctrl.select_attack_and_np(2,first_np_region='JP'))
        self.assertEqual([c.args[1] for c in first.call_args_list],[2,2,2])
        self.assertEqual([c.args for c in self.ctrl.click.call_args_list][:1],[(960,320)])
        self.assertEqual(len(self.ctrl.click.call_args_list),3)

    def test_cn_musashi_real_first_only_and_unselected_cards(self):
        regions = []
        with Image.open(Path(__file__).parent/'fixtures/cn_musashi_np_order.webp') as sample:
            for i in range(3):
                frame = Image.new('RGB',(1920,1080))
                for j,x in enumerate((610,960,1310)):
                    frame.paste(sample.crop((200*j,97*i,200*(j+1),97*(i+1))), (x-90,267))
                regions.append(frame)
        with Image.open(Path(__file__).resolve().parents[1]/'data/templates/cn_first_np_selected.png') as marker:
            template = np.array(marker)
        for i, frame in enumerate(regions):
            self.assertEqual([bool(AnchorVerifier.cn_first_np_marked(frame,slot,template)) for slot in (1,2,3)],
                             [i > 0,False,False])
        # 保留「行动」和原横线，另加一划；相同前缀不能证明首位。
        two_strokes = regions[1].copy()
        two_strokes.paste('white',(652,303,692,310))
        self.assertFalse(AnchorVerifier.cn_first_np_marked(two_strokes,1,template))
        self.ctrl.open_command_cards = MagicMock(return_value=regions[0])
        self.ctrl.screencap = MagicMock(side_effect=[regions[0],regions[1],self.settled])
        with patch.object(AnchorVerifier,'is_card_select_back_button_present',return_value=True):
            self.assertTrue(self.ctrl.select_attack_and_np(1,first_np_region='CN'))
        self.assertEqual([c.args for c in self.ctrl.click.call_args_list],[(700,320),(225,750),(562,750)])


if __name__=='__main__':unittest.main()
