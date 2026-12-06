"""Execute the verified Japanese summer Ibuki / double Castoria / Waver formation."""
import time

import cv2
import numpy as np

from src.strategy.anchor_verifier import AnchorVerifier
from src.strategy.auto_team_builder import AutoTeamBuilder
from src.strategy.laplace import LaplaceService
from src.strategy.screen_detector import ScreenDetector
from src.workflows.jp_combat import ANCHORS, StageInput


class JapaneseArtsLoop(StageInput):
    def __init__(self, combat, *, ce_id=9406580):
        self.combat = combat
        self.ctrl = combat.ctrl
        self.ce_id = ce_id
        self.dps_id = 704300
        self.required_second = 504500
        self.replan_cards = None
        self.prepared_party = None
        self.verified_phone_support = False
        self.ce_anchor = {9406580: "loop_ce", 9406020: "loop_ce_princess"}[ce_id]

    def wait(self, predicate, message, seconds):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            frame = self.combat.frame()
            if predicate(frame):
                return frame
            time.sleep(.18)
        raise RuntimeError(message)

    def support_row(self, frame):
        gray = np.asarray(frame.convert("L"))
        name = "support_castoria_name"
        left, _, right, _ = ANCHORS[name]
        scores = cv2.matchTemplate(gray[284:1056, left:right], self.combat.templates[name],
                                   cv2.TM_CCOEFF_NORMED)[:, 0]
        for offset in np.flatnonzero(scores > .90):
            y = 284 + int(offset)
            x, top, right, bottom = ANCHORS["support_castoria_skills"]
            shift = y - ANCHORS[name][1]
            if bottom + shift > 1060:
                continue
            patch = gray[top+shift:bottom+shift, x:right]
            skills = cv2.matchTemplate(patch, self.combat.templates["support_castoria_skills"],
                                       cv2.TM_CCOEFF_NORMED)[0, 0]
            # Summer Castoria has the same Japanese name and similar skill
            # icons. The Caster's NP name identifies the class variant.
            x, top, right, bottom = ANCHORS["support_castoria_np"]
            np_score = cv2.matchTemplate(gray[top+shift:bottom+shift, x:right],
                                         self.combat.templates["support_castoria_np"],
                                         cv2.TM_CCOEFF_NORMED)[0, 0]
            if skills > .88 and np_score > .88:
                return y + 24
        return None

    def select_support(self):
        frame = self.combat.frame()
        if isinstance(self.combat.phone_frame, np.ndarray):
            self.select_phone_support()
            return
        if not self.combat.matches(frame, "support_title"):
            raise RuntimeError("请从当前目标阶段的日服助战页启动")
        frame = self.wait(lambda f: self.combat.matches(f, "support_title")
                          and self.combat.matches(f, "support_refresh"), "日服助战列表未加载完成", 15)
        for _ in range(3):
            if self.combat.matches(frame, "support_caster_selected"):
                break
            self.click_stage(652, 190, delay_after=1.2)
            frame = self.combat.frame()
        if not self.combat.matches(frame, "support_caster_selected"):
            raise RuntimeError("未确认助战列表已切到术阶")
        for index in range(10):
            frame = self.combat.frame()
            if not self.combat.matches(frame, "support_title"):
                raise RuntimeError("寻找术呆时离开了助战页")
            if not self.combat.matches(frame, "support_caster_selected"):
                self.click_stage(652, 190, delay_after=1.2)
                continue
            y = self.support_row(frame)
            if y is not None:
                self.click_stage(720, y, delay_after=1)
                return
            if index < 9:
                self.swipe_stage(1350, 910, 1350, 465, 550)
                time.sleep(.5)
        raise RuntimeError("目前的助战列表未找到三技能满级的术呆")

    def select_phone_support(self):
        from src.core.path_helper import get_resource_path
        from PIL import Image
        c = self.combat
        with Image.open(get_resource_path("data/jp_battle_ui/event_9208/caster_tab.png")) as image:
            tab = np.asarray(image.convert("L"))
        refreshed = 0
        previous = None
        for page in range(60):
            c.frame()
            if c.phone_anchor("support_title") is None or c.phone_anchor("support_refresh") is None:
                raise RuntimeError("未确认日服手机助战标题及刷新按钮")
            small = cv2.resize(c.phone_frame, (820,378))
            tab_score = cv2.matchTemplate(small[45:90,248:291],tab[4:35],cv2.TM_CCOEFF_NORMED).max()
            if tab_score < .88:
                c.ctrl.click(632,191,delay_after=1.2)
                print(f"选择术阶助战筛选，选中图标得分 {tab_score:.2f}", flush=True)
                continue
            gray = c.phone_frame
            name = c.templates["support_castoria_name"]
            area = gray[267:1060,610:1060+name.shape[1]]
            result = cv2.matchTemplate(area, name, cv2.TM_CCOEFF_NORMED)
            for y in np.flatnonzero(result.max(axis=1) > .89):
                x = 610 + int(result[y].argmax())
                dy, dx = 267 + int(y) - 710, x - 545
                for anchor in ("support_castoria_np", "support_castoria_skills"):
                    l,t,r,b = ANCHORS[anchor]
                    patch = gray[max(0,t+dy-8):b+dy+8, l+dx-35:r+dx+35]
                    template = c.templates[anchor]
                    if patch.shape[0] < template.shape[0] or cv2.matchTemplate(patch,template,cv2.TM_CCOEFF_NORMED).max() < .87:
                        break
                else:
                    print("已找到术阶阿尔托莉雅，宝具名称和三个满级技能均已确认", flush=True)
                    c.ctrl.click(round((x+100)*1920/gray.shape[1]),267+int(y)+22,delay_after=1.2)
                    self.verified_phone_support = True
                    return
            sample = small[105:360,120:504].astype(np.int16)
            if previous is not None and np.abs(previous-sample).mean()<2.0:
                if refreshed >= 2:
                    raise RuntimeError("刷新两次后，术阶助战列表均已到底，未找到模拟所需术呆")
                c.ctrl.click(*c.phone_anchor("support_refresh"),delay_after=1.2)
                refreshed += 1
                print(f"当前列表已到底，已请求第 {refreshed} 次刷新助战",flush=True)
                previous = None
                continue
            previous = sample
            print(f"扫描术阶助战列表第 {page+1} 屏",flush=True)
            c.ctrl.swipe(1350,900,1350,470,530)
            time.sleep(.6)
        raise RuntimeError("术阶助战列表中未找到宝具和三项技能均匹配的术呆")

    def waver_ready(self, frame):
        c = self.combat
        return c.command_ready(frame) and c.matches(c.hud(frame, "skills"), "front_waver")

    def swap(self, on_confirm):
        c = self.combat
        c.click_hud(1790,470,"master",.35)
        self.wait(lambda f: AnchorVerifier.is_master_skill_panel_open(c.hud(f,"master")) and
                  AnchorVerifier.is_master_skill_ready(c.hud(f,"master"), 3), "换人技能未就绪", 5)
        c.click_hud(1624,467,"master",.4)
        self.wait(lambda f: all(c.matches(f, k) for k in ("order_title", "order_button", "order_waver")),
                  "未确认第四槽的孔明和日服换人窗口", 6)
        self.click_stage(510, 530, delay_after=.3)
        self.click_stage(1110, 530, delay_after=.4)
        self.wait(lambda f: c.matches(f, "order_second") and c.matches(f, "order_fourth"),
                  "换人槽位选择未得到确认", 4)
        self.click_stage(960, 940, delay_after=.5)
        on_confirm()
        self.wait(self.waver_ready,
                  "未确认孔明进入前排第二槽", 22)
        print("实机确认换人：二号术呆换为四号孔明", flush=True)

    def noble_phantasm(self, wave, record):
        c = self.combat
        frame = self.wait(c.command_ready, "出卡前未就绪", 8)
        charge = c.read_charges(frame,(1,))
        if 1 not in charge or charge[1] < 100:
            raise RuntimeError(f"第{wave}波伊吹宝具未就绪：{charge}")
        c.click_combat_button("attack",1690,906,.9)
        cards = self.wait(c.card_screen, "未确认日服指令卡界面", 6)
        record(wave)
        self.click_stage(610, 314, delay_after=.5)
        self.wait(lambda f: c.matches(f, "first_np_selected"), "未确认伊吹宝具位于首卡", 4)
        self.finish_cards(cards)
        print(f"第{wave}波：一号打手 NP {charge[1]}%，宝具首卡已确认", flush=True)

    def finish_cards(self, cards, count=2):
        colors = AnchorVerifier.detect_command_card_colors(cards)
        positions = sorted(zip(colors, (196, 578, 960, 1345, 1725)), key=lambda pair: pair[0] != "Arts")
        for _, x in positions[:count]:
            self.click_stage(x, 742, delay_after=.35)

    def use_turn_skills(self, turn, *, swapped, on_swap, completed=0, before_skill=None):
        swap = next((action for action in turn.master_skills if action.swap), None)
        if swap and not swapped:
            if swap.swap != [2, 4]:
                raise ValueError("日服实测阵容只支持二号位术呆换四号位孔明")
            for action in turn.skills:
                if action.servant == 2:
                    self.combat.use_servant_skill(2, action.skill, action.target)
            self.swap(on_swap)
        for index, action in enumerate(turn.skills):
            if swap and action.servant == 2:
                continue
            if index < completed:
                continue
            slot = 2 if action.servant == 4 else action.servant
            target = 1 if self.dps_id == 704300 and slot == 1 and action.skill == 2 else action.target
            if before_skill is not None:
                before_skill(index)
            self.combat.use_servant_skill(slot, action.skill, target)
        for action in turn.master_skills:
            if action.swap is None:
                self.combat.cast_master_buff(action.skill, action.target)

    def plan(self, quest_key, account, *, accept_plan=None):
        from src.strategy.quest_catalog import quest_binding
        if account.region != "JP" or not quest_key.startswith("atlas_jp_") or "@phase=" not in quest_key:
            raise ValueError("需要日服账号和明确的关卡阶段")
        entry = quest_binding(quest_key)
        if entry is None:
            raise ValueError(f"日服关卡阶段不在目录中：{quest_key}")
        service = LaplaceService()
        stages = service.data.get("JP", "quest", entry["id"], entry["phase"])["stages"]
        wave_count = len(stages)
        if wave_count not in (1, 2, 3):
            raise ValueError(f"{quest_key} 的 {wave_count} 波战斗缺少对应的冲浪执行方案")
        builder=AutoTeamBuilder(account)
        enemies=stages[0]["enemies"]
        seed=404200 if all(e["svt"]["className"]=="foreigner" for e in enemies) and 404200 in account.servants else 704300
        rec = builder.recommend_for_quest(quest_id=quest_key, dps_id=seed, ce_id=self.ce_id)
        candidates = [rec]
        if wave_count == 1:
            burst = rec.model_copy(deep=True)
            first, third = (burst.strategy.turns[i] for i in (1, 3))
            first.skills.extend(skill for skill in third.skills if skill.servant == 1)
            first.master_skills.extend(skill for skill in third.master_skills if skill.swap is None)
            candidates.append(burst)
            swapped = rec.model_copy(deep=True)
            first, second, third = (swapped.strategy.turns[i] for i in (1, 2, 3))
            first.skills.extend(second.skills + third.skills)
            first.master_skills.extend(third.master_skills)
            del swapped.strategy.turns[2]
            del swapped.strategy.turns[3]
            candidates.append(swapped)
            if sum(e["deck"]=="enemy" for e in enemies)==1 and all(e["deck"] in ("enemy","shift") for e in enemies):
                from src.strategy.battle_plans import SkillAction
                for sid in (303800,900800):
                    if sid not in account.servants or account.servants[sid].in_storage:
                        continue
                    svt=service.data.get("JP","servant",sid)
                    for ce_id in dict.fromkeys((9400480,self.ce_id)):
                        if ce_id not in account.craft_essences:
                            continue
                        ce=account.craft_essences[ce_id]
                        for base in (burst,swapped):
                            solo=base.model_copy(deep=True)
                            solo.slot1_svt_id=sid
                            solo.slot1_dps=svt["name"]
                            solo.slot1_class=svt["className"]
                            solo.slot1_affinity=AutoTeamBuilder.calc_class_affinity(svt["className"],stages[0]["enemies"][0]["svt"]["className"])
                            solo.slot1_ce=ce.name
                            solo.slot1_ce_detail=ce.model_dump() | {"is_owned":True}
                            for t in solo.strategy.turns.values():
                                t.skills=[s for s in t.skills if s.servant!=1]
                            solo.strategy.turns[1].skills.extend(
                                SkillAction(servant=1,skill=i,target=1 if sid==900800 and i==1 else None)
                                for i in (1,2,3))
                            candidates.append(solo)
        if wave_count in (2, 3):
            charge_groups = ((1, 2, 3),) if wave_count == 2 else ((1,), (2, 3), (1, 2, 3))
            for charge_skills in charge_groups:
                early = rec.model_copy(deep=True)
                second, third = (early.strategy.turns[i] for i in (2, 3))
                swap = next(action for action in third.master_skills if action.swap == [2, 4])
                third.master_skills.remove(swap)
                second.master_skills.append(swap)
                moved = [skill for skill in third.skills if skill.servant == 4 and skill.skill in charge_skills]
                second.skills.extend(moved)
                third.skills = [skill for skill in third.skills if skill not in moved]
                if wave_count == 2:
                    second.skills.extend(third.skills)
                    second.master_skills.extend(third.master_skills)
                    del early.strategy.turns[3]
                candidates.append(early)
        for limit in (3, 9):
            for candidate in candidates:
                if service._validate_one(candidate, account, None, print, turn_limit=limit):
                    if accept_plan is not None and not accept_plan(candidate):
                        continue
                    rec = candidate
                    break
                if candidate.laplace["status"] != "failed":
                    raise RuntimeError(f"{quest_key}：{candidate.laplace['message']}")
            else:
                continue
            if rec.laplace["passed"]:
                break
        else:
            print(f"{quest_key}：伊吹冲浪的 {len(candidates)} 种顺序均未通过，按账号练度和职阶试算其他编队与礼装", flush=True)
            rec = AutoTeamBuilder(account).recommend_for_quest(quest_id=quest_key)
            if not service.validate(rec, account, self.ctrl.cancel_event, print, **({"accept_plan":accept_plan} if accept_plan else {})):
                raise RuntimeError(f"{quest_key}：{rec.laplace['message']}")
            print(f"模拟通过的阵容：{rec.laplace['party_servant_ids']}，礼装：{rec.laplace['required_equipment']}，"
                  f"实机所需回合：{len(rec.laplace['steps'])}", flush=True)
        self.dps_id = rec.laplace["party_servant_ids"][1]
        if (rec.laplace["party_servant_ids"] != {1:self.dps_id, 2:504500, 3:504500, 4:501900}
                or rec.laplace["required_mystic_code_id"] != 20
                or any(step["attack_mode"] != "charge_wait" and (step["attack_mode"] != "np" or step["np_servant"] != 1)
                       for step in rec.laplace["steps"])):
            raise ValueError("模拟阵容或出卡策略与实机冲浪队不一致")
        return rec

    def run(self, quest_key, account):
        self.execute(self.plan(quest_key, account), account)

    def execute(self, rec, account):
        self.select_support()
        self.execute_formation(rec, account)

    def formation_ready(self, frame, required, *, supports_only=False):
        c = self.combat
        if c.phone_frame is None:
            names = ("loop_castoria","loop_guest","loop_waver","loop_suit") if supports_only else required
            return all(c.matches(frame, name) for name in names)
        from PIL import Image
        from src.core.path_helper import get_resource_path
        full = c.phone_frame
        offset = (full.shape[1] - 1920) // 2
        names = ("loop_castoria", "loop_waver") if supports_only else ("loop_ibuki", self.ce_anchor, "loop_castoria", "loop_waver")
        if self.required_second==705500:
            with Image.open(get_resource_path("data/jp_battle_ui/event_9208/matsunaga_second.png")) as icon:
                region=cv2.resize(full,(820,378))[85:196,194:299]
                if cv2.matchTemplate(region,np.asarray(icon.convert("L")),cv2.TM_CCOEFF_NORMED).max()<.90:
                    return False
            names=tuple(n for n in names if n!="loop_castoria")
        if "loop_castoria" in names and self.required_second==504500:
            from src.strategy.auto_party_assembler import AutoPartyAssembler
            if AutoPartyAssembler(print).verify_slot_has_servant(frame,2,504500)[0]:
                names=tuple(name for name in names if name!="loop_castoria")
        for name in names:
            left, top, right, bottom = ANCHORS[name]
            region = full[top-55:bottom-15, left+offset-7:right+offset+7]
            if cv2.minMaxLoc(cv2.matchTemplate(region,c.templates[name],cv2.TM_CCOEFF_NORMED))[1] < .82:
                return False
        from PIL import Image
        from src.core.path_helper import get_resource_path
        if c.phone_anchor("loop_suit") is None:
            return False
        # The simulation only uses this support's skills. Grailing raises base
        # stats without changing these skills. Verify the model's minimum level.
        left, top, right, bottom = ANCHORS["loop_guest"]
        levels = full[top-55:bottom-15,left+offset-7:right+offset+7]
        if cv2.matchTemplate(levels,c.templates["loop_guest"],cv2.TM_CCOEFF_NORMED).max() < .82:
            if not 90 <= c.party_slot_level(3) <= 120:
                return False
        region = full[260:514,offset+695:offset+910]
        # A selected friend can change ascension art. The support badge follows
        # the guest if a preset moves them to a different slot.
        if self.verified_phone_support:
            with Image.open(get_resource_path("data/jp_battle_ui/party_support_badge.png")) as im:
                badge = np.asarray(im)
            area = full[215:300,offset+710:offset+960]
            return cv2.matchTemplate(area,badge,cv2.TM_CCOEFF_NORMED).max() >= .90
        for asset in ("arts_guest_phone.png", "arts_guest_phone_ascension.png", "arts_guest_phone_robes.png"):
            with Image.open(get_resource_path(f"data/jp_battle_ui/{asset}")) as im:
                guest = np.asarray(im)
            if cv2.matchTemplate(region,guest,cv2.TM_CCOEFF_NORMED).max() >= .87:
                return True
        return False

    @staticmethod
    def preset_number(frame):
        # The fifteen dots are centered under the PARTY heading, 37.5 px apart.
        pixels = np.asarray(frame.convert("RGB"))
        active = []
        for index in range(15):
            x = round(960 + (index - 7) * 37.5)
            red, green, blue = np.median(pixels[62:71, x-3:x+4], axis=(0, 1))
            if red > 195 and green > 155 and blue < 75:
                active.append(index + 1)
        if len(active) != 1:
            raise RuntimeError(f"未能识别唯一的日服队伍编号：{active}")
        return active[0]

    def select_formation(self, rec, account):
        c = self.combat
        required = ("party_title", "loop_ibuki", self.ce_anchor, "loop_castoria", "loop_guest", "loop_waver", "loop_suit")
        def on_party(frame):
            if c.phone_frame is None:
                return c.matches(frame, "party_title")
            region = c.phone_frame[:155, c.phone_frame.shape[1]//2:]
            return cv2.matchTemplate(region, c.templates["party_title"], cv2.TM_CCOEFF_NORMED).max() >= .82
        frame = self.wait(on_party, "未进入日服编队确认页", 15)
        if c.phone_frame is not None and self.dps_id == 704300 and rec.laplace["required_ce_id"] == self.ce_id and self.formation_ready(frame,required):
            print("已核验当前预设与模拟阵容、礼装一致",flush=True)
            return
        if c.phone_frame is not None or self.dps_id != 704300 or rec.laplace["required_ce_id"] != self.ce_id:
            from src.workflows.jp_party_editor import JapanesePartyEditor
            editor = JapanesePartyEditor(self, rec, account)
            editor.select(frame, on_party)
            return
        if self.formation_ready(frame, required):
            return
        from src.strategy.auto_party_assembler import AutoPartyAssembler
        from src.strategy.craft_essence_picker import CraftEssencePicker
        print("直接在当前队伍按模拟编队",flush=True)
        if not AutoPartyAssembler(print).assemble_party_on_confirm_screen(self.ctrl, rec, account):
            raise RuntimeError("日服编队器未能完成模拟阵容")
        if not CraftEssencePicker(self.ctrl, print).ensure(rec, account):
            raise RuntimeError("日服编队器未能装备模拟礼装")
        self.wait(lambda f: on_party(f) and self.formation_ready(f, required), "重编后实机阵容与模拟方案不符", 10)

    def execute_formation(self, rec, account, record=lambda wave, stage: None):
        c = self.combat
        if self.prepared_party != rec.target_quest_id:
            self.select_formation(rec, account)
        record(1, "opening")
        if c.phone_frame is None:
            self.click_stage(1750, 1005, delay_after=1)
        else:
            c.start_party()
        self.execute_waves(rec, 0, record)

    def execute_waves(self, rec, finished, record, *, swapped=False, completed=0, after_skills=False):
        c = self.combat
        steps = rec.laplace["steps"]
        wave_total = steps[-1]["wave"]
        turn_reader = None
        if wave_total != len(steps):
            from src.core.ocr import create_ocr
            from src.core.path_helper import get_resource_path, get_root_dir
            turn_reader = create_ocr(rec_model_path=str(get_resource_path("data/jp_battle_ui/japan_rec.onnx")))
            portrait_file = get_root_dir()/f"event_front_{rec.target_quest_id.replace('@phase=', '_')}.npy"
        for step in steps[finished:]:
            wave = step["wave"]
            def wave_ready(frame):
                if step["turn"]>1 and (c.matches(frame,"bond") or c.matches(frame,"exp")):
                    return True
                if c.command_ready(frame):
                    hud = c.hud(frame,"wave")
                    return (ScreenDetector.read_battle_counter(hud) == (wave, wave_total)
                            and (turn_reader is None or c.turn_number(frame,turn_reader) == step["turn"]))
                if c.phone_frame is not None:
                    for name, x, y in (("skip_confirm",1242,841),("story_skip",1794,58)):
                        if c.phone_anchor(name) is not None:
                            self.click_stage(x,y,delay_after=1.2)
                            print(f"出击后剧情已处理 {name}",flush=True)
                            return False
                route = c.navigation(frame, "interlude")
                if route and route[0] in ("story", "story_confirm"):
                    self.click_stage(route[1], route[2], delay_after=1)
                return False
            ready=self.wait(wave_ready, f"未进入第{wave}波、第{step['turn']}回合", 100)
            if c.matches(ready,"bond") or c.matches(ready,"exp"):
                print(f"实机提前通过 {rec.quest_name}，已确认结算页",flush=True)
                return
            if turn_reader is not None:
                if c.phone_frame is not None:
                    ids = rec.laplace["party_servant_ids"]
                    already_swapped = swapped or (after_skills and any(m.swap for m in rec.strategy.turns[step["turn"]].master_skills)) or any(m.swap for t,d in rec.strategy.turns.items()
                                                      if t < step["turn"] for m in d.master_skills)
                    data = LaplaceService().data
                    front=step.get("front_slots",[1,4 if already_swapped else 2,3])
                    if already_swapped and any(m.swap for m in rec.strategy.turns[step["turn"]].master_skills):
                        front=[1,4,3]
                    names = [data.get("JP","servant",ids[i])["battleName"] for i in front]
                    self.wait(lambda f:c.command_ready(f) and c.phone_front_names(turn_reader,names),
                              f"实机第 {step['turn']} 回合前排姓名与 {names} 不符",12)
                else:
                    icons = c.front_skill_icons(ready)
                    if step["turn"]==1 and not swapped and not completed:
                        np.save(portrait_file, icons, allow_pickle=False)
                    else:
                        expected=np.load(portrait_file,allow_pickle=False)
                        for slot,(actual,known) in enumerate(zip(icons,expected,strict=True),1):
                            if swapped and slot==2 and c.matches(c.hud(ready,"skills"),"front_waver"):
                                continue
                            scores=[cv2.matchTemplate(a,b,cv2.TM_CCOEFF_NORMED)[0,0] for a,b in zip(actual,known,strict=True)]
                            if sum(score>=.77 for score in scores)<2:
                                raise RuntimeError(f"实机第 {step['turn']} 回合前排 {slot} 号位已变化或不可辨认，当前模拟无法继续")
            print(f"实机已进入第 {wave} 波，执行模拟第 {step['turn']} 回合", flush=True)
            turn = rec.strategy.turns[step["turn"]]
            if not after_skills:
                self.use_turn_skills(turn, swapped=swapped, on_swap=lambda: record(step["turn"], "swap"),
                                 completed=completed, before_skill=lambda i: record(step["turn"], f"skill:{i}"))
            if turn_reader is not None and c.phone_frame is None and any(action.swap for action in turn.master_skills):
                after=self.wait(self.waver_ready,"换人回合未确认孔明仍在二号位",8)
                expected=np.load(portrait_file,allow_pickle=False)
                expected[1]=c.front_skill_icons(after)[1]
                np.save(portrait_file,expected,allow_pickle=False)
            for action in rec.laplace.get("post_skills",{}).get(str(step["turn"]),[]):
                record(step["turn"],"post_skill")
                if action["kind"]=="master":
                    c.cast_master_buff(action["skill"],None,resume=after_skills)
                else:
                    actor=action["actor"]
                    if not after_skills or AnchorVerifier.is_skill_ready(c.hud(c.frame(),"skills"),actor,action["skill"]):
                        c.use_servant_skill(actor,action["skill"],actor)
                print(f"第 {step['turn']} 回合现场复算行动已核验：{action}",flush=True)
            after_skills=False
            if turn_reader is not None and self.replan_cards is not None and step.get("np_order"):
                record(step["turn"],"np_chain")
                gauges={}
                def readable(f):
                    if not c.command_ready(f):
                        return False
                    gauges.update(c.read_charges(f,(1,2,3)))
                    return len(gauges)==3
                self.wait(readable,"宝具指令前未读齐前排 NP",12)
                if any(gauges[n]<100 for n in step["np_order"]):
                    self.replan_cards(rec,step,turn_reader,gauges)
                    record(step["turn"],"np_chain")
                    return self.execute_waves(rec,step["turn"]-1,record,after_skills=True)
            completed = 0
            swapped = False
            if step.get("np_order") and step["np_order"] != [1]:
                from src.workflows.jp_manual_battle import JapaneseManualBattle
                record(step["turn"], "np_chain")
                print(f"执行存活模拟核验的宝具顺序 {step['np_order']}",flush=True)
                JapaneseManualBattle(c, wide_hud=c.phone_frame is not None).attack(*step["np_order"])
            elif step["attack_mode"] == "charge_wait":
                print("模拟本回合等待技能冷却，按蓝卡优先选择三张指令卡", flush=True)
                c.click_combat_button("attack",1690,906,.9)
                cards = self.wait(c.card_screen, "等待回合未确认指令卡界面", 8)
                self.finish_cards(cards, 3)
                self.wait(lambda f: not c.card_screen(f), "等待回合选卡后未进入攻击", 8)
            else:
                self.noble_phantasm(wave, lambda number: record(step["turn"], "cards"))
        self.wait(lambda f: c.matches(f, "bond") or c.matches(f, "exp"), "未确认通关结算", 100)
        print(f"实机通过 {rec.quest_name} {rec.target_quest_id}", flush=True)
