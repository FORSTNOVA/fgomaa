"""Locate the selected JP event destination by its map label and quest title."""
import re
import unicodedata

import cv2
import numpy as np

from src.core.ocr import create_ocr
from src.core.path_helper import get_resource_path
from src.strategy.laplace import PublicData


def label(text):
    return re.sub(r"[\s・【】「」]", "", unicodedata.normalize("NFKC", text))


class PointGate(Exception):
    def __init__(self, points, required):
        super().__init__(f"当前活动积分 {points:,}，本关需要 {required:,}")
        self.points = points


class EventMap:
    def __init__(self, combat):
        self.combat = combat
        root = get_resource_path("data/jp_battle_ui/event_9208")
        self.templates = {name: cv2.imdecode(np.fromfile(root/f"{name}.png", np.uint8), 0)
                          for name in ("event_tab", "map", "list", "quest_clear", "points_reward", "reward_next",
                                       "friend_question", "friend_finish", "94164103", "94164104", "94164105",
                                       "formation_cancel", "formation_decide", "repeat_prompt", "repeat_close","before_battle_party","before_battle_start",
                                       "raid_announcement", "raid_announcement_close", "boar_map_label","reward_yamatai","shop_ce_9409690","one_gift_selected","received_9409690",
                                       "story_card", "reward_touch","reward_gold_corner","reward_card_touch","reward_detail_tabs","reward_exp_name")}
        self.ocr = create_ocr(rec_model_path=str(get_resource_path("data/jp_battle_ui/japan_rec.onnx")))
        self.pans = 0

    def pan_towards(self, entry, rows, box):
        spots = PublicData().get("JP", "war", entry["war_id"])["spots"]
        target = next(s for s in spots if s["id"] == entry["spot_id"])
        landmarks = {label(s["name"]): s for s in spots if s["mapId"] == target["mapId"] and s["name"]}
        raw = self.combat.raw_frame
        estimates = {}
        for points, text, confidence in rows:
            landmark = landmarks.get(label(text))
            if landmark is not None and float(confidence) >= .72:
                x,y = np.mean(points,axis=0)
                x,y=x*820/raw.width+box[0],y*378/raw.height+box[1]
                if x<160 and y<213:
                    continue
                estimates[landmark["id"]]=(x+.66*(target["x"]-landmark["x"]),
                                           y+.66*(target["y"]-landmark["y"]))
        if not estimates or self.pans >= 5:
            return False
        candidates=np.array(list(estimates.values()))
        x,y=np.median(candidates,axis=0)
        if 160 <= x <= 670 and 100 <= y <= 275:
            agreed=candidates[np.linalg.norm(candidates-[x,y],axis=1)<15]
            if len(agreed)<2:
                return False
            x,y=np.mean(agreed,axis=0)
            self.combat.ctrl.click(round(x*1920/820),round(y*1080/378),delay_after=1.3)
            return f"根据 {len(agreed)} 个据点交叉定位选择 {entry['spot']}"
        dx,dy = np.clip([410-x,195-y],[-250,-105],[250,105])
        self.combat.ctrl.swipe(960,550,round(960+dx*1920/820),round(550+dy*1080/378),550)
        self.pans += 1
        return f"按地图据点坐标移向 {entry['spot']}"

    def navigate(self, entry, *, story_finished=False, required_points=0):
        raw = self.combat.raw_frame
        small = np.asarray(raw.convert("L").resize((820, 378)))
        def match(name, x, y, w, h):
            area = small[y:y+h, x:x+w]
            return cv2.matchTemplate(area, self.templates[name], cv2.TM_CCOEFF_NORMED).max() > .88
        if match("raid_announcement", 249, 13, 315, 44) and match("raid_announcement_close", 690, 0, 44, 42):
            self.combat.ctrl.click(1667, 57, delay_after=1.2)
            return "关闭金色首领出现的活动公告"
        if match("before_battle_party",215,117,384,59) and match("before_battle_start",467,280,94,33):
            self.combat.ctrl.click(1205,845,delay_after=1.3)
            return "确认先播放剧情，再按模拟方案编队"
        if match("points_reward", 125, 7, 250, 40) and match("reward_next", 580, 305, 155, 58):
            self.combat.ctrl.click(1535, 965, delay_after=1.2)
            return "领取活动积分奖励"
        if match("reward_detail_tabs",320,40,225,60) and match("reward_exp_name",345,0,180,45):
            self.combat.ctrl.click(151,59,delay_after=1.2)
            return "关闭新获得的礼装经验卡详情"
        if match("reward_gold_corner",303,18,62,55) and match("reward_card_touch",309,340,203,37):
            self.combat.ctrl.click(960,1017,delay_after=1.2)
            return "已领取活动剧情卡片"
        if match("story_card", 305, 228, 215, 129) and match("reward_touch", 305, 337, 215, 37):
            self.combat.ctrl.click(960, 1017, delay_after=1.2)
            return "已领取活动剧情卡片"
        if match("friend_question", 235, 75, 350, 70) and match("friend_finish", 160, 296, 175, 55):
            self.combat.ctrl.click(575, 922, delay_after=1.2)
            return "结束助战结算"
        if match("formation_cancel", 65, 310, 108, 55) and match("formation_decide", 678, 303, 107, 64):
            self.combat.ctrl.click(276, 972, delay_after=1.2)
            return "取消未提交的队列编辑，返回编队核验"
        if match("repeat_prompt", 245, 35, 330, 55) and match("repeat_close", 240, 277, 140, 56):
            self.combat.ctrl.click(718, 873, delay_after=1.3)
            return "关闭直接连续出击，返回列表为下一场核验编队"
        if match("quest_clear", 120, 20, 600, 100):
            self.combat.ctrl.click(960, 980, delay_after=1.2)
            return "确认关卡奖励"
        if not match("event_tab", 650, 0, 140, 50):
            return None
        if story_finished and (match("map", 48, 0, 105, 48) or match("list", 48, 0, 105, 48)):
            return "剧情结束并返回活动地图"
        if required_points and (match("map",48,0,105,48) or match("list",48,0,105,48)):
            from src.strategy.screen_detector import ScreenDetector
            scale = (raw.width/820,raw.height/378)*2
            boxes = ((85,62,150,82),(95,63,149,81))
            crops = [np.asarray(raw.crop(tuple(round(a*b) for a,b in zip(box,scale))).convert("RGB")) for box in boxes]
            readings,_ = ScreenDetector.get_ocr().text_recognizer(crops)
            values = [int(re.sub(r"[,，.]","",word)) for word,score in readings if score >= .67
                      and re.fullmatch(r"\d{1,3}(?:[,.，]\d{3})+|\d+",word)]
            if len(values)!=2 or values[0]!=values[1]:
                raise RuntimeError(f"活动地图积分读数不一致：{readings}")
            if values[0]<required_points:
                raise PointGate(values[0],required_points)
        if match("map", 48, 0, 105, 48):
            target = entry["spot"]
            if entry["id"]==94164605:
                scores=cv2.matchTemplate(small[75:330,170:750],self.templates["boar_map_label"],cv2.TM_CCOEFF_NORMED)
                _,score,_,(left,top)=cv2.minMaxLoc(scores)
                if score>=.94:
                    self.combat.ctrl.click(round((170+left+33)*1920/820),round((75+top-29)*1080/378),delay_after=1.3)
                    return f"已核对地图据点名称并选择 {target}"
            box = (20, 60, 800, 360)
        elif match("list", 48, 0, 105, 48):
            target = entry["name"].removeprefix("【GUNMA巡り】")
            box = (426, 37, 775, 337)
            name = str(entry["id"])
            if name in self.templates:
                template = self.templates[name]
                values = cv2.matchTemplate(small[45:310,505:695], template, cv2.TM_CCOEFF_NORMED)
                _, score, _, (tx,ty) = cv2.minMaxLoc(values)
                if score >= .93:
                    self.combat.ctrl.click(round((505+tx+template.shape[1]/2)*1920/820),
                                           round((45+ty+template.shape[0]/2)*1080/378), delay_after=1.3)
                    return f"已核对关卡标题并选择 {target}"
            from src.strategy.quest_catalog import quest_bindings
            spots = {label(q["spot"]) for q in quest_bindings("JP").values() if q["event_id"] == 80639}
            w,h = raw.size
            spot = raw.crop((round(215*w/820),round(239*h/378),round(303*w/820),round(269*h/378)))
            spot_rows, _ = self.ocr(np.asarray(spot.convert("RGB")))
            if spot_rows:
                observed = {label(t) for _,t,s in spot_rows if float(s)>=.72} & spots
                if len(observed) == 1 and label(entry["spot"]) not in observed:
                    self.combat.ctrl.click(212, 62, delay_after=1.2)
                    return f"关闭其他据点列表，前往 {entry['spot']}"
        else:
            return None
        x,y,r,b = box
        region = raw.crop((round(x*raw.width/820), round(y*raw.height/378),
                           round(r*raw.width/820), round(b*raw.height/378)))
        rows, _ = self.ocr(np.asarray(region.convert("RGB")))
        names = [(points, text) for points,text,score in (rows if rows is not None else ())
                 if float(score) >= .72 and re.sub(r"^[\[I1|（(]{0,2}GUNMA巡り[\]I1|）)]{0,2}", "",label(text)) == label(target)]
        if box[0]==20:
            names=[(points,text) for points,text in names if not(
                np.mean(points,axis=0)[0]*820/raw.width+box[0]<160 and
                np.mean(points,axis=0)[1]*378/raw.height+box[1]<213)]
        if not names and box[0]==426 and rows:
            # Chapter number and every base kana must agree. Voicing marks on the
            # small title font can be confused by OCR (e.g. ぶ versus ぷ).
            def chapter_text(value):
                return unicodedata.normalize("NFD",label(value)).translate({0x3099:None,0x309a:None})
            title=chapter_text(target)
            if re.match(r"第\d+話",title):
                names=[(points,text) for points,text,score in rows
                       if float(score)>=.72 and chapter_text(text)==title]
        if not names and box[0]==426 and rows and 94164600<=entry["id"]<=94164606:
            encounter=label(target).removesuffix("ぷに滅戦")
            names=[(points,text) for points,text,score in rows if float(score)>=.72 and
                   re.fullmatch(re.escape(encounter)+r"[ぁ-ゖァ-ヶ]に[滅減]戦",label(text))]
        if len(names) != 1:
            if not names and rows and box[0] == 20:
                route=self.pan_towards(entry,rows,box)
                if route:
                    return route
            readings = [text for _, text, _ in rows] if rows is not None else []
            raise RuntimeError(f"活动界面未唯一识别目标「{target}」，匹配 {len(names)} 行；识别到 {readings}")
        points, text = names[0]
        cx, cy = np.mean(points, axis=0)
        self.combat.ctrl.click(round((cx/raw.width + x/820)*1920), round((cy/raw.height+y/378)*1080), delay_after=1.3)
        return f"已选活动目标 {target}"




