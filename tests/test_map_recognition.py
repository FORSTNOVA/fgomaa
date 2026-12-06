import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock,patch
from PIL import Image

from src.strategy.map_recognition import (map_spots,landmarks,project_target,
    read_target_label,unique_near_name)
from src.strategy.chapter_navigation import ChapterNavigator,CHAPTERS
from src.strategy.screen_detector import ScreenDetector,GameScreen
from src.strategy.smart_engine import SmartEngine
from tests.test_chapter_navigation import word,frame


def traum():
    war=json.loads((Path(__file__).parents[1]/'data/laplace/public/CN/war/310.json').read_text(encoding='utf8'))
    target=next(s for s in war['spots'] if s['id']==31006)
    ocr=[word('中部森林',1638,258,.785),word('王道界域据点',363,564,.779),
         word('锡尔米乌姆',1704,649,.769),word('天山脉',1132,501,.531)]
    return war,target,ocr


class TestMapRecognition(unittest.TestCase):
    def test_real_landmarks_project_visible_rare_character_target(self):
        war,target,ocr=traum();anchors=landmarks(ocr,map_spots(war,target['mapId']))
        self.assertEqual(len(anchors),3)
        x,y,count=project_target(anchors,target)
        self.assertLess(abs(x-1132),20);self.assertLess(abs(y-501),20);self.assertEqual(count,3)

    def test_ambiguous_names_duplicate_spots_short_names_and_other_layers_are_rejected(self):
        war,target,_=traum()
        self.assertEqual(unique_near_name('天检山脉',war,31001),'天崄山脉')
        self.assertIsNone(unique_near_name('天检山脉',war,31002))
        war['spots'].append({**target,'id':999,'name':'天检山脉'})
        self.assertIsNone(unique_near_name('天睑山脉',war,31001))
        war['spots'].pop();war['spots'].append({**target,'id':998,'x':target['x']+500})
        self.assertIsNone(unique_near_name('天检山脉',war,31001))
        self.assertIsNone(unique_near_name('山脉',war,31001))

    def test_geometry_needs_two_spread_consistent_anchors(self):
        war,target,ocr=traum();anchors=landmarks(ocr,map_spots(war,31001))
        self.assertIsNone(project_target(anchors[:1],target))
        self.assertIsNone(project_target([(s,-x,y) for s,x,y in anchors],target))
        self.assertIsNone(project_target([(s,x,500) for s,x,y in anchors],target))
        duplicates=landmarks([ocr[0],word('中部森林',900,500)],map_spots(war,31001))
        self.assertFalse(duplicates)

    def test_local_read_requires_two_independent_results_and_nearby_text(self):
        war,target,_=traum();image=Image.new('RGB',(1920,1080));prediction=(1132,501,3)
        good=[word('天检山脉',300,84,.8)];bad=[word('王道界域据点',300,84,.9)]
        with patch.object(ScreenDetector,'run_ocr',side_effect=[good,bad,[]]):
            self.assertIsNone(read_target_label(image,[],war,target,prediction))
        with patch.object(ScreenDetector,'run_ocr',return_value=[word('天检山脉',30,84,.9)]):
            self.assertIsNone(read_target_label(image,[],war,target,prediction))
        with patch.object(ScreenDetector,'run_ocr',side_effect=[good,[word('天睑山脉',300,84,.8)]]):
            self.assertEqual(read_target_label(image,[],war,target,prediction)[:2],(1132,501))

    def test_real_label_crop_recovers_full_screen_missing_character(self):
        war,target,ocr=traum();image=Image.new('RGB',(1920,1080))
        with Image.open(Path(__file__).parent/'fixtures/traum_mountain_label.png') as crop:
            image.paste(crop,(950,455))
        projection=project_target(landmarks(ocr,map_spots(war,31001)),target)
        result=read_target_label(image,ocr,war,target,projection)
        self.assertIsNotNone(result)
        self.assertLess(abs(result[0]-1132),20);self.assertLess(abs(result[1]-501),20)

    def test_visible_target_is_not_repeatedly_panned_away(self):
        war,target,ocr=traum();e=SimpleNamespace(ctrl=MagicMock(),log=MagicMock())
        nav=ChapterNavigator(e,310);nav.war=war
        with patch('src.strategy.quest_catalog.quest_binding',return_value={'war_id':310,'spot_id':31006}):
            results=[nav.pan(ocr,'target') for _ in range(8)]
        self.assertIn(False,results)
        first=e.ctrl.swipe.call_args_list[0].args
        self.assertEqual(first[0],first[2]);self.assertLessEqual(abs(first[3]-first[1]),120)
        e.ctrl.click.assert_not_called()
        self.assertTrue(any('停止' in c.args[0] for c in e.log.call_args_list))

    def test_stop_signal_from_pan_ends_navigation_immediately(self):
        e=SmartEngine(MagicMock(cancel_event=None),log_callback=lambda _:None)
        e.get_current_screen=MagicMock(return_value=frame(GameScreen.REGIONAL_MAP,[word('死想显现界域',1500,60)]))
        with (patch.object(ChapterNavigator,'locate',return_value=None),
              patch.object(ChapterNavigator,'pan',return_value=False),
              patch('src.strategy.smart_engine.time.sleep')):
            self.assertFalse(e.navigate_to_free_quest(CHAPTERS[310][1],'天崄山脉','要害之堡垒',inspect_only=True,quest_key='target'))
        self.assertEqual(e.get_current_screen.call_count,1);e.ctrl.click.assert_not_called()

    def test_recovered_map_label_only_opens_spot_then_exact_card_is_required(self):
        war,target,ocr=traum();e=SmartEngine(MagicMock(cancel_event=None),log_callback=lambda _:None)
        header=[word('死想显现界域',1500,60)]
        card=header+[word('关闭',160,60),word('要害之堡垒',1400,230),word('自由关卡',1450,285),word('AP21',1200,310)]
        e.get_current_screen=MagicMock(side_effect=[frame(GameScreen.REGIONAL_MAP,header+ocr),frame(GameScreen.REGIONAL_MAP,card)])
        e.current_recommendation=SimpleNamespace(target_quest_id='target',laplace={'quest_ap':21})
        with (patch.object(ChapterNavigator,'locate',return_value=(1132,501)),patch('src.strategy.smart_engine.time.sleep')):
            self.assertTrue(e.navigate_to_free_quest(CHAPTERS[310][1],'天崄山脉','要害之堡垒',inspect_only=True,quest_key='target'))
        self.assertEqual(e.ctrl.click.call_count,1)
        self.assertEqual(e.ctrl.click.call_args.args,(1132,501))


if __name__=='__main__':unittest.main()
