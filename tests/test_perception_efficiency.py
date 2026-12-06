import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock,patch
from PIL import Image

from src.core.controller import FGOController
from src.strategy.screen_detector import ScreenDetector,GameScreen
from src.strategy.anchor_verifier import AnchorVerifier
from src.strategy.craft_essence_picker import CraftEssencePicker,EquipmentError
from src.strategy.first_clear_progress import inspect_free_quest
from src.strategy.quest_battle import QuestBattleExecutor
from tests.test_craft_essence_picker import target,word
from tests.test_first_clear_mode import entry,observation
from tests import test_party_assembly_safety as party_tests


class TestCombatPerceptionEfficiency(unittest.TestCase):
    def setUp(self):
        self.image=Image.new('RGB',(1920,1080))

    def controller(self):
        ctrl=object.__new__(FGOController);ctrl.cancel_event=None
        ctrl.log=MagicMock();ctrl._safe_sleep=MagicMock();ctrl.click=MagicMock()
        return ctrl

    def test_dialog_roi_translates_absolute_button_coordinates(self):
        local=[word('关闭',400,665)]
        with (patch.object(ScreenDetector,'run_ocr',return_value=local) as ocr,
              patch.object(AnchorVerifier,'is_skill_confirm_dialog_open',return_value=False),
              patch.object(AnchorVerifier,'is_skill_target_dialog_open',return_value=False)):
            result=ScreenDetector.read_combat_dialog(self.image)
        self.assertEqual(ocr.call_args.args[0].size,(800,780))
        self.assertEqual(ScreenDetector.find_text_coordinate(result,'关闭'),(960,845))

    def test_unclear_modal_and_roi_failure_fall_back_to_full_frame(self):
        full=[word('技能使用',960,400)]
        for failure in [[],RuntimeError('local OCR failed')]:
            with self.subTest(failure=failure),patch.object(ScreenDetector,'run_ocr',side_effect=[failure,full]) as ocr,\
                 patch.object(AnchorVerifier,'is_skill_confirm_dialog_open',return_value=True):
                self.assertEqual(ScreenDetector.read_combat_dialog(self.image),full)
                self.assertEqual([c.args[0].size for c in ocr.call_args_list],[(800,780),(1920,1080)])

    def test_both_ocr_failures_stop_without_clicking(self):
        ctrl=self.controller();ctrl.screencap=MagicMock(return_value=self.image)
        with patch.object(ScreenDetector,'run_ocr',side_effect=RuntimeError('OCR unavailable')):
            self.assertFalse(ctrl.wait_for_combat_command_ready())
        ctrl.click.assert_not_called()

    def test_synthetic_modal_labels_are_preserved_by_real_roi_ocr(self):
        for kind,text in [('confirm','技能使用'),('target','请选择对象'),('error','无法使用技能')]:
            with self.subTest(kind=kind),Image.open(Path(__file__).parent/f'fixtures/perception_dialog_{kind}.png') as image:
                rows=ScreenDetector.read_combat_dialog(image)
                self.assertTrue(any(text in t.replace(' ','') for _,t,_ in rows),rows)
                if kind=='error':
                    self.assertFalse(AnchorVerifier.is_attack_button_ready(image))
                    ctrl=self.controller();ctrl.screencap=MagicMock(return_value=image)
                    self.assertFalse(ctrl.wait_for_combat_command_ready())
                    x,y=ctrl.click.call_args_list[0].args
                    self.assertTrue(760<x<1160 and 775<y<875)

    def test_ready_frame_used_once_then_recaptured(self):
        ctrl=self.controller();ctrl._combat_ready_frame=self.image
        ctrl.screencap=MagicMock(return_value=Image.new('RGB',(1920,1080)))
        self.assertIs(ctrl._take_combat_ready_frame(),self.image)
        ctrl.screencap.assert_not_called()
        self.assertIsNot(ctrl._take_combat_ready_frame(),self.image)
        ctrl.screencap.assert_called_once_with(force_fresh=True)

    def test_star_choice_real_ocr_and_partial_crop_retry(self):
        with Image.open(Path(__file__).parent / 'fixtures/star_choice_modal.png') as frame:
            full = ScreenDetector.read_combat_dialog(frame)
            self.assertTrue(ScreenDetector.has_star_choice_text(full), full)
            for partial in ([word('暴击星', 400, 91)], [word('不消耗', 400, 458)]):
                with patch.object(ScreenDetector, 'run_ocr', side_effect=[partial, full]) as ocr:
                    self.assertEqual(ScreenDetector.read_combat_dialog(frame), full)
                    self.assertEqual([c.args[0].size for c in ocr.call_args_list], [(800, 780), (1920, 1080)])
            local = [word('追加效果', 400, 91), word('不消耗', 400, 458)]
            with patch.object(ScreenDetector, 'run_ocr', return_value=local) as ocr:
                rows = ScreenDetector.read_combat_dialog(frame)
                self.assertEqual(ScreenDetector.find_text_coordinate(rows, '不消耗'), (960, 638))
                ocr.assert_called_once()

    def test_touch_invalidates_ready_frame(self):
        ctrl=self.controller();ctrl.click=FGOController.click.__get__(ctrl)
        ctrl._combat_ready_frame=self.image;ctrl.width=1920;ctrl.height=1080
        ctrl.adb_path='mock-adb';ctrl.device_serial='mock-device';ctrl._run_cmd=MagicMock()
        ctrl.click(100,100,delay_after=0)
        self.assertIsNone(ctrl._combat_ready_frame)

    def test_targeted_skill_checks_late_dialog_without_repeating_click(self):
        for consumed in [True,False]:
            with self.subTest(consumed=consumed):
                ctrl=self.controller()
                before,mid,after=[Image.new('RGB',(1920,1080)) for _ in range(3)]
                ctrl.screencap=MagicMock(side_effect=[before,mid]+[after]*4)
                with (patch.object(ScreenDetector,'read_combat_dialog',return_value=[]),
                      patch.object(AnchorVerifier,'is_skill_confirm_dialog_open',return_value=False),
                      patch.object(AnchorVerifier,'is_skill_target_dialog_open',return_value=False),
                      patch.object(AnchorVerifier,'is_attack_button_ready',side_effect=lambda f:f is not mid),
                      patch.object(AnchorVerifier,'is_skill_ready',side_effect=lambda frame,*_:frame is before or not consumed)):
                    self.assertEqual(ctrl.cast_servant_skill(2,2,1),consumed)
                self.assertEqual(ctrl.screencap.call_count,3 if consumed else 6)
                self.assertEqual(ctrl.click.call_count,1)


class TestEquipmentFastVerification(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with Image.open(Path(__file__).parent/'fixtures/ce_picker_black_grail.png') as image:cls.image=image.copy()
        cls.ocr=ScreenDetector.run_ocr(cls.image)

    def setUp(self):
        self.ctrl=MagicMock(cancel_event=None);self.picker=CraftEssencePicker(self.ctrl)
        self.picker.back_to_party=MagicMock()
        self.picker.clear_filters=MagicMock();self.picker.to_top=MagicMock()

    def test_current_equipment_passes_without_filter_scroll_or_repeated_ocr(self):
        self.picker.frame=MagicMock(side_effect=AssertionError('must reuse opening frame'))
        self.picker.find(target(),verify_only=True,initial=(self.image,self.ocr))
        self.picker.frame.assert_not_called();self.picker.clear_filters.assert_not_called()
        self.picker.to_top.assert_not_called();self.ctrl.click.assert_not_called();self.ctrl.swipe.assert_not_called()

    def test_missing_marker_wrong_level_or_wrong_name_require_full_search(self):
        cases=[([r for r in self.ocr if r[1]!='卸除'],target()),
               (self.ocr,replace(target(),level=80)),
               ([r for r in self.ocr if r[1]!='黑之圣杯'],target())]
        self.picker.clear_filters.side_effect=EquipmentError('full search required')
        for ocr,required in cases:
            with self.subTest(required=required,rows=len(ocr)),self.assertRaisesRegex(EquipmentError,'full search'):
                self.picker.find(required,verify_only=True,initial=(self.image,ocr))

    def test_final_independent_audit_catches_equipment_displaced_after_selection(self):
        self.picker.open_slot=MagicMock(side_effect=[(self.image,self.ocr),
            (self.image,[r for r in self.ocr if r[1]!='卸除'])])
        self.picker.clear_filters.side_effect=EquipmentError('equipment changed')
        with self.assertRaisesRegex(EquipmentError,'equipment changed'):
            self.picker.equip_and_verify([target()])
        self.assertEqual(self.picker.open_slot.call_count,2)


class TestPerceptionHandoffs(unittest.TestCase):
    def test_party_level_checks_share_only_the_same_image_ocr(self):
        party_tests.TestPartyAssemblySafety.setUpClass()
        fixture=party_tests.TestPartyAssemblySafety();fixture.setUp();self.addCleanup(fixture.doCleanups)
        self.assertTrue(fixture.assemble())
        calls=fixture.assembler.verify_slot_level.call_args_list
        self.assertGreaterEqual(len(calls),6)
        self.assertTrue(all(c.args[3] is fixture.start_ocr for c in calls))
        # One OCR for the initial frame and a separate final image audit.
        self.assertEqual(fixture.ocr.call_count,2)

    def test_support_confirmed_party_is_consumed_without_another_detect(self):
        rec=MagicMock();rec.laplace={}
        e=SimpleNamespace(ctrl=MagicMock(),log=MagicMock(),is_cancelled=lambda:False,current_recommendation=rec,chaldea_parser=None,
            _ensure_laplace=MagicMock(return_value=True),party_assembler=MagicMock())
        e.party_assembler.select_support_on_support_screen.return_value=(700,500)
        e.party_assembler.assemble_party_on_confirm_screen.return_value=False
        e.get_current_screen=MagicMock(side_effect=[(GameScreen.SUPPORT_SELECT,{}),(GameScreen.PARTY_CONFIRM,{})])
        executor=QuestBattleExecutor(e);executor.prepare=MagicMock(return_value=True);executor.navigate=MagicMock(return_value=True)
        plan=SimpleNamespace(runs=1,quest_id='test',name='quest',spot='spot',war='war')
        self.assertFalse(executor.run(plan))
        self.assertEqual(e.get_current_screen.call_count,2)
        e.party_assembler.assemble_party_on_confirm_screen.assert_called_once()
        self.assertEqual(e.ctrl.click.call_count,1)  # Support selection only, no sortie.

    def inspect_engine(self,key='q'):
        first,second=[Image.new('RGB',(1920,1080)) for _ in range(2)]
        e=MagicMock();e.is_cancelled.return_value=False;e.first_clear_observation_dir=None
        e._inspected_quest_frame=(key,first,[]);e.ctrl.screencap.return_value=second
        return e,first,second

    def test_card_first_frame_handoff_keeps_second_fresh_capture(self):
        e,first,second=self.inspect_engine()
        with (patch('src.strategy.first_clear_progress.ScreenDetector') as detector,
              patch('src.strategy.first_clear_progress.read_card_progress',return_value=observation(1)) as read):
            detector.identify_regional_map.return_value=('map','war')
            self.assertEqual(inspect_free_quest(e,'q',entry())['next_phase'],1)
        self.assertEqual(e.ctrl.screencap.call_count,1);self.assertEqual(detector.run_ocr.call_count,1)
        self.assertIs(read.call_args_list[0].args[0],first);self.assertIs(read.call_args_list[1].args[0],second)
        self.assertIsNone(e._inspected_quest_frame)

    def test_card_handoff_never_hides_progress_disagreement_or_capture_failure(self):
        for fail_capture in [False,True]:
            e,_,_=self.inspect_engine()
            if fail_capture:e.ctrl.screencap.side_effect=RuntimeError('fresh capture failed')
            with (patch('src.strategy.first_clear_progress.ScreenDetector') as detector,
                  patch('src.strategy.first_clear_progress.read_card_progress',side_effect=[observation(1),observation(2)])):
                detector.identify_regional_map.return_value=('map','war')
                with self.assertRaises((ValueError,RuntimeError)):inspect_free_quest(e,'q',entry())
            e.ctrl.click.assert_not_called()

    def test_different_quest_snapshot_is_not_reused(self):
        e,_,_=self.inspect_engine(key='other')
        with (patch('src.strategy.first_clear_progress.ScreenDetector') as detector,
              patch('src.strategy.first_clear_progress.read_card_progress',return_value=observation(1))):
            detector.identify_regional_map.return_value=('map','war');inspect_free_quest(e,'q',entry())
        self.assertEqual(e.ctrl.screencap.call_count,2)


if __name__=='__main__':unittest.main()
