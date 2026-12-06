"""Inspect a mandatory owned event servant on the selected JP device."""
import time
import re
import unicodedata
import cv2
import numpy as np
from PIL import Image
from src.core.path_helper import get_resource_path

from src.workflows.jp_arts_loop import JapaneseArtsLoop


def read_detail_samples(reader, samples, serial, event_id, folder):
    from src.strategy.laplace import PublicData
    meta=PublicData().get("JP","servant",705500)
    names=[next(sk["name"].split()[0] for sk in meta["skills"] if sk["num"]==n) for n in (1,2,3)]
    levels={}; locked=set(); stats={}; evidence=[]
    with Image.open(get_resource_path("data/jp_battle_ui/event_9208/matsunaga_np1.png")) as im:
        np1=np.asarray(im.convert("L"))
    for path,raw,rows in samples:
        words=[unicodedata.normalize("NFKC",t).replace(" ","") for _,t,c in rows if float(c)>.65]
        joined="".join(words)
        if "仮加入" in joined and "COST" in joined:
            def value(box,pattern):
                patch=raw.crop(tuple(round(k*v) for k,v in zip(box,(raw.width/820,raw.height/378)*2)))
                readings,_=reader.text_recognizer([np.asarray(patch.convert("RGB"))])
                word,score=readings[0]
                match=re.fullmatch(pattern,word.strip().replace(",",""))
                if not match or score<.70:
                    raise ValueError(f"状态数值未核验：{box} {readings}")
                return int(match[1])
            stats.update(lv=value((527,114,580,146),r"(\d+)/\d+"),hp=value((502,157,556,179),r"(\d+)"),
                         atk=value((612,156,660,178),r"(\d+)"))
        for number,name in enumerate(names,1):
            at=joined.find(unicodedata.normalize("NFKC",name))
            if at<0:continue
            section=joined[at:].split("SKILL",1)[0]
            skill_level=re.match(re.escape(unicodedata.normalize("NFKC",name))+r"[A-Z+\-]*Lv\.(\d+)",section,re.I)
            if skill_level:levels[number]=int(skill_level[1])
            if "解放条件" in section and "霊基再臨" in section:locked.add(number)
        small=np.asarray(raw.convert("L").resize((820,378)))
        if "対軍宝具" in joined and cv2.matchTemplate(small[94:338,470:630],np1,cv2.TM_CCOEFF_NORMED).max()>.93:
            stats["np_lv"]=1
        evidence.append(path.relative_to(folder).as_posix())
    if set(stats)!={"lv","hp","atk","np_lv"} or set(levels)|locked!={1,2,3} or set(levels)&locked:
        raise ValueError(f"实机资料不完整：{stats}，已解锁技能 {levels}，未解锁 {locked}")
    if locked!={2,3} or stats["lv"]!=1:
        raise ValueError("当前临时卡已再临或强化，需要核实再临阶段和追加技能")
    return dict(stats,serial=serial,event=event_id,svt_id=705500,name=meta["name"],ascension=0,
                skills=[levels[n] if n in levels else None for n in (1,2,3)],evidence=evidence)


def inspect_required(event, navigator, entry, identity):
    battle = event.combat
    loop = JapaneseArtsLoop(battle)
    event.report(f"前往实机编队页核验临时自有从者 {identity}")
    with Image.open(get_resource_path("data/jp_battle_ui/event_9208/party_before_battle.png")) as image:
        prompt = np.asarray(image.convert("L"))
    root = get_resource_path("data/jp_battle_ui/event_9208")
    with Image.open(root/"matsunaga_restriction.png") as image:
        restriction = np.asarray(image.convert("L"))
    with Image.open(root/"matsunaga_face.png") as image:
        face = np.asarray(image.convert("L"))
    with Image.open(root/"matsunaga_second.png") as image:
        second_face = np.asarray(image.convert("L"))
    with Image.open(root/"matsunaga_name.png") as image:
        nameplate = np.asarray(image.convert("L"))
    from src.server.accounts import read_json
    record_path = event.control.folder / f"event_{entry['event_id']}_owned_{identity}.json"
    if record_path.exists():
        from src.parser.chaldea_parser import ServantProfile
        from src.strategy.laplace import PublicData
        info = read_json(record_path)
        if (info["serial"],info["event"],info["svt_id"]) != (battle.ctrl.device_serial,entry["event_id"],identity):
            raise ValueError("实机从者资料与当前设备或活动不符")
        if not all((event.control.folder / path).is_file() for path in info["evidence"]):
            raise ValueError("临时从者详情截图缺失")
        svt = PublicData().get("JP","servant",identity)
        idx = info["lv"]-1
        profile = ServantProfile(svt_id=identity,name=info["name"],lv=info["lv"],ascension=info["ascension"],
            np_lv=info["np_lv"],skill_lv1=info["skills"][0],atk_fou=info["atk"]-svt["atkGrowth"][idx],
            hp_fou=info["hp"]-svt["hpGrowth"][idx])
        for n,level in enumerate(info["skills"],1):
            skill = next(s for s in svt["skills"] if s["num"]==n)
            if (level is None) != (skill["condLimitCount"]>profile.ascension):
                raise ValueError("详情技能锁定状态与灵基再临不符")
            if level is not None:
                setattr(profile,f"skill_lv{n}",level)
        event.account.servants[identity] = profile
        event.report(f"已核对临时自有{profile.name} Lv.{profile.lv}，宝具 {profile.np_lv}/5，技能 {info['skills']}")
        battle.frame()
        small = np.asarray(battle.raw_frame.convert("L").resize((820,378)))
        if cv2.matchTemplate(small[:48,615:790],nameplate,cv2.TM_CCOEFF_NORMED).max()>.93:
            battle.ctrl.click(151,64,delay_after=1)
        return
    last_page = None
    until = time.monotonic()+360
    while time.monotonic() < until:
        event.control.check()
        frame = battle.frame()
        small = np.asarray(battle.raw_frame.convert("L").resize((820,378)))
        if cv2.matchTemplate(small[110:215,200:620],prompt,cv2.TM_CCOEFF_NORMED).max() >= .93:
            event.report("已核对战斗前编队提示，进入前置剧情")
            battle.ctrl.click(1206,844,delay_after=1.5)
            continue
        if identity != 705500:
            raise ValueError(f"尚无指定从者 {identity} 的实机头像")
        if cv2.matchTemplate(small[93:164,190:625],restriction,cv2.TM_CCOEFF_NORMED).max() >= .92:
            event.report("已核对松永久秀的自有首发限制")
            battle.ctrl.click(960,904,delay_after=1)
            continue
        if cv2.matchTemplate(small[:48,615:790],nameplate,cv2.TM_CCOEFF_NORMED).max()>.93:
            event.report("核验松永久秀的状态、宝具等级与持有技能")
            samples=[]
            for page in range(38):
                battle.frame()
                picture = battle.raw_frame
                picture.save(event.control.run/f"matsunaga_{page:02}.png")
                text,_ = navigator.ocr(np.asarray(picture.convert("RGB").resize((1640,756))))
                print(f"详情第 {page+1} 屏 " + " | ".join(t for _,t,c in text if float(c)>.65),flush=True)
                samples.append((event.control.run/f"matsunaga_{page:02}.png",picture,text))
                if any("宝具強化" in t or "宝具レベル" in t for _,t,_ in text):
                    break
                battle.ctrl.swipe(1370,860,1370,535,650)
                time.sleep(.6)
            from src.server.accounts import write_json
            profile_data=read_detail_samples(navigator.ocr,samples,battle.ctrl.device_serial,entry["event_id"],event.control.folder)
            write_json(record_path,profile_data)
            return inspect_required(event,navigator,entry,identity)
        second_present = cv2.matchTemplate(small[85:196,194:299],second_face,cv2.TM_CCOEFF_NORMED).max()>.90
        if second_present:
            with Image.open(root/"formation_decide.png") as image:
                decide = np.asarray(image.convert("L"))
            if cv2.matchTemplate(small[303:367,678:785],decide,cv2.TM_CCOEFF_NORMED).max()>.90:
                event.report("核对二号位为临时加入的松永久秀，保存当前编队")
                battle.ctrl.click(1710,965,delay_after=1.2)
                continue
            if event.detected(frame,"start") or event.detected(frame,"battle_start"):
                event.report("长按编队页已核对的松永久秀查看宝具与技能")
                battle.ctrl.swipe(572,408,572,408,1650)
                time.sleep(1.5)
                battle.frame()
                continue
        rows,_ = navigator.ocr(np.asarray(battle.raw_frame.convert("RGB").resize((1640,756))))
        words = [t for _,t,c in (rows if rows is not None else []) if float(c)>.65]
        if any("サーヴァント選択" in t for t in words):
            area = small[91:356,93:720]
            best = (-1,None)
            for scale in np.arange(.70,1.65,.04):
                needle = cv2.resize(face,None,fx=scale,fy=scale)
                _,score,_,(x,y) = cv2.minMaxLoc(cv2.matchTemplate(area,needle,cv2.TM_CCOEFF_NORMED))
                if score > best[0]:
                    best = (score,(93+x+needle.shape[1]/2,91+y+needle.shape[0]/2))
            if best[0] >= .78:
                x,y = best[1]
                event.report(f"已识别松永久秀头像，相似度 {best[0]:.2f}，长按打开详情")
                ix,iy = round(x*1920/820),round(y*1080/378)
                battle.ctrl.swipe(ix,iy,ix,iy,950)
                time.sleep(1.2)
                battle.frame()
                continue
            if last_page is not None and np.abs(area.astype(float)-last_page).mean() < 2:
                raise RuntimeError(f"从者列表已到底，未核对到松永久秀头像；得分 {best[0]:.2f}")
            last_page = area.astype(float)
            battle.ctrl.swipe(1330,930,1330,520,520)
            time.sleep(.7)
            continue
        if event.detected(frame,"battle_start") or event.detected(frame,"start"):
            event.report("已进入实机编队页，打开自有二号位从者列表")
            battle.click_stage(475,350,delay_after=1)
            continue
        if event.detected(frame,"support_title"):
            loop.select_support()
            continue
        for name,x,y in (("late_party",1253,847),("skip_confirm",1242,841),("story_skip",1794,58)):
            if event.detected(frame,name):
                battle.click_stage(x,y,delay_after=1.3)
                break
        else:
            route = navigator.navigate(entry)
            if route:
                event.report(route)
            else:
                time.sleep(.8)
    raise RuntimeError("实机未能进入指定从者的编队页")
