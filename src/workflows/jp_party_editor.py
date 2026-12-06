"""Select an owned JP damage dealer and their simulated CE on the party screen."""
import re
import time
import unicodedata

import cv2
import numpy as np

from src.core.ocr import create_ocr
from src.core.path_helper import get_resource_path, get_root_dir
from src.strategy.auto_party_assembler import AutoPartyAssembler
from src.strategy.craft_essence_picker import CraftEssencePicker, EquipmentTarget
from src.strategy.laplace import PublicData
from src.server.accounts import read_json, write_json


class JapanesePartyEditor:
    def __init__(self, loop, rec, account):
        self.loop = loop
        self.c = loop.combat
        self.matcher = AutoPartyAssembler(print)
        self.ocr = create_ocr(rec_model_path=str(get_resource_path("data/jp_battle_ui/japan_rec.onnx")))
        self.rec = rec
        self.ids = rec.laplace["party_servant_ids"]
        self.account = account
        self.set_slot(1)
        ce_id = rec.laplace["required_ce_id"]
        profile = account.craft_essences[ce_id]
        data = PublicData().get("JP","equip",ce_id)
        self.ce = EquipmentTarget(1, ce_id, data["name"], profile.lv, profile.is_mlb, data["lvMax"],
                                  data["extraAssets"]["faces"]["equip"][str(ce_id)])
        self.equips = CraftEssencePicker(self.c.ctrl, print)
        self.state_path = get_root_dir() / "event_party_edit.json"
        self.identity = {"quest":rec.target_quest_id,"device":self.c.ctrl.device_serial,
                         "dps":self.dps,"ce":ce_id}

    def set_slot(self, slot):
        self.slot = slot
        self.dps = self.ids[slot]
        self.level = self.account.servants[self.dps].lv
        self.svt_name = PublicData().get("JP","servant",self.dps)["name"]

    def mark(self, number, field):
        write_json(self.state_path, {**self.identity,"number":number,"field":field})

    def resume(self):
        if not self.state_path.exists():
            return False
        record = read_json(self.state_path)
        if any(record[k]!=v for k,v in self.identity.items()):
            return False
        owned_slots = {"servant":1,"second":2,"fourth":4,"fifth":5,"sixth":6}
        servant = record["field"] in owned_slots
        if servant:
            self.set_slot(owned_slots[record["field"]])
        title = "サーヴァント選択" if servant else "概念礼装選択"
        self.on_party = lambda frame: self.c.phone_anchor("start") is not None or self.c.phone_anchor("battle_start") is not None
        if self.restore_original_party():
            return True
        if not servant and self.ce.ce_id==9409690 and self.confirm_newest_ce():
            self.c.frame()
        if servant and self.filter_control("formation_cancel",(65,310,173,365)):
            cx=(145,249,354,468,573,678)[self.slot-1]
            if self.filter_control("empty_slot",(cx-49,115,cx+49,185)):
                self.c.ctrl.click(276,972,delay_after=1.2)
                self.loop.wait(lambda f:self.filter_control("cancel_party_title",(242,15,578,65)), "未确认编队取消提示",8)
                self.restore_original_party()
                print("已取消未保存的空槽编辑，重新核验原队伍",flush=True)
                return True
        if servant and self.commit_servant():
            return True
        if self.filter_control("filter_title",(325,12,490,54)):
            self.clear_filters()
            self.c.frame()
        if not self.is_picker(title):
            return False
        self.choose(title,servant=servant)
        self.c.frame()
        self.commit_servant()
        frame=self.loop.wait(self.on_party,"未返回队伍确认页",12)
        if not servant:
            if not (self.dps_present(frame) and self.loop.formation_ready(frame,(),supports_only=True)):
                raise RuntimeError("礼装选择后队伍与模拟不符")
            self.loop.prepared_party = self.identity["quest"]
            self.state_path.unlink()
        return True

    def restore_original_party(self):
        if not self.filter_control("cancel_party_title",(242,15,578,65)):
            return False
        if not self.filter_control("cancel_party_accept",(435,304,598,365)):
            raise RuntimeError("取消编辑对话框的决定按钮未识别")
        self.c.ctrl.click(1205,951,delay_after=1.2)
        self.loop.wait(self.on_party,"未返回已保存的原队伍",12)
        self.state_path.unlink()
        return True

    def words(self, frame, box):
        l,t,r,b = box
        rows,_ = self.ocr(np.asarray(frame.crop(box).convert("RGB")))
        if rows is None:
            return []
        return [(unicodedata.normalize("NFKC", word).replace(" ", ""), float(score),
                 (round(l+np.mean(points,axis=0)[0]),round(t+np.mean(points,axis=0)[1])))
                for points,word,score in rows]

    def dps_present(self, frame):
        return self.matcher.verify_slot_has_servant(frame, self.slot, self.dps)[0]

    def select(self, frame, on_party):
        self.on_party = on_party
        def stable_party(next_frame):
            if not on_party(next_frame):
                return False
            box=(40,245,1760,535)
            a=np.asarray(frame.crop(box).convert("L").resize((160,38)),dtype=np.int16)
            b=np.asarray(next_frame.crop(box).convert("L").resize((160,38)),dtype=np.int16)
            return np.abs(a-b).mean()<2.5
        for _ in range(8):
            time.sleep(.35)
            visible=self.c.frame()
            if stable_party(visible):
                frame=visible
                break
            frame=visible
        else:
            raise RuntimeError("当前队伍的卡面未稳定")
        self.c.raw_frame.save(self.state_path.with_name("event_current_party.png"))
        number = self.loop.preset_number(frame)
        print(f"直接在当前队伍 {number} 按模拟逐槽编队",flush=True)
        owned_fields = {1:"servant",2:"second",4:"fourth",5:"fifth",6:"sixth"}
        for slot in sorted(self.ids.keys() & owned_fields.keys()):
            field = owned_fields[slot]
            self.set_slot(slot)
            if self.dps_present(frame):
                continue
            self.mark(number,field)
            print(f"第 {slot} 槽改配 {self.svt_name} Lv.{self.level}",flush=True)
            self.loop.click_stage(*self.matcher.SLOT_CLICK_COORDS[slot],delay_after=.9)
            self.choose("サーヴァント選択",servant=True)
            self.c.frame()
            self.commit_servant()
            frame=self.loop.wait(on_party,"换人后未返回队伍确认页",12)
            if not self.dps_present(frame):
                raise RuntimeError(f"保存后第 {slot} 槽与模拟从者不符")
        self.set_slot(1)
        if not self.loop.formation_ready(frame,(),supports_only=True):
            raise RuntimeError(f"当前队伍 {number} 的助战、辅助或御主礼装与模拟不符")
        if (self.dps==704300 and self.ce.ce_id==self.loop.ce_id
                and self.loop.formation_ready(frame,("loop_ibuki",self.loop.ce_anchor,"loop_castoria","loop_guest","loop_waver","loop_suit"))):
            self.state_path.unlink(missing_ok=True)
            return
        self.mark(number, "ce")
        self.loop.click_stage(195, 655, delay_after=.9)
        self.choose("概念礼装選択", servant=False)
        frame = self.loop.wait(self.on_party, "选定礼装后未返回编队", 10)
        if not (self.dps_present(frame) and self.loop.formation_ready(frame, (), supports_only=True)):
            raise RuntimeError("保存后日服队伍与模拟槽位不符")
        print("打手、礼装、助战、后排及御主装备均已核验", flush=True)
        self.state_path.unlink()

    def is_picker(self, title):
        name = "servant_picker" if title == "サーヴァント選択" else "ce_picker"
        return self.filter_control(name,(525,0,792,48))

    def choose(self, title, *, servant):
        last = None
        selected = False
        previously_equipped = False
        filters_checked = False
        for page in range(80):
            frame = self.c.frame()
            if not self.is_picker(title):
                if selected and servant and self.commit_servant():
                    return
                if selected and self.on_party(frame):
                    return
                raise RuntimeError(f"未确认日服{title}界面")
            if not filters_checked:
                filters_checked = True
                if not servant and self.ce.ce_id==9409690:
                    self.sort_newest_ce()
                    frame=self.c.frame()
                rgb=np.asarray(self.c.raw_frame.convert("RGB").resize((820,378)))
                red,green,blue=rgb[58:80,595:638].astype(int).mean(axis=(0,1))
                if red>green+30 and red>blue+80:
                    print("日服库存已有筛选条件，正在清除以匹配模拟卡片",flush=True)
                    self.c.ctrl.click(1440,191,delay_after=.8)
                    self.clear_filters()
                    continue
            info = self.words(frame,(140,180,1790,520))
            texts = [w for w,s,_ in info if s>=.65]
            name = unicodedata.normalize("NFKC",self.svt_name if servant else self.ce.name).replace(" ","")
            level = self.level if servant else self.ce.level
            levels = [tuple(map(int,m.groups())) for word in texts
                      if (m:=re.search(r"(?:Lv\.?|LV\.?)(\d{1,3})/(\d{1,3})",word,re.I))]
            full = "".join(texts)
            correct_level = any(lv == level and (servant or (maximum == self.ce.max_level) == self.ce.mlb)
                                for lv,maximum in levels)
            buttons = [point for word,score,point in info if word == "決定" and score >= .70]
            title_matches = name in full or (not servant and self.ce.ce_id==9406580 and
                            self.filter_control("ce_title_9406580",(211,92,323,126)))
            if not servant and not selected and title_matches:
                selected=self.selected_ce_matches(frame)
            if not servant and selected and title_matches and self.filter_control("ce_decide",(617,133,718,184)):
                self.c.ctrl.click(1563,454,delay_after=1)
                self.c.frame()
                self.commit_servant()
                print(f"已核验礼装 {name} Lv.{level} 并装备",flush=True)
                return
            if servant and name in full and correct_level and len(buttons) == 1:
                self.loop.click_stage(*buttons[0],delay_after=1)
                print(f"已核对并选定 {name} Lv.{level}，等级读数 {levels}",flush=True)
                return
            if selected and previously_equipped and name not in full and any(t=="+0)" for t in texts):
                print("已核对再次点选原礼装会取消装备，按原卡面和等级重新点选",flush=True)
                selected=False
                previously_equipped=False
            if selected:
                raise RuntimeError(f"已定位候选卡，但名称、等级或决定按钮不符：{name}，识别 {texts}")
            if page == 0:
                self.scroll_inventory_to_top(servant)
                frame = self.c.frame()
            if servant:
                found,score,point = self.matcher.match_servant_in_region(frame,self.dps,(100,284,1850,1050),
                    scales=[1.65,1.8,1.95,2.1,2.25],threshold=.82)
                print(f"从者库存第 {page+1} 屏，目标 {name} 匹配 {score:.2f}",flush=True)
            else:
                found,point = self.find_ce(frame)
            if found:
                previously_equipped = not servant and name in full
                self.loop.click_stage(*point,delay_after=.8)
                selected = True
                continue
            sample = np.asarray(frame.crop((160,585,1740,988)).convert("L").resize((120,40)),dtype=np.int16)
            if last is not None and np.abs(last-sample).mean()<1.6:
                raise RuntimeError(f"已扫描至日服列表末端，未找到 {name}")
            last=sample
            self.loop.swipe_stage(1350,930,1350,580,480)
            time.sleep(.45)
        raise RuntimeError(f"日服库存扫描超出可识别范围：{title}")

    def sort_newest_ce(self):
        frame=self.c.frame()
        if any("入手順" in w for w,_,_ in self.words(frame,(1550,137,1865,245))):
            return
        self.c.ctrl.click(1625,194,delay_after=.7)
        frame=self.c.frame()
        options=self.words(frame,(250,85,1700,1000))
        print(f"礼装排序选项：{[(w,p) for w,s,p in options if s>=.65]}",flush=True)
        choices=[p for w,s,p in options if w=="入手順" and s>=.65]
        if len(choices)!=1:
            raise RuntimeError("礼装排序面板没有唯一识别到入手順")
        self.loop.click_stage(*choices[0],delay_after=.6)
        frame=self.c.frame()
        if self.confirm_newest_ce():
            frame=self.c.frame()
        if not self.is_picker("概念礼装選択"):
            raise RuntimeError("更改入手顺序后未回到礼装库存")

    def confirm_newest_ce(self):
        if self.filter_control("ce_sort_newest",(466,144,579,192)) and self.filter_control("ce_sort_confirm",(464,309,577,360)):
            self.c.ctrl.click(1222,954,delay_after=1.1)
            return True
        return False

    def scroll_inventory_to_top(self, servant):
        top = 95 if servant else 189
        for attempt in range(2):
            raw=np.asarray(self.c.raw_frame.convert("RGB").resize((820,378)))
            thumb=np.flatnonzero(raw[top:373,754,:].min(axis=1)>213)+top
            if not len(thumb):
                raise RuntimeError("日服库存未识别到滚动条")
            if thumb[0]<=top+11:
                return
            if attempt==0:
                y=round(float(np.median(thumb))*1080/378)
                self.c.ctrl.swipe(round(754*1920/820),y,round(754*1920/820),round(48*1080/378),800)
                time.sleep(.7)
                self.c.frame()
        raise RuntimeError("未确认日服库存已回到顶部")

    def commit_servant(self):
        if not (self.filter_control("formation_decide",(678,303,785,367)) and
                self.filter_control("formation_cancel",(65,310,173,365))):
            return False
        frame = self.c.frame()
        if not self.dps_present(frame):
            raise RuntimeError("队伍编辑页目标槽位与模拟从者不符，未保存")
        level = self.c.party_slot_level(self.slot)
        if level!=self.level:
            raise RuntimeError(f"第 {self.slot} 槽等级 {level} 与模拟 Lv.{self.level} 不符")
        self.c.ctrl.click(1710,965,delay_after=1.2)
        self.loop.wait(self.on_party, "保存从者后未返回队伍确认页", 10)
        print(f"FGOMAA 已在第 {self.slot} 槽选定 {self.svt_name} Lv.{self.level} 并保存",flush=True)
        return True

    def clear_filters(self):
        frame=self.c.frame()
        if self.filter_control("filter_title",(325,12,490,54)) and self.filter_control("filter_reset",(130,310,257,357)):
            self.c.ctrl.click(450,954,delay_after=.6)
            self.c.frame()
            if not (self.filter_control("filter_title",(325,12,490,54)) and self.filter_control("filter_ok",(565,311,685,357))):
                raise RuntimeError("筛选重置后未确认决定按钮")
            self.c.ctrl.click(1468,954,delay_after=.8)
            return
        buttons=self.words(frame,(0,850,1920,1080))
        reset=[point for word,score,point in buttons if score>=.60 and
               any(token in word for token in ("初期状態","リセット","初期設定","初期化"))]
        if len(reset)!=1:
            raise RuntimeError(f"日服筛选页未唯一识别重置按钮：{[w for w,_,_ in buttons]}")
        self.loop.click_stage(*reset[0],delay_after=.6)
        frame=self.c.frame()
        buttons=self.words(frame,(750,810,1920,1080))
        ok=[point for word,score,point in buttons if score>=.60 and word in ("決定","OK")]
        if len(ok)!=1:
            raise RuntimeError(f"日服筛选页未唯一识别决定按钮：{[w for w,_,_ in buttons]}")
        self.loop.click_stage(*ok[0],delay_after=.8)

    def filter_control(self,name,box):
        template = cv2.imdecode(np.fromfile(get_resource_path(f"data/jp_battle_ui/event_9208/{name}.png"),np.uint8),0)
        small = self.c.raw_frame.convert("L").resize((820,378)).crop(box)
        return cv2.matchTemplate(np.asarray(small),template,cv2.TM_CCOEFF_NORMED).max() >= .9

    def selected_ce_matches(self,frame):
        small=np.asarray(self.c.raw_frame.convert("L").resize((820,378)))
        marker=cv2.imdecode(np.fromfile(get_resource_path("data/jp_battle_ui/event_9208/ce_remove.png"),np.uint8),0)
        _,score,_,(left,top)=cv2.minMaxLoc(cv2.matchTemplate(small[189:375,115:713],marker,cv2.TM_CCOEFF_NORMED))
        if score < .90:
            return False
        cx=left+115+marker.shape[1]/2
        cy=top+189+marker.shape[0]/2
        x=round((cx-410)*1080/378+960)
        y=round(cy*1080/378)
        if self.equips.face_score(frame,{"roi":(x-126,y-233,x+126,y+8)},self.ce)<.81:
            return False
        from src.strategy.screen_detector import ScreenDetector
        raw=self.c.raw_frame
        scale=(raw.width/820,raw.height/378)*2
        boxes=[(cx-31,cy-78,cx+43,cy-60),(cx-29,cy-78,cx+43,cy-61)]
        rows,_=ScreenDetector.get_ocr().text_recognizer([
            np.asarray(raw.crop(tuple(round(v*k) for v,k in zip(box,scale))).convert("RGB")) for box in boxes])
        return any((m:=re.search(r"(\d{1,3})/(\d{1,3})",text)) and score>=.65
                   and int(m[1])==self.ce.level and (int(m[2])==self.ce.max_level)==self.ce.mlb for text,score in rows)

    def find_ce(self, frame):
        if self.ce.ce_id==9409690:
            # Acquisition order shows a date on every thumbnail instead of its level.
            area=cv2.cvtColor(np.asarray(frame.crop((100,545,1830,1080)).convert("RGB")),cv2.COLOR_RGB2BGR)
            face=self.equips.template(self.ce)[0]
            for scale in (1.65,1.75,1.85,1.95,2.05):
                sample=cv2.resize(face,None,fx=scale,fy=scale)
                _,score,_,(x,y)=cv2.minMaxLoc(cv2.matchTemplate(area,sample,cv2.TM_CCOEFF_NORMED))
                if score>=.84:
                    print(f"已按入手顺序定位新领取的川中岛礼装，卡面匹配 {score:.2f}",flush=True)
                    return True,(100+x+sample.shape[1]//2,545+y+sample.shape[0]//2)
            return False,None
        for word,confidence,(x,y) in self.words(frame,(60,540,1850,1060)):
            reading=re.search(r"(\d{1,3})/(\d{1,3})",word)
            if confidence<.70 or reading is None or int(reading[1])!=self.ce.level:
                continue
            if (int(reading[2])==self.ce.max_level)!=self.ce.mlb:
                continue
            center=min(self.equips.COLUMNS,key=lambda cx:abs(cx-x))
            card={"roi":(center-137,max(510,y-55),center+137,min(1080,y+255))}
            if self.equips.face_score(frame,card,self.ce)>=.81:
                print(f"日服礼装库存已匹配卡面和等级 {word}",flush=True)
                return True,(center,y+70)
        return False,None



