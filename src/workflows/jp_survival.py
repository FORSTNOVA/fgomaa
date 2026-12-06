"""Replay JP event loop candidates against public quest AI before deployment."""
from src.strategy.interactive_simulation import InteractiveSimulation
from src.strategy.manual_simulation import SupportStats


class UnsuitableFormation(ValueError):
    """The proposed turn sequence cannot survive the simulated battle."""


def command_events(turn):
    skills = [{"kind": "skill", "actor": s.servant, "skill": s.skill,
               **({"target": s.target} if s.target else {})} for s in turn.skills]
    swaps = [m for m in turn.master_skills if m.swap]
    if swaps:
        swap, = swaps
        outgoing = swap.swap[0]
        yield from (s for s in skills if s["actor"] == outgoing)
        yield {"kind": "master", "skill": swap.skill, "swap": swap.swap}
        skills = [s for s in skills if s["actor"] != outgoing]
    yield from skills
    for m in turn.master_skills:
        if not m.swap:
            yield {"kind": "master", "skill": m.skill, **({"target": m.target} if m.target else {})}


def verify_event_turns(plan, account, control, *, observed_turn=None, observations=None):
    ids = plan.laplace["party_servant_ids"]
    party = [{"source":"owned","svt_id":ids[1],"ce_id":plan.slot1_ce_detail["ce_id"]},
             {"source":"owned","svt_id":ids[2]},
             {"source":"support","svt_id":ids[3],"support":SupportStats().model_dump()},
             {"source":"owned","svt_id":ids[4]}]
    # Fill the engine's six positions. Reject any line that depends on reserve entry.
    reserves = [s for s in account.servants if s not in ids.values()][:2]
    party.extend({"source":"owned","svt_id":s} for s in reserves)
    draft = {"party":party,"quest_id":plan.target_quest_id,"mystic_code_id":plan.laplace["required_mystic_code_id"]}
    sim = InteractiveSimulation(root=control.run/"survival")
    state = sim.enter(draft,account,control,version=3,seed=1)
    events = []

    def scene(result):
        if result["failure"]:
            failure=result["failure"]
            if failure["message"]=="Bad state: 角色不能行动、技能封印或条件不满足":
                raise UnsuitableFormation(f"模拟操作 {failure['event']} 无法执行：{failure['message']}")
            raise RuntimeError(f"敌方行动复核失败：{result['failure']}")
        return result["scene"]

    def play(actions):
        events.extend(actions)
        return scene(sim.replay(state["session_id"],events,control,observations=observations))

    current = scene(state)
    expected = [1,2,3]
    verified_steps = []
    original = plan.laplace["steps"]
    turns = list(plan.strategy.turns) if observed_turn else [s["turn"] for s in original]
    for turn in sorted(turns):
        control.check()
        step = dict(original[turn-1]) if turn<=len(original) else {"turn":turn,"wave":current["wave"]}
        if current["turn"] != turn or current["wave"] != step["wave"]:
            raise UnsuitableFormation(f"敌方行动模拟未按方案进入第 {turn} 回合第 {step['wave']} 波")
        directive = plan.strategy.turns[turn]
        if plan.strategy.id=="jp_chapter_ten_break":
            step["front_slots"]=list(expected)
        if plan.strategy.id=="jp_chapter_ten_break" and observed_turn and turn>=4 and turn>observed_turn:
            from src.strategy.battle_plans import SkillAction
            directive.skills=[]
            for p in current["players"]:
                if p["slot"] not in expected:
                    continue
                actor=p["slot"]
                for skill in p["skills"]:
                    i=skill["num"]
                    if skill["ready"]:
                        target=1 if (actor in (2,3) and i in (2,3) or actor==4 and i==1 or actor==1 and (ids[1],i) in ((900800,1),(2501700,3))) else None
                        directive.skills.append(SkillAction(servant=actor,skill=i,target=target))
        for master in directive.master_skills:
            if master.swap:
                outgoing,incoming = master.swap
                expected[expected.index(outgoing)] = incoming
        current = play([*command_events(directive),{"kind":"cards"}])
        extra=plan.laplace.get("post_skills",{}).get(str(turn),[])
        if extra:
            current=play([{"kind":"back"},*extra,{"kind":"cards"}])
        active=sorted((p for p in current["players"] if 1<=p["position"]<=3),key=lambda p:p["position"])
        if observed_turn and turn<observed_turn:
            choices=[{"kind":"np","actor":expected[pos-1]} for pos in step["np_order"]]
        else:
            ready=[p for p in active if p["np_ready"]]
            use_dps = any(p["slot"]==1 for p in ready) if observed_turn else step["attack_mode"]=="np"
            if use_dps and not any(p["slot"]==1 for p in ready):
                raise UnsuitableFormation(f"第 {turn} 回合打手宝具未就绪")
            choices=[{"kind":"np","actor":1}] if use_dps else []
            for player in sorted(ready,key=lambda p: ids[p["slot"]]==504500):
                if ids[player["slot"]] in (501900,504500):
                    choices.append({"kind":"np","actor":player["slot"]})
            step["np_order"]=[expected.index(choice["actor"])+1 for choice in choices]
            step["attack_mode"]="np" if use_dps else "charge_wait"
        verified_steps.append(step)
        hand = sorted(current["hand"], key=lambda c:c["card_type"] != 1)
        choices.extend({"kind":"card","card":c["index"]} for c in hand[:3-len(choices)])
        current = play([*choices,{"kind":"attack"}])
        chapter_ten_break=(plan.target_quest_id=="atlas_jp_94164010@phase=1" and
                           any(e["name"]=="葵" and e["max_hp"]==475591 for e in current["enemies"]))
        if current["phase"] == "enemy" and not chapter_ten_break:
            current = play([{"kind":"enemy_turn"}])
        print(f"敌方行动复核第 {turn} 回合：{current['phase']}，敌方 {[(e['hp'],e['max_hp']) for e in current['enemies']]}，在场生命 " +
              str([(p["slot"],p["hp"]) for p in current["players"] if 1 <= p["position"] <= 3]),flush=True)
        if current["won"] or chapter_ten_break:
            if observed_turn and turn<observed_turn:
                raise UnsuitableFormation("复算在当前实机回合前已经结束")
            plan.laplace["steps"]=verified_steps
            if observations:
                plan.laplace["observations"]=observations
            return
        front = sorted((p for p in current["players"] if 1 <= p["position"] <= 3),key=lambda p:p["position"])
        if (plan.strategy.id=="jp_chapter_ten_break" and expected==[1,4,3] and
                [p["slot"] for p in front]==[1,2,3] and not current["lost"]):
            expected=[1,2,3]
            print(f"第 {turn} 回合孔明退场，原二号位术呆补入，按其实际冷却重排后续技能",flush=True)
            continue
        if current["lost"] or [p["slot"] for p in front] != expected:
            raise UnsuitableFormation(f"第 {turn} 回合主力退场，编队无法照方案执行")
    raise UnsuitableFormation("敌方行动复核未能在计划回合内通关")
