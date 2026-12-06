"""迦摩幕间每阶段使用不同外观的客将；战斗中所有杀阶迦摩均享有场地增益。"""

from collections import Counter


FIELDS = {1: (803305, 964705, 800217, 2), 2: (803315, 964706, 800216, 0),
          3: (803325, 964707, 800218, 3)}
BOSSES = [(803475, 964731, 800926, 148), (803495, 964732, 800928, 127),
          (803515, 964733, 800930, 118)]
TRIGGERED_SKILLS = {1: (964744,964724,964726), 2: (964744,964728,964730), 3: (964744,964708)}


def final_candidate(base, parser, quest, npc):
    from src.strategy.auto_team_builder import AutoTeamBuilder
    from src.strategy.battle_plans import MasterSkillAction, SkillAction, TeamStrategy, TurnDirective
    cores = (1100900, 504500, 304400)
    if any(sid not in parser.servants or parser.servants[sid].in_storage for sid in cores):
        return []
    equips = sorted(parser.craft_essences.values(), key=lambda ce:(ce.initial_np,ce.lv), reverse=True)
    if len(equips)<2 or equips[0].initial_np<80 or equips[1].initial_np<70:
        return []
    ishtar, castoria, yu = cores
    classes = Counter(e['svt']['className'] for s in quest['stages'] for e in s['enemies'])
    rec = AutoTeamBuilder(parser).recommend_for_quest(quest_id=base.target_quest_id,
            enemy_classes=classes,dps_id=ishtar,ce_id=equips[0].ce_id)
    rec.battle_mode = 'rotation'
    rec.direction_name = '太空伊什塔尔两连发，雏罂收尾'
    rec.slot2_support = '阿尔托莉雅·Caster'
    rec.slot3_friend_support = npc['svt']['name']
    rec.slot4_backline_support = parser.servants[yu].name
    rec.party_servant_ids = {1:ishtar, 2:castoria, 3:npc['svt']['id'], 4:yu}
    rec.party_ce_details = {1:rec.slot1_ce_detail,4:{**equips[1].model_dump(),'is_owned':True,
                                                    'effect_summary':equips[1].effect_summary()}}
    def skill(slot, num, target=None):
        return SkillAction(servant=slot,skill=num,target=target)
    rec.strategy = TeamStrategy(id='kama_double_core',name=rec.direction_name,
            match_servants=[rec.slot1_dps,rec.slot2_support],mystic_code_id=20,turns={
        1:TurnDirective(np_servant=1,skills=[skill(2,2,1),skill(2,3,1),skill(1,1)]),
        2:TurnDirective(np_servant=1,skills=[skill(2,1),skill(1,3)],master_skills=[
            MasterSkillAction(skill=3,swap=[3,4]),MasterSkillAction(skill=1)]),
        3:TurnDirective(np_servant=4,skills=[skill(4,2,4),skill(4,3)]),
    })
    return [rec]


def reaction_skills(quest, npc):
    field, skill, follower, ascension = FIELDS[quest['phase']]
    expected_fields = [[field], [], []] if quest['phase'] == 3 else [[field]]
    if (npc['svt']['id'] != 603700 or npc['npcSvtFollowerId'] != follower or npc['limit']['limitCount'] != ascension
            or [[f['id'] for f in stage['fieldAis']] for stage in quest['stages']] != expected_fields):
        raise ValueError('迦摩幕间的客将形态、固定位置或场地已变化')
    if quest['phase'] != 3:
        return [skill]
    for stage, (node, _, boss, _) in zip(quest['stages'], BOSSES):
        if not any(e['npcId'] == boss and e['ai']['aiId'] == node for e in stage['enemies']):
            raise ValueError('迦摩幕间各波敌方开场技的施加者不符')
    return [skill, *(s for _, s, _, _ in BOSSES)]


def verify_effects(quest, team, steps, trace, *, opening_only=False):
    from src.strategy.laplace import LaplaceError
    phase = quest['phase']
    field, skill, _, _ = FIELDS[phase]
    # Wave-start triggers run before the new turn counter increments.
    events = [(1, field, skill, None, None)]
    if phase == 3:
        events.extend((w, node, enemy_skill, boss, debuff)
                      for w,(node,enemy_skill,boss,debuff) in enumerate(BOSSES,1) if not opening_only or w == 1)
    tracked = {skill,*(s for _,s,_,_ in BOSSES)}
    effects = [e for e in trace if e['type'] == 'kama_effect']
    casts = [e for e in trace if e['type'] == 'skill' and e['skill_id'] in tracked]
    wanted = [s for _,_,s,_,_ in events]
    if ([e['skill_id'] for e in effects] != wanted or [e['skill_id'] for e in casts] != wanted
            or not all(e['activated'] for e in casts)):
        raise LaplaceError('迦摩场地或敌方每波技能缺失、重复或顺序错误')
    players = {('player',p['party_slot']): p['svt_id'] for p in team}
    if not any(slot <= 3 and sid == 603700 for (_,slot),sid in players.items()):
        raise LaplaceError('迦摩未首发')
    for event,cast,(wave,node,skill_id,boss,debuff) in zip(effects,casts,events):
        enemies = quest['stages'][wave-1]['enemies']
        roster = {**players, **{('enemy',e['deckId']):e['svt']['id'] for e in enemies}}
        subjects = event['participants']
        if (len(subjects) != len(roster) or {(p['side'],p['slot']):p['svt_id'] for p in subjects} != roster):
            raise LaplaceError('迦摩场地或波次效果的参与者不完整')
        timing = 'wave_start' if boss else 'field:waveStart'
        turn = next(s['turn'] for s in steps if s['wave']==wave)-1
        if any((e['wave'],e['turn'],e['timing'],e['node']) != (wave,turn,timing,f'{node}:1') for e in (cast,event)):
            raise LaplaceError('迦摩场地或敌方效果的波次或施放时机错误')
        boss_slot = next(e['deckId'] for e in enemies if e['npcId']==boss) if boss else None
        if (event['source_npc'],event['source_slot']) != (boss,boss_slot):
            raise LaplaceError('迦摩幕间效果的实际施加者错误')
        buffs = [(debuff,100,3,-1)] if boss else [(2996,964744,-1,-1),(140,300,-1,-1)]
        if skill_id == 964707:
            buffs.append((2991,964708,-1,-1))
        for p in subjects:
            affected = p['side']=='player' and (boss is not None or p['svt_id']==603700)
            if Counter(map(tuple,p['buffs'])) != Counter(buffs if affected else []):
                raise LaplaceError('迦摩幕间的实际受益人、弱化对象、效果值或持续时间错误')
    if not opening_only:
        verify_triggers(quest, trace)


def verify_triggers(quest, trace):
    from src.strategy.laplace import LaplaceError
    phase = quest['phase']
    deaths = [e for e in trace if e['type'] == 'kama_defeat']
    expected_enemies = Counter((s['wave'],e['deckId'],e['npcId']) for s in quest['stages'] for e in s['enemies'])
    if Counter((d['wave'],d['slot'],d['npc']) for d in deaths) != expected_enemies:
        raise LaplaceError('迦摩幕间未逐一确认全部敌人的实际退场')
    cooldowns = Counter((e['turn'],slot) for e in trace if e['type']=='kama_end_turn' for slot in e['slots'])
    stars = Counter((d['turn'],d['killer_slot'],d['npc']) for d in deaths if phase==3 and d['killer_id']==603700)
    death_skills = {800922:964724,800923:964726,800924:964728,800925:964730}
    death_effects = Counter((d['turn'],d['slot'],death_skills[d['npc']]) for d in deaths if phase in (1,2))
    remaining = {e['deckId'] for e in quest['stages'][0]['enemies']}
    for e in (e for e in trace if e['type']=='kama_trigger'):
        sid, turn, slot = e['skill_id'], e['turn'], e['actor_slot']
        if sid == 964744:
            if (e['trigger']!='functionSelfturnend' or e['actor_id']!=603700 or
                    e['cd_after'] != [max(0,cd-1) for cd in e['cd_before']]):
                raise LaplaceError('迦摩的回合结束技能冷却未按实值减少1')
            cooldowns[turn,slot] -= 1
        elif sid == 964708:
            if (e['trigger']!='functionDeadattack' or e['actor_id']!=603700 or
                    e['stars_after'] != min(e['star_limit'],e['stars_before']+20)):
                raise LaplaceError('迦摩的亲手击杀与暴击星增加20不符')
            stars[turn,slot,e['opponent_npc']] -= 1
        else:
            if e['trigger']!='functionDead' or death_skills[e['actor_npc']]!=sid:
                raise LaplaceError('恐怖分子的退场被动施加者不符')
            death_effects[turn,slot,sid] -= 1
            debuffs = [(148,300,-1,-1)] if phase==1 else [(127,100,-1,-1),(148,200,-1,-1)]
            enemy_slots = [a['slot'] for a in e['actors'] if a['side']=='enemy']
            if sorted(enemy_slots) != sorted(remaining):
                raise LaplaceError('恐怖分子退场时未核对全部在场与后备槽位')
            remaining.remove(slot)
            # ptFull includes reserves. The kernel excludes dead targets from status application.
            for a in e['actors']:
                eligible = a['side']=='enemy' and a['hp']>0
                if Counter(map(tuple,a['buffs'])) != Counter(debuffs if eligible else []):
                    raise LaplaceError('恐怖分子退场被动作用对象或攻防降幅不符')
    if any(cooldowns.values()) or any(stars.values()) or any(death_effects.values()):
        raise LaplaceError('迦摩的回合结束、击杀或敌人退场被动发动次数不符')
