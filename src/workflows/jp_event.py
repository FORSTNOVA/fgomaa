"""Run the selected JP event stage from its map, support list, or party screen."""
import time
from src.workflows.jp_arts_loop import JapaneseArtsLoop
from src.server.accounts import read_json, write_json
from src.strategy.screen_detector import ScreenDetector
from src.strategy.anchor_verifier import AnchorVerifier
from src.workflows.jp_event_map import EventMap, PointGate

def event_lineup(record):
    return {key: record[key] for key in ("target_quest_id", "slot1_svt_id", "slot1_ce_detail",
            "slot2_support","slot3_friend_support","slot4_backline_support")} | {"turns": record["strategy"]["turns"]}


def remaining_stages(start):
    from src.strategy.quest_catalog import quest_binding
    ordered = []
    for chapter in range(13):
        if chapter == 10:
            ordered.extend(range(94164600, 94164607))
        ordered.append(94164000 + chapter)
        ordered.extend({2: (94164100, 94164101, 94164102), 3: (94164103,), 5: (94164104,),
                        8: (94164105,), 9: (94164106,), 12: (94164107, 94164108)}.get(chapter, ()))
    stages = []
    for quest in ordered:
        entry = quest_binding(f"atlas_jp_{quest}@phase=1")
        if entry is None:
            raise ValueError(f"当前活动缺少关卡资料 {quest}")
        stages.extend(f"atlas_jp_{quest}@phase={phase}" for phase in entry["phases"])
    return stages[stages.index(start):]

class JapaneseEvent:
    def __init__(self, combat, control, account):
        self.combat = combat
        self.control = control
        self.step = ""
        self.account = account

    def report(self, step):
        if step != self.step:
            self.step = step
            self.control.update(step=step)
            print(step, flush=True)

    def detected(self, frame, name):
        if self.combat.phone_frame is None:
            return self.combat.matches(frame, name)
        return self.combat.phone_anchor(name) is not None

    def retreat(self):
        import numpy as np
        from src.workflows.jp_event_map import label
        battle = self.combat
        checkpoint = self.control.folder / "event_cards.json"
        saved = read_json(checkpoint)
        if (saved["quest"], saved["device"]) != (self.control.status["event_quest"], battle.ctrl.device_serial):
            raise ValueError("撤退授权与设备或关卡断点不一致")
        frame = battle.frame()
        nav = EventMap(battle)

        def buttons():
            image = battle.raw_frame.convert("RGB")
            rows, _ = nav.ocr(np.asarray(image))
            if not rows:
                raise RuntimeError("撤退界面未识别到文字")
            return [(label(t), np.mean(box, axis=0) / image.size) for box,t,score in rows if float(score) >= .70]

        def press(choices, rows):
            matches = [point for word, point in rows if word in choices]
            if len(matches) != 1:
                raise RuntimeError(f"撤退界面未唯一识别 {choices}，实际文字 {[w for w,_ in rows]}")
            x,y = matches[0]
            battle.ctrl.click(round(x*1920), round(y*1080), delay_after=1.4)
            battle.frame()

        def verified(anchors):
            import cv2
            from PIL import Image
            from src.core.path_helper import get_resource_path
            small = np.asarray(battle.raw_frame.convert("L").resize((820,378)))
            for name,(x,y,r,b) in anchors:
                with Image.open(get_resource_path(f"data/jp_battle_ui/event_9208/{name}.png")) as image:
                    if cv2.matchTemplate(small[y-3:b+3,x-3:r+3],np.asarray(image),cv2.TM_CCOEFF_NORMED).max() < .92:
                        return False
            return True

        confirm = (("retreat_question",(278,123,535,160)), ("retreat_decide",(463,176,605,210)))
        receipt = (("retreat_receipt",(283,51,542,89)),)
        if not verified(receipt) and not verified(confirm):
            rows = buttons()
            if battle.command_ready(frame) and not any("スキル使用確認" in w for w,_ in rows):
                self.report("打开当前战斗的战斗菜单")
                battle.click_hud(1740, 305, "master", 1.4)
                battle.frame()
                rows = buttons()
            if not any("スキル使用確認" in word for word,_ in rows):
                raise RuntimeError("当前未识别到战斗菜单或撤退确认框")
            self.report("已核对战斗菜单，选择撤退")
            press({"撤退","撤退する"}, rows)
            if not verified(confirm):
                raise RuntimeError("撤退问题及确认按钮图像未匹配")
        if verified(confirm):
            self.report("已核对撤退确认框，确认撤退")
            battle.ctrl.click(round(536*1920/820),round(193*1080/378),delay_after=1.5)
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            self.control.check()
            battle.frame()
            if verified(receipt):
                self.report("游戏已确认撤退，关闭撤退回执")
                battle.ctrl.click(960,845,delay_after=1.2)
                continue
            if nav.navigate({}, story_finished=True) == "剧情结束并返回活动地图":
                from src.strategy.quest_catalog import quest_binding
                entry = quest_binding(saved["quest"])
                plan_path = self.control.folder / f"event_plan_{entry['id']}_{entry['phase']}.json"
                rejected = event_lineup(read_json(plan_path))
                write_json(plan_path.with_suffix(".retreated.json"), rejected)
                checkpoint.unlink()
                self.report("已撤退并返回活动地图")
                return
            time.sleep(1)
        raise RuntimeError("确认撤退后未识别到活动地图")

    def run(self):
        battle = self.combat
        key = self.control.status["event_quest"]
        checkpoint = self.control.folder / "event_cards.json"
        reward_stage = self.control.folder / "event_reward.json"
        def record(turn, stage):
            write_json(checkpoint, {"quest": key, "device": battle.ctrl.device_serial, "turn": turn,
                                    "stage": stage, "steps": plan.laplace["steps"]})
        plan = None
        previous_points = None
        if key:
            navigator = EventMap(battle)
            exchange=self.control.folder/"event_80639_exchange_9409690.json"
            if exchange.exists() and key=="atlas_jp_94164010@phase=1":
                from src.workflows.jp_event_exchange import exchange_event_ce
                exchange_event_ce(self,navigator,exchange)
            self.report(f"模拟活动关卡 {key}")
            from src.strategy.quest_catalog import quest_binding
            from src.strategy.laplace import PublicData
            entry = quest_binding(key)
            phase = PublicData().get("JP","quest",entry["id"],entry["phase"])
            entry = dict(entry, spot=phase["spotName"], spot_id=phase["spotId"], war_id=phase["warId"])
            if phase["stages"]:
                from src.workflows.jp_required_servant import inspect_required
                for rule in phase["restrictions"]:
                    restriction = rule["restriction"]
                    if restriction["type"] == "fixedMySvtIndividualityPositionMain":
                        for identity in restriction["targetVals"]:
                            if identity not in self.account.servants:
                                inspect_required(self,navigator,entry,identity)
                loop = JapaneseArtsLoop(battle)
                from src.strategy.auto_team_builder import AutoTeamRecommendation
                from src.strategy.laplace import LaplaceService
                plan_file = self.control.folder / f"event_plan_{entry['id']}_{entry['phase']}.json"
                from src.workflows.jp_survival import UnsuitableFormation, verify_event_turns

                def accept(candidate):
                    retired = plan_file.with_suffix(".retreated.json")
                    if retired.exists() and event_lineup(candidate.model_dump(mode="json")) == read_json(retired):
                        print("已排除本关实机撤退的相同战术，继续选择其他候选", flush=True)
                        return False
                    steps = candidate.laplace["steps"]
                    if len(steps) <= len(phase["stages"]):
                        return True
                    self.report("按敌方行动与实机出牌顺序复核多回合编队")
                    try:
                        verify_event_turns(candidate, self.account, self.control)
                    except UnsuitableFormation as exc:
                        print(f"放弃编队 {candidate.slot1_dps} / {candidate.slot1_ce}：{exc}",flush=True)
                        return False
                    return True

                if plan_file.exists():
                    cached = AutoTeamRecommendation.model_validate(read_json(plan_file))
                    if cached.target_quest_id != key:
                        raise ValueError("保存的配队方案关卡标识不一致")
                    limit = 9 if len(cached.laplace["steps"]) > 3 else 3
                    if checkpoint.exists() and read_json(checkpoint)["quest"] == key:
                        saved = read_json(checkpoint)
                        if (saved["device"] != battle.ctrl.device_serial or saved["steps"] != cached.laplace["steps"]
                                or not cached.laplace["passed"]):
                            raise RuntimeError("活动实机断点与已出击的模拟方案不一致")
                        cached.laplace["party_servant_ids"] = {int(k):v for k,v in cached.laplace["party_servant_ids"].items()}
                        plan = cached
                        loop.dps_id = cached.laplace["party_servant_ids"][1]
                        self.report("已恢复本场出击时核验的模拟阵容与卡序")
                    elif cached.strategy.id=="jp_required_boss" and (self.control.folder/"event_party_edit.json").is_file():
                        edit=read_json(self.control.folder/"event_party_edit.json")
                        if ((edit["quest"],edit["device"],edit["dps"],edit["ce"]) !=
                                (key,battle.ctrl.device_serial,cached.slot1_svt_id,cached.laplace["required_ce_id"])
                                or not cached.laplace["passed"]):
                            raise ValueError("实际编队编辑断点与已通过的强制首发方案不符")
                        cached.laplace["party_servant_ids"]={int(k):v for k,v in cached.laplace["party_servant_ids"].items()}
                        plan=cached
                        loop.dps_id=cached.slot1_svt_id
                        self.report("已核对并恢复正在编队的强制首发模拟方案")
                    elif cached.strategy.id=="jp_chapter_ten_break":
                        cached.laplace["party_servant_ids"]={int(k):v for k,v in cached.laplace["party_servant_ids"].items()}
                        if accept(cached):
                            plan=cached
                            loop.dps_id=plan.slot1_svt_id
                    elif cached.strategy.id != "jp_required_boss" and LaplaceService()._validate_one(cached, self.account, self.control, print, turn_limit=limit) and accept(cached):
                        plan = cached
                        loop.dps_id = plan.laplace["party_servant_ids"][1]
                    else:
                        print("已保存的活动阵容复核失败，重新选择编队", flush=True)
                if plan is None:
                    if key=="atlas_jp_94164010@phase=1":
                        from src.strategy.auto_team_builder import AutoTeamBuilder
                        from src.strategy.battle_plans import TurnDirective,SkillAction
                        ce_id=9409690 if 9409690 in self.account.craft_essences else 9400480
                        base=AutoTeamBuilder(self.account).recommend_for_quest(quest_id=key,dps_id=404200,ce_id=ce_id)
                        equipment=self.account.craft_essences[ce_id]
                        base.slot1_ce=equipment.name
                        base.slot1_ce_detail=equipment.model_dump() | {"is_owned":True}
                        ids={2:504500,3:504500,4:501900}
                        for sid in (2501700,1001900,303800,900800,3300100,1001700):
                            if sid not in self.account.servants or self.account.servants[sid].in_storage:
                                continue
                            svt=PublicData().get("JP","servant",sid)
                            for split,swap_turn in ((True,2),(True,3),(False,2),(False,3),(False,1)):
                                candidate=base.model_copy(deep=True)
                                candidate.slot1_svt_id=sid
                                candidate.slot1_dps=svt["name"]
                                candidate.slot1_class=svt["className"]
                                candidate.party_servant_ids={1:sid,**ids}
                                candidate.strategy.id="jp_chapter_ten_break"
                                candidate.strategy.turns={n:TurnDirective() for n in range(1,10)}
                                def actions(actor,skills):
                                    return [SkillAction(servant=actor,skill=i,target=1 if (
                                        actor in (2,3) and i in (2,3) or actor==4 and i==1 or actor==1 and (sid,i) in ((900800,1),(2501700,3))) else None)
                                        for i in skills]
                                turns=candidate.strategy.turns
                                turns[1].skills=actions(2,(1,2,3))+actions(3,(1,3))+actions(1,(1,2,3))
                                turns[2].skills.extend(actions(3,(2,)))
                                turns[swap_turn].master_skills=[m for m in base.strategy.turns[3].master_skills if m.swap]
                                if split:
                                    turns[1].skills=actions(2,(1,2,3))+actions(3,(3,))+actions(1,(1,2))
                                    turns[2].skills=actions(3,(1,2))+actions(1,(3,))
                                    turns[swap_turn].skills.extend(actions(4,(2,3)))
                                    turns[3].skills.extend(actions(4,(1,)))
                                else:
                                    turns[swap_turn].skills.extend(actions(4,(1,2,3)))
                                turns[3].master_skills.extend(m for m in base.strategy.turns[3].master_skills if not m.swap)
                                from src.strategy.battle_plans import MasterSkillAction
                                turns[3].master_skills.append(MasterSkillAction(skill=2))
                                candidate.laplace={"steps":[],"party_servant_ids":candidate.party_servant_ids,
                                    "required_mystic_code_id":20,"required_ce_id":ce_id,"required_equipment":{1:candidate.slot1_ce}}
                                print(f"按第三次换血条验证 {svt['name']}，第 {swap_turn} 回合换人",flush=True)
                                try:
                                    verify_event_turns(candidate,self.account,self.control,observed_turn=1)
                                except UnsuitableFormation as exc:
                                    print(f"未通过：{exc}",flush=True)
                                    continue
                                candidate.laplace.update(passed=True,status="passed")
                                retired=plan_file.with_suffix(".retreated.json")
                                if retired.exists() and event_lineup(candidate.model_dump(mode="json"))==read_json(retired):
                                    print("排除本关已撤退的相同战术",flush=True)
                                    continue
                                plan=candidate
                                loop.dps_id=sid
                                break
                            if plan is not None:
                                break
                        if plan is None:
                            raise RuntimeError("第十话未找到九回合内实测练度可完成三次换血条的阵容")
                    elif any(r["restriction"]["type"]=="fixedMySvtIndividualityPositionMain" and
                           r["restriction"]["targetVals"]==[705500] for r in phase["restrictions"]):
                        from src.workflows.jp_required_plan import plan_required
                        plan = plan_required(self.account,self.control,key)
                        loop.dps_id = plan.slot1_svt_id
                    else:
                        plan = loop.plan(key, self.account, accept_plan=accept)
                if plan.strategy.id!="jp_required_boss" :
                    def replan_cards(rec,step,reader,gauges):
                        n=step["turn"]
                        front=[1,2,3]
                        for t,d in sorted(rec.strategy.turns.items()):
                            if t>n:break
                            for skill in d.master_skills:
                                if skill.swap:front[front.index(skill.swap[0])]=skill.swap[1]
                        ids=rec.laplace["party_servant_ids"]
                        if "front_slots" in step and not any(m.swap for m in rec.strategy.turns[n].master_skills):
                            front=step["front_slots"]
                        names=[PublicData().get("JP","servant",ids[i])["battleName"] for i in front]
                        if not battle.phone_front_names(reader,names):
                            raise RuntimeError(f"实机复算前排不符：{names}")
                        enemy=battle.remaining_boss(reader,phase["stages"][step["wave"]-1]["enemies"])
                        observations=dict(rec.laplace.get("observations",{}))
                        observations[str(n)]={**enemy,"wave":step["wave"],"after_skills":True,
                            "players":[{"id":ids[i],"np":gauges[pos]} for pos,i in enumerate(front,1)]}
                        self.report(f"第 {n} 回合已释放技能；按实机首领 HP {enemy['enemy_hp']}、前排 NP {gauges} 复算")
                        try:
                            verify_event_turns(rec,self.account,self.control,observed_turn=n,observations=observations)
                        except UnsuitableFormation as initial:
                            print(f"实测读数下原战术未通过：{initial}",flush=True)
                            choices=[]
                            stun_used=any(m.skill==2 for t,d in rec.strategy.turns.items() if t<=n for m in d.master_skills)
                            if not stun_used and not any(a["kind"]=="master" and a["skill"]==2 for actions in rec.laplace.get("post_skills",{}).values() for a in actions):
                                choices.append({"kind":"master","skill":2})
                            for pos,actor in enumerate(front,1):
                                if ids[actor]==504500 and 80<=gauges[pos]<100 and any(
                                    s.servant==actor and s.skill==2 for t,d in rec.strategy.turns.items() if t>n for s in d.skills):
                                    choices.append({"kind":"skill","actor":actor,"skill":2,"target":actor})
                            for action in choices:
                                candidate=rec.model_copy(deep=True)
                                if action["kind"]=="skill":
                                    for t,d in sorted(candidate.strategy.turns.items()):
                                        remove=next((s for s in d.skills if s.servant==action["actor"] and s.skill==2),None)
                                        if t>n and remove is not None:
                                            d.skills.remove(remove)
                                            break
                                candidate.laplace.setdefault("post_skills",{})[str(n)]=[action]
                                print(f"模拟第 {n} 回合追加 {action}",flush=True)
                                try:
                                    verify_event_turns(candidate,self.account,self.control,observed_turn=n,observations=observations)
                                except UnsuitableFormation as error:
                                    print(f"追加行动未通过：{error}",flush=True)
                                    continue
                                rec.strategy=candidate.strategy
                                rec.laplace=candidate.laplace
                                break
                            else:
                                raise UnsuitableFormation(f"实机读数下九回合内未找到可存活的宝具顺序：{initial}") from initial
                        write_json(plan_file,rec.model_dump(mode="json"))
                    loop.replan_cards=replan_cards
                loop.required_second = plan.laplace["party_servant_ids"][2]
                write_json(plan_file, plan.model_dump(mode="json"))
                print(plan.quest_name, [(s["turn"], s["attack_mode"], s.get("np_before_attack")) for s in plan.laplace["steps"]], flush=True)
                for number, turn in plan.strategy.turns.items():
                    print(f"第 {number} 回合：{turn.model_dump()}", flush=True)
        story = (("skip_confirm", 1242, 841), ("late_party", 1253, 847),
                 ("no_battle", 1253, 847), ("story_skip", 1794, 58))
        last_clicked = ""
        since = time.monotonic()
        unrecognized_since = None
        fruit_selected = False
        story_finished = False
        selected_story = False
        while True:
            self.control.check()
            frame = battle.frame()
            if self.detected(frame, "ap_menu"):
                if not self.control.status["use_fruit"] or not self.detected(frame, "gold_item"):
                    raise RuntimeError("AP 不足，未获本次活动任务的黄金果实授权或未识别到黄金果实")
                if fruit_selected:
                    raise RuntimeError("选择黄金果实后未进入补充确认窗口")
                battle.click_combat_button("gold_item", 890, 489, 1)
                fruit_selected = True
                continue
            if fruit_selected:
                if not self.detected(frame, "gold_confirm") or not self.detected(frame, "gold_ok"):
                    raise RuntimeError("补充确认窗口与黄金果实不符")
                battle.click_combat_button("gold_ok", 1255, 845, 1.3)
                fruit_selected = False
                self.report("已确认使用一个黄金果实")
                continue
            if battle.attack_ready(frame) or battle.card_screen(frame):
                if plan is None or not checkpoint.exists():
                    raise RuntimeError("当前战斗缺少已验证的出卡记录")
                saved = read_json(checkpoint)
                turn_number = saved["turn"]
                wave = saved["steps"][turn_number-1]["wave"]
                if (saved["quest"] != key or saved["device"] != battle.ctrl.device_serial
                        or saved["steps"] != plan.laplace["steps"]):
                    raise RuntimeError("设备、关卡或模拟方案与操作记录不符")
                def same_wave(visible):
                    counter = ScreenDetector.read_battle_counter(battle.hud(visible, "wave"))
                    if counter is None:
                        return False
                    if counter != (wave, saved["steps"][-1]["wave"]):
                        raise RuntimeError(f"实机波次 {counter} 与第 {wave} 波断点不符")
                    return True
                self.report(f"等待第 {wave} 波标识清晰可见")
                frame = loop.wait(same_wave, "波次标识持续不可读，无法确认技能断点", 60)
                if len(saved["steps"]) != saved["steps"][-1]["wave"]:
                    from src.core.ocr import create_ocr
                    from src.core.path_helper import get_resource_path
                    reader = create_ocr(rec_model_path=str(get_resource_path("data/jp_battle_ui/japan_rec.onnx")))
                    visible_turn=None
                    def readable_turn(f):
                        nonlocal visible_turn
                        visible_turn=battle.turn_number(f,reader)
                        return visible_turn is not None
                    frame=loop.wait(readable_turn,"实机回合数持续无法读取",15)
                    if (saved["stage"] in ("cards","np_chain") and visible_turn == turn_number+1
                            and turn_number < len(saved["steps"]) and battle.command_ready(frame)):
                        self.report(f"已核实上回合出卡结束，从第 {visible_turn} 回合接续")
                        loop.execute_waves(plan,turn_number,record)
                        battle.play()
                        checkpoint.unlink(missing_ok=True)
                        self.control.battle_cleared()
                        return
                    if visible_turn != turn_number:
                        raise RuntimeError(f"实机第 {visible_turn} 回合与技能断点第 {turn_number} 回合不符")
                if saved["stage"] == "opening" and turn_number==1 and battle.command_ready(frame):
                    self.report("从已核验阵容的首回合接续")
                    loop.execute_waves(plan,0,record)
                elif (saved["stage"] == "np_chain" and battle.command_ready(frame)
                      and plan.strategy.id == "jp_required_boss" and not plan.strategy.turns[turn_number].skills
                      and not plan.strategy.turns[turn_number].master_skills):
                    import numpy as np
                    from src.workflows.jp_required_plan import plan_required
                    positions=(1,4,3)
                    ids=plan.laplace["party_servant_ids"]
                    names=[PublicData().get("JP","servant",ids[i])["battleName"] for i in positions]
                    frame=loop.wait(lambda f:battle.command_ready(f) and battle.phone_front_names(reader,names),
                                    f"现场重算前未核对到原定前排 {names}",12)
                    charges=battle.read_charges(frame,(1,2,3))
                    raw=battle.raw_frame
                    region=raw.crop(tuple(round(a*v) for a,v in zip((237,18,291,38),(raw.width/820,raw.height/378)*2)))
                    hp,_=reader.text_recognizer([np.asarray(region.convert("RGB"))])
                    text,confidence=hp[0]
                    if confidence<.75 or not text.replace(",","").isdigit() or set(charges)!={1,2,3}:
                        raise RuntimeError(f"现场重算读取不完整：{hp}，{charges}")
                    readings=dict(plan.laplace.get("observations",{}))
                    readings[str(turn_number)]={"wave":wave,"enemy_hp":int(text.replace(",","")),
                        "players":[{"id":ids[i],"np":charges[n]} for n,i in enumerate(positions,1)]}
                    self.report(f"按实机第 {turn_number} 回合敌方 HP {text} 和前排 NP {charges} 重算")
                    plan=plan_required(self.account,self.control,key,current=plan,observations=readings)
                    write_json(plan_file,plan.model_dump(mode="json"))
                    record(turn_number,"np_chain")
                    loop.execute_waves(plan,turn_number-1,record)
                elif saved["stage"] in ("np_chain","post_skill") and battle.command_ready(frame) and loop.replan_cards is not None:
                    loop.execute_waves(plan,turn_number-1,record,after_skills=True)
                elif saved["stage"] == "np_chain" and battle.card_screen(frame):
                    from src.workflows.jp_manual_battle import JapaneseManualBattle
                    manual = JapaneseManualBattle(battle,wide_hud=battle.phone_frame is not None)
                    order = saved["steps"][turn_number-1]["np_order"]
                    if not manual.first_np_marked(frame,order[0]):
                        raise RuntimeError("未识别到本回合已选的第一张宝具")
                    second = len(order)>1 and manual.second_np_marked(frame,order[1])
                    self.report(f"已核验第 {turn_number} 回合宝具顺序，从已选卡接续")
                    manual.finish_np_chain(frame,order,second_selected=second)
                    loop.execute_waves(plan,turn_number,record)
                elif saved["stage"] == "cards" and battle.card_screen(frame) and battle.matches(frame, "first_np_selected"):
                    self.report(f"从第 {wave} 波已选宝具接续")
                    checkpoint.unlink()
                    loop.finish_cards(frame)
                    loop.execute_waves(plan, turn_number, record)
                elif saved["stage"] == "swap" and loop.waver_ready(frame):
                    self.report(f"从第 {wave} 波孔明换入二号位接续")
                    checkpoint.unlink()
                    loop.execute_waves(plan, turn_number-1, record, swapped=True)
                elif saved["stage"].startswith("skill:") and battle.command_ready(frame):
                    index = int(saved["stage"].split(":")[1])
                    turn = plan.strategy.turns[turn_number]
                    action = turn.skills[index]
                    swapped = any(skill.swap for skill in turn.master_skills)
                    if swapped and not loop.waver_ready(frame):
                        raise RuntimeError("实机未确认换人后的孔明")
                    slot = 2 if action.servant == 4 else action.servant
                    used = not AnchorVerifier.is_skill_ready(battle.hud(frame, "skills"), slot, action.skill)
                    self.report(f"第 {wave} 波技能断点核验：前排 {slot} 号技能 {action.skill}，已使用={used}")
                    loop.execute_waves(plan, turn_number-1, record, swapped=swapped, completed=index+int(used))
                else:
                    raise RuntimeError("实机阵容或指令卡与已执行操作记录不符")
                battle.play()
                checkpoint.unlink(missing_ok=True)
                self.control.battle_cleared()
                return
            for name, x, y in story:
                if self.detected(frame, name):
                    unrecognized_since = None
                    self.report("推进剧情")
                    if name != last_clicked:
                        last_clicked, since = name, time.monotonic()
                    elif time.monotonic() - since > 12:
                        raise RuntimeError(f"日服活动剧情控件未完成跳转：{name}")
                    battle.click_stage(x, y, delay_after=1.3)
                    if name == "skip_confirm":
                        story_finished = selected_story
                    break
            else:
                last_clicked = ""
                if self.detected(frame, "battle_start") or self.detected(frame, "start"):
                    if plan is None:
                        self.report("等待指定战斗阶段，尚未出击")
                        time.sleep(1)
                        continue
                    self.report(f"核验模拟编队并执行 {plan.quest_name}")
                    checkpoint.unlink(missing_ok=True)
                    loop.execute_formation(plan, self.account, record)
                    battle.play()
                    checkpoint.unlink(missing_ok=True)
                    self.control.update(cleared=self.control.status["cleared"]+1)
                    return
                else:
                    if plan is not None and self.detected(frame, "support_title"):
                        self.report("按模拟方案选择助战术呆")
                        loop.select_support()
                        continue
                    if plan is not None and (self.control.folder/"event_party_edit.json").exists():
                        from src.workflows.jp_party_editor import JapanesePartyEditor
                        if JapanesePartyEditor(loop,plan,self.account).resume():
                            self.report("已接续完成库存选择，重新核验整队")
                            continue
                    if key:
                        gate = max((rule["value"] for rule in phase["releaseConditions"]
                                    if rule["type"]=="eventTotalPoint"),default=0)
                        try:
                            route = navigator.navigate(entry, story_finished=plan is None and story_finished, required_points=gate)
                        except PointGate as limit:
                            if not self.control.status["follow_event"] or entry["id"]!=94164009:
                                raise RuntimeError(str(limit)) from limit
                            if previous_points is not None and limit.points<=previous_points:
                                raise RuntimeError(f"自由关结算后活动积分未增加：{limit.points}") from limit
                            previous_points = limit.points
                            self.report(f"{limit}，按模拟方案周回廃校舎后再次核对")
                            self.control.update(event_quest="atlas_jp_94164105@phase=1")
                            JapaneseEvent(battle,self.control,self.account).run()
                            self.control.update(event_quest=key)
                            continue
                        if route is not None:
                            unrecognized_since = None
                            self.report(route)
                            if plan is None and route in (f"已选活动目标 {entry['spot']}",
                                    f"已选活动目标 {entry['name']}", f"已核对关卡标题并选择 {entry['name']}"):
                                selected_story = True
                            if route == "确认关卡奖励" and story_finished and plan is None:
                                write_json(reward_stage, key)
                            if (route == "已领取活动剧情卡片" and plan is None
                                    and reward_stage.exists() and read_json(reward_stage) == key):
                                reward_stage.unlink()
                                self.control.battle_cleared()
                                return
                            if route == "剧情结束并返回活动地图":
                                self.control.battle_cleared()
                                return
                            continue
                    self.report("等待选关或画面切换")
                    if unrecognized_since is None:
                        unrecognized_since = time.monotonic()
                    else:
                        in_battle_transition = (checkpoint.exists() and
                            ScreenDetector.read_battle_counter(battle.hud(frame,"wave")) is not None)
                        timeout = 120 if in_battle_transition else 25
                        if time.monotonic() - unrecognized_since > timeout:
                            raise RuntimeError(f"活动界面持续 {timeout} 秒未进入可操作状态，最后画面见本次任务日志目录")
                    time.sleep(.8)

