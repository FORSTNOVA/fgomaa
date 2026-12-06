"""Authenticated one-copy event CE exchange, scoped to this account's task."""
from pathlib import Path

import cv2
import numpy as np

from src.server.accounts import read_json, write_json
from src.workflows.jp_event_map import label


def exchange_event_ce(event, nav, request: Path):
    order=read_json(request)
    if (order["device"],order["item"],order["quantity"])!=(event.combat.ctrl.device_serial,9409690,1):
        raise ValueError("礼装兑换授权与当前设备或物品不符")
    if order["state"]=="received":
        add_received_ce(event)
        return
    c=event.combat
    for _ in range(10):
        event.control.check()
        c.frame()
        raw=c.raw_frame
        small=np.asarray(raw.convert("L").resize((820,378)))
        def match(name,x,y,w,h):
            return cv2.matchTemplate(small[y:y+h,x:x+w],nav.templates[name],cv2.TM_CCOEFF_NORMED).max()>.90
        def click(x,y):
            c.ctrl.click(round(x*1920/820),round(y*1080/378),delay_after=1.5)
        if order["state"]=="claiming" and match("received_9409690",316,277,191,75) and match("reward_card_touch",309,340,203,37):
            raw.save(event.control.run/"received_9409690.png")
            order["state"]="returning"
            write_json(request,order)
            event.report("已核验川中岛礼装获得画面、名称及初始攻击力 +500")
            click(410,357)
            continue
        if match("friend_question",235,75,350,70) and match("friend_finish",160,296,175,55):
            click(245,324)
            continue
        if (match("reward_gold_corner",303,18,62,55) or match("reward_yamatai",314,278,192,48)) and match("reward_card_touch",309,340,203,37):
            click(410,357)
            continue
        if match("reward_detail_tabs",320,40,225,60) and match("reward_exp_name",345,0,180,45):
            click(65,21)
            continue
        if match("event_tab",650,0,140,50) and match("map",48,0,105,48):
            if order["state"]=="returning":
                order["state"]="received"
                write_json(request,order)
                add_received_ce(event)
                return
            event.report("打开活动商店核验礼装与兑换材料")
            click(722,22)
            continue
        rows,_=nav.ocr(np.asarray(raw.convert("RGB")))
        if rows is None:
            raise RuntimeError("当前活动兑换画面没有可辨认的文字")
        words=[(label(t),np.mean(box,axis=0)*[820/raw.width,378/raw.height]) for box,t,s in rows if float(s)>=.60]
        print("活动兑换界面："+str([(w,tuple(np.round(p).astype(int).tolist())) for w,p in words]),flush=True)
        def seen(text,x,y):
            return any(w==text and abs(p[0]-x)<25 and abs(p[1]-y)<8 for w,p in words)
        if order["state"]=="returning" and seen("いざ、尋常に川中島!?",569,279) and seen("詳細情報",486,72) and seen("500",621,182):
            raw.save(event.control.run/"owned_9409690.png")
            click(65,22)
            continue
        if order["state"]=="returning" and seen("閉じる",102,23) and (seen("イベントアイテム交換一覧",595,105) or
            seen("対象を選んで受け取る",632,196) or any("川中島!?" in w for w,p in words)):
            click(96,22)
            continue
        message="".join(w for w,p in words if 150<p[1]<198)
        if order["state"]=="claiming" and seen("やり直す",515,295) and seen("ゲームサーバーとの通信が切れました",402,139) and any("リトライしますか" in w for w,p in words):
            event.report("礼装领取请求遇到游戏通信中断，重试同一领取请求")
            click(515,295)
            continue
        if order["state"]=="in_gift_box" and seen("対象を選んで受け取る",632,196):
            target=[p for w,p in words if w.replace("X","×")=="いざ、尋常に川中島!?×1" and p[0]<410]
            if len(target)!=1:
                raise RuntimeError("礼物箱未唯一识别目标礼装")
            if seen("0/99件",202,77):
                click(495,target[0][1]+32)
                continue
            y=int(target[0][1])+32
            rgb=np.asarray(raw.convert("RGB").resize((820,378)))
            checked=rgb[y-10:y+10,485:507]
            orange=np.mean((checked[:,:,0]>220)&(checked[:,:,1]>90)&(checked[:,:,2]<90))
            if match("one_gift_selected",166,66,75,22) and orange>.45 and any("ショップから入手したカード" in w and abs(p[1]-target[0][1]-25)<7 for w,p in words):
                order["state"]="claiming"
                write_json(request,order)
                click(630,197)
                continue
        if order["state"]=="submitted" and "尋常に川中島!?×1" in message and "プレゼントボックスに送りました" in message and seen("閉じる",410,295):
            order["state"]="in_gift_box"
            write_json(request,order)
            event.report("兑换成功，游戏确认川中岛礼装 ×1 已送入礼物箱")
            click(410,295)
            continue
        if order["state"]=="in_gift_box" and seen("イベントアイテム交換一覧",595,105):
            click(370,246)
            continue
        if order["state"]=="authorized" and all(seen(*field) for field in (
                ("いざ、尋常に川中島!?",362,250),("YAKIまんじゅう",339,211),("150",527,211),
                ("1個",546,252),("交換する",500,314),("キャンセル",319,314))):
            order["state"]="submitted"
            write_json(request,order)
            event.report("提交兑换一张川中岛礼装，消耗 150 个 YAKIまんじゅう")
            click(500,314)
            continue
        if any(w=="イベントアイテム交換一覧" for w,p in words) and order["state"]=="authorized":
            score=cv2.matchTemplate(small[125:,413:495],nav.templates["shop_ce_9409690"],cv2.TM_CCOEFF_NORMED)
            _,confidence,_,(_,offset)=cv2.minMaxLoc(score)
            row_y=125+offset
            if confidence>=.93 and any(w.startswith("いざ、尋常に川") and abs(p[1]-row_y)<16 for w,p in words):
                click(452,row_y+8)
                continue
        if any(w.startswith(("LOADING","CONNECTING")) for w,p in words):
            import time
            time.sleep(1)
            continue
        raise RuntimeError("当前活动兑换画面待核验")
    raise RuntimeError("活动兑换未到达确认画面")


def add_received_ce(event):
    from src.parser.chaldea_parser import CraftEssenceProfile
    if 9409690 not in event.account.craft_essences:
        event.account.craft_essences[9409690]=CraftEssenceProfile(ce_id=9409690,name="いざ、尋常に川中島！？",lv=1,is_mlb=False,initial_np=30)
