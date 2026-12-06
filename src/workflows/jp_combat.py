"""Run Japanese-client battles and campaigns on the selected device."""
import argparse
import json
import re
import time

import cv2
import numpy as np
from PIL import Image

from src.core.controller import FGOController
from src.core.path_helper import get_resource_path
from src.strategy.auto_party_assembler import stage_point, to_stage_image
from src.strategy.anchor_verifier import AnchorVerifier


ANCHORS = {
    "skill_target": (718, 258, 1208, 320),
    "attack": (1590, 884, 1818, 952),
    "attack_text_phone": (1635, 888, 1753, 918),
    "attack_text_wide": (1635, 874, 1867, 928),
    "master": (1740, 446, 1835, 512),
    "caster_skadi": (158, 655, 250, 750),
    "rikyu": (668, 648, 767, 744),
    "cards": (1725, 1006, 1860, 1045),
    "speed": (1605, 116, 1800, 147),
    "interlude_spot_back": (35, 159, 249, 232),
    "interlude_quick_link": (1228, 362, 1564, 426),
    "profile_notice0": (536, 484, 1393, 560),
    "profile_notice1": (458, 796, 862, 889),
    "quest_list_close": (29, 21, 234, 109),
    "interlude_unlock0": (707, 703, 1209, 781),
    "interlude_unlock1": (1061, 795, 1462, 897),
    "loop_ibuki": (64, 321, 318, 537),
    "loop_castoria": (368, 321, 624, 537),
    "loop_waver": (998, 321, 1250, 537),
    "loop_ce": (66, 664, 310, 767),
    "loop_ce_princess": (66, 664, 310, 767),
    "loop_suit": (55, 977, 103, 1046),
    "order_title": (185, 221, 1718, 266),
    "order_button": (791, 909, 1114, 981),
    "order_waver": (993, 448, 1224, 620),
    "order_second": (446, 269, 550, 359),
    "order_fourth": (1048, 269, 1154, 359),
    "front_waver": (651, 616, 768, 745),
    "battle_support": (1232, 587, 1403, 624),
    "first_np_selected": (566, 256, 651, 371),
    "second_np_selected": (1242, 244, 1344, 334),
    "quest_unlock_message": (704, 520, 1196, 584),
    "quest_unlock_close": (766, 798, 1155, 887),
    "skill_unlock": (895, 216, 1690, 419),
    "ce_reward_type": (900, 885, 1022, 920),
    "ce_reward_touch": (609, 1004, 1318, 1067),
    "network_retry_message": (704, 421, 1228, 479),
    "network_retry_button": (1115, 813, 1399, 873),
    "support_castoria_name": (545, 710, 930, 766),
    "support_castoria_np": (548, 778, 879, 810),
    "support_castoria_skills": (1241, 791, 1434, 848),
    "loop_guest": (680, 784, 763, 826),
    "rank_title": (1440, 4, 1900, 103),
    "rank_row": (1172, 239, 1455, 268),
    "support_title": (1410, 2, 1905, 104),
    "support_row": (375, 416, 527, 458),
    "party_title": (1420, 3, 1905, 100),
    "start": (1640, 971, 1860, 1037),
    "battle_start": (1640, 971, 1860, 1037),
    "support_refresh": (1338, 149, 1450, 245),
    "bond": (100, 240, 588, 317),
    "exp": (977, 274, 1260, 335),
    "loot": (162, 48, 570, 109),
    "next": (1565, 915, 1775, 1005),
    "daily": (873, 172, 1060, 251),
    "weekly": (1075, 172, 1251, 251),
    "clear": (173, 105, 1150, 282),
    "skill_up": (960, 359, 1510, 427),
    "skill_up_alt": (960, 359, 1510, 427),
    "np_up": (831, 358, 1618, 430),
    "np_up_alt": (1020, 190, 1595, 345),
    "friend_prompt": (526, 245, 1400, 366),
    "friend_finish": (273, 877, 715, 963),
    "interlude": (1470, 3, 1900, 100),
    "interlude_row": (1170, 804, 1400, 829),
    "story_skip": (1696, 23, 1895, 96),
    "skip_confirm": (458, 435, 1450, 521),
    "no_battle": (557, 434, 1360, 504),
    "late_party": (413, 400, 1454, 480),
    "bond_up": (979, 438, 1794, 513),
    "bond_up_alt": (1000, 478, 1769, 552),
    "bond_continue": (614, 940, 1300, 1000),
    "gold_item": (470, 406, 905, 561),
    "ap_menu": (672, 91, 1250, 149),
    "gold_confirm": (617, 291, 1302, 358),
    "gold_ok": (1065, 798, 1451, 893),
    "defeat_progress": (461, 301, 1450, 515),
    "defeat_progress_start": (1066, 797, 1450, 887),
    "required_member": (837, 111, 1088, 179),
    "required_close": (759, 853, 1164, 947),
    "special_auto": (706, 81, 1205, 144),
    "special_auto_accept": (1198, 855, 1585, 946),
    "special_drag": (451, 919, 1454, 968),
    "special_decide": (1633, 963, 1893, 1059),
}


class StageInput:
    def click_stage(self, x, y, *, delay_after=0.5):
        self.ctrl.click(*stage_point(self.ctrl, x, y), delay_after=delay_after)

    def swipe_stage(self, x1, y1, x2, y2, duration_ms=300):
        self.ctrl.swipe(*stage_point(self.ctrl, x1, y1), *stage_point(self.ctrl, x2, y2), duration_ms)


class JapaneseCombat(StageInput):
    def __init__(self, controller):
        self.phone_frame = None
        self.ctrl = controller
        self.workflow = json.loads(get_resource_path("data/jp_battle_ui/workflow.json").read_text(encoding="utf-8"))
        self.templates = {}
        for name in ANCHORS:
            with Image.open(get_resource_path(f"data/jp_battle_ui/{name}.png")) as image:
                self.templates[name] = np.asarray(image.convert("L"))

    def matches(self, image, name):
        if name in ("attack", "cards", "speed", "next", "loot", "bond", "exp", "first_np_selected") and self.phone_frame is not None:
            return self.phone_anchor(name) is not None
        if name == "support_caster_selected":
            tab = np.asarray(image.crop((607, 180, 689, 244)).convert("RGB"), dtype=np.int16)
            red, green, blue = np.moveaxis(tab, 2, 0)
            return np.count_nonzero((blue > 180) & (blue - red > 105) & (green > 65)) > 350
        left, top, right, bottom = ANCHORS[name]
        pad = 20 if name == "attack" else 8 if name == "front_waver" else 4
        if name == "quest_unlock_message":
            # The same message moves vertically when the quest title wraps.
            pad = 36
        crop = np.asarray(image.crop((left-pad, top-pad, right+pad, bottom+pad)).convert("L"))
        template = self.templates[name]
        scores = cv2.matchTemplate(crop, template, cv2.TM_CCOEFF_NORMED)
        _, score, _, (x, y) = cv2.minMaxLoc(scores)
        height, width = template.shape
        observed = crop[y:y+height, x:x+width]
        if name == "story_skip":
            # The white SKIP lettering overlays the moving story background.
            ink = template > 235
            return score >= .42 and np.mean(observed[ink] > 216) >= .9
        return score >= .82 and cv2.absdiff(observed, template).mean() < 28

    def frame(self):
        ctrl = self.ctrl
        for _ in range(3):
            result = ctrl._run_cmd([ctrl.adb_path, "-s", ctrl.device_serial, "shell", "dumpsys",
                                    "window", "displays"], text=True, timeout=8)
            active = re.search(r"mCurrentFocus=Window\{[^\n}]*?\s([\w.]+)/", result.stdout or "")
            if active:
                if active[1] != "com.aniplex.fategrandorder":
                    raise RuntimeError("当前设备前台并非日服")
                self.raw_frame = ctrl.screencap(force_fresh=True, require_capture=True)
                raw = self.raw_frame
                width = round(raw.width * 1080 / raw.height)
                self.phone_frame = np.asarray(raw.convert("L").resize((width, 1080))) if width > 1980 else None
                frame = to_stage_image(raw)
                if self.matches(frame, "network_retry_message") and self.matches(frame, "network_retry_button"):
                    raise RuntimeError(f"日服提示服务器通信断开，当前设备 {ctrl.device_serial} 停在游戏重试弹窗")
                return frame
            time.sleep(.6)
        raise RuntimeError("无法从所选设备确认前台应用")

    def phone_anchor(self, name):
        full = self.phone_frame
        width = full.shape[1]
        left, top, right, bottom = ANCHORS[name]
        y0 = max(0, top - 70)
        region = full[y0:min(1080, bottom + 70), left:right + width - 1920]
        template = self.templates[name]
        scores = cv2.matchTemplate(region, template, cv2.TM_CCOEFF_NORMED)
        _, score, _, (x, y) = cv2.minMaxLoc(scores)
        if score >= (.82 if name == "support_title" else .87):
            return round((left + x + template.shape[1]/2)*1920/width), round(y0 + y + template.shape[0]/2)
        return None

    def phone_arts_opening(self):
        """Locate Castoria and summer Ibuki by both complete sets of ready skill icons."""
        full = self.phone_frame
        with Image.open(get_resource_path("data/jp_battle_ui/castoria_ibuki_skills.png")) as image:
            icons = np.asarray(image)
        size = icons.shape[0]
        region = full[740:910, :full.shape[1]//2]
        points = []
        for index, icon in enumerate(np.hsplit(icons, 6)):
            scores = cv2.matchTemplate(region, icon, cv2.TM_CCOEFF_NORMED)
            _, score, _, (x, y) = cv2.minMaxLoc(scores)
            if score < .9:
                return False
            points.append((x + size//2, y + size//2 + 740))
        if any(abs(y - points[0][1]) > 10 for _, y in points):
            return False
        if any(abs(points[i][0] - points[0][0] - dx) > 14 for i, dx in enumerate((0,132,266,483,612,746))):
            return False
        for index in (0, 5, 2, 1, 3, 4):
            frame = self.frame()
            if not self.attack_ready(frame):
                raise RuntimeError("发动蓝卡队技能前未确认攻击界面")
            x, y = points[index]
            self.ctrl.click(round(x*1920/full.shape[1]), y, delay_after=.8)
            if index in (1, 2, 4):
                frame = self.frame()
                if not self.matches(frame, "skill_target") and not AnchorVerifier.is_skill_target_dialog_open(frame):
                    raise RuntimeError("未确认蓝卡队技能选人弹窗")
                self.click_stage(960, 565, delay_after=.4)
            time.sleep(3.1)
        print("日服蓝卡队已向二号位伊吹施加技能", flush=True)
        return True

    def attack_ready(self, frame):
        if self.phone_frame is not None:
            return self.attack_point() is not None
        return self.matches(frame, "master") and (self.matches(frame, "attack") or AnchorVerifier.is_attack_button_ready(frame))

    def attack_point(self):
        if self.phone_anchor("master") is None:
            return None
        for variant in ("attack", "attack_text_phone", "attack_text_wide"):
            point = self.phone_anchor(variant)
            if point is not None:
                return point
        return None

    def click_combat_button(self, name, x, y, delay):
        if self.phone_frame is None:
            self.click_stage(x, y, delay_after=delay)
        else:
            point = self.attack_point() if name == "attack" else self.phone_anchor(name)
            if point is None:
                raise RuntimeError(f"未定位战斗按钮：{name}")
            self.ctrl.click(*point, delay_after=delay)

    def start_party(self):
        # FGO anchors the heading and start button outside the centered battle field on phones.
        raw = self.raw_frame
        width = round(raw.width * 1080 / raw.height)
        full = np.asarray(raw.convert("L").resize((width, 1080)))
        def locate(names, top, bottom):
            left = width // 2
            region = full[top:bottom, left:]
            for name in names:
                template = self.templates[name]
                scores = cv2.matchTemplate(region, template, cv2.TM_CCOEFF_NORMED)
                _, confidence, _, (x, y) = cv2.minMaxLoc(scores)
                if confidence >= .82:
                    return round((left + x + template.shape[1]/2)*1920/width), round(top+y+template.shape[0]/2)
            raise ValueError(f"未确认日服编队页面控件：{names[0]}")
        locate(("party_title",), 0, 155)
        x, y = locate(("battle_start", "start"), 850, 1080)
        self.ctrl.click(x, y, delay_after=1)

    def mission_progress(self, frame):
        from src.strategy.screen_detector import ScreenDetector

        for tab, goal, box in (("daily", 4, (1480, 284, 1610, 348)),
                               ("weekly", 7, (1260, 284, 1395, 348))):
            if self.matches(frame, tab):
                readings = ScreenDetector.run_ocr(frame.crop(box))
                values = [int(match[1]) for _, text, score in readings if score >= .65
                          and (match := re.fullmatch(rf"([0-{goal}])\s*/\s*{goal}", text.strip()))]
                if len(values) == 1:
                    return tab, values[0], goal
        raise ValueError("未读到日服御主任务页的完成数")

    def interlude_row(self, frame, anchor="interlude_row"):
        template = self.templates[anchor]
        left, _, right, _ = ANCHORS[anchor]
        strip = np.asarray(frame.crop((left, 180, right, 910)).convert("L"))
        scores = cv2.matchTemplate(strip, template, cv2.TM_CCOEFF_NORMED)
        for y in np.flatnonzero(scores[:, 0] >= .82):
            if cv2.absdiff(template, strip[y:y+len(template)]).mean() < 20:
                return 180 + int(y) + len(template)//2
        return None

    def hud_origin(self, panel):
        # Wide-screen FGO lays out the command bar, wave counter and master panel separately.
        extra = self.phone_frame.shape[1] - 1920
        ratio, y = {"skills": (.17, -28), "wave": (.87, 0), "master": (.77, 0)}[panel]
        return round(extra * ratio), y

    def hud(self, frame, panel):
        if self.phone_frame is None:
            return frame
        x, y = self.hud_origin(panel)
        im = self.raw_frame.convert("RGB").resize((self.phone_frame.shape[1],1080))
        return im.crop((x,y,x+1920,y+1080))

    def click_hud(self, x, y, panel, delay):
        if self.phone_frame is None:
            self.click_stage(x,y,delay_after=delay)
        else:
            dx,dy = self.hud_origin(panel)
            self.ctrl.click(round((x+dx)*1920/self.phone_frame.shape[1]), y+dy, delay_after=delay)

    def command_ready(self, frame):
        return self.attack_ready(frame)

    def turn_number(self, frame, reader):
        if self.phone_frame is None:
            from src.workflows.jp_manual_battle import JapaneseManualBattle
            return JapaneseManualBattle.read_turn(frame,reader)
        raw = self.raw_frame
        scale = (raw.width / 820, raw.height / 378) * 2
        boxes = ((590, 40, 638, 56), (589, 39, 639, 57))
        readings, _ = reader.text_recognizer([
            np.asarray(raw.crop(tuple(round(v * s) for v, s in zip(box, scale))).convert("RGB"))
            for box in boxes])
        numbers=[m[1] for word,score in readings if score>=.60 and
                 (m:=re.fullmatch(r"([1-9]\d?)\s*[タ夕][ー一-]?ン",word.strip()))]
        return int(numbers[0]) if (len(numbers)==2 and numbers[0]==numbers[1]
                                    and max(score for _,score in readings)>=.68) else None

    def remaining_boss(self,reader,enemies):
        raw=self.raw_frame
        scale=(raw.width/820,raw.height/378)*2
        def strings(boxes):
            rows,_=reader.text_recognizer([np.asarray(raw.crop(tuple(round(i*v) for i,v in zip(box,scale))).convert("RGB")) for box in boxes])
            return [word.strip() for word,score in rows if score>=.66]
        count=strings(((589,20,640,40),(586,20,648,41)))
        if len(count)!=2 or any(not re.fullmatch(r"残り1体[。．.]*",v) for v in count):
            raise RuntimeError(f"当前敌方数量未核对为一体：{count}")
        initial=[e for e in enemies if e["deck"]=="enemy"]
        if len(initial)==1 and initial[0]["enemyScript"].get("shift"):
            ids=[initial[0]["npcId"],*initial[0]["enemyScript"]["shift"]]
            badge=raw.convert("L").resize((820,378)).crop((169,31,222,59))
            with Image.open(get_resource_path("data/jp_battle_ui/short_foreigner_label.png")) as template:
                if cv2.matchTemplate(np.asarray(badge),np.asarray(template),cv2.TM_CCOEFF_NORMED).max()<.9:
                    raise RuntimeError("未识别换血条从者的短血条位置")
            rgb=np.asarray(raw.convert("RGB").resize((820,378)),dtype=int)
            gems=[]
            for n in range(len(ids)-1):
                x=216+9*n
                patch=rgb[32:35,x:x+3]
                gems.append(np.median(patch.max(axis=2)-patch.min(axis=2))>65)
            if gems!=sorted(gems,reverse=True):
                raise RuntimeError(f"剩余血条标记次序异常：{gems}")
            identity=ids[len(ids)-1-sum(gems)]
            enemy=next(e for e in enemies if e["npcId"]==identity)
            hp=strings(((237,18,291,37),(236,18,291,36)))
            values=[int(m[1].replace(",","")) for v in hp
                    if (m:=re.fullmatch(r"(\d{1,3}(?:,\d{3})*|\d+)-?",v))]
            if len(values)!=2 or values[0]!=values[1] or not 0<values[0]<=enemy["hp"]:
                raise RuntimeError(f"第 {ids.index(identity)+1} 条血条 HP 未核实：{hp}")
            return {"npc_id":identity,"enemy_max_hp":enemy["hp"],"enemy_hp":values[0]}
        with Image.open(get_resource_path("data/jp_battle_ui/enemy_servant_label.png")) as template:
            badge=raw.convert("L").resize((820,378)).crop((38,41,85,58))
            servant=cv2.matchTemplate(np.asarray(badge),np.asarray(template),cv2.TM_CCOEFF_NORMED).max()>=.91
        if servant:
            names=strings(((70,3,135,21),(69,2,144,21)))
            hp=strings(((346,17,411,37),(351,19,410,36)))
        else:
            names=strings(((123,3,186,16),(123,2,195,16),(120,1,220,17)))
            hp=strings(((345,14,394,30),(346,15,393,30)))
        if len(hp)!=2 or hp[0]!=hp[1] or not re.fullmatch(r"[0-9,]+",hp[0]):
            raise RuntimeError(f"首领 HP 读数不一致：{hp}")
        value=int(hp[0].replace(",",""))
        possible=[e for e in enemies if 0<value<=e["hp"]]
        matches={(e["npcId"],e["hp"]) for e in possible}
        if len(matches)>1:
            matches={(e["npcId"],e["hp"]) for e in possible if any(
                e["name"]==word.rstrip("ー・.-") for word in names)}
        if len(matches)!=1:
            raise RuntimeError(f"敌方姓名或所在血条不明确：{names}，HP {value}")
        npc,maximum=matches.pop()
        return {"npc_id":npc,"enemy_max_hp":maximum,"enemy_hp":value}

    def party_slot_level(self, slot):
        from src.strategy.screen_detector import ScreenDetector
        x=(95,199,304,419,523,628)[slot-1]
        boxes=((x,259,x+41,277),(x+1,260,x+42,277),(x+2,258,x+43,279))
        raw=self.raw_frame
        scale=(raw.width/820,raw.height/378)*2
        rows,_=ScreenDetector.get_ocr().text_recognizer([
            np.asarray(raw.crop(tuple(round(v*k) for v,k in zip(box,scale))).convert("RGB")) for box in boxes])
        levels=[(int(m[1]),score) for word,score in rows if score>=.60 and
                (m:=re.fullmatch(r"(?:L[vy][.]?)?(\d{1,3})",word.strip(),re.I))]
        if len({value for value,_ in levels})==1 and (
                len(levels)==3 or sum(score>=.70 for _,score in levels)>=2):
            return levels[0][0]
        raise RuntimeError(f"队伍第 {slot} 槽等级读数未能一致：{rows}")

    def read_charges(self, frame, slots):
        from src.strategy.screen_detector import ScreenDetector
        if self.phone_frame is None:
            return ScreenDetector.read_servant_np_percentages(frame, slots=slots)
        raw = self.raw_frame
        scale = (raw.width/820, raw.height/378)*2
        crops = []
        boxes=((331,3,345),(333,3,345),(335,-4,345),(335,3,345),(330,4,348),(333,1,346),(329,3,348))
        for slot in slots:
            x = (180, 348, 516)[slot-1]
            for top,right,bottom in boxes:
                box = tuple(round(i*v) for i,v in zip((x-(37 if top==329 else 38),top,x+right,bottom),scale))
                crops.append(np.asarray(raw.crop(box).convert("RGB")))
        rows, _ = ScreenDetector.get_ocr().text_recognizer(crops)
        charges = {}
        for n, slot in enumerate(slots):
            values = [int(match[1]) for text, confidence in rows[n*len(boxes):(n+1)*len(boxes)]
                      if confidence >= .6 and (match := re.fullmatch(r"(\d{1,3})[%％][-~>]*",re.sub(r"(?<=\d)[.,](?=\d)","",text.strip())))]
            if len(values) >= 2 and len(set(values)) == 1 and values[0] <= 300:
                charges[slot] = values[0]
        return charges

    def phone_front_names(self, reader, expected):
        raw = self.raw_frame
        scale = (raw.width/820, raw.height/378)*2
        for left,name in zip((110,278,446),expected,strict=True):
            patches = [raw.crop(tuple(round(i*v) for i,v in zip((left,top,left+width,bottom),scale)))
                       for top,width,bottom in ((350,60,367),(351,73,367),(350,87,368),(351,87,368))]
            readings,_ = reader.text_recognizer([np.asarray(p.convert("RGB")) for p in patches])
            if name == "ハベトロット" and sum(t.strip()=="ハペトロット" and s>=.80 for t,s in readings)>=2:
                with Image.open(get_resource_path("data/jp_battle_ui/habetrot_battle_name.png")) as template:
                    area=raw.convert("L").resize((820,378)).crop((left,351,left+68,368))
                    if cv2.matchTemplate(np.asarray(area),np.asarray(template),cv2.TM_CCOEFF_NORMED).max()>=.91:
                        continue
            if not any(text.strip() == name and score >= .72 for text,score in readings):
                return False
        return True

    def front_skill_icons(self, frame):
        hud=self.hud(frame,"skills").convert("L")
        return np.array([[np.asarray(hud.crop((x-24,834,x+24,863))) for x in row]
                          for row in AnchorVerifier.SKILL_X_COORDS.values()])

    def cast_master_buff(self, skill, target, *, resume=False):
        if skill not in (1,2) or target is not None:
            raise ValueError(f"战斗服群体攻击强化不支持技能 {skill} 或目标 {target}")
        frame = self.frame()
        if not self.command_ready(frame):
            raise RuntimeError("御主攻击强化前未进入指令界面")
        if not AnchorVerifier.is_master_skill_panel_open(self.hud(frame,"master")):
            self.click_hud(1790,470,"master",.6)
        panel = self.hud(self.frame(), "master")
        if not AnchorVerifier.is_master_skill_panel_open(panel):
            raise RuntimeError("御主技能面板未打开")
        if not AnchorVerifier.is_master_skill_ready(panel,skill):
            if resume:
                self.click_hud(1790,470,"master",.4)
                return
            raise RuntimeError(f"御主技能 {skill} 未就绪")
        self.click_hud((1360,1490)[skill-1],470,"master",.5)
        deadline = time.monotonic() + 18
        while time.monotonic() < deadline:
            frame = self.frame()
            panel = self.hud(frame, "master")
            if AnchorVerifier.is_master_skill_panel_open(panel):
                if not AnchorVerifier.is_master_skill_ready(panel, skill):
                    self.click_hud(1790,470,"master",.4)
                    print(f"御主技能 {skill} 已进入冷却", flush=True)
                    return
            elif self.command_ready(frame):
                self.click_hud(1790,470,"master",.5)
            time.sleep(.2)
        raise RuntimeError("未确认御主攻击强化已进入冷却")

    def use_servant_skill(self, slot, skill, target):
        frame = self.frame()
        if not self.command_ready(frame):
            raise RuntimeError(f"发动从者 {slot} 技能 {skill} 前未确认攻击界面")
        if not AnchorVerifier.is_skill_ready(self.hud(frame,"skills"), slot, skill):
            raise RuntimeError(f"从者 {slot} 技能 {skill} 尚未就绪")
        x = ((111, 243, 375), (588, 720, 852), (1064, 1196, 1328))[slot-1][skill-1]
        self.click_hud(x, 864, "skills", .5)
        selected = False
        deadline = time.monotonic() + 16
        while time.monotonic() < deadline:
            frame = self.frame()
            if self.matches(frame, "skill_target") and not selected:
                if target not in (1, 2, 3):
                    raise RuntimeError(f"从者 {slot} 技能 {skill} 需要明确目标")
                self.click_stage((492, 960, 1428)[target-1], 555, delay_after=.5)
                selected = True
            elif self.command_ready(frame) and not AnchorVerifier.is_skill_ready(self.hud(frame,"skills"), slot, skill):
                print(f"实机技能已确认：前排 {slot} 号位，技能 {skill}，目标 {target}", flush=True)
                return
            time.sleep(.12)
        raise RuntimeError(f"未确认从者 {slot} 技能 {skill} 进入冷却")

    def card_screen(self, frame):
        return self.matches(frame, "cards") and (
            self.matches(frame, "speed") or AnchorVerifier.has_card_portraits(frame, require_border=False)
        )

    def navigation(self, frame, mode):
        for route in self.workflow["routes"]:
            if mode not in route["modes"] or not all(self.matches(frame, a) for a in route["all"]):
                continue
            if route["any"] and not any(self.matches(frame, a) for a in route["any"]):
                continue
            x, y = route["tap"]
            if y in ("interlude_row", "interlude_quick_link"):
                y = self.interlude_row(frame, y)
                if y is None:
                    continue
            return route["page"], x, y
        return None

    def play(self, *, rank_up=False, interlude=False, gold_apples=False, ce_id=9406580):
        if rank_up or interlude:
            self.frame()
            from src.server.web_server import GlobalState
            from src.workflows.jp_campaign import JapaneseCampaign

            mode = "rank" if rank_up else "interlude"
            JapaneseCampaign(self, GlobalState("JP").chaldea_parser, mode, gold_apples, ce_id=ce_id).run()
            return
        last = time.monotonic()
        opening = True
        apple_selected = False
        last_page = None
        last_page_since = last
        while time.monotonic() - last < 65:
            frame = self.frame()
            if self.attack_ready(frame):
                if opening and self.phone_frame is not None and self.phone_arts_opening():
                    opening = False
                    continue
                team = next((team for team in self.workflow["teams"] if opening and
                             all(self.matches(frame, anchor) for anchor in team["front_anchors"])), None)
                if team:
                    opening = False
                    for action in team["opening"]:
                        x = ((108, 243, 376), (584, 718, 850), (1060, 1195, 1328))[action["servant"]-1][action["skill"]-1]
                        current = self.frame()
                        if not AnchorVerifier.is_attack_button_ready(current):
                            break
                        self.click_stage(x, 864, delay_after=.8)
                        if AnchorVerifier.is_skill_target_dialog_open(self.frame()):
                            if "target" not in action:
                                raise RuntimeError("技能目标与配队记录不符")
                            self.click_stage((500, 960, 1420)[action["target"]-1], 570, delay_after=.5)
                        time.sleep(3.5)
                    continue
                self.click_combat_button("attack", 1690, 906, 1.2)
            elif self.card_screen(frame):
                # Each slot's Noble Phantasm appears above its corresponding servant.
                # Empty NP slots do nothing on the card screen.
                colors = AnchorVerifier.detect_command_card_colors(frame)
                positions = zip(colors, (196, 578, 960, 1345, 1725))
                normals = [(x, 730) for _, x in sorted(positions, key=lambda card: (
                    -colors.count(card[0]) if colors.count(card[0]) >= 3 else 0,
                    ("Arts", "Buster", "Quick").index(card[0])))]
                for x, y in [(960, 320), (1310, 320), (606, 320), *normals]:
                    current = self.frame()
                    if not self.card_screen(current):
                        break
                    self.click_stage(x, y, delay_after=.3)
            elif self.matches(frame, "loot") and self.matches(frame, "next"):
                print("日服战利品结算已确认", flush=True)
                self.click_combat_button("next", 1650, 960, 2)
                return
            elif gold_apples and self.matches(frame, "ap_menu") and self.matches(frame, "gold_item"):
                self.click_stage(890, 489, delay_after=1)
                apple_selected = True
            elif apple_selected and self.matches(frame, "gold_confirm") and self.matches(frame, "gold_ok"):
                apple_selected = False
                self.click_stage(1255, 845, delay_after=2)
                print("已提交使用 1 个黄金果实", flush=True)
            elif route := self.navigation(frame, "combat"):
                page, x, y = route
                if page != last_page:
                    print(f"日服页面已识别：{page}", flush=True)
                    last_page_since = time.monotonic()
                elif time.monotonic() - last_page_since > 60:
                    raise RuntimeError(f"日服页面未完成跳转：{page}")
                last_page = page
                self.click_stage(x, y, delay_after=1.5)
                last = time.monotonic()
                continue
            else:
                time.sleep(.7)
                continue
            last_page = None
            last = time.monotonic()
        raise RuntimeError("65 秒内未确认日服战斗或结算画面，已停止操作")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb", required=True)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--gold-apples", action="store_true", help="use one golden fruit when AP runs low")
    parser.add_argument("--arts-ce", type=int, choices=(9406580, 9406020), default=9406580,
                        help="已实机装备的伊吹礼装：9406580 酒池滚滚，9406020 幻想公主")
    parser.add_argument("--formation-ref", help="与手动模拟方案逐槽核对后的日服出击确认截图")
    parser.add_argument("--grand-duel", action="store_true", help="允许完整执行方案后仍有敌人存活的模拟结果")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--manual-plan", help="从日服出击确认页模拟并执行指定的 ManualPlan JSON")
    mode.add_argument("--arts-quest", help="从已选关卡的助战页按实际狂伊吹冲浪队模拟并执行，例如 atlas_jp_91900101@phase=2")
    mode.add_argument("--rank-up", action="store_true", help="continue from the rank-up list")
    mode.add_argument("--interlude", action="store_true", help="continue from the interlude list")
    mode.add_argument("--mission-progress", action="store_true", help="read the open Master Mission tab")
    args = parser.parse_args()
    if bool(args.manual_plan) != bool(args.formation_ref):
        parser.error("--manual-plan 与 --formation-ref 必须一起提供")
    if args.grand_duel and not args.manual_plan:
        parser.error("--grand-duel 需要 --manual-plan")
    combat = JapaneseCombat(FGOController(args.serial, adb_path=args.adb))
    if args.manual_plan:
        from pathlib import Path
        from src.server.web_server import GlobalState
        from src.strategy.manual_simulation import ManualPlan
        from src.workflows.jp_manual_battle import JapaneseManualBattle

        plan = ManualPlan.model_validate_json(Path(args.manual_plan).read_text(encoding="utf-8-sig"))
        battle = JapaneseManualBattle(combat)
        with Image.open(args.formation_ref) as formation:
            battle.execute(plan, GlobalState("JP").chaldea_parser, formation, strict_simulation=not args.grand_duel)
        battle.settle()
    elif args.arts_quest:
        from src.server.web_server import GlobalState
        from src.workflows.jp_arts_loop import JapaneseArtsLoop
        JapaneseArtsLoop(combat, ce_id=args.arts_ce).run(args.arts_quest, GlobalState("JP").chaldea_parser)
    elif args.mission_progress:
        print(*combat.mission_progress(combat.frame()))
    else:
        combat.play(rank_up=args.rank_up, interlude=args.interlude, gold_apples=args.gold_apples,
                    ce_id=args.arts_ce)


