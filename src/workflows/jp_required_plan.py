"""Plan the JP battle with the observed mandatory starter and wave-start AI."""
from src.strategy.auto_team_builder import AutoTeamBuilder, AutoTeamRecommendation
from src.strategy.quest_catalog import quest_binding
from src.strategy.battle_plans import TeamStrategy
from src.strategy.battle_plans import TurnDirective
from src.strategy.interactive_simulation import InteractiveSimulation
from src.strategy.manual_simulation import SupportStats
from src.workflows.jp_survival import command_events


def plan_required(account, control, key, *, current=None, observations=None):
    sim = InteractiveSimulation(root=control.run/"required_sim")
    candidates = ((3300100,9400480),(900800,9400480),(303800,9400480),(2800200,9400480),
                   (406000,9400480),(401400,9400480),(3300100,9405300))
    if current is not None:
        candidates=[(current.slot1_svt_id,current.laplace["required_ce_id"])]
    for dps,ce in candidates:
        servant = sim.service.data.get("JP","servant",dps)
        equip = account.craft_essences[ce]
        detail=equip.model_dump() | {"is_owned":True}
        color={"1":"Arts","2":"Buster","3":"Quick"}[str(servant["noblePhantasms"][0]["card"])]
        rec=AutoTeamRecommendation(target_quest_id=key,slot1_svt_id=dps,quest_name=quest_binding(key)["name"],
            enemy_class="caster",enemy_class_cn="术",waves=[1],direction=color,direction_name="强制首发单首领战",
            direction_reason="按三好长庆的血条、复活与关卡 AI 计算",slot1_class=servant["className"],
            slot1_affinity=AutoTeamBuilder.calc_class_affinity(servant["className"],"caster"),
            slot1_ce=equip.name,slot1_ce_detail=detail,slot1_dps=servant["name"],slot2_support="松永久秀",
            slot3_friend_support="助战 阿尔托莉雅·Caster",slot4_backline_support="诸葛孔明",mystic_code="迦勒底战斗服",
            strategy=TeamStrategy(id="jp_required_boss",name="强制首发首领战",match_servants=[]))
        ids = {1:dps,2:705500,3:504500,4:501900,5:406100,6:800100}
        party = [{"source":"owned","svt_id":dps,"ce_id":ce},
                 {"source":"owned","svt_id":ids[2],"ce_id":9409660},
                 {"source":"support","svt_id":ids[3],"support":SupportStats().model_dump()},
                 {"source":"owned","svt_id":ids[4],"ce_id":9409660},
                 {"source":"owned","svt_id":ids[5]},{"source":"owned","svt_id":ids[6],"mash_form":"paladin"}]
        start=sim.enter({"quest_id":key,"party":party,"mystic_code_id":20},account,control,version=3,seed=1)
        if start["failure"]:
            raise RuntimeError(f"强制首发进场模拟失败：{start['failure']}")
        scene=start["scene"]
        opening=[e for e in scene["ai_trace"] if e.get("skill_id")==94164042]
        if not opening:
            raise RuntimeError("松永久秀未触发本关开场技能 94164042")
        print(f"强制首发模拟：{rec.slot1_dps} / {rec.slot1_ce}；松永久秀 Lv.{account.servants[705500].lv}，开场技能已触发",flush=True)
        swaps=(1,2,3) if current is None else [next(n for n,t in current.strategy.turns.items() if any(m.swap for m in t.master_skills))]
        for swap_turn in swaps:
            events=[];steps=[];turns={}
            scene=start["scene"]
            def play(actions):
                events.extend(actions)
                result=sim.replay(start["session_id"],events,control,observations=observations)
                if result["failure"]:
                    raise RuntimeError(f"强制首发模拟操作失败：{result['failure']}")
                return result["scene"]
            for turn in range(1,10):
                control.check()
                front={p["slot"]:p for p in scene["players"] if 1<=p["position"]<=3}
                expected={1,3,2 if turn<=swap_turn else 4}
                if set(front)!=expected:
                    print(f"第 {turn} 回合前排变更，原技能顺序不可用",flush=True)
                    break
                skills=[];master=[]
                for pos in ((2,3,1,4) if turn==swap_turn else tuple(front)):
                    if pos==4 and turn==swap_turn:
                        actor=next(p for p in scene["players"] if p["slot"]==4)
                    else:
                        actor=front[pos]
                    for sk in actor["skills"]:
                        n=sk["num"]
                        if pos==2 and n!=1:continue
                        if not sk["ready"] and not (turn==swap_turn and pos==4 and sk["cooldown"]==0):continue
                        if pos==1 and dps==703600 and n==3 and turn>1:continue
                        target = 1 if ((pos==3 and n in (2,3)) or (pos==4 and n==1) or
                                       (pos==1 and any(f['funcTargetType']=='ptOne' for skdata in servant['skills'] if skdata['num']==n for f in skdata['functions']))) else None
                        skills.append({"servant":pos,"skill":n,"target":target})
                if turn==swap_turn:master.append({"skill":3,"swap":[2,4]})
                if turn==2:master.append({"skill":1})
                directive=TurnDirective(skills=skills,master_skills=master)
                scene=play([*command_events(directive),{"kind":"cards"}])
                active=[p for p in scene["players"] if 1<=p["position"]<=3]
                nps=sorted((p for p in active if p["np_ready"]),key=lambda p:(p["slot"]==3,p["slot"]!=1))
                order=[p["position"] for p in nps]
                hand=sorted(scene["hand"],key=lambda c:c["card_type"]!=1)
                scene=play([*[{"kind":"np","actor":p["slot"]} for p in nps],
                            *[{"kind":"card","card":c["index"]} for c in hand[:3-len(nps)]],{"kind":"attack"}])
                if scene["phase"]=="enemy":scene=play([{"kind":"enemy_turn"}])
                directive.attack_mode="np" if nps else "charge_wait"
                turns[turn]=directive
                steps.append({"turn":turn,"wave":1,"attack_mode":directive.attack_mode,"np_order":order})
                print(f"换人 T{swap_turn}，模拟 T{turn}，宝具 {order}，敌方 {[e['hp'] for e in scene['enemies']]}，{scene['phase']}",flush=True)
                if scene["won"]:
                    rec.strategy.turns=turns
                    rec.slot2_support="松永久秀"
                    rec.party_servant_ids=ids
                    rec.laplace={"passed":True,"status":"passed","steps":steps,"party_servant_ids":ids,
                                 "required_mystic_code_id":20,"required_ce_id":ce,"required_equipment":{1:rec.slot1_ce}}
                    if observations:
                        first_changed=max(map(int,observations))
                        if steps[:first_changed-1]!=current.laplace["steps"][:first_changed-1]:
                            raise RuntimeError("重算改变了实机已执行的指令")
                        rec.laplace["observations"]=observations
                    return rec
                if scene["lost"]:break
    raise RuntimeError("九回合内的指定首发候选阵容未通过实机练度模拟")
