"""Chaldea Laplace preflight: local engine, public game data and executable skill plans."""
from __future__ import annotations

import copy
from collections import Counter
from itertools import chain
import hashlib
from http.client import IncompleteRead
import json
import os
from pathlib import Path
import re
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.request
import uuid

from src.core.path_helper import get_resource_path, get_root_dir
from src.strategy.battle_plans import BattlePlanManager, SkillAction, TeamStrategy, uses_chen_gong_substitute
from src.strategy.quest_catalog import wave_enemy_counts


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def free_battle_signature(quest):
    """普通自由关卡只忽略阶段编号与掉落统计，保留有序波次、敌人及战斗条件。"""
    if (quest.get('type') != 'free' or not quest.get('stages')
            or any(not stage.get('enemies') for stage in quest['stages'])
            or any(quest.get(k) for k in ('phaseScripts', 'restrictions', 'scripts', 'supportServants', 'isNpcOnly'))
            or len(quest.get('availableEnemyHashes', [])) > 1):
        return None
    data = {k:v for k,v in quest.items() if k not in ('phase','drops','dropsFromAllHashes')}
    data['stages'] = [{**stage, 'enemies': [
        {k:v for k,v in enemy.items() if k != 'drops'} for enemy in stage['enemies']
    ]} for stage in quest['stages']]
    return _digest(data)


def recommendation_signature(rec, parser):
    from src.strategy.quest_catalog import catalog_sync
    snapshot = catalog_sync(getattr(parser, "region", "CN")).snapshot()
    return _digest({"recommendation": rec.model_dump(exclude={"laplace"}),
                    "quest_data_revision": [snapshot.get("revision"), snapshot.get("enemy_refresh_after")],
                    "servants": [s.model_dump() for s in parser.servants.values()],
                    "ces": [c.model_dump() for c in parser.craft_essences.values()],
                    "quests": parser.quest_records,
                    "quests_complete": parser.quest_records_complete,
                    "mystic_codes": parser.mystic_codes,
                    "mystic_codes_complete": parser.mystic_codes_complete})


class LaplaceError(RuntimeError):
    pass


class UnsupportedGuestAI(LaplaceError):
    pass


def interlude_has_successive_groups(quest):
    if quest.get('type') != 'friendship':
        return False
    stages = quest['stages']
    return len(stages) > 1 or any(sum(e['deck'] == 'enemy' for e in stage['enemies']) > 3 or
                                  any(e['deck'] == 'shift' for e in stage['enemies']) for stage in stages)


def _minimum_burst_turns(quest):
    """按实战上场批或单敌血条决定可缩短的宝具时序。"""
    stages = quest['stages']
    if quest.get('type') != 'friendship':
        return len(stages)
    from src.strategy.interlude import gauge_hit_points
    bars = gauge_hit_points(quest)
    if bars:
        return len(bars)
    turns = 0
    for stage in stages:
        enemies = stage['enemies']
        turns += ((len(enemies) + 2) // 3
                  if len(enemies) > 3 and all(e['deck'] == 'enemy' for e in enemies) else 1)
    return turns


def verify_escape_reinforcement_ai(quest, ai_store):
    """只有各批全体致死时没有额外事件的普通敌人，才可把退场视为死亡表现。"""
    enemies = [enemy for stage in quest['stages'] for enemy in stage['enemies']]
    if not any(enemy['enemyScript'].get('deathType') == 'escape' for enemy in enemies):
        return
    ordinary = {'attack', 'skill1', 'skill2', 'skill3', 'skillRandom', 'changeThinking'}
    for identity in sorted({enemy['ai']['aiId'] for enemy in enemies}):
        graph = ai_store.get('ai/svt', identity)
        for row in graph['mainAis'] + graph['relatedAis']:
            action = row['aiAct']
            if row['actNum'] != 'anytime' or action['type'] not in ordinary or action['script']:
                raise LaplaceError(f"四批退场的敌方 AI {identity} 有额外机制：{row['actNum']} / {action['type']}")


def check_guest_ai(quest, npc):
    if (quest.get('id'), quest.get('phase')) == (912500602, 4):
        if npc is not None:
            raise UnsupportedGuestAI('梵高第四节无换人冲浪仅支持普通好友术呆')
        return [968997]
    if (quest.get('id'), quest.get('phase')) == (912500602, 5):
        raise UnsupportedGuestAI('梵高第五节须按实机接手：敌方可能解除强化或开启回避；第二次破条会施加一次强化无效，'
                                 '末条击破后以22638 HP复活。请逐回合核对前排、宝具值和敌方状态，胜利后再记通关。')
    if (quest.get('id'), quest.get('phase')) == (911100501, 3):
        from src.strategy.lobo_interlude import check_stage
        check_stage(quest, npc)
        return []
    if (quest.get('id'), quest.get('phase')) == (911100501, 2):
        from src.strategy.interlude import reinforcement_batches
        batches = reinforcement_batches(quest)
        if npc is not None or [(b['wave'],len(b['hp'])) for b in batches] != [(1,3),(1,3),(1,3),(2,1)]:
            raise UnsupportedGuestAI('黑狼第二阶段的场地或四批敌方布局已变化')
        return [962468]
    if (quest.get('id'), quest.get('phase')) == (91702302, 2):
        return [962647]
    if (quest.get('id'), quest.get('phase')) == (91701402, 1):
        from src.strategy.nightingale_interlude import schedule
        schedule(quest)
        return [962461]
    if quest.get('id') == 91602102 and quest['phase'] in (1,3):
        phase = quest['phase']
        fields = [[803395],[803385,803395]] if phase==1 else [[803385,803405,803415]]
        stage = quest['stages'][-1]
        boss = 800943 if phase==1 else 800944
        if (npc is not None or [[a['id'] for a in s['fieldAis']] for s in quest['stages']] != fields
                or [e['npcId'] for e in stage['enemies']] != [boss,800945]):
            raise UnsupportedGuestAI('酒吞幕间普通好友路线的场地或首领与预期不符')
        return [964736 if phase==1 else 964737]
    if quest.get('id') == 91603701:
        from src.strategy.kama_interlude import reaction_skills
        return reaction_skills(quest, npc)
    if quest.get('id') == 91603602:
        from src.strategy.inheritance import opening_skills
        return opening_skills(quest)
    if (quest.get('id'),quest.get('phase')) == (91601901,2):
        from src.strategy.interlude import danzo_gauge_turns
        danzo_gauge_turns(quest)
        return [961240]
    if quest.get('id') == 91600802 and quest['phase'] == 4:
        if (len(quest['stages']) != 1 or quest['stages'][0]['fieldAis'] != [{'day':0, 'id':802030}]
                or quest['stages'][0].get('aiAllocations')):
            raise UnsupportedGuestAI('心之所在的艳后场地或从者专用 AI 已变化')
        return [962058]
    if quest.get('id') == 91503901 and quest['phase'] in (1, 2):
        phase = quest['phase']
        fields, enemies, skills = {
            1: ([(0, 807970)], [(801094, 1000000)] * 2 + [(801091, 807960)] + [(801095, 1000000)] * 4, [967423]),
            2: ([(1, 807970), (2, 807980)], [(801092, 1000000), (801093, 105250), (801091, 807960)], [967423, 967424]),
        }[phase]
        if npc is not None and npc['svt']['id'] == 503900 and len(quest['stages']) == 1:
            stage = quest['stages'][0]
            if ([(row['day'], row['id']) for row in stage['fieldAis']] == fields
                    and [(row['npcId'], row['ai']['aiId']) for row in stage['enemies']] == enemies
                    and all(row['deck'] == 'enemy' for row in stage['enemies'])
                    and not stage.get('aiAllocations')):
                return skills
        raise UnsupportedGuestAI('跨越无间冰焰世纪的首发客将、敌方或场地 AI 与已核对阶段不符')
    if quest.get('id') == 91404701 and quest.get('phase') in (1, 2, 3):
        stages = quest['stages']
        enemy_ai = [[(e['npcId'], e['deck'], e['ai']['aiId']) for e in stage['enemies']] for stage in stages]
        field_ai = [stage['fieldAis'] for stage in stages]
        allocations = [stage.get('aiAllocations', []) for stage in stages]
        if quest['phase'] == 1:
            if (enemy_ai == [[(i, 'enemy', 1000000) for i in (801181, 801181, 801182, 801182, 801181, 801182)]]
                    and field_ai == [[{'day': 0, 'id': 808700}]]
                    and [[(a['individuality']['id'], a['applySvtType'], a['aiIds']) for a in row]
                         for row in allocations] == [[(104700, ['npc'], [808740])]]):
                return [94098615]
        elif quest['phase'] == 2:
            if (enemy_ai == [[(801183, 'enemy', 1000000)], [(801184, 'enemy', 1000000)] * 2,
                             [(801189, 'enemy', 808750), (801185, 'enemy', 1000000)]]
                    and field_ai == [[{'day': 0, 'id': 808710}], [{'day': 0, 'id': 808720}], []]
                    and allocations == [[], [], []]):
                return [94098616, 94098617, 94098607]
        elif (enemy_ai == [[(801190, 'enemy', 808770), (801191, 'shift', 808780)]]
              and field_ai == [[]]
              and [[(a['individuality']['id'], a['applySvtType'], a['aiIds']) for a in row]
                   for row in allocations] == [[(404700, ['own'], [808790])]]):
            return [94098608, 94098613]
        raise UnsupportedGuestAI('致不灭之物的场地或敌方 AI 与已核对的路线不符')
    if npc and any(stage.get('aiAllocations') for stage in quest['stages']):
        profiles = {
            (91404301, 4): (404300, [808980], [(801211, 'enemy', 808950), (801212, 'shift', 808960)],
                            [94099117, 94099118, 94099119]),
            (91404401, 1): (404400, [808880, 808890], [(801197, 'enemy', 808820), (801198, 'shift', 808830)],
                            [94099100, 94099101, 94099102, 94099103]),
            (91404401, 2): (404400, [808900], [(i, 'enemy', 1000000) for i in
                            (801199, 801199, 801199, 801200, 801199, 801199, 801200, 801200)], [94099104]),
            (91404401, 3): (404400, [808900], [(801202, 'enemy', 808840), (801203, 'shift', 808850)],
                            [94099104, 94099105, 94099106]),
            (91404401, 4): (404400, [808900, 808910], [(801204, 'enemy', 808860), (801205, 'shift', 808870)],
                            [94099104, 94099107, 94099108, 94099109]),
        }
        profile = profiles.get((quest.get('id'), quest.get('phase')))
        if profile is not None and len(quest['stages']) == 1:
            guest, ai_ids, expected_enemies, skills = profile
            stage = quest['stages'][0]
            allocations = [(a['individuality']['id'], a['applySvtType'], a['aiIds']) for a in stage['aiAllocations']]
            enemies = [(e['npcId'], e['deck'], e['ai']['aiId']) for e in stage['enemies']]
            if (npc['svt']['id'] == guest and allocations == [(guest, ['own', 'npc'], ai_ids)]
                    and enemies == expected_enemies and not stage.get('fieldAis')):
                return skills
        raise UnsupportedGuestAI('本关为限定从者分配了专用 AI。自动模拟尚未执行这组触发与复活效果，不能验证胜利。')


def guest_support_profile(npc, quest):
    svt = npc['svt']
    # NONE 是关卡数据指定的“沿用从者名”，实名覆盖适用于该客将实例。
    profile = {'id': svt['id'], 'name': svt['name'] if npc['name'] == 'NONE' else npc['name'],
               'lv': npc['lv'], 'hp': npc['hp'], 'atk': npc['atk'],
               'class': svt['className'], 'follower_id': npc['npcSvtFollowerId']}
    if any(enemy['deck'] == 'transform' and enemy['svt']['id'] == svt['id']
           for stage in quest['stages'] for enemy in stage['enemies']):
        np = npc['noblePhantasm']
        profile['transformed_np'] = {'name': np['noblePhantasm']['name'], 'level': np['noblePhantasmLv']}
        profile['skill_levels'] = [npc['skills'][f'skillLv{i}'] for i in (1, 2, 3)]
    return profile


def jekyll_first_turn_quest(quest, guest):
    """规划只观察开场可攻击的三敌，供原生使用的原始变身资料保留。"""
    if len(quest['stages']) != 1 or guest is None or guest['svt']['id'] != 600710:
        raise LaplaceError('杰基尔关卡的客将或波次未核实')
    stage, = quest['stages']
    lineup = [(e['deck'], e['deckId'], e['svt']['id'], e['hp']) for e in stage['enemies']]
    if lineup != [('enemy', 1, 9933500, 52676), ('enemy', 2, 9933500, 52676),
                  ('enemy', 3, 600700, 246160), ('transform', 0, 600710, 246160)]:
        raise LaplaceError('杰基尔的开场三敌或宝具变身资料已变化')
    return {**quest, 'stages':[{**stage, 'enemies':stage['enemies'][:3]}]}


def verify_jekyll_first_turn(steps):
    expected_hp = [52676, 52676, 246160]
    if (len(steps) != 1 or steps[0]['turn'] != 1 or steps[0]['wave'] != 1 or steps[0]['attack_mode'] != 'np'
            or sorted(enemy['hp'] for enemy in steps[0]['enemies']) != expected_hp
            or sorted(hit['hp'] for hit in steps[0]['damage']) != expected_hp
            or any(hit['damage'] < hit['hp'] for hit in steps[0]['damage'])):
        raise LaplaceError('杰基尔需第一回合以宝具击破三敌；无法验证其宝具变身后的敌方行动')


def verify_jack_dream_opening(phase, steps):
    # 魔本在低血量可用白之页，社会机构在敌方行动时使用社会统管。
    # 在这两关只接受首轮足额伤害清敌，避免使用未模拟的敌方回合。
    hp = {2:[198685,198685,202469], 3:[406147]}[phase]
    if (len(steps) != 1 or steps[0]['turn'] != 1 or steps[0]['wave'] != 1
            or steps[0]['attack_mode'] != 'np' or not steps[0]['cleared']
            or sorted(e['hp'] for e in steps[0]['enemies']) != hp
            or sorted(h['hp'] for h in steps[0]['damage']) != hp
            or any(h['damage'] < h['hp'] for h in steps[0]['damage'])):
        raise LaplaceError('浅眠梦幻曲的敌方行动尚未模拟，须首回合以宝具清场')


def verify_skadi_field_trace(phase, trace):
    # 波次初始化时为 T0，第一玩家指令开始前进入 T1。两个场地节点施放后均转向无动作节点。
    expected = [(967423, '807970:1', 'field:waveStart', 1, 0)]
    if phase == 2:
        expected.append((967424, '807980:1', 'field:turnStart', 1, 1))
    if not isinstance(trace, list):
        raise LaplaceError('内核没有返回斯卡蒂的场地生效记录')
    observed = [(row['skill_id'], row['node'], row['timing'], row['wave'], row['turn'])
                for row in trace if row['type'] == 'skill' and row['skill_id'] in (967423, 967424)
                and row['activated']]
    if observed != expected:
        raise LaplaceError(f'斯卡蒂场地技能生效次序或次数不符：{observed}')


def verify_shuten_friend(phase, team, steps, trace):
    fields = {1:[803395],2:[803385,803395]} if phase==1 else {1:[803385,803405,803415]}
    expected = [(s['wave'],s['turn'],f) for s in steps for f in fields[s['wave']]]
    checks = [e for e in trace if e['type']=='shuten_field']
    if ([(e['wave'],e['turn'],e['field_id']) for e in checks]!=expected or
            any(e['marked_slots'] or e['timing']!='field:turnStart' for e in checks)):
        raise LaplaceError('酒吞幕间未核实普通好友路线各回合的剧情场地条件')
    wave,node,sid,npc = (2,803575,964736,800943) if phase==1 else (1,803585,964737,800944)
    start = next(s['turn'] for s in steps if s['wave']==wave)-1
    skills = [e for e in trace if e['type']=='skill' and e['skill_id'] in (964714,964715,964716,964717,964736,964737)]
    effects = [e for e in trace if e['type']=='shuten_effect']
    if (len(skills)!=1 or not skills[0]['activated'] or len(effects)!=1 or
            any((e['wave'],e['turn'],e['node'],e['timing'],e['skill_id'])!=(wave,start,f'{node}:1','wave_start',sid)
                for e in [*skills,*effects])):
        raise LaplaceError('酒吞幕间首领开场技能漏施、重复或误触剧情客将技能')
    effect = effects[0]
    roster = {('player',p['party_slot']) for p in team} | {('enemy',1),('enemy',3)}
    if (effect['source_npc']!=npc or effect['source_slot']!=1 or len(effect['participants'])!=len(roster) or
            {(p['side'],p['slot']) for p in effect['participants']}!=roster):
        raise LaplaceError('酒吞幕间的首领、随从或前后排名单不符')
    for p in effect['participants']:
        expected = [[126,200,-1,-1],[144,200,-1,-1]] if (p['side'],p['slot'])==('enemy',3) else []
        if sorted(p['buffs'])!=expected:
            raise LaplaceError('酒吞幕间的永久攻击与暴击发生率提升未正确作用于枪阶随从')


def verify_yan_qing_forms(steps, forms):
    # 气息遮断对敌方生效的是暴击发生率 144；星星发生率 117 只适用玩家阵营。
    passive_states = ([], [[144,60,-1,-1,[]],[100,50,-1,-1,[]],[142,50,-1,-1,[]]],
                      [[855,0,-1,-1,[3047]]])
    if len(steps)!=len(forms) or len(forms)!=3 or not steps[-1]['cleared']:
        raise LaplaceError('燕青三种形态未按三回合击破')
    for turn,(step,form,passives) in enumerate(zip(steps,forms,passive_states),1):
        actual = step.get('enemy_form')
        if (actual is None or step['wave']!=1 or step['turn']!=turn or step['attack_mode']!='np'
                or actual['model_id']!=form['svt_id'] or any(actual[k]!=form[k] for k in
                        ('svt_id','npc_id','class_id','hp','ai_id','np_id','active_skills'))
                or sorted(actual['passives'])!=sorted(passives)):
            raise LaplaceError(f'第{turn}条敌方职阶、从者模型、被动或技能未与实际个体绑定')
        damage = step['damage']
        if (len(damage)!=1 or damage[0]['hp']!=form['hp'] or damage[0]['damage']<form['hp']
                or (turn<3 and not step.get('gauge_broken'))):
            raise LaplaceError(f'第{turn}条未按实际形态和宝具伤害确认击破')


def verify_danzo_shift(steps, turns, trace):
    if len(steps) != 3 or not steps[-1]['cleared'] or not steps[1].get('gauge_broken'):
        raise LaplaceError('段藏须在第二回合破条、第三回合清场')
    for i,(step,expected) in enumerate(zip(steps,turns),1):
        hp = sorted(n for n in expected['slots'] if n is not None)
        if (step['turn'] != i or step['wave'] != expected['wave'] or step['attack_mode'] != 'np'
                or step.get('enemy_slots') != expected['slots']
                or sorted(h['hp'] for h in step['damage']) != hp
                or any(h['damage'] < h['hp'] for h in step['damage'])):
            raise LaplaceError('段藏的实际槽位、伤害或出场顺序与三回合方案不符')
    if steps[2].get('pierces_invincible') is not True:
        raise LaplaceError('第三回合的打手没有无敌贯通，无法保证击穿段藏回避')
    buffs = [e for e in trace if e['type'] == 'danzo_attack_up']
    skills = [e for e in trace if e['type'] == 'skill' and e['skill_id'] == 961240]
    if (len(buffs) != 1 or len(skills) != 1 or not skills[0]['activated']
            or any((e['node'],e['wave'],e['turn'],e['timing']) != ('801050:1',2,2,'shift_after') for e in buffs+skills)
            or (buffs[0]['npc_id'],buffs[0]['enemy_slot']) != (800305,2) or len(set(buffs[0]['player_slots'])) != 3):
        raise LaplaceError('风魔之血未在中位破条后对段藏及三名前排实际生效')


def verify_cleopatra_field_trace(steps, trace):
    if not isinstance(trace, list):
        raise LaplaceError('内核没有返回艳后场地核验记录')
    checks = [e for e in trace if e['type'] == 'cleopatra_field']
    expected = [(s['turn'], timing) for s in steps for timing in ('field:turnStart', 'player_start')]
    if any(c['wave'] != 1 for c in checks) or [(c['turn'], c['timing']) for c in checks] != expected:
        raise LaplaceError('内核未逐回合验证艳后的场地发动时机')
    for check in checks:
        recipients = sorted(check['cleopatra_slots']) if check['front_present'] and not check['front_marked'] else []
        if sorted(check['applied_slots']) != recipients:
            raise LaplaceError('艳后场地的真实受益者与首发身份或已有状态不符')


def require_supported_np_refunds(rec, servant, slot, np_id):
    """固定概率门槛不覆盖前置即死成功时的零回收，重复宝具暂不放行。"""
    uses = sum(t.attack_mode == "np" and t.np_servant == slot for t in rec.strategy.turns.values())
    if uses < 2:
        return
    np = next(n for n in servant["noblePhantasms"] if n["id"] == np_id)
    before_death = False
    for function in np.get("functions", []):
        kind = function.get("funcType", "")
        if kind in ("instantDeath", "forceInstantDeath"):
            before_death = True
        if kind.startswith("damageNp") and before_death:
            raise LaplaceError("前置即死宝具连发尚未覆盖即死成功时的零 NP 回收，不能确认稳定三回合")


class PublicData:
    def __init__(self, root=None, cancel_event=None):
        self.root = Path(root or get_resource_path("data/laplace/public"))
        self.cancel_event = cancel_event

    def check_cancelled(self):
        if self.cancel_event is not None and self.cancel_event.is_set():
            raise LaplaceError("计算已取消")

    def download(self, path):
        request = urllib.request.Request(f"https://api.atlasacademy.io/nice/{path}",
                                         headers={"User-Agent": "FGO-MAA-Laplace/1"})
        max_bytes = 15 * 1024 * 1024
        connection_errors = (ssl.SSLError, TimeoutError, ConnectionError, IncompleteRead)
        for attempt in range(3):
            self.check_cancelled()
            try:
                with urllib.request.urlopen(request, timeout=15) as response:
                    raw = response.read(max_bytes + 1)
                if len(raw) > max_bytes:
                    raise LaplaceError(f"公开游戏数据超出大小限制（{path}）")
                self.check_cancelled()
                return raw
            except (urllib.error.URLError, *connection_errors) as error:
                if isinstance(error, urllib.error.HTTPError):
                    retryable = error.code in (429, 500, 502, 503, 504)
                    error.close()
                else:
                    reason = error.reason if isinstance(error, urllib.error.URLError) else error
                    retryable = isinstance(reason, (ssl.SSLEOFError, TimeoutError, ConnectionError, IncompleteRead))
                    retryable |= getattr(reason, "reason", None) == "UNEXPECTED_EOF_WHILE_READING"
                self.check_cancelled()
                if not retryable or attempt == 2:
                    raise LaplaceError(f"Atlas 公开数据下载失败（{path}，尝试 {attempt + 1} 次）\n{error}") from error
            delay = 0.5 * (attempt + 1)
            if self.cancel_event is not None:
                self.cancel_event.wait(delay)
            else:
                time.sleep(delay)

    def get(self, region, kind, identity, phase=None, *, lore=False):
        self.check_cancelled()
        id_field = "funcId" if kind == "function" else "id"
        suffix = f"_{phase}" if phase is not None else ""
        if lore:
            suffix += "_lore"
        file = self.root / region / kind / f"{int(identity)}{suffix}.json"
        from src.strategy.quest_catalog import catalog_sync
        stale_after = catalog_sync(region).snapshot().get("enemy_refresh_after",0) if kind == "quest" else 0
        if file.exists() and file.stat().st_mtime >= stale_after:
            value = json.loads(file.read_text(encoding="utf-8"))
        else:
            path = f"{region}/{kind}/{int(identity)}"
            if phase is not None:
                path += f"/{int(phase)}"
            raw = self.download(path + ("?lore=true" if lore else ""))
            value = json.loads(raw)
            if not isinstance(value, dict) or value.get(id_field) != int(identity):
                raise LaplaceError("公开数据的 ID 与请求不一致")
            if phase is not None and value.get("phase") != phase:
                raise LaplaceError("新下载的关卡阶段与请求不一致，保留旧缓存")
            file.parent.mkdir(parents=True, exist_ok=True)
            temporary = file.with_suffix(f".{uuid.uuid4().hex}.tmp")
            temporary.write_bytes(raw)
            temporary.replace(file)
        self.check_cancelled()
        if not isinstance(value, dict) or value.get(id_field) != int(identity):
            raise LaplaceError("本地公开数据 ID 校验失败")
        if phase is not None and value.get("phase") != phase:
            raise LaplaceError("关卡阶段与请求不一致")
        return value

    def constants(self):
        file = self.root / "constData.json"
        if not file.exists():
            raise LaplaceError("缺少 Laplace 游戏常量，请修复客户端数据文件")
        return json.loads(file.read_text(encoding="utf-8"))


class LaplaceService:
    _lock = threading.Lock()
    _cache = {}

    def __init__(self, runtime=None, data=None, jobs=None):
        self.runtime = Path(runtime or get_resource_path("runtime/laplace"))
        self.data = data or PublicData()
        self.jobs = Path(jobs or (get_root_dir() / ".app_profile/laplace/jobs"))

    def status(self):
        manifest = self.runtime / "manifest.json"
        ready = all((self.runtime / p).is_file() for p in
                    ("flutter_tester.exe", "icudtl.dat", "assets/kernel_blob.bin", "manifest.json"))
        info = json.loads(manifest.read_text(encoding="utf-8")) if manifest.exists() else {}
        ready = ready and info.get("protocol") == 4
        return {"available": ready, "engine": "Chaldea Laplace", "revision": info.get("revision", ""),
                "message": "本地战斗计算组件已就绪" if ready else "缺少 Laplace 计算组件，请修复客户端安装"}

    def _load_quest(self, target, cancel_event):
        self.data.cancel_event = cancel_event
        self.data.check_cancelled()
        from src.strategy.quest_catalog import quest_binding
        entry = quest_binding(target)
        if entry is None:
            raise LaplaceError("此关卡尚未绑定准确的游戏关卡 ID，不能用近似关卡代替计算")
        region = "JP" if target.startswith("atlas_jp_") else "CN"
        quest = self.data.get(region, "quest", entry["id"], entry["phase"])
        if region == "CN" and (not quest.get("stages") or any(not s.get("enemies") for s in quest["stages"])):
            quest = self.data.get("JP", "quest", entry["id"], entry["phase"])
            region = "JP"
        if not quest.get("stages") or any(not s.get("enemies") for s in quest["stages"]):
            raise LaplaceError("没有完整敌人数据，不能将空关卡判定为通关")
        if entry.get('war_id') == 1001 and any(quest.get(field) for field in (
                'restrictions', 'supportServants', 'isNpcOnly', 'phaseScripts', 'scripts')):
            raise LaplaceError("强化关卡有特殊编队或阶段脚本，不能按普通队伍自动出击")
        if not 1 <= len(quest["stages"]) <= 3:
            raise LaplaceError("当前自动编队仅校验三回合以内的普通周回")
        return entry, quest, region

    def reuse_free_phase(self, previous, plan, parser, cancel_event):
        """只在本次首通的前一阶段实机获胜并完成进度确认后调用。"""
        proof = getattr(previous, 'laplace', {})
        if (plan.kind != 'free' or not proof.get('passed') or not proof.get('free_battle_signature')
                or proof.get('quest_id') != plan.game_id or proof.get('phase') != plan.phase - 1
                or proof.get('signature') != recommendation_signature(previous, parser)):
            return None
        entry, quest, region = self._load_quest(plan.quest_id, cancel_event)
        if (entry['id'] != plan.game_id or entry['phase'] != plan.phase
                or region != proof.get('enemy_region')
                or free_battle_signature(quest) != proof['free_battle_signature']):
            return None
        rec = previous.model_copy(deep=True)
        rec.target_quest_id = plan.quest_id
        rec.laplace.update(phase=plan.phase, quest_ap=quest['consume'], reused_from_phase=proof['phase'],
                           signature=recommendation_signature(rec, parser))
        return rec

    def _prepare(self, rec, parser, cancel_event):
        from src.strategy.auto_party_assembler import AutoPartyAssembler
        from src.parser.chaldea_parser import ServantProfile
        from src.strategy.account_versions import resolve_versions

        entry, quest, region = self._load_quest(rec.target_quest_id, cancel_event)
        from src.strategy.interlude import excluded_servant, gauge_hit_points, mixed_gauge_interlude, required_npc, stage_gauge_hp
        bars = gauge_hit_points(quest) if entry.get('kind') == 'friendship' else []
        from src.strategy import van_gogh_interlude
        martha_break = (entry['id'], entry['phase']) == van_gogh_interlude.PHASE
        gogh_fourth = (entry['id'], entry['phase']) == (912500602, 4)
        if gogh_fourth:
            from src.strategy import van_gogh_p4
            van_gogh_p4.check_phase(self.data.get(parser.region, 'quest', entry['id'], entry['phase']), quest)
        if martha_break:
            region_quest = self.data.get(parser.region, 'quest', entry['id'], entry['phase'])
            van_gogh_interlude.check_phase(region_quest, quest)
        npc = required_npc(quest) if entry.get('kind') == 'friendship' else None
        mixed_gauge = mixed_gauge_interlude(entry['id'], entry['phase'])
        reaction_skills = check_guest_ai(quest, npc)
        guest_quest = quest
        if npc and region=='JP' and not rec.target_quest_id.startswith('atlas_jp_'):
            guest_quest = self.data.get('CN','quest',entry['id'],entry['phase'])
            cn_npc = required_npc(guest_quest)
            if cn_npc is None or cn_npc['svt']['id'] != npc['svt']['id']:
                raise LaplaceError('国服指定 NPC 与敌方样本的首发限制不一致')
            npc = cn_npc
        waves = len(quest['stages'])
        if (rec.slot1_svt_id==504400 and rec.battle_mode=='loop' and waves>1
                and not uses_chen_gong_substitute(rec.strategy,waves)):
            raise LaplaceError('陈宫宝具会使前排退场，此方案无法核对后续技能的实际槽位')
        assumptions = ["按推荐从者、礼装与当前导入练度计算；需在游戏中保持一致。",
                       "助战按技能 10/10/10、无礼装与附加技能计算；未包含敌方行动与点击失败。",
                       "技能/宝具版本按账号任务与形态记录判定；未核实的强化不计入。职阶刻痕等额外加成不计入。"]
        if not parser.quest_records_complete:
            assumptions.append("账号缺少完整任务快照；无完成证据的强化按未完成处理，不默认使用最新版本。")
        account_region = getattr(parser, "region", "CN")
        if (account_region == "JP") != rec.target_quest_id.startswith("atlas_jp_"):
            raise LaplaceError("账号与目标关卡区服不一致")
        if region == "JP" and account_region == "CN":
            assumptions.append("国服接口缺少敌人数据，敌人采用相同关卡 ID 的日服公开战斗样本。")
        dps_id = rec.slot1_svt_id
        if not dps_id:
            candidates = rec.candidate_dps_ranking
            dps_id = next((x["svt_id"] for x in candidates if x["name"] == rec.slot1_dps), 0)
        ids = {1: dps_id, 2: AutoPartyAssembler.resolve_support_servant_id(rec.slot2_support),
               3: AutoPartyAssembler.resolve_support_servant_id(rec.slot3_friend_support)}
        if rec.party_servant_ids:
            ids = dict(rec.party_servant_ids)
        if npc is not None:
            guest_actions = any(t.np_servant == 3 or any(s.servant == 3 for s in t.skills)
                                for t in rec.strategy.turns.values())
            if ids[3] != npc['svt']['id'] or (guest_actions and
                    (rec.party_servant_ids.get(3) != npc['svt']['id'] or rec.slot3_friend_support != npc['svt']['name'])):
                raise LaplaceError('强制前排 NPC 方案仍引用原好友助战的技能或宝具')
            ids[3] = npc['svt']['id']
        swapping = any(m.swap for t in rec.strategy.turns.values() for m in t.master_skills)
        if swapping and 4 not in ids:
            ids[4] = AutoPartyAssembler.resolve_support_servant_id(rec.slot4_backline_support)
        if any(not sid for sid in ids.values()):
            raise LaplaceError("推荐阵容包含未明确的从者，无法模拟")
        excluded = excluded_servant(quest)
        if entry['id'] == 91602102 and entry['phase'] in (1,3) and excluded != 602100:
            raise LaplaceError('酒吞幕间的暗匿者酒吞禁用规则已变化，停止出击')
        if entry['id'] == 91600502 and entry['phase'] in (1, 2) and excluded != 600500:
            raise LaplaceError('浅眠梦幻曲的杰克禁用规则已变化，停止编队')
        if excluded is not None and excluded in ids.values():
            raise LaplaceError(f'此幕间禁止从者 {excluded} 出击，包含助战在内的编队须满足限制')
        if account_region == "JP" and entry.get("event_id") == 80639:
            if quest.get("isNpcOnly") and rec.slot3_friend_support:
                raise LaplaceError("此阶段限定关卡助战，当前好友助战方案不可出击")
            if "disableMasterSkill" in quest["flags"] and any(turn.master_skills for turn in rec.strategy.turns.values()):
                raise LaplaceError("此阶段禁止御主技能，当前方案使用了御主技能")
            front = {sid for slot, sid in ids.items() if slot <= 3}
            for rule in quest["restrictions"]:
                restriction = rule["restriction"]
                kind, targets = restriction["type"], restriction["targetVals"]
                if kind == "fixedMySvtIndividualityPositionMain":
                    missing = [sid for sid in targets if sid not in parser.servants or parser.servants[sid].in_storage]
                    if missing:
                        raise LaplaceError(f"日服账号资料缺少可上场的指定自有从者 {missing}：{rule['dialogMessage'].replace(chr(10), ' ')}")
                    legal = set(targets).issubset({ids[1],ids[2]})
                elif kind == "mySvtOrNpc":
                    legal = set(targets).issubset(front)
                elif kind == "svtNum" and restriction["rangeType"] == "equal":
                    legal = len(ids) == targets[0]
                elif kind == "individuality" and restriction["rangeType"] == "notEqual":
                    legal = set(targets).isdisjoint(ids.values())
                else:
                    raise LaplaceError(f"活动编队限制尚未支持：{kind}")
                if not legal:
                    raise LaplaceError("活动阵容不符合关卡限制：" + rule["dialogMessage"].replace("\n", " "))
        equipment = dict(rec.party_ce_details) if rec.battle_mode == "rotation" else {1: rec.slot1_ce_detail}
        used_ces = set()
        for slot, ce in equipment.items():
            owned_ce = parser.craft_essences.get(ce.get("ce_id"))
            if not owned_ce or not ce.get("is_owned"):
                raise LaplaceError("缺少已持有礼装的实际数据，不能按理论礼装放行出击")
            if (owned_ce.lv, owned_ce.is_mlb) != (ce.get("lv"), ce.get("is_mlb")):
                raise LaplaceError("礼装练度已变化，请重新生成编队")
            if ce["ce_id"] in used_ces:
                raise LaplaceError("尚未确认相同礼装的持有份数，不能给多个从者重复分配")
            used_ces.add(ce["ce_id"])
        servants, team, versions = {}, [], {}
        # Laplace 按队伍数组的位置入场，槽号映射的插入顺序没有站位含义。
        for slot, sid in sorted(ids.items()):
            svt = self.data.get(account_region, "servant", sid)
            servants[sid] = svt
            owned = parser.servants.get(sid)
            if slot == 3 and npc is not None:
                npc_lv = npc['lv']
                row = {'svt_id':sid, 'lv':npc_lv, 'np_lv':npc['noblePhantasm']['noblePhantasmLv'],
                       'ascension':npc['limit']['limitCount'], 'atk_fou':npc['atk']-svt['atkGrowth'][npc_lv-1],
                       'hp_fou':npc['hp']-svt['hpGrowth'][npc_lv-1],
                       **{f'skill_lv{i}':npc['skills'][f'skillLv{i}'] for i in (1,2,3)}}
            elif slot == 3:
                row = {"svt_id": sid, "name": svt["name"], "ascension": 4, "lv": svt["lvMax"], "np_lv": 1,
                       "skill_lv1": 10, "skill_lv2": 10, "skill_lv3": 10,
                       "append_skill_lv1": 0, "append_skill_lv2": 0, "append_skill_lv3": 0, "fou": 0}
            elif owned is None:
                raise LaplaceError(f"账号未持有推荐从者 {sid}")
            else:
                row = owned.model_dump()
            profile = ServantProfile.model_validate(row)
            try:
                resolved, notes = resolve_versions(svt, profile, parser.quest_records if slot != 3 else {})
            except ValueError as exc:
                raise LaplaceError(str(exc)) from exc
            if slot == 3 and npc is not None:
                resolved = {'skill_ids':[npc['skills'][f'skillId{i}'] for i in (1,2,3)],
                            'np_id':npc['noblePhantasm']['noblePhantasmId']}
            row.update(resolved)
            row["append_levels"] = profile.append_skills
            row["atk_fou"] = profile.atk_fou if profile.atk_fou is not None else profile.fou
            row["hp_fou"] = profile.hp_fou if profile.hp_fou is not None else profile.fou
            versions[slot] = resolved
            require_supported_np_refunds(rec, svt, slot, resolved["np_id"])
            assumptions.extend(notes)
            if not 1 <= row["lv"] <= len(svt["atkGrowth"]) or not 1 <= row["np_lv"] <= 5:
                raise LaplaceError("从者等级或宝具等级无效")
            row.update(party_slot=slot, is_friend=slot == 3)
            if slot in equipment:
                row["ce"] = copy.deepcopy(equipment[slot])
            if slot == 3 and npc is not None:
                row['is_npc'] = True
                row['guest_passives'] = []
                for passive in npc['passiveSkills']:
                    skill = passive['skill']
                    if (skill['id'] != passive['skillId'] or not skill['functions'] or
                            any(len(f['svals']) != 1 for f in skill['functions'])):
                        raise LaplaceError(f"客将被动 {passive['skillId']} 缺少唯一可核验的效果等级")
                    row['guest_passives'].append(skill)
                if npc['equips']:
                    ce = npc['equips'][0]
                    row['ce'] = {'ce_id':ce['equip']['id'], 'lv':ce['lv'], 'is_mlb':ce['limitCount']==4}
            team.append(row)
        # Only the exact swap outfit is used; never treat different Mystic Codes as equivalent.
        mc_id = rec.strategy.mystic_code_id or (20 if swapping else None)
        if mc_id not in (None, 20):
            raise LaplaceError("该御主魔术礼装尚未适配自动作战")
        master_actions = any(t.master_skills for t in rec.strategy.turns.values())
        if master_actions and mc_id is None:
            raise LaplaceError("推荐方案含未指定魔术礼装的御主技能，需明确礼装后才能校验")
        if mc_id:
            if parser.mystic_codes_complete and mc_id not in parser.mystic_codes:
                raise LaplaceError("账号未持有方案所需的迦勒底战斗服")
            mc_lv = parser.mystic_codes.get(mc_id, 10)
            assumptions.append(f"御主技能绑定迦勒底战斗服 Lv{mc_lv}。")
        else:
            mc_lv = 0
        data = {"servants": list(servants.values()), "quest": quest,
                "craft_essences": [self.data.get(account_region, "equip", c["ce_id"]) for c in equipment.values()],
                "mystic_codes": [self.data.get(account_region, "MC", mc_id)] if mc_id else [],
                "const_data": self.data.constants(), "base_skills": [], "base_functions": []}
        if entry.get('event_id'):
            data['war']={'id':quest['warId'],'eventId':entry['event_id']}
        for file in (self.data.root / "JP/skill").glob("*.json"):
            data["base_skills"].append(json.loads(file.read_text(encoding="utf-8")))
        if entry['id'] == 91603701:
            from src.strategy.kama_interlude import TRIGGERED_SKILLS
            present = {s['id'] for s in data['base_skills']}
            data['base_skills'].extend(self.data.get(region,'skill',sid) for sid in TRIGGERED_SKILLS[entry['phase']]
                                       if sid not in present)
        forbidden = {str(w): [[slot, skill] for slot, sid in ids.items() for skill in range(1, 4)
                             if versions[slot]['skill_ids'][skill - 1] == 0 or
                             (sid == 404200 and skill == 3) or
                             (sid == 2800100 and skill == 3 and w < len(quest["stages"]))]
                     for w in range(1, 4)}
        request = {"protocol": 4, "quest_data": "quest", "quest_id": entry["id"], "phase": entry["phase"], "team": team,
                   "strategy": rec.strategy.model_dump(), "runtime_forbidden": forbidden,
                   "mystic_code_id": mc_id, "mystic_code_lv": mc_lv,
                   "allow_facecards": rec.battle_mode == "rotation",
                   "battle_mode": rec.battle_mode,
                   "scenarios": [{"name": "minimum", "random": 900, "dynamic": True, "guards": True}]}
        if entry['id'] == 91600701 or (entry['id'] == 91600502 and entry['phase'] in (2, 3)):
            request.update(turn_limit=1, allow_facecards=False)
        ce = equipment.get(1, {})
        metadata = {"quest_id": entry["id"], "phase": entry["phase"], "enemy_region": region, "account_region": account_region,
                    "free_battle_signature": free_battle_signature(quest),
                    "quest_ap": quest.get("consume"),
                    "recommended_level": int(quest["recommendLv"]) if str(quest.get("recommendLv", "")).isdigit() else None,
                    "quest_name": entry["name"], "spot": entry["spot"], "war": entry["war"],
                    "waves": wave_enemy_counts(quest),
                    "assumptions": assumptions, "required_mystic_code_id": mc_id,
                    "required_mystic_code_level": mc_lv,
                    "required_ce_id": ce.get("ce_id"), "required_ce_name": ce.get("name", "空礼装"),
                    "required_equipment": {str(slot): c["name"] for slot, c in equipment.items()},
                    "party_servant_ids": ids, "party_versions": versions}
        if ((entry['id'] == 91600502 and entry['phase'] in (1, 2)) or entry['id'] == 91603602 or
                (entry['id'] == 91602102 and entry['phase'] in (1,3))):
            metadata['excluded_servant_id'] = excluded
        if bars:
            request['gauge_hp'] = metadata['gauge_hp'] = bars
            if martha_break:
                request.update(mixed_gauge_turns=True, allow_facecards=False)
                metadata['mixed_gauge_turns'] = [{'wave': 1, 'slots': [None, van_gogh_interlude.OPENING_HP, None]}]
                if not any(s['id'] == 401900 for s in data['servants']):
                    data['servants'].append(self.data.get(region, 'servant', 401900))
                if not any(s['id'] == 968995 for s in data['base_skills']):
                    data['base_skills'].append(self.data.get(region, 'skill', 968995))
                assumptions.append('完整保留三条血；首条击破后，必须由玛尔达第二形态的回合开始节点实际判定胜利。')
            if (entry['id'],entry['phase']) == (911100501,3):
                if (rec.strategy.id != 'lobo_p3_galatea' or ids != {1:703900,2:504500,3:504500}
                        or ce.get('ce_id') != 9408260 or mc_id != 20):
                    raise LaplaceError('黑狼第三阶段仅支持指定眩晕、礼装与双术呆两连发阵容')
                request.update(lobo_break_gandr=True, mixed_gauge_turns=True, allow_facecards=False)
                data['servants'].append(self.data.get(region,'servant',9933400,lore=True))
                assumptions.append('首回合使用战斗服眩晕，按换条后同一眩晕仍使中位奇美拉不能行动验证。')
            if (entry['id'],entry['phase']) == (91602601,3):
                from src.strategy.interlude import yan_qing_forms
                forms = yan_qing_forms(quest)
                request['enemy_forms'] = metadata['enemy_forms'] = forms
                request['allow_facecards'] = False
                metadata['party_hud_labels'] = {str(slot):(servants[sid]['battleName'], servants[sid]['className'])
                                               for slot,sid in ids.items()}
                for form in forms:
                    if form['svt_id'] not in servants:
                        data['servants'].append(self.data.get(region,'servant',form['svt_id']))
                assumptions.append('敌方两次破条后可以攻击或使用技能；后续回合须核对实际前排及宝具可用状态。')
            assumptions.append('按同一敌人的实际血条逐回合模拟。伤害与充能不计敌方攻击带来的收益；实机每回合复核血量、前排和实际 NP。')
            if (entry['id'], entry['phase']) == (91304101, 1):
                enemies = quest['stages'][0]['enemies']
                boss = next(e for e in enemies if e['deck'] == 'enemy')
                final_id = boss['enemyScript']['shift'][-1]
                if len(bars) != 3 or not any(e['npcId'] == final_id and e['ai']['aiId'] == 804300 for e in enemies):
                    raise LaplaceError('阿周那末条的充能行动数据已变化，需重新核对破条保护')
                if mc_id != 20 or 2 not in rec.strategy.turns:
                    raise LaplaceError('阿周那第二次破条会增加充能，此方案未配备可在第二回合使用的战斗服')
                from src.strategy.battle_plans import MasterSkillAction
                actions = request['strategy']['turns'][2]['master_skills']
                if not any(a['skill'] == 2 for a in actions):
                    actions.append(MasterSkillAction(skill=2).model_dump())
                metadata['break_stun_turn'] = 2
                assumptions.append('第二次破条前对阿周那施放战斗服眩晕，阻止其充能后的宝具。')
        elif (entry['id'], entry['phase']) == (91701402, 1):
            from src.strategy.nightingale_interlude import schedule
            if 701400 in ids.values() or rec.strategy.id != 'nightingale_mixed_shift':
                raise LaplaceError('南丁第二幕间当前仅验证了不含狂阶南丁的双核破条方案')
            turns = schedule(quest)
            request['mixed_gauge_turns'] = metadata['mixed_gauge_turns'] = turns
            request['gauge_schedule'] = [{'wave': t['wave']} for t in turns]
            request['allow_facecards'] = False
            metadata['party_hud_labels'] = {str(slot): (servants[sid]['battleName'], servants[sid]['className'])
                                            for slot, sid in ids.items()}
        elif (entry['id'], entry['phase']) == (91601901,2):
            from src.strategy.interlude import danzo_gauge_turns
            turns = danzo_gauge_turns(quest)
            request['mixed_gauge_turns'] = metadata['mixed_gauge_turns'] = turns
            metadata['party_hud_labels'] = {str(slot): (servants[sid]['battleName'], servants[sid]['className'])
                                           for slot, sid in ids.items()}
            request['gauge_schedule'] = [{'wave':1}, {'wave':2}, {'wave':2, 'hp':turns[2]['slots'][1]}]
            request['allow_facecards'] = False
            assumptions.append('段藏破条后可能回避。第三回合须核对从者仍在预定位置、NP与无敌贯通。')
        elif mixed_gauge is not None:
            turns = mixed_gauge.schedule(quest)
            request['mixed_gauge_turns'] = metadata['mixed_gauge_turns'] = turns
            metadata['party_hud_labels'] = {str(slot): (servants[sid]['battleName'], servants[sid]['className'])
                                           for slot, sid in ids.items()}
            request['allow_facecards'] = False
            assumptions.append('逐回合验证右、中、左槽的血条及清场，破条后实机复核前排与宝具。')
        elif entry.get('kind') == 'friendship' and any(stage_gauge_hp(stage) for stage in quest['stages']):
            schedule = [{'wave': wave, 'hp': hp} for wave,stage in enumerate(quest['stages'],1)
                        for hp in (stage_gauge_hp(stage) or [None])]
            request['gauge_schedule'] = metadata['gauge_schedule'] = schedule
        if npc is not None:
            metadata['npc_support'] = guest_support_profile(npc, quest)
            metadata['npc_support_only'] = bool(quest.get('isNpcOnly') and
                                                (not quest.get('restrictions') or entry['id'] == 91603602))
            for rule in guest_quest.get('restrictions', []):
                if rule['restriction']['targetVals'] == [npc['svt']['id']] and 'dialogMessage' in rule:
                    metadata['npc_support']['restriction_text'] = rule['dialogMessage']
            metadata['hidden_guest'] = metadata['npc_support_only'] and 'hideSupport' in npc.get('flags', ())
            if metadata['hidden_guest']:
                guest_quest = self.data.get(account_region, 'quest', entry['id'], entry['phase'])
                metadata['hidden_guest_count'] = sum(not s['releaseConditions'] for s in guest_quest['supportServants'])
            if npc['equips']:
                data['craft_essences'].append(npc['equips'][0]['equip'])
        if quest.get('type') == 'friendship' and any(
                len(stage['enemies']) > 3 and all(e['deck'] == 'enemy' for e in stage['enemies'])
                for stage in quest['stages']):
            request['reinforcement'] = metadata['reinforcement'] = True
        if entry['id'] == 912500602 and entry['phase'] in (1, 3):
            from src.strategy.van_gogh_batches import checked_batches
            region_quest = self.data.get(parser.region, 'quest', entry['id'], entry['phase'])
            metadata['reinforcement_batches'] = checked_batches(region_quest, quest)
            request['allow_facecards'] = False
        if rec.strategy.id == 'reinforcement_four_batches':
            from src.strategy.battle_ai_data import BattleAIData
            from src.strategy.interlude import reinforcement_batches
            batches = reinforcement_batches(quest)
            if len(batches) != 4:
                raise LaplaceError('本关出场批次与四次清场方案不一致')
            verify_escape_reinforcement_ai(quest, BattleAIData(self.data, region))
            metadata['reinforcement_batches'] = batches
            request['allow_facecards'] = False
        if (entry['id'], entry['phase']) == (91404301, 1):
            from src.strategy.interlude import taigong_reinforcements
            if len(quest['stages']) != 1 or not taigong_reinforcements(quest['stages'][0]):
                raise LaplaceError('太公望幕间首领、增援或换血条数据已变化')
            if rec.strategy.id != 'taigong_arts' or equipment[1]['ce_id'] != 9401680:
                raise LaplaceError('首领破条后获得概率回避，当前方案缺少已核实的无敌贯通礼装')
            request['reinforcement'] = metadata['reinforcement'] = True
            metadata['mixed_boss_hp'] = [quest['stages'][0]['enemies'][i]['hp'] for i in (0,-1)]
        if (entry['id'], entry['phase']) == (91205101, 2):
            stage = quest['stages'][0]
            if stage['fieldAis'] != [{'id': 809120}] or stage['enemies'][0]['npcId'] != 801232:
                raise LaplaceError('杉谷幕间的开场狙击脚本或首位敌人已变化')
            shot = self.data.get(region, 'skill', 94137905)['functions'][0]
            if (shot['funcType'], shot['funcTargetType']) != ('damageValue', 'enemy'):
                raise LaplaceError('杉谷幕间开场狙击的伤害类型或目标已变化')
            amount = shot['svals'][0]
            metadata['opening_shot_damage'] = [amount['Value'], amount['Value2']]
            assumptions.append('按敌人满血模拟，首回合实机另核对杉谷对首位敌人的开场狙击伤害。')
        if (entry['id'], entry['phase']) == (91201102, 1):
            leaders = [e for stage in quest['stages'] for e in stage['enemies']
                       if e['enemyScript'].get('leader')]
            if len(leaders) != 1 or leaders[0]['svt']['id'] != 502500:
                raise LaplaceError('未从关卡数据唯一核对到首领托马斯·爱迪生')
            request['defeat_npc_id'] = metadata['defeat_npc_id'] = leaders[0]['npcId']
            request['allow_facecards'] = False
        if (entry['id'], entry['phase']) == (91401201, 1):
            from src.strategy.battle_ai_data import BattleAIData
            bosses = [e for e in quest['stages'][0]['enemies'] if e['ai']['aiId'] == 801060]
            death_rules = BattleAIData(self.data, region).get('ai/svt', 801060)['mainAis']
            ends_on_death = any(r['actNum'] == 'reactionDead' and r['cond'] == 'none' and
                                not r['condNegative'] and r['probability'] == 100 and
                                r['aiAct']['type'] == 'battleEnd' for r in death_rules)
            if len(bosses) != 1 or not ends_on_death:
                raise LaplaceError('未核实斯芬克斯首领及其死亡时结束战斗的 AI')
            request['defeat_npc_id'] = metadata['defeat_npc_id'] = bosses[0]['npcId']
            request['allow_facecards'] = False
        class_counts = Counter(e["svt"]["className"] for s in quest["stages"] for e in s["enemies"] if e['deck'] != 'transform')
        class_names = {"saber": "剑阶", "archer": "弓阶", "lancer": "枪阶", "rider": "骑阶", "caster": "术阶",
                       "assassin": "杀阶", "berserker": "狂阶"}
        metadata["enemy_class_cn"] = "/".join(f"{class_names.get(c, c)}{n}只" for c, n in class_counts.items())
        payload = {"request": request, "data": data}
        if reaction_skills or 'enemy_forms' in request or mixed_gauge is not None or request.get('lobo_break_gandr') or martha_break:
            from src.strategy.battle_ai_data import freeze_battle_ai
            freeze_battle_ai(payload, parser, self.data, region)
            # 此关是否实际发动取决于当时前排和2354标记；由逐回合轨迹验证发动与未发动两种情况。
            request['reaction_skills'] = [] if (martha_break or 'enemy_forms' in request or
                    (entry['id'], entry['phase']) == (91600802, 4)) else reaction_skills
            request['turn_limit'] = (len(request['gauge_schedule']) if 'gauge_schedule' in request else
                                     3 if metadata.get('reinforcement') else len(bars) if bars else waves)
            if mixed_gauge is not None:
                request['turn_limit'] = len(request['mixed_gauge_turns'])
            if martha_break:
                request['turn_limit'] = 1
            if (entry['id'], entry['phase']) == (91404701, 1):
                request['random_field_skill'] = 94098615
        if gogh_fourth:
            van_gogh_p4.check_request(request)
        return payload, metadata

    def _run_worker(self, payload, cancel_event=None):
        self.jobs.mkdir(parents=True, exist_ok=True)
        folder = self.jobs / uuid.uuid4().hex
        folder.mkdir()
        job_id = folder.name
        digest = _digest(payload)
        job = {**payload, "job_id": job_id, "input_digest": digest}
        file = folder / "job.json"
        file.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
        env = dict(os.environ, FGOMAA_LAPLACE_JOB=str(file.resolve()))
        command = [str(self.runtime / "flutter_tester.exe"), "--disable-vm-service", "--non-interactive",
                   "--enable-software-rendering", f"--icu-data-file-path={self.runtime / 'icudtl.dat'}",
                   f"--flutter-assets-dir={self.runtime / 'assets'}", str(self.runtime / "assets/kernel_blob.bin")]
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        with (folder / "worker.log").open("wb") as log:
            process = subprocess.Popen(command, cwd=self.runtime, env=env, stdout=log, stderr=subprocess.STDOUT,
                                       creationflags=flags)
            started = time.monotonic()
            try:
                while process.poll() is None:
                    if cancel_event is not None and cancel_event.is_set():
                        raise LaplaceError("计算已取消")
                    if time.monotonic() - started > 60:
                        raise LaplaceError("Laplace 计算超时，已停止")
                    time.sleep(0.1)
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=5)
        output = folder / "result.json"
        if not output.exists():
            raise LaplaceError("Laplace 未返回结果；请检查本地计算组件")
        result = json.loads(output.read_text(encoding="utf-8"))
        if result.get("job_id") != job_id or result.get("input_digest") != digest:
            raise LaplaceError("Laplace 结果与本次输入不一致，拒绝复用旧结果")
        if process.returncode and not result.get("missing_data"):
            raise LaplaceError(result.get("message", "Laplace 计算进程失败"))
        return result

    @staticmethod
    def _short_burst_variant(candidate, last_wave):
        turns = candidate.strategy.turns
        if candidate.battle_mode != "loop" or not {1, 2, 3} <= set(turns):
            return None
        if any(turns[i].master_skills for i in range(last_wave, 3)) or not any(action.swap for action in turns[3].master_skills):
            return None
        variant = candidate.model_copy(deep=True)
        final = variant.strategy.turns[last_wave]
        used = {(a.servant, a.skill) for wave in range(1, last_wave+1) for a in turns[wave].skills}
        for wave in range(last_wave+1, 4):
            later = variant.strategy.turns.pop(wave)
            for action in later.skills:
                key = (action.servant, action.skill)
                if key not in used:
                    final.skills.append(action)
                    used.add(key)
            final.master_skills.extend(later.master_skills)
        label = '第一波' if last_wave == 1 else '第二波'
        variant.direction_name = variant.strategy.name = f"{variant.slot1_dps} · {label}换人爆发"
        return variant

    @classmethod
    def _loop_candidates(cls, rec, parser, quest):
        from src.strategy.auto_team_builder import AutoTeamBuilder, SERVANT_TACTICAL_DB
        builder = AutoTeamBuilder(parser)
        classes = dict(Counter(e["svt"]["className"] for stage in quest.get("stages", [])
                               for e in stage["enemies"])) or None
        ranked = builder.recommend_for_quest(quest_id=rec.target_quest_id, enemy_classes=classes)
        rows = ranked.candidate_dps_ranking
        # 给完全克制、泛用克制与等倍各留试算机会；同档按推荐顺序，最多6名打手。
        selected = []
        for lower, upper, limit in ((2, float("inf"), 4), (1.0001, 2, 1), (1, 1.0001, 1)):
            selected.extend([r for r in rows if lower <= r["affinity"] < upper][:limit])
        for row in rows:
            if len(selected) >= 6:
                break
            if row not in selected:
                selected.append(row)
        if interlude_has_successive_groups(quest):
            for color in ('Arts', 'Quick'):
                loopers = [row for row in rows if row['direction'] == color
                           and not parser.servants[row['svt_id']].in_storage]
                selected.extend(row for row in loopers[:2] if row not in selected)
                selected.extend(row for row in loopers if row not in selected and
                                SERVANT_TACTICAL_DB[row['svt_id']].role == 'dps_st')
        selected.sort(key=lambda r: (r["affinity"], r["score"]), reverse=True)
        candidates = []
        for row in selected:
            sid = row["svt_id"]
            if sid not in parser.servants:
                continue
            base = rec if rec.battle_mode == "loop" and sid == rec.slot1_svt_id else builder.recommend_for_quest(
                quest_id=rec.target_quest_id, dps_id=sid, enemy_classes=classes)
            candidates.append(base)
            current_ce = base.slot1_ce_detail.get("ce_id")
            for _, _, detail in builder.craft_essence_candidates(SERVANT_TACTICAL_DB[sid], base.direction):
                if detail["ce_id"] == current_ce:
                    continue
                alternative = builder.recommend_for_quest(quest_id=rec.target_quest_id, dps_id=sid,
                                                         ce_id=detail["ce_id"], enemy_classes=classes)
                candidates.append(alternative)
        from src.strategy.interlude import gauge_hit_points
        stage_count = len(quest.get("stages", []))
        turns_needed = len(gauge_hit_points(quest)) if stage_count == 1 and quest.get('type') == 'friendship' else 0
        if turns_needed == 3 and not quest['isNpcOnly'] and not quest['restrictions']:
            # 首条交战斗服加攻。两位术呆的单充和奥伯龙的群充在第二条一起补 NP。
            bursts = []
            for c in candidates:
                if not (c.direction == 'Arts' and SERVANT_TACTICAL_DB[c.slot1_svt_id].role == 'dps_st'
                        and c.slot1_ce_detail['initial_np'] >= 40 and c.slot4_backline_support == '奥伯龙'):
                    continue
                variant = c.model_copy(deep=True)
                first, second, third = (variant.strategy.turns[t] for t in (1, 2, 3))
                single_charge = [a for a in first.skills if a.servant == 2 and a.skill == 2]
                first.skills = [a for a in first.skills if a not in single_charge]
                group_charge = [a for a in third.skills if a.servant == 4 and a.skill == 1]
                third.skills = [a for a in third.skills if a not in group_charge]
                second.skills = single_charge + second.skills + group_charge
                first.master_skills = [a for a in third.master_skills if a.skill == 1]
                second.master_skills = [a for a in third.master_skills if a.swap == [2, 4]]
                third.master_skills = []
                variant.direction_name = '单体蓝宝具三连发，第二回合换奥伯龙'
                variant.strategy.name = f'{variant.slot1_dps} · {variant.direction_name}'
                bursts.append(variant)
                if ((quest.get('id'), quest.get('phase')) == (91602601, 3) and c.slot1_svt_id == 703900
                        and c.slot1_ce_detail['ce_id'] == 9408260
                        and any((a.servant, a.skill) == (3, 1) for a in first.skills)):
                    # 首管狂阶可省一位术呆的领袖气质，第二管杀阶需要战斗服加攻。
                    timed = variant.model_copy(deep=True)
                    opener, middle, final = (timed.strategy.turns[t] for t in (1, 2, 3))
                    charisma = next(a for a in opener.skills if (a.servant, a.skill) == (3, 1))
                    opener.skills.remove(charisma)
                    middle.skills.insert(0, charisma)
                    middle.master_skills = opener.master_skills + middle.master_skills
                    opener.master_skills = []
                    final.skills = [a for a in final.skills if (a.servant, a.skill) != (1, 1)]
                    timed.direction_name = '伽拉忒亚三连发，第二管集中充能与加攻'
                    timed.strategy.id = 'yan_qing_galatea'
                    timed.strategy.name = timed.direction_name
                    bursts.insert(0, timed)
            candidates = bursts + candidates
        battle_turns = _minimum_burst_turns(quest)
        if battle_turns in (1, 2):
            shortened = []
            for candidate in candidates:
                variant = cls._short_burst_variant(candidate, battle_turns)
                if variant is not None:
                    shortened.append(variant)
                    if turns_needed == 2 and candidate.direction in ('Arts', 'Quick'):
                        # 黑杯打手首条需要自充和战斗服加攻，第二条靠回收与奥伯龙完成。
                        opener = variant.model_copy(deep=True)
                        first, final = opener.strategy.turns[1], opener.strategy.turns[2]
                        charge_skill = SERVANT_TACTICAL_DB[opener.slot1_svt_id].self_charge_skill
                        charge = [a for a in final.skills if a.servant == 1 and a.skill == charge_skill]
                        atk = [a for a in final.master_skills if a.skill == 1]
                        if charge or atk:
                            first.skills.extend(charge)
                            final.skills = [a for a in final.skills if a not in charge]
                            first.master_skills.extend(atk)
                            final.master_skills = [a for a in final.master_skills if a not in atk]
                            opener.direction_name = '单体两条血：首回合加攻，次回合换人'
                            opener.strategy.name = f'{opener.slot1_dps} · {opener.direction_name}'
                            shortened.append(opener)
            candidates = shortened + candidates
        return candidates or [rec]

    @staticmethod
    def _candidate_affinity(rec, quest):
        from src.strategy.auto_team_builder import AutoTeamBuilder, SERVANT_TACTICAL_DB
        values = []
        for wave, stage in enumerate(quest.get("stages", []), 1):
            turn = rec.strategy.turns.get(wave)
            slot = turn.np_servant if turn and turn.np_servant else 1
            sid = rec.party_servant_ids.get(slot) if rec.battle_mode == "rotation" else rec.slot1_svt_id
            meta = SERVANT_TACTICAL_DB.get(sid)
            if not meta:
                return (0, 0)
            classes = dict(Counter(e["svt"]["className"] for e in stage["enemies"]))
            values.append(AutoTeamBuilder.calc_multiclass_affinity(meta.class_name, classes))
        return (min(values), sum(values)) if values else (rec.slot1_affinity, rec.slot1_affinity)

    @staticmethod
    def _damage_headroom(rec):
        return min((d["damage"] / d["hp"] for step in rec.laplace.get("steps", [])
                    for d in step.get("damage", []) if d.get("hp", 0) > 0), default=0)

    def simplify_loop(self, rec, parser, cancel_event=None):
        """Re-prove shorter action lists with the exact same team and stage."""
        if rec.battle_mode != "loop" or not rec.laplace.get("passed"):
            return rec
        def cost(plan):
            return sum(len(turn.skills) + sum(4 if m.swap else 1 for m in turn.master_skills)
                       for turn in plan.strategy.turns.values())

        best = rec
        def try_plan(candidate):
            nonlocal best
            if (cancel_event is not None and cancel_event.is_set()) or not self._validate_one(candidate, parser, cancel_event):
                return
            if len(candidate.laplace['steps']) == len(best.laplace['steps']) and cost(candidate) < cost(best):
                best = candidate

        # Removing the swap together with its incoming servant's actions can
        # save the entire order-change sequence when the boss already dies.
        for wave, turn in rec.strategy.turns.items():
            swap = next((m for m in turn.master_skills if m.swap), None)
            if swap:
                candidate = best.model_copy(deep=True)
                candidate.strategy.turns[wave].master_skills.remove(swap)
                for directive in candidate.strategy.turns.values():
                    directive.skills = [s for s in directive.skills if s.servant != swap.swap[1]]
                try_plan(candidate)
        for wave in sorted(best.strategy.turns, reverse=True):
            turn = best.strategy.turns[wave]
            for field, action in ([("master_skills", m) for m in turn.master_skills if not m.swap]
                                  + [("skills", s) for s in reversed(turn.skills)]):
                if cancel_event is not None and cancel_event.is_set():
                    return best
                candidate = best.model_copy(deep=True)
                actions = getattr(candidate.strategy.turns[wave], field)
                if action in actions:
                    actions.remove(action)
                    try_plan(candidate)
        return best

    @staticmethod
    def _boss_buff_variants(tried,last_wave):
        from src.strategy.auto_team_builder import SERVANT_TACTICAL_DB
        # 开局已有足够伤害，关底才失败：把打手首波的增伤逐个留给关底，
        # 由模拟器重新核验此前各波的伤害和 NP 回收。
        closest = {}
        for rec in tried:
            steps = rec.laplace.get('steps') or []
            if (rec.battle_mode!='loop' or last_wave<2 or last_wave not in rec.strategy.turns
                    or len(steps)!=last_wave or not steps[-1].get('damage')):
                continue
            deficit = max((h['hp']-h['damage'])/max(1,h['hp']) for h in steps[-1]['damage'])
            if deficit<=0:
                continue
            old = closest.get(rec.slot1_svt_id)
            if old is None or deficit<old[0]:
                closest[rec.slot1_svt_id]=(deficit,rec)
        for _,rec in sorted(closest.values(),key=lambda row:row[0])[:4]:
            meta=SERVANT_TACTICAL_DB.get(rec.slot1_svt_id)
            if meta is None:
                continue
            final = rec.strategy.turns[last_wave]
            for action in rec.strategy.turns[1].skills:
                if (action.servant!=1 or action.skill not in meta.buff_skills
                        or action.skill==meta.self_charge_skill or action in final.skills):
                    continue
                candidate=rec.model_copy(deep=True)
                candidate.strategy.turns[1].skills.remove(action)
                candidate.strategy.turns[last_wave].skills.append(action)
                candidate.direction_name=f'打手第{action.skill}技能留给关底'
                candidate.strategy.name=f'{candidate.slot1_dps} · {candidate.direction_name}'
                yield candidate

    def _expanded_candidates(self, base, parser, quest, tried):
        from src.strategy.auto_team_builder import AutoTeamBuilder, SERVANT_TACTICAL_DB
        from src.strategy.low_hp_planner import rotation_candidates
        for hold in self._boss_buff_variants(tried,len(quest.get('stages',[]))):
            yield hold
            # 留技后会改变前两波的回收量。若复算停在第 2 波，保留关底增伤，
            # 只把刚好够用的奥伯龙充能提前，而不是丢弃这套高伤害礼装。
            steps=hold.laplace.get('steps') or []
            if (len(steps)!=2 or steps[-1].get('wave')!=2 or hold.slot4_backline_support!='奥伯龙'
                    or len(quest.get('stages',[]))!=3):
                continue
            np=steps[-1].get('np_before_attack')
            if np is None or not 30<=np<100:
                continue
            actions = (1,) if np>=80 else (2,) if np>=50 else (1,2)
            candidate=hold.model_copy(deep=True)
            second, third = candidate.strategy.turns[2],candidate.strategy.turns[3]
            swap=next((m for m in third.master_skills if m.swap==[2,4]),None)
            early=[a for a in third.skills if a.servant==4 and a.skill in actions]
            if not swap or len(early)!=len(actions):
                continue
            second.master_skills.append(swap)
            third.master_skills.remove(swap)
            second.skills.extend(early)
            third.skills=[a for a in third.skills if a not in early]
            candidate.direction_name += '，第二波奥伯龙补充NP'
            candidate.strategy.name=f'{candidate.slot1_dps} · {candidate.direction_name}'
            yield candidate

        # Use the actual failed turn to prioritize variants instead of spending
        # every fallback trial on equipment for the same high-affinity DPS.
        for rec in tried:
            if (rec.battle_mode != "loop" or rec.direction != "Arts"
                    or rec.slot2_support != "阿尔托莉雅·Caster"
                    or rec.slot3_friend_support != "助战 阿尔托莉雅·Caster"
                    or set(rec.strategy.turns) != {1, 2, 3}):
                continue
            # A full starting gauge allows Castoria's group charges to cover a
            # low-refund single enemy. Prove the shifted damage buff in Laplace.
            variant = rec.model_copy(deep=True)
            first, second, third = (variant.strategy.turns[i] for i in (1, 2, 3))
            swap = next((m for m in third.master_skills if m.swap == [2, 4]), None)
            if not swap:
                continue
            if rec.slot1_ce_detail.get("initial_np", 0) < 100:
                # One tough opening enemy yields little NP. Trade the usual
                # final-wave burst for opening damage and a second-wave charge.
                if (len(quest.get("stages", [])) != 3 or len(quest["stages"][0]["enemies"]) != 1
                        or rec.slot1_ce_detail.get("initial_np") != 0
                        or rec.slot4_backline_support != "奥伯龙"):
                    continue
                first.skills.extend(s for s in second.skills if s.servant in (2, 3))
                second.skills = [s for s in second.skills if s.servant not in (2, 3)]
                meta = SERVANT_TACTICAL_DB.get(rec.slot1_svt_id)
                if meta and any(s.servant == 1 and s.skill == meta.self_charge_skill for s in third.skills):
                    first.skills = [s for s in first.skills if (s.servant, s.skill) != (1, meta.self_charge_skill)]
                second.master_skills.append(swap)
                first.master_skills.extend(m for m in third.master_skills if m.skill == 1 and not m.swap)
                third.master_skills = [m for m in third.master_skills if m != swap and m.skill != 1]
                early = [s for s in third.skills if s.servant == 4 and s.skill in (1, 2)]
                second.skills.extend(early)
                third.skills = [s for s in third.skills if s not in early]
                variant.direction_name = "首波御主增伤，第二波奥伯龙充能"
                yield variant
                continue
            delayed = [s for s in first.skills if s.servant in (2, 3) and s.skill == 1]
            first.skills = [s for s in first.skills if s not in delayed]
            second.skills.extend(delayed)
            burst = [m for m in third.master_skills if m.skill == 1 and not m.swap]
            third.master_skills = [m for m in third.master_skills if m not in burst]
            first.master_skills.extend(burst)
            variant.direction_name = "满初始NP，第二波集中充能"
            yield variant

        loops = [rec for rec in tried if rec.battle_mode == "loop" and rec.laplace.get("steps")]
        loops.sort(key=lambda rec: (len(rec.laplace["steps"]),
                                    rec.laplace["steps"][-1].get("np_before_attack", 0)),
                   reverse=True)
        timing_candidates = []
        for sid in list(dict.fromkeys(r.slot1_svt_id for r in loops))[:4]:
            choices = [r for r in loops if r.slot1_svt_id == sid]
            timing_candidates.append(choices[0])
            # 回收礼装能到关底却打不死时，也试高伤害礼装。第 2 波若只缺
            # 20 NP，分别试打手自充提前、奥伯龙提前换人只开一技能；
            # 把大充能和三技能留给关底。每种时序均须重新验证所有波次。
            near_ready = [r for r in choices if r.slot4_backline_support == '奥伯龙'
                          and r.laplace['steps'][-1].get('wave') == 2
                          and 80 <= r.laplace['steps'][-1].get('np_before_attack',0) < 100]
            # Use simulated hits: some CE buffs only apply to a particular enemy.
            damage = max(near_ready,key=lambda r:sum(hit.get('damage',0)
                         for hit in r.laplace['steps'][0].get('damage',[])),default=None)
            if damage is not None and damage is not choices[0]:
                timing_candidates.append(damage)
        for rec in timing_candidates:
            third = rec.strategy.turns.get(3)
            if third is None or 2 not in rec.strategy.turns:
                continue
            meta = SERVANT_TACTICAL_DB.get(rec.slot1_svt_id)
            charge = next((s for s in third.skills if meta and s.servant == 1
                           and s.skill == meta.self_charge_skill), None)
            if charge and all(charge not in rec.strategy.turns[wave].skills for wave in (1, 2)
                              if wave in rec.strategy.turns):
                variant = rec.model_copy(deep=True)
                variant.strategy.turns[3].skills.remove(charge)
                variant.strategy.turns[2].skills.append(charge)
                variant.direction_name = "打手自充提前到第2波"
                variant.strategy.name = f"{variant.slot1_dps} · {variant.direction_name}"
                yield variant
            swap = next((action for action in third.master_skills if action.swap == [2, 4]), None)
            if swap is None:
                continue
            supports = [(rec.slot4_backline_support, [s for s in third.skills if s.servant == 4])]
            for sid, name, targets in ((501900, "诸葛孔明", (1, None, None)),
                                       (403200, "莱妮丝", (None, 1, 1))):
                profile = parser.servants.get(sid)
                if profile and not profile.in_storage and name != rec.slot4_backline_support:
                    supports.append((name, [SkillAction(servant=4, skill=i, target=target)
                                            for i, target in enumerate(targets, 1)]))
            for name, skills in supports:
                schedules = [(2, [s for s in skills if name != "奥伯龙" or s.skill != 3]), (3, [])]
                if name == "奥伯龙":
                    schedules.insert(0, (2, [s for s in skills if s.skill == 1]))
                for wave, early in schedules:
                    if wave == 3 and name == rec.slot4_backline_support:
                        continue
                    # Keep the finisher for the boss and try holding the
                    # large charge when a small second-wave top-up suffices.
                    variant = rec.model_copy(deep=True)
                    variant.slot4_backline_support = name
                    turns = variant.strategy.turns
                    turns[3].skills = [s for s in turns[3].skills if s.servant != 4]
                    turns[3].skills.extend(skills)
                    if wave == 2:
                        turns[3].master_skills.remove(swap)
                        turns[2].master_skills.append(swap)
                        turns[2].skills.extend(early)
                        turns[3].skills = [s for s in turns[3].skills if s not in early]
                    variant.direction_name = f"{name}第{wave}波换人"
                    if name == "奥伯龙" and wave == 2 and len(early) == 1:
                        variant.direction_name += "，保留大充能"
                    variant.strategy.name = f"{variant.slot1_dps} · {variant.direction_name}"
                    yield variant

        if max((e["hp"] for s in quest.get("stages", []) for e in s["enemies"]), default=0) > 60000:
            yield from rotation_candidates(base, parser, quest, limit=8, expanded=True)

        classes = dict(Counter(e["svt"]["className"] for s in quest.get("stages", []) for e in s["enemies"]))
        if classes:
            builder = AutoTeamBuilder(parser)
            ranked = builder.recommend_for_quest(quest_id=base.target_quest_id, enemy_classes=classes)
            attempted = {rec.slot1_svt_id for rec in tried}
            battle_turns = _minimum_burst_turns(quest)
            for row in [r for r in ranked.candidate_dps_ranking if r["svt_id"] not in attempted][:4]:
                candidate = builder.recommend_for_quest(quest_id=base.target_quest_id,
                                                        enemy_classes=classes, dps_id=row["svt_id"])
                if battle_turns in (1, 2):
                    variant = self._short_burst_variant(candidate, battle_turns)
                    if variant is not None:
                        yield variant
                yield candidate

    def validate(self, rec, parser, cancel_event=None, log=None, *, allow_rotation=True, accept_plan=None):
        from src.strategy.interlude import SkippableQuestError, mixed_gauge_interlude, required_npc
        from src.strategy.low_hp_planner import rotation_candidates
        log = log or (lambda message: None)
        if cancel_event is not None and cancel_event.is_set():
            rec.laplace = {"status": "cancelled", "passed": False, "message": "计算已取消"}
            return False
        try:
            runtime = self.status()
            if not runtime["available"]:
                raise LaplaceError(runtime["message"])
            entry, quest, enemy_region = self._load_quest(rec.target_quest_id, cancel_event)
            npc = required_npc(quest) if quest.get('type')=='friendship' else None
            reaction_skills = check_guest_ai(quest, npc)
            mixed_gauge = mixed_gauge_interlude(entry['id'], entry['phase'])
            lobo_batches = (entry['id'], entry['phase']) == (911100501, 2)
            if (entry.get('id'), entry.get('phase')) == (91404301, 2):
                from src.strategy.battle_ai_data import BattleAIData
                stage = quest['stages'][0]
                if stage['fieldAis'] != [{'id': 808970}]:
                    raise SkippableQuestError('太公望第二阶段的场地 AI 已变化，须重新核对胜利条件')
                graph = BattleAIData(self.data, enemy_region).get('ai/field', 808970)
                limits = {tuple(row['vals']) for row in graph['relatedAis'] if row['cond'] == 'turnHigher'
                          and row['aiAct']['type'] == 'battleEnd' and not row['condNegative']}
                if limits != {(5,), (6,)}:
                    raise SkippableQuestError('太公望第二阶段未核实按回合结束的场地条件')
                raise SkippableQuestError('此战需存活至场地脚本结束；首领会无限毅力复活，普通清敌模拟无法验证生存')
            if npc and enemy_region=='JP' and not rec.target_quest_id.startswith('atlas_jp_'):
                npc = required_npc(self.data.get('CN','quest',entry['id'],entry['phase']))
            if entry.get('id') == 91600701:
                quest = jekyll_first_turn_quest(quest, npc)
            candidates = [rec] if rec.battle_mode == "rotation" else []
            candidates += rotation_candidates(rec, parser, quest) if allow_rotation else []
            candidates += self._loop_candidates(rec, parser, quest)
            candidates.sort(key=lambda candidate: self._candidate_affinity(candidate, quest), reverse=True)
            if npc is None and quest.get('type') == 'friendship':
                from src.strategy.low_hp_planner import single_target_buster_candidates
                candidates = single_target_buster_candidates(rec, parser, quest, self.data) + candidates
            if npc is not None:
                from src.strategy.low_hp_planner import npc_arts_loop_candidates, npc_break_candidates, npc_reinforcement_candidates, npc_burst_candidates
                candidates = (npc_arts_loop_candidates(rec, parser, quest, npc) + npc_break_candidates(rec,parser,quest,npc) + npc_burst_candidates(rec, parser, quest, npc)
                              + npc_reinforcement_candidates(rec, parser, quest, npc) + candidates)
                if (entry['id'], entry['phase']) == (91201102, 1):
                    from src.strategy.low_hp_planner import edison_candidates
                    candidates = edison_candidates(rec, parser, npc) + candidates
            if interlude_has_successive_groups(quest):
                candidates.sort(key=lambda c: c.battle_mode == 'loop' and c.direction in ('Arts', 'Quick'),
                                reverse=True)
            if (entry['id'],entry['phase']) == (91601901,2):
                from src.strategy.low_hp_planner import danzo_arts_candidate
                candidates = danzo_arts_candidate(rec,parser) + candidates
            if (entry['id'], entry['phase']) == (91602601, 3):
                candidates.sort(key=lambda c: c.strategy.id == 'yan_qing_galatea', reverse=True)
            if (entry['id'], entry['phase']) == (91603602, 2):
                candidates.sort(key=lambda c: c.strategy.id == 'mandricardo_arts_refund', reverse=True)
            burst_config = {
                (911000101, 3): (703600, 9400480), (911000101, 4): (703900, 9400480),
                (91600502, 1): (703600, 9400480), (91600502, 2): (404200, 9400480),
                (91600502, 3): (605100, 9400480),
                (91602102, 1): (703600, 9400480), (91602102, 3): (703600, 9400480),
                (91602601, 1): (703900, 9408260), (91602601, 2): (703600, 9408260),
                (91602701, 1): (2501100, 9400480), (91602701, 5): (703600, 9400480),
                (91602702, 1): (703600, 9408260), (91603201, 1): (1100900, 9408260),
                (91700102, 2): (605100, 9400480),
            }
            target_phase = (entry['id'], entry['phase'])
            if target_phase in burst_config:
                from src.strategy.auto_team_builder import AutoTeamBuilder
                core, ce = burst_config[target_phase]
                servant = parser.servants.get(core)
                if (servant is not None and not servant.in_storage and ce in parser.craft_essences
                        and any(row['svt_id'] == core for row in rec.candidate_dps_ranking)):
                    classes = Counter(e['svt']['className'] for stage in quest['stages'] for e in stage['enemies'])
                    recommended = AutoTeamBuilder(parser).recommend_for_quest(quest_id=rec.target_quest_id,
                        dps_id=core, ce_id=ce, enemy_classes=classes)
                    turns = {(91602601, 1): 2, (91602601, 2): 3, (91602702, 1): 3}.get(
                        target_phase, len(quest['stages']))
                    burst = recommended if turns == 3 else self._short_burst_variant(recommended, turns)
                    if burst is not None:
                        candidates.insert(0,burst)
            if npc is not None and entry['id'] == 91503901 and entry['phase'] in (1, 2):
                from src.strategy.low_hp_planner import skadi_field_candidates
                candidates = skadi_field_candidates(rec, parser, entry['phase'], npc) + candidates
            if npc is not None and entry['id'] == 91700602 and entry['phase'] in (1, 2):
                from src.strategy.low_hp_planner import kintoki_oe_candidates
                candidates = kintoki_oe_candidates(rec, parser, entry['phase'], npc) + candidates
            if (entry['id'], entry['phase']) == (91701402, 1):
                from src.strategy import nightingale_interlude
                candidates = nightingale_interlude.candidates(rec, parser, npc)
                if not candidates:
                    raise LaplaceError('南丁第二幕间缺少双核破条方案的从者或礼装，须人工接管')
            if npc is not None and (entry['id'],entry['phase']) == (91603701,3):
                from src.strategy.kama_interlude import final_candidate
                candidates = final_candidate(rec,parser,quest,npc) + candidates
            if npc is not None and (entry['id'], entry['phase']) == (91404301, 1):
                from src.strategy.low_hp_planner import taigong_arts_candidates
                candidates = taigong_arts_candidates(rec, parser, quest, npc)
                if not candidates:
                    raise SkippableQuestError('太公望与太空伊什塔尔三回合方案缺少从者或起源弹礼装')
            if npc is not None and (entry['id'], entry['phase']) == (91404301, 4):
                from src.strategy.low_hp_planner import taigong_final_candidates
                candidates = taigong_final_candidates(rec, parser, npc) + candidates
            if npc is not None and entry['id'] == 91404401 and entry['phase'] in (3, 4):
                from src.strategy.low_hp_planner import nikitich_dragon_loop_candidates
                candidates = nikitich_dragon_loop_candidates(rec, parser, entry['phase'], npc) + candidates
            if allow_rotation and (entry['id'], entry['phase']) == (91404701, 2):
                from src.strategy.low_hp_planner import constantine_barrier_candidates
                candidates = constantine_barrier_candidates(rec, parser) + candidates
            if entry['id'] == 912500602 and entry['phase'] in (1, 3):
                from src.strategy.van_gogh_batches import preferred_loop
                preferred = preferred_loop(rec, parser, quest)
                if preferred is not None:
                    candidates.insert(0, preferred)
            if target_phase == (912500602,2):
                from src.strategy.van_gogh_interlude import candidate as martha_candidate
                opener = martha_candidate(rec, parser)
                if opener is not None:
                    candidates.insert(0, opener)
            elif target_phase == (912500602,4):
                from src.strategy import van_gogh_p4
                candidates = [van_gogh_p4.candidate(rec, parser)]
            elif target_phase == (911100501,3):
                from src.strategy.lobo_interlude import candidate as lobo_candidate
                plan = lobo_candidate(rec, parser)
                if plan is None:
                    raise SkippableQuestError('黑狼第三阶段缺少伽拉忒亚、术呆或魔法少女希翁，须人工处理')
                candidates = [plan]
            elif lobo_batches:
                from src.strategy.low_hp_planner import four_batch_candidates
                if not allow_rotation:
                    raise SkippableQuestError('黑狼第二阶段需启用经四批核验的轮换队伍')
                candidates = four_batch_candidates(rec, parser, quest)
                if not candidates:
                    raise SkippableQuestError('黑狼第二阶段缺少四批方案所需的从者或礼装')
            elif allow_rotation and npc is None and not reaction_skills and not quest.get('restrictions'):
                from src.strategy.low_hp_planner import four_batch_candidates
                candidates = four_batch_candidates(rec, parser, quest) + candidates
            if mixed_gauge is not None:
                candidates = mixed_gauge.candidates(rec, parser, entry['phase'])
                if not candidates:
                    raise SkippableQuestError(f"【{entry['name']}】缺少四回合方案所需的从者或礼装")
        except (UnsupportedGuestAI, SkippableQuestError) as error:
            rec.laplace = {'status':'error', 'passed':False, 'engine':'Chaldea Laplace', 'message':str(error)}
            log('[Laplace 停止] ' + str(error))
            return False
        except Exception as error:
            message = f"关卡 {rec.target_quest_id} 候选规划失败（{type(error).__name__}）：{error}"
            cancelled = cancel_event is not None and cancel_event.is_set()
            rec.laplace = {"status": "cancelled" if cancelled else "error", "passed": False,
                           "engine": "Chaldea Laplace", "message": message}
            log("[Laplace 停止] " + message)
            if isinstance(error, (LaplaceError, OSError, ValueError)):
                return False
            raise LaplaceError(message) from error
        attempts = []
        extended_candidates = []

        def check(candidate, turn_limit=3, *, prove_gauge_followups=False):
            if npc is not None and candidate.battle_mode == 'loop' and (
                    candidate.party_servant_ids.get(3) != npc['svt']['id']
                    or candidate.slot3_friend_support != npc['svt']['name']):
                for directive in candidate.strategy.turns.values():
                    directive.skills = [s for s in directive.skills if s.servant != 3]
                candidate.slot3_friend_support = npc['svt']['name']
                candidate.party_servant_ids = {1:candidate.slot1_svt_id, 3:npc['svt']['id']}
                from src.strategy.auto_party_assembler import AutoPartyAssembler
                candidate.party_servant_ids[2] = AutoPartyAssembler.resolve_support_servant_id(candidate.slot2_support)
            log(f"[打手与礼装试算] 【{candidate.slot1_dps}】 / 【{candidate.slot1_ce}】，职阶倍率 {candidate.slot1_affinity}。")
            if prove_gauge_followups:
                passed = self._validate_one(candidate, parser, cancel_event, log, prove_gauge_followups=True)
            elif turn_limit == 3:
                passed = self._validate_one(candidate, parser, cancel_event, log)
            else:
                passed = self._validate_one(candidate, parser, cancel_event, log, turn_limit=turn_limit)
            if (turn_limit == 3 and not passed and not reaction_skills and target_phase != (911100501,3) and entry.get('id') != 91600701
                    and not (entry['id'] == 91600502 and entry['phase'] in (2, 3)) and candidate.laplace.get('steps')):
                extended_candidates.append(candidate)
            if passed and accept_plan is not None:
                passed = accept_plan(candidate)
            attempts.append({"name": candidate.direction_name, "passed": passed,
                             "dps_id": candidate.slot1_svt_id, "dps": candidate.slot1_dps,
                             "affinity": list(self._candidate_affinity(candidate, quest)),
                             "ce_id": candidate.slot1_ce_detail.get("ce_id"), "ce": candidate.slot1_ce,
                             "message": candidate.laplace.get("message", "")})
            return passed

        expanded = (self._expanded_candidates(rec, parser, quest, candidates)
                    if allow_rotation and mixed_gauge is None and target_phase not in ((91701402, 1),(911100501,3),(912500602,4))
                    and not lobo_batches else ())
        for index, candidate in enumerate(chain(candidates, expanded)):
            if cancel_event is not None and cancel_event.is_set():
                rec.laplace = {"status": "cancelled", "passed": False, "message": "计算已取消"}
                return False
            if candidate.battle_mode == "rotation":
                log(f"[低血量编队] 尝试 {candidate.slot1_dps} / {candidate.slot2_support} / {candidate.slot3_friend_support}；普攻未通过则尝试宝具。")
            if candidate.strategy.id in ('reinforcement_four_batches', 'nightingale_mixed_shift'):
                passed = check(candidate, 4)
            else:
                passed = check(candidate, 9) if candidate.strategy.id in ('edison_three_dps','taigong_arts') else check(candidate)
            if not passed and npc is None and candidate.battle_mode == 'loop' and candidate.direction == 'Arts' and interlude_has_successive_groups(quest):
                steps = candidate.laplace.get('steps', [])
                if (len(steps) == 2 and steps[1]['turn'] == 2 and steps[1]['np_before_attack'] < 100
                        and candidate.slot2_support == '阿尔托莉雅·Caster'
                        and candidate.slot3_friend_support == '助战 阿尔托莉雅·Caster'
                        and candidate.slot1_ce_detail['initial_np'] >= 80):
                    delayed = candidate.model_copy(deep=True)
                    first, second = delayed.strategy.turns[1], delayed.strategy.turns[2]
                    charges = [s for s in first.skills if s.servant in (2, 3) and s.skill == 1]
                    if charges:
                        first.skills = [s for s in first.skills if s not in charges]
                        second.skills.extend(charges)
                        log('[冲浪试算] 两位术呆的群充留到第二回合，重新核验首波伤害和逐波 NP。')
                        if check(delayed):
                            candidate, passed = delayed, True
            if passed:
                # 已有可行方案后，额外证明同打手的零初始NP高宝威方案。
                # 黑杯只有实际三波启动/回收均通过且伤害裕量更高时才替换。
                damage_options = [c for c in candidates[index + 1:]
                                  if candidate.battle_mode == c.battle_mode == "loop"
                                  and c.slot1_svt_id == candidate.slot1_svt_id
                                  and c.slot1_ce_detail.get("initial_np") == 0
                                  and c.slot1_ce_detail.get("np_damage_up", 0) > candidate.slot1_ce_detail.get("np_damage_up", 0)]
                if damage_options:
                    damage_option = max(damage_options, key=lambda c: c.slot1_ce_detail["np_damage_up"])
                    if check(damage_option) and self._damage_headroom(damage_option) > self._damage_headroom(candidate):
                        candidate = damage_option
                        log("[礼装优化] 零初始NP宝威礼装的逐波充能与回收通过，采用伤害裕量更高的方案。")
                if ((entry['id'], entry['phase'], candidate.slot1_svt_id) == (91404401, 4, 602900)
                        and any(s.servant == 1 and s.skill == 2 for s in candidate.strategy.turns[1].skills)):
                    log('[破条校验] 根据首回合前排卡组校验宝具后的两张追击卡及诅咒。')
                    if not check(candidate, prove_gauge_followups=True):
                        continue
                if cancel_event is not None and cancel_event.is_set():
                    rec.laplace = {"status": "cancelled", "passed": False, "message": "计算已取消"}
                    return False
                if candidate is not rec:
                    for field in type(rec).model_fields:
                        setattr(rec, field, copy.deepcopy(getattr(candidate, field)))
                rec.laplace["attempts"] = attempts
                return True
        if (quest.get('type') == 'friendship' or (enemy_region == 'JP' and entry.get('event_id') == 80639)) and extended_candidates:
            turn_limit = 9
            if len(quest['stages']) == 1:
                enemies = quest['stages'][0]['enemies']
                if (not extended_candidates[0].laplace.get('defeat_npc_id') and len(enemies) > 27
                        and all(e['deck'] == 'enemy' for e in enemies)):
                    turn_limit = (len(enemies) + 2) // 3
            log(f'[延长回合] 三回合方案均未通过，开始验证 {turn_limit} 回合内的方案。')
            for candidate in sorted(extended_candidates, key=lambda c: len(c.laplace['steps']), reverse=True):
                if cancel_event is not None and cancel_event.is_set():
                    break
                if check(candidate, turn_limit):
                    if candidate is not rec:
                        for field in type(rec).model_fields:
                            setattr(rec, field, copy.deepcopy(getattr(candidate, field)))
                    rec.laplace['attempts'] = attempts
                    return True
        cancelled = cancel_event is not None and cancel_event.is_set()
        message = (f"已试算 {len(attempts)} 组打手与礼装，均未通过；最后原因：{attempts[-1]['message']}"
                   if attempts else "没有可校验的编队方案")
        rec.laplace.update(status="cancelled" if cancelled else "failed", passed=False,
                           message="计算已取消" if cancelled else message)
        rec.laplace["attempts"] = attempts
        return False

    def _validate_one(self, rec, parser, cancel_event=None, log=None, *, turn_limit=3, prove_gauge_followups=False):
        log = log or (lambda message: None)
        rec.laplace = {"status": "running", "passed": False, "message": "正在进行 Laplace 战斗校验"}
        try:
            if not self.status()["available"]:
                raise LaplaceError(self.status()["message"])
            while not self._lock.acquire(timeout=0.1):
                if cancel_event is not None and cancel_event.is_set():
                    raise LaplaceError("计算已取消")
            try:
                original_signature = recommendation_signature(rec, parser)
                payload, metadata = self._prepare(rec, parser, cancel_event)
                if prove_gauge_followups:
                    payload['request']['prove_gauge_followups'] = True
                    metadata['assumptions'].append('宝具伤害与充能按不计普通卡收益验证；换血条时根据实际打出的两张卡色核对追击结算。')
                if turn_limit > 3:
                    exact_lobo_batches = ((metadata['quest_id'], metadata['phase'], turn_limit) == (911100501, 2, 4)
                                          and 'reinforcement_batches' in metadata)
                    exact_nightingale = (rec.strategy.id == 'nightingale_mixed_shift' and turn_limit == 4
                                         and (metadata['quest_id'], metadata['phase']) == (91701402, 1))
                    if 'reaction_skills' in payload['request'] and not (exact_lobo_batches or exact_nightingale):
                        raise LaplaceError('本关仅验证逐批清场或逐条击破，延长战斗须另行核对敌方行动')
                    if 'break_stun_turn' in metadata:
                        raise LaplaceError('延长回合未验证阿周那第二次破条时的眩晕时机')
                    payload['request']['turn_limit'] = metadata['turn_limit'] = turn_limit
                manifest = json.loads((self.runtime / "manifest.json").read_text(encoding="utf-8"))
                key = _digest({"payload": payload, "engine": manifest, "account": original_signature})
                result = copy.deepcopy(self._cache.get(key))
                if result is None:
                    log(f"[Laplace] 正在按最低伤害浮动校验【{rec.quest_name}】的逐波方案…")
                    for attempt in range(4):
                        result = self._run_worker(payload, cancel_event)
                        missing = result.get("missing_data", [])
                        if not missing:
                            break
                        if attempt == 3:
                            raise LaplaceError("公开技能依赖仍不完整，停止校验")
                        for url in sorted(set(missing)):
                            match = re.fullmatch(r"https://api\.atlasacademy\.io/nice/(JP|CN)/(skill|function|common-release)/(\d+)", url)
                            if not match:
                                raise LaplaceError(f"不支持的模拟数据依赖：{url}")
                            region, kind, identity = match.groups()
                            if kind == "skill":
                                payload["data"]["base_skills"].append(self.data.get(region, kind, int(identity)))
                            elif kind == "function":
                                payload["data"]["base_functions"].append(self.data.get(region, kind, int(identity)))
                            else:
                                from src.strategy.battle_ai_data import BattleAIData
                                releases = BattleAIData(self.data, region).get(kind, int(identity))
                                payload["data"].setdefault("common_releases", {})[f"{region}/{identity}"] = releases
                                records = payload["data"].setdefault("release_quest_records", {})
                                for release in releases:
                                    if release["condType"] in ("questClear", "questClearPhase"):
                                        quest_id = release["condId"]
                                        record = parser.quest_records.get(quest_id)
                                        if record is None and not parser.quest_records_complete:
                                            raise LaplaceError(f"缺少解锁条件所需的任务记录：{quest_id}")
                                        records[str(quest_id)] = record or {}
                    if result.get("success"):
                        if len(self._cache) >= 16:
                            self._cache.pop(next(iter(self._cache)))
                        self._cache[key] = copy.deepcopy(result)
                if cancel_event is not None and cancel_event.is_set():
                    raise LaplaceError("计算已取消")
                if not result.get("success"):
                    raise LaplaceError(result.get("message", "Laplace 计算失败"))
                if recommendation_signature(rec, parser) != original_signature:
                    raise LaplaceError("计算期间账号练度或方案已变化，请重新计算")
                validation = result.get("validation", {})
                steps = validation.get("steps", [])
                if payload['request'].get('lobo_break_gandr') and validation.get('success'):
                    from src.strategy.lobo_interlude import verify
                    verify(steps,validation['reaction_trace'])
                if metadata['quest_id'] == 91600701 and validation.get('success'):
                    verify_jekyll_first_turn(steps)
                if 'enemy_forms' in metadata and validation.get('success'):
                    verify_yan_qing_forms(steps,metadata['enemy_forms'])
                if metadata['quest_id']==91602102 and validation.get('success'):
                    verify_shuten_friend(metadata['phase'],payload['request']['team'],steps,validation['reaction_trace'])
                if metadata['quest_id'] == 91603602 and validation.get('success'):
                    from src.strategy.inheritance import verify_opening
                    verify_opening(payload['data'], payload['request']['team'], validation['reaction_trace'])
                if metadata['quest_id'] == 91603701 and validation.get('success'):
                    from src.strategy.kama_interlude import verify_effects
                    verify_effects(payload['data']['quest'], payload['request']['team'], steps, validation['reaction_trace'])
                if metadata['quest_id'] == 91600502 and metadata['phase'] in (2, 3) and validation.get('success'):
                    verify_jack_dream_opening(metadata['phase'], steps)
                if metadata['quest_id'] == 91503901 and validation.get('success'):
                    verify_skadi_field_trace(metadata['phase'], validation.get('reaction_trace'))
                if (metadata['quest_id'], metadata['phase']) == (91600802, 4) and validation.get('success'):
                    verify_cleopatra_field_trace(steps, validation.get('reaction_trace'))
                if (metadata['quest_id'], metadata['phase']) == (912500602, 2) and validation.get('success'):
                    from src.strategy.van_gogh_interlude import verify
                    verify(payload, steps, validation['reaction_trace'])
                elif (metadata['quest_id'], metadata['phase']) == (912500602, 4) and validation.get('success'):
                    from src.strategy import van_gogh_p4
                    van_gogh_p4.verify(payload, result)
                elif (metadata['quest_id'], metadata['phase']) == (91701402, 1) and validation.get('success'):
                    from src.strategy.nightingale_interlude import verify
                    metadata['mixed_gauge_turns'] = verify(steps, metadata['mixed_gauge_turns'], validation['reaction_trace'])
                elif metadata['quest_id'] == 91702302 and 'mixed_gauge_turns' in metadata and validation.get('success'):
                    from src.strategy.raikou_second_interlude import verify
                    verify(steps, metadata['mixed_gauge_turns'], validation['reaction_trace'])
                elif metadata['quest_id'] == 91702002 and 'mixed_gauge_turns' in metadata and validation.get('success'):
                    from src.strategy.beowulf_second_interlude import verify
                    verify(steps, metadata['mixed_gauge_turns'])
                elif 'mixed_gauge_turns' in metadata and validation.get('success'):
                    verify_danzo_shift(steps,metadata['mixed_gauge_turns'],validation['reaction_trace'])
                if (prove_gauge_followups and validation.get('success') and
                        (len(steps) != 2 or not steps[1].get('opening_hp_by_card_colors'))):
                    raise LaplaceError('模拟内核未返回追击指令卡对应的破条血量')
                if 'random_field_skill' in payload['request'] and validation.get('success'):
                    if 'field_target_cases' not in validation:
                        raise LaplaceError('模拟内核未验证场地技能的随机目标')
                    metadata['field_target_cases'] = validation['field_target_cases']
                passed = (validation.get("success") is True and not validation.get("battle_errors")
                          and (1 <= len(steps) <= turn_limit and all(s['turn'] == i for i,s in enumerate(steps,1))
                               if turn_limit > 3 else 1 <= len(steps) <= 3 if metadata.get('reinforcement') else
                               len(steps) == len(metadata.get("mixed_gauge_turns",
                                   metadata.get("gauge_schedule", metadata.get("gauge_hp", metadata["waves"])))))
                          and all((turn_limit == 9 and s.get('attack_mode') == 'charge_wait' and s.get('enemies')) or
                                  (s.get("damage") or (s.get("instant_death_clear") is True and s.get("cleared") is True and s.get("enemies"))) and (
                              (s.get("attack_mode", "np") == "np" and s.get("np_before_attack", 0) >= 100)
                              or (s.get("attack_mode") == "facecards" and s.get("facecard_proof", {}).get("all_triples") is True))
                                  for s in steps))
                compiled = result.get("compiled_strategy")
                if passed and 'reinforcement_batches' in metadata:
                    from src.strategy.interlude import cleared_reinforcement_batches
                    passed = cleared_reinforcement_batches(steps, metadata['reinforcement_batches'])
                    if passed and (metadata['quest_id'], metadata['phase']) == (911100501,2):
                        applied = [(e['wave'],e['turn'],e['timing'],e['node'],e['skill_id'])
                                   for e in validation['reaction_trace'] if e['type']=='skill' and e['activated']]
                        if applied != [(1,0,'field:waveStart','802180:1',962468)]:
                            raise LaplaceError('黑狼第二阶段未核实首波恰有一次场地降防')
                if turn_limit > 9:
                    # 长增援战只放行逐批清场的方案，不能依赖未验证的敌方行动来等待技能冷却。
                    passed = passed and len(steps) == turn_limit and all(
                        step.get('reinforcements_arrived') is True for step in steps[:-1])
                if 'defeat_npc_id' in metadata:
                    passed = passed and steps[-1].get('defeated_npc_id') == metadata['defeat_npc_id']
                if 'mixed_boss_hp' in metadata:
                    first, last = metadata['mixed_boss_hp']
                    passed = (passed and [s.get('np_servant') for s in steps] == [3,1,1]
                              and [len(s['enemies']) for s in steps] == [3,3,2]
                              and steps[0]['enemies'][0]['hp'] == first
                              and 0 < steps[1]['enemies'][0]['hp'] < first
                              and steps[2]['enemies'][0]['hp'] == last)
                if not passed or not compiled:
                    rec.laplace = {**metadata, "status": "failed", "passed": False,
                                   "engine": "Chaldea Laplace", "message": validation.get("stop_reason", "战斗计算未通过"),
                                   "steps": steps}
                    log("[Laplace 未通过] " + rec.laplace["message"])
                    return False
                rec.strategy = TeamStrategy(**compiled)
                if rec.battle_mode == "rotation":
                    normal = sum(s.get("attack_mode") == "facecards" for s in steps)
                    casts = [t.np_servant for t in rec.strategy.turns.values() if t.attack_mode == 'np']
                    if casts:
                        cores = len(set(casts))
                        label = '单发宝具' if len(casts) == 1 else ('单核宝具连发' if cores == 1 else f'{cores} 名打手轮换宝具')
                        rec.direction_name = f'普攻＋{label}' if normal else label
                    else:
                        rec.direction_name = '技能普攻清场'
                    rec.strategy.name = rec.direction_name
                    rec.direction_reason = "按各波次真实 HP 与职阶试算；每回合指定打手，普攻不依赖暴击与特定发牌。"
                elif 'npc_support' in metadata:
                    cast_count = sum(turn.attack_mode == 'np' for turn in rec.strategy.turns.values())
                    rec.direction_name = f'{rec.slot1_dps} · {len(steps)} 回合 {cast_count} 次宝具'
                    rec.strategy.name = rec.direction_name
                    rec.direction_reason = f'前排为{rec.slot1_dps}、{rec.slot2_support}及限定客将{metadata["npc_support"]["name"]}，逐回合校验伤害与 NP。'
                if 'reinforcement_batches' in metadata:
                    if metadata['quest_id'] == 912500602 and metadata['phase'] in (1, 3):
                        rec.direction_name = f'{rec.slot1_dps} · 同波两批宝具清场'
                    else:
                        rec.direction_name = f'{rec.slot1_dps}、{rec.slot2_support}四回合轮换宝具'
                    rec.strategy.name = rec.direction_name
                    metadata['assumptions'].append('每回合需单发宝具清空当前批次，出手前核对波次、回合和全部敌方血条。')
                elif turn_limit > 3:
                    rec.direction_name = f'{rec.slot1_dps} · {len(steps)} 回合方案'
                    rec.strategy.name = rec.direction_name
                    assumptions = metadata['assumptions']
                    assumptions.append('等待冷却时按普攻零伤害、零指令卡回收计算，实机按当前波次、回合与宝具槽核验。')
                rec.waves = metadata["waves"]
                if 'opening_shot_damage' in metadata:
                    steps[0] = {**steps[0], 'opening_shot_damage': metadata['opening_shot_damage']}
                rec.direction_reason = rec.direction_reason.replace(rec.enemy_class_cn, metadata["enemy_class_cn"])
                rec.enemy_class_cn = metadata["enemy_class_cn"]
                rec.mystic_code = (f"迦勒底战斗服 Lv{metadata['required_mystic_code_level']}"
                                   if metadata["required_mystic_code_id"] else "不使用御主技能")
                manager = BattlePlanManager()
                rec.turn_descriptions = {t: manager.format_turn_instructions(rec.strategy, t) for t in rec.strategy.turns}
                rec.laplace = {**metadata, "status": "passed", "passed": True, "engine": "Chaldea Laplace",
                               "message": f"最低伤害浮动下 {len(steps)}T 模拟通关；已采用校验后的技能顺序",
                               "steps": steps, "random": 0.9, "engine_revision": manifest.get("revision", ""),
                               "signature": recommendation_signature(rec, parser)}
                log("[Laplace 通过] " + rec.laplace["message"])
                return True
            finally:
                self._lock.release()
        except Exception as error:
            rec.laplace = {"status": "cancelled" if cancel_event is not None and cancel_event.is_set() else "error",
                           "passed": False, "engine": "Chaldea Laplace", "message": str(error)}
            log("[Laplace 停止] " + str(error))
            return False
