"""Bounded low-HP candidates. Charge estimates only rank; Laplace must prove every candidate."""
from itertools import permutations

from src.strategy.auto_team_builder import AutoTeamBuilder, SERVANT_TACTICAL_DB
from src.strategy.battle_plans import TeamStrategy, TurnDirective, SkillAction


def taigong_arts_candidates(base, parser, quest, npc):
    """太公望先清第一批骷髅，太空伊什塔尔持无敌贯通礼装连发两次。"""
    from collections import Counter
    from src.strategy.battle_plans import MasterSkillAction
    core, oberon, caster, ce_id = 1100900, 2800100, 504500, 9401680
    if (npc['svt']['id'] != 404300 or ce_id not in parser.craft_essences
            or any(s not in parser.servants or parser.servants[s].in_storage for s in (core, oberon, caster))):
        return []
    classes = Counter(e['svt']['className'] for e in quest['stages'][0]['enemies'] if e['deck'] == 'enemy')
    rec = AutoTeamBuilder(parser).recommend_for_quest(quest_id=base.target_quest_id, enemy_classes=dict(classes),
                                                     dps_id=core, ce_id=ce_id)
    rec.battle_mode = 'rotation'
    rec.party_servant_ids = {1:core, 2:oberon, 3:404300, 4:caster}
    rec.slot2_support, rec.slot3_friend_support, rec.slot4_backline_support = '奥伯龙', npc['svt']['name'], '阿尔托莉雅·Caster'
    rec.party_ce_details = {1:rec.slot1_ce_detail}
    def skills(pairs):
        return [SkillAction(servant=i, skill=k, target=1) for i,k in pairs]
    rec.strategy = TeamStrategy(id='taigong_arts', name='太公望与太空伊什塔尔宝具轮换', mystic_code_id=20,
        match_servants=[rec.slot1_dps,rec.slot2_support], turns={
            1:TurnDirective(np_servant=3, skills=skills([(1,1),(3,1),(3,2),(3,3),(2,1)])),
            2:TurnDirective(np_servant=1, skills=skills([(4,1),(4,3),(1,3)]),
                            master_skills=[MasterSkillAction(skill=3,swap=[3,4])]),
            3:TurnDirective(np_servant=1, skills=skills([(4,2),(2,2),(2,3)]),
                            master_skills=[MasterSkillAction(skill=1)])})
    return [rec]


def taigong_final_candidates(base, parser, npc):
    """术阶斯卡蒂辅助客将先破条，再由河上彦斋与奥伯龙收尾。"""
    from src.strategy.battle_plans import MasterSkillAction
    core, skadi, oberon, black_grail = 605100, 503900, 2800100, 9400480
    if black_grail not in parser.craft_essences or any(
            sid not in parser.servants or parser.servants[sid].in_storage for sid in (core, skadi, oberon)):
        return []
    rec = AutoTeamBuilder(parser).recommend_for_quest(
        quest_id=base.target_quest_id, enemy_classes={'berserker': 2}, dps_id=core, ce_id=black_grail)
    rec.battle_mode = 'rotation'
    rec.party_servant_ids = {1: core, 2: skadi, 3: npc['svt']['id'], 4: oberon}
    rec.slot2_support = parser.servants[skadi].name
    rec.slot3_friend_support = npc['svt']['name']
    rec.slot4_backline_support = parser.servants[oberon].name
    rec.party_ce_details = {1: rec.slot1_ce_detail}
    def cast(slot, target):
        return [SkillAction(servant=slot, skill=i, target=target) for i in (1, 2, 3)]
    rec.strategy = TeamStrategy(id='taigong_guest_opens', name='太公望先破条，河上彦斋收尾',
        mystic_code_id=20, match_servants=[rec.slot1_dps,rec.slot2_support], turns={
            1: TurnDirective(np_servant=3, skills=cast(3,3) + cast(2,3),
                             master_skills=[MasterSkillAction(skill=1)]),
            2: TurnDirective(np_servant=1, skills=cast(1,1) + cast(4,1),
                             master_skills=[MasterSkillAction(skill=3, swap=[2,4])])})
    return [rec]


def nikitich_dragon_loop_candidates(base, parser, phase, npc):
    """借尼基季奇的全队对龙特攻，用同一名克制打手连续打穿两条血。"""
    from src.strategy.battle_plans import MasterSkillAction

    caster, koyan, oberon = 504500, 604200, 2800100
    if phase == 3:
        attacker_class = 'Saber'
        # 兰斯洛特宝具无视第二条血的防御提升，莫德雷德可用自充和奥伯龙连发。
        attackers = [(102000, 'Arts', (1,)), (100900, 'Buster', (1,))]
    else:
        attacker_class = 'Assassin'
        attackers = [(602900, 'Arts', (1, 2, 3)), (605100, 'Buster', (1, 2))]
    starts = [ce for ce in parser.craft_essences.values() if ce.initial_np >= 50]
    if not starts:
        return []
    plans = []
    for attacker, color, opening_skills in attackers:
        support = caster if color == 'Arts' else koyan
        if any(sid not in parser.servants or parser.servants[sid].in_storage
               for sid in (attacker, support, oberon)):
            continue
        ce = max(starts, key=lambda c: (c.np_damage_up + (c.card_buff_rate if c.card_buff_color in (color, 'All') else 0), c.lv))
        rec = base.model_copy(deep=True)
        rec.battle_mode = 'loop'
        rec.party_servant_ids = {1: attacker, 2: support, 3: npc['svt']['id'], 4: oberon}
        rec.slot1_svt_id, rec.slot1_dps = attacker, parser.servants[attacker].name
        rec.slot1_class, rec.slot1_affinity = attacker_class, 2
        rec.slot2_support, rec.slot3_friend_support = parser.servants[support].name, npc['svt']['name']
        rec.slot4_backline_support = parser.servants[oberon].name
        rec.slot1_ce = ce.name
        rec.slot1_ce_detail = {**ce.model_dump(), 'is_owned': True, 'effect_summary': ce.effect_summary()}
        rec.party_ce_details = {1: rec.slot1_ce_detail}
        rec.direction, rec.direction_name = color, f'{rec.slot1_dps}对龙宝具二连发'
        rec.direction_reason = '尼基季奇先给全队对龙特攻，破条后换奥伯龙给打手补充 NP 和宝具威力。'
        # 兰斯洛特自充 30%，首回合用术呆单充可同时提高回收；千代女首回合需要群充。
        opening_charge = 2 if attacker == 102000 else 1
        first = [(3, 3), (2, opening_charge), (2, 3)] + [(1, skill) for skill in opening_skills]
        closing_charge = (2, 3 - opening_charge) if color == 'Arts' else (1, 3)
        second = [closing_charge, (4, 1), (4, 2), (4, 3)]
        rec.strategy = TeamStrategy(
            id='nikitich_dragon_loop', name=rec.direction_name, match_servants=[rec.slot1_dps, rec.slot2_support],
            mystic_code_id=20, turns={
                1: TurnDirective(skills=[SkillAction(servant=i, skill=k, target=1) for i, k in first],
                                 master_skills=[MasterSkillAction(skill=1)]),
                2: TurnDirective(skills=[SkillAction(servant=i, skill=k, target=1) for i, k in second],
                                 master_skills=[MasterSkillAction(skill=3, swap=[3, 4])]),
            })
        plans.append(rec)
    return plans


def constantine_barrier_candidates(base, parser):
    """地球姬用满充和换人两连发，两骑阶/术阶首领由提亚马特克制收尾。"""
    from src.strategy.battle_plans import MasterSkillAction

    tiamat, earth, koyan, oberon = 1001600, 2300500, 604200, 2800100
    if any(sid not in parser.servants or parser.servants[sid].in_storage for sid in (tiamat, earth, oberon)):
        return []
    grail_id = 9400480
    openers = [ce for ce in parser.craft_essences.values() if ce.ce_id != grail_id and ce.np_damage_up > 0]
    if grail_id not in parser.craft_essences or not openers:
        return []
    grail = parser.craft_essences[grail_id]
    opener = max(openers, key=lambda ce: (ce.np_damage_up, ce.lv))
    rec = base.model_copy(deep=True)
    rec.battle_mode = 'rotation'
    rec.party_servant_ids = {1: tiamat, 2: earth, 3: koyan, 4: oberon}
    rec.slot1_svt_id, rec.slot1_dps = tiamat, parser.servants[tiamat].name
    rec.slot1_class, rec.slot1_affinity = 'Alterego', 1.5
    rec.slot2_support, rec.slot3_friend_support = parser.servants[earth].name, '助战 光之高扬斯卡娅'
    rec.slot4_backline_support = parser.servants[oberon].name
    rec.party_ce_details = {i: {**ce.model_dump(), 'is_owned': True, 'effect_summary': ce.effect_summary()}
                            for i, ce in ((1, grail), (2, opener))}
    rec.slot1_ce_detail, rec.slot1_ce, rec.slot2_ce = rec.party_ce_details[1], grail.name, opener.name
    rec.direction, rec.direction_name = 'Buster', '地球姬宝具两连发、提亚马特击破第三防壁'
    rec.direction_reason = '光之高扬斯卡娅提前给提亚马特增伤，留充能给地球姬打第二道防壁。'
    def turn(attacker, actions, master=()):
        return TurnDirective(np_servant=attacker, master_skills=list(master),
                             skills=[SkillAction(servant=i, skill=k, target=t) for i, k, t in actions])
    rec.strategy = TeamStrategy(id='constantine_barriers', name=rec.direction_name,
        match_servants=[rec.slot1_dps, rec.slot2_support], mystic_code_id=20, turns={
            1: turn(2, [(2,1,2), (2,2,2), (3,2,1), (3,3,1)]),
            2: turn(2, [(3,1,2), (4,1,2), (4,2,2)], [MasterSkillAction(skill=3, swap=[3,4])]),
            3: turn(1, [(2,3,1), (1,1,1), (1,2,1), (1,3,1), (4,3,1)], [MasterSkillAction(skill=1)]),
        })
    return [rec]


def four_batch_candidates(base, parser, quest):
    """首尾由爆发打手负责，中间两批优先用蓝卡回收，也可用地球姬满充连发。"""
    from src.strategy.battle_plans import MasterSkillAction
    from src.strategy.interlude import reinforcement_batches
    from collections import Counter

    batches = reinforcement_batches(quest)
    if len(batches) != 4:
        return []
    openers = [ce for ce in parser.craft_essences.values() if ce.initial_np >= 80]
    if not openers:
        return []
    opener = max(openers, key=lambda ce: (ce.np_damage_up, ce.lv))
    damage_ces = [ce for ce in parser.craft_essences.values() if ce.ce_id != opener.ce_id and ce.np_damage_up > 0]
    if not damage_ces:
        return []
    damage_ce = max(damage_ces, key=lambda ce: (ce.np_damage_up, ce.lv))
    oberon = 2800100
    classes = Counter(enemy['svt']['className'] for stage in quest['stages'] for enemy in stage['enemies'])
    swap = MasterSkillAction(skill=3, swap=[3,4])
    attack = MasterSkillAction(skill=1)

    def turn(slot, actions, *master):
        return TurnDirective(np_servant=slot, master_skills=list(master),
                             skills=[SkillAction(servant=i, skill=k, target=t) for i,k,t in actions])

    plans = [
        (1001600, 403500, 504500, '阿尔托莉雅·Caster', 'Arts', '骑阶达·芬奇两连发', [
            turn(1, [(1,1,1),(1,2,1),(1,3,1),(3,1,1),(2,3,2)]),
            turn(2, [(2,1,2),(2,2,2),(3,3,2)]),
            turn(2, [(3,2,2),(4,1,1),(1,3,1)], swap),
            turn(1, [(4,2,1),(4,3,1)], attack),
        ]),
        (202000, 2300500, 604200, '光之高扬斯卡娅', 'Buster', '地球姬两连发', [
            turn(1, [(2,1,2),(3,3,1),(3,1,1),(1,1,1),(1,2,1)]),
            turn(2, [(3,2,2),(4,1,2)], swap),
            turn(2, [(2,2,2),(2,3,2),(1,3,1)]),
            turn(1, [(4,2,1),(4,3,1)], attack),
        ]),
    ]
    if (quest.get('id'), quest.get('phase')) == (91602701, 4):
        # 骑阶达芬奇打杀阶只有半伤；同一套首尾爆发可改用太空伊什塔尔回收中间两批。
        plans.insert(0, (1001600, 1100900, 504500, '阿尔托莉雅·Caster', 'Arts', '太空伊什塔尔两连发', [
            turn(1, [(1,1,1),(1,2,1),(1,3,1),(2,1,2)]),
            turn(2, [(3,1,2),(3,3,2)]),
            turn(2, [(3,2,1),(2,3,2),(4,1,1),(1,3,1)], swap),
            turn(1, [(4,2,1),(4,3,1)], attack),
        ]))
    candidates = []
    for main, second, friend, friend_name, color, label, turns in plans:
        if any(sid not in parser.servants or parser.servants[sid].in_storage for sid in (main, second, oberon)):
            continue
        rec = base.model_copy(deep=True)
        rec.battle_mode = 'rotation'
        rec.party_servant_ids = {1:main, 2:second, 3:friend, 4:oberon}
        rec.slot1_svt_id, rec.slot1_dps = main, parser.servants[main].name
        rec.slot1_class = 'Alterego' if main == 1001600 else 'Archer'
        rec.slot1_affinity = AutoTeamBuilder.calc_multiclass_affinity(rec.slot1_class, classes)
        rec.slot2_support = parser.servants[second].name
        rec.slot3_friend_support, rec.slot4_backline_support = '助战 ' + friend_name, parser.servants[oberon].name
        main_ce = damage_ce
        if second == 1100900:
            charged = [ce for ce in parser.craft_essences.values() if ce.ce_id != opener.ce_id and ce.initial_np >= 40]
            if not charged:
                continue
            main_ce = max(charged, key=lambda ce: (ce.np_damage_up, ce.lv))
        rec.party_ce_details = {i: {**ce.model_dump(), 'is_owned':True, 'effect_summary':ce.effect_summary()}
                                for i,ce in ((1,main_ce), (2,opener))}
        rec.slot1_ce_detail, rec.slot1_ce, rec.slot2_ce = rec.party_ce_details[1], main_ce.name, opener.name
        rec.direction, rec.direction_name = color, f'{rec.slot1_dps}首尾爆发，{label}'
        rec.strategy = TeamStrategy(id='reinforcement_four_batches', name=rec.direction_name, mystic_code_id=20,
                                    match_servants=[rec.slot1_dps, rec.slot2_support], turns=dict(enumerate(turns, 1)))
        if color == 'Buster':
            # 光狐第二回合换下，退场前可把三回合红魔放交给中间两批的打手。
            middle = rec.model_copy(deep=True)
            first, second_turn = middle.strategy.turns[1], middle.strategy.turns[2]
            buff = next(skill for skill in first.skills if (skill.servant, skill.skill) == (3, 3))
            first.skills.remove(buff)
            buff.target = 2
            second_turn.skills.insert(0, buff)
            middle.direction_name += '（光狐强化地球姬）'
            middle.strategy.name = middle.direction_name
            middle_peak = max(max(batch['hp']) for batch in batches[1:3])
            candidates.extend([middle, rec] if middle_peak > max(batches[0]['hp']) else [rec, middle])
        else:
            candidates.append(rec)
    return candidates


def kintoki_oe_candidates(base, parser, phase, npc):
    """剧情风魔占据助战位，两名自有打手交替开宝具。"""
    from src.strategy.battle_plans import MasterSkillAction

    first = phase == 1
    main, second = (1001600, 202000) if first else (202000, 2300500)
    equipment = (9400340, 9403680) if first else (9404940, 9400340)
    oberon = 2800100
    if (npc['svt']['id'] != 601900 or any(ce not in parser.craft_essences for ce in equipment)
            or any(sid not in parser.servants or parser.servants[sid].in_storage for sid in (main, second, oberon))):
        return []
    rec = base.model_copy(deep=True)
    rec.battle_mode, rec.direction = 'rotation', 'Buster'
    rec.slot1_svt_id, rec.slot1_dps = main, parser.servants[main].name
    rec.slot1_class, rec.slot1_affinity = ('Alterego', 1.5) if first else ('Archer', 1)
    rec.slot2_support, rec.slot3_friend_support = parser.servants[second].name, npc['svt']['name']
    rec.slot4_backline_support = parser.servants[oberon].name
    rec.party_servant_ids = {1: main, 2: second, 3: npc['svt']['id'], 4: oberon}
    ces = [parser.craft_essences[ce] for ce in equipment]
    rec.party_ce_details = {slot: {**ce.model_dump(), 'is_owned': True, 'effect_summary': ce.effect_summary()}
                            for slot, ce in enumerate(ces, 1)}
    rec.slot1_ce_detail, rec.slot1_ce, rec.slot2_ce = rec.party_ce_details[1], ces[0].name, ces[1].name

    def cast(slot, skill, target=None):
        return SkillAction(servant=slot, skill=skill, target=target)

    swap = MasterSkillAction(skill=3, swap=[3, 4])
    attack = MasterSkillAction(skill=1)
    if first:
        rec.direction_name = '提亚马特、伊什塔尔三回合轮换'
        strategy_id = 'kintoki_tiamat_ishtar'
        turns = {
            1: TurnDirective(np_servant=1, skills=[cast(1, 2), cast(1, 3), cast(2, 1), cast(2, 3), cast(4, 1)],
                             master_skills=[swap, attack]),
            2: TurnDirective(np_servant=2, skills=[cast(2, 2)]),
            3: TurnDirective(np_servant=1, skills=[cast(1, 1), cast(1, 3), cast(4, 2, 1), cast(4, 3, 1)]),
        }
    else:
        rec.direction_name = '伊什塔尔、地球姬四批轮换'
        strategy_id = 'reinforcement_four_batches'
        turns = {
            1: TurnDirective(np_servant=1, skills=[cast(1, 2)]),
            2: TurnDirective(np_servant=2, skills=[cast(4, 1)], master_skills=[swap]),
            3: TurnDirective(np_servant=2, skills=[cast(2, 2), cast(2, 3), cast(1, 3)]),
            4: TurnDirective(np_servant=1, skills=[cast(2, 1), cast(4, 2, 1), cast(4, 3, 1), cast(1, 1)],
                             master_skills=[attack]),
        }
    rec.strategy = TeamStrategy(id=strategy_id, name=rec.direction_name, mystic_code_id=20,
                                match_servants=[rec.slot1_dps, rec.slot2_support], turns=turns)
    return [rec]


def skadi_field_candidates(base, parser, phase, npc):
    """首批击破库丘林；第二阶段用单发红卡光炮清掉三名敌人。"""
    from src.strategy.battle_plans import MasterSkillAction

    first = phase == 1
    core, second = (404200, 2300500) if first else (202000, 604200)
    owned_ids = [core, second, 2800100] if first else [core, second]
    if any(sid not in parser.servants or parser.servants[sid].in_storage for sid in owned_ids):
        return []
    ces = list(parser.craft_essences.values())
    damage_ces = [ce for ce in ces if ce.np_damage_up > 0]
    if not damage_ces:
        return []
    damage_ce = max(damage_ces, key=lambda ce: (ce.np_damage_up, ce.lv))
    equipment = {1:damage_ce}
    party = {1:core, 2:second, 3:npc['svt']['id']}
    attack = MasterSkillAction(skill=1)

    def turn(actor, skills, *master):
        return TurnDirective(np_servant=actor, master_skills=list(master),
                             skills=[SkillAction(servant=i, skill=k, target=target) for i,k,target in skills])

    if first:
        openers = [ce for ce in ces if ce.ce_id != damage_ce.ce_id and ce.initial_np >= 80]
        if not openers:
            return []
        equipment[2] = max(openers, key=lambda ce: ce.lv)
        party[4] = 2800100
        # 奥伯龙三技能给已完成任务的哈贝，地球姬依靠初始礼装和自身100%充能清两批增援。
        turns = {1:turn(1, [(1,2,1),(2,1,1),(3,2,1),(3,3,1),(4,1,2),(4,3,1)],
                        MasterSkillAction(skill=3,swap=[3,4]), attack),
                 2:turn(2, []), 3:turn(2, [(2,2,2)])}
        name = '哈贝击破库丘林 · 地球姬清增援'
    else:
        turns = {1:turn(1, [(1,1,1),(1,2,1),(2,3,1),(3,2,1),(3,3,1)], attack)}
        name = '伊什塔尔与术斯卡蒂 · 首回合清敌'
    rec = base.model_copy(deep=True)
    rec.battle_mode, rec.direction, rec.direction_name = 'rotation', SERVANT_TACTICAL_DB[core].card_color, name
    rec.party_servant_ids = party
    rec.slot1_svt_id, rec.slot1_dps, rec.slot1_class = core, parser.servants[core].name, SERVANT_TACTICAL_DB[core].class_name
    rec.slot1_affinity = 2 if first else 1
    rec.slot2_support, rec.slot3_friend_support = parser.servants[second].name, npc['svt']['name']
    rec.slot4_backline_support = parser.servants[2800100].name if first else '任意蹭羁绊从者'
    rec.party_ce_details = {slot:{**ce.model_dump(), 'is_owned':True, 'effect_summary':ce.effect_summary()}
                            for slot, ce in equipment.items()}
    rec.slot1_ce_detail, rec.slot1_ce = rec.party_ce_details[1], damage_ce.name
    rec.slot2_ce = equipment[2].name if first else '自由'
    rec.strategy = TeamStrategy(id='skadi_field', name=name, match_servants=[rec.slot1_dps, rec.slot2_support],
                                mystic_code_id=20, turns=turns)
    return [rec]


def edison_candidates(base, parser, npc):
    """地球姬两次宝具、奥伯龙一次宝具清增援，牛若丸击破爱迪生。"""
    from src.strategy.battle_plans import MasterSkillAction

    rider, moon, oberon = 401400, 2300500, 2800100
    if any(sid not in parser.servants or parser.servants[sid].in_storage for sid in (rider, moon, oberon)):
        return []
    owned = list(parser.craft_essences.values())
    starts = [ce for ce in owned if ce.initial_np + parser.servants[moon].get_append_np_charge() + 20 >= 100]
    if not starts:
        return []
    opener = max(starts, key=lambda ce: ce.lv)
    finisher = max((ce for ce in owned if ce.ce_id != opener.ce_id), key=lambda ce: (ce.np_damage_up, ce.lv), default=None)
    if finisher is None:
        return []
    middle = [ce for ce in owned if ce.ce_id not in (opener.ce_id, finisher.ce_id) and ce.initial_np >= 50]
    if not middle:
        return []
    equipment = {1: finisher, 2: opener, 4: max(middle, key=lambda ce: ce.lv)}
    rec = base.model_copy(deep=True)
    rec.battle_mode = 'rotation'
    rec.party_servant_ids = {1:rider, 2:moon, 3:npc['svt']['id'], 4:oberon}
    rec.slot1_svt_id, rec.slot1_dps, rec.slot1_class = rider, parser.servants[rider].name, 'Rider'
    rec.slot1_affinity = 2
    rec.slot2_support, rec.slot3_friend_support, rec.slot4_backline_support = parser.servants[moon].name, npc['svt']['name'], '奥伯龙'
    rec.party_ce_details = {i:{**ce.model_dump(),'is_owned':True,'effect_summary':ce.effect_summary()} for i,ce in equipment.items()}
    rec.slot1_ce_detail, rec.slot1_ce, rec.slot2_ce = rec.party_ce_details[1], finisher.name, opener.name
    rec.direction, rec.direction_name = 'Quick', '增援战首领击破'
    def directive(attacker, pairs, master=()):
        return TurnDirective(np_servant=attacker, master_skills=list(master),
                             skills=[SkillAction(servant=i, skill=k, target=1) for i,k in pairs])
    rec.strategy = TeamStrategy(id='edison_three_dps', name=rec.direction_name, match_servants=[rec.slot1_dps,rec.slot2_support],
        mystic_code_id=20, turns={
            1: directive(2, [(2,1),(4,1)], [MasterSkillAction(skill=3,swap=[3,4])]),
            2: directive(2, [(2,2),(2,3)]),
            3: directive(4, [(1,2)]),
            4: directive(1, [(1,1),(1,3),(4,2),(4,3)], [MasterSkillAction(skill=1)]),
        })
    return [rec]


def danzo_arts_candidate(base, parser):
    """武藏以三回合无敌贯通处理段藏，黑杯提高关底伤害与前两波过量回收。"""
    musashi = parser.servants.get(703600)
    if musashi is None or musashi.in_storage or 9400480 not in parser.craft_essences:
        return []
    rec = AutoTeamBuilder(parser).recommend_for_quest(quest_id=base.target_quest_id,
        dps_id=703600,ce_id=9400480,enemy_classes={'assassin':6})
    return [rec]


def single_target_buster_candidates(base, parser, quest, data):
    """三波单敌时，让河上彦斋连发单体宝具。"""
    from src.strategy.battle_plans import MasterSkillAction
    stages = quest['stages']
    if len(stages) != 3 or any(len(stage['enemies']) != 1 for stage in stages):
        return []
    attacker, koyan, oberon = 605100, 604200, 2800100
    if any(sid not in parser.servants or parser.servants[sid].in_storage for sid in (attacker, koyan, oberon)):
        return []
    svt = data.get(parser.region, 'servant', attacker)
    ces = sorted((ce for ce in parser.craft_essences.values() if ce.initial_np >= 50),
                 key=lambda ce: (ce.initial_np, ce.np_damage_up, ce.lv), reverse=True)
    plans = []
    for ce in ces[:4]:
        rec = base.model_copy(deep=True)
        rec.battle_mode = 'loop'
        rec.slot1_svt_id, rec.slot1_dps, rec.slot1_class = attacker, svt['name'], svt['className'].capitalize()
        rec.slot1_affinity = min(AutoTeamBuilder.calc_class_affinity(rec.slot1_class, stage['enemies'][0]['svt']['className'].capitalize()) for stage in stages)
        rec.slot2_support = SERVANT_TACTICAL_DB[koyan].name
        rec.slot3_friend_support, rec.slot4_backline_support = f'助战 {rec.slot2_support}', '奥伯龙'
        rec.party_servant_ids = {1:attacker, 2:koyan, 3:koyan, 4:oberon}
        rec.slot1_ce_detail = {**ce.model_dump(), 'is_owned':True, 'effect_summary':ce.effect_summary()}
        rec.slot1_ce, rec.direction, rec.direction_name = ce.name, 'Buster', '三波单体红卡连发'
        def skills(pairs):
            return [SkillAction(servant=slot, skill=n, target=1) for slot, n in pairs]
        rec.strategy = TeamStrategy(id='single_buster_loop', name=rec.direction_name,
            match_servants=[rec.slot1_dps,rec.slot2_support], mystic_code_id=20, turns={
                1: TurnDirective(np_servant=1,skills=skills([(1,1),(1,3),(2,3),(3,3)])),
                2: TurnDirective(np_servant=1,skills=skills([(2,1),(3,1)])),
                3: TurnDirective(np_servant=1,skills=skills([(1,3),(4,1),(4,2),(4,3)]),
                                 master_skills=[MasterSkillAction(skill=3,swap=[2,4]),MasterSkillAction(skill=1)])})
        plans.append(rec)
    return plans


def npc_arts_loop_candidates(base, parser, quest, npc):
    """客将占前排时，用自有术呆和奥伯龙支持一名蓝卡打手连续开宝具。"""
    from collections import Counter
    from src.strategy.battle_plans import MasterSkillAction
    stages = quest['stages']
    waves = len(stages)
    if waves == 1:
        enemies = stages[0]['enemies']
        if len(enemies) > 3 and all(e['deck'] == 'enemy' for e in enemies):
            waves = min(3, (len(enemies) + 2) // 3)
    if waves not in (2, 3) or 'disableMasterSkill' in quest['flags']:
        return []
    caster, oberon = 504500, 2800100
    if any(s not in parser.servants or parser.servants[s].in_storage for s in (caster, oberon)):
        return []
    ces = [ce for ce in parser.craft_essences.values() if ce.initial_np >= 80]
    damage_ces = [ce for ce in parser.craft_essences.values() if ce.np_damage_up > 0 and ce.initial_np == 0]
    damage_ce = max(damage_ces, key=lambda c: (c.np_damage_up, c.lv)) if damage_ces and waves == 2 else None
    if not ces and damage_ce is None:
        return []
    ce = max(ces, key=lambda c: (c.initial_np, c.lv)) if ces else damage_ce
    builder = AutoTeamBuilder(parser)
    classes = dict(Counter(e['svt']['className'] for stage in stages for e in stage['enemies']))
    ranked = builder.recommend_for_quest(quest_id=base.target_quest_id, enemy_classes=classes)
    plans = []
    no_swap = []
    damage_loops = []
    for row in ranked.candidate_dps_ranking:
        if row['direction'] != 'Arts':
            continue
        sid = row['svt_id']
        meta = SERVANT_TACTICAL_DB[sid]
        rec = builder.recommend_for_quest(quest_id=base.target_quest_id, enemy_classes=classes,
                                         dps_id=sid, ce_id=ce.ce_id)
        rec.slot3_friend_support, rec.slot4_backline_support = npc['svt']['name'], '奥伯龙'
        rec.party_servant_ids = {1: sid, 2: caster, 3: npc['svt']['id'], 4: oberon}
        turns = {i: TurnDirective(np_servant=1) for i in range(1, waves + 1)}
        turns[1].master_skills = [MasterSkillAction(skill=3, swap=[3,4])]
        turns[2].master_skills = [MasterSkillAction(skill=1)]
        # 首波靠初始 NP 和术呆二技能启动，次波自充，末波保留群充与奥伯龙二技能。
        support_skills = ((1,2,2), (1,2,3), (waves,2,1), (2,4,1), (waves,4,2), (waves,4,3))
        for turn, slot, skill in support_skills:
            turns[turn].skills.append(SkillAction(servant=slot, skill=skill, target=1))
        for skill in dict.fromkeys([*meta.buff_skills, meta.self_charge_skill, meta.secondary_charge_skill]):
            if skill:
                turn = 2 if skill == meta.self_charge_skill else 1
                turns[turn].skills.append(SkillAction(servant=1, skill=skill, target=1))
        rec.direction_name = f'限定客将换人 · 蓝卡宝具{waves}连发'
        rec.strategy = TeamStrategy(id='npc_arts_loop', name=rec.direction_name,
                                    match_servants=[meta.name,rec.slot2_support], mystic_code_id=20, turns=turns)
        if damage_ce is not None and meta.self_charge_skill:
            # 首波由自充、术呆群充和奥伯龙群充启动。保留两位辅助的单充补足次波回收。
            damage = rec.model_copy(deep=True)
            equipment = builder.rank_craft_essences(meta, 0, 'Arts', 0)
            damage.slot1_ce, _, damage.slot1_ce_detail = next(row for row in equipment if row[2]['ce_id'] == damage_ce.ce_id)
            first, second = damage.strategy.turns[1], damage.strategy.turns[2]
            first.master_skills.extend(second.master_skills)
            second.master_skills = []
            first.skills = [SkillAction(servant=slot, skill=skill, target=1) for slot,skill in ((2,1),(2,3),(4,1))]
            first.skills.extend(action for turn in turns.values() for action in turn.skills if action.servant == 1)
            second.skills = [SkillAction(servant=slot, skill=skill, target=1) for slot,skill in ((2,2),(4,2),(4,3))]
            damage_loops.append(damage)
            if (quest.get('id'), quest.get('phase'), sid) == (91603602, 2, 1100900):
                # 曼迪卡尔多首发。把术呆的黄金律放在第一批，回收满 30% 后换奥伯龙补 70%。
                first_charge = next(a for a in second.skills if (a.servant, a.skill) == (2, 2))
                second_charge = next(a for a in first.skills if (a.servant, a.skill) == (4, 1))
                first.skills.remove(second_charge)
                second.skills.remove(first_charge)
                first.skills.insert(0, first_charge)
                second.skills.insert(0, second_charge)
                order_change = next(a for a in first.master_skills if a.swap)
                first.master_skills.remove(order_change)
                second.master_skills.append(order_change)
                damage.strategy.id = 'mandricardo_arts_refund'
        if not ces:
            continue
        if waves == 2:
            # 先验证首波回收配合自充与术呆群充即可收尾的队伍，免去换人与奥伯龙技能。
            short = rec.model_copy(deep=True)
            short.slot4_backline_support = '任意蹭羁绊从者'
            del short.party_servant_ids[4]
            short.strategy.turns[1].master_skills = []
            second = short.strategy.turns[2]
            second.skills = [action for action in second.skills if action.servant != 4]
            no_swap.append(short)
            refund = rec.model_copy(deep=True)
            # 次波保留术呆群充和奥伯龙单充，先试算依赖首波回收的方案。
            second = refund.strategy.turns[2]
            second.skills = [a for a in second.skills if (a.servant, a.skill) != (4, 1)]
            plans.append(refund)
        plans.append(rec)
    return no_swap + damage_loops + plans


def npc_burst_candidates(base, parser, quest, npc):
    from src.strategy.battle_plans import MasterSkillAction
    if len(quest['stages']) != 1:
        return []
    enemies = quest['stages'][0]['enemies']
    if not 1 <= len(enemies) <= 3 or any(e['deck'] != 'enemy' or e.get('enemyScript', {}).get('shift') for e in enemies):
        return []
    available = {sid for sid, profile in parser.servants.items() if not profile.in_storage}
    oberon = 2800100
    if oberon not in available or 'disableMasterSkill' in quest['flags']:
        return []
    builder = AutoTeamBuilder(parser)
    attackers = []
    for sid, meta in SERVANT_TACTICAL_DB.items():
        if sid not in available or meta.role not in ('dps_aoe', 'dps_st') or (len(enemies) > 1 and meta.role == 'dps_st'):
            continue
        affinity = min(builder.calc_class_affinity(meta.class_name, e['svt']['className'].capitalize()) for e in enemies)
        if affinity >= 1:
            attackers.append((meta, affinity))
    attackers.sort(key=lambda row: (row[1], row[0].role == 'dps_st', parser.servants[row[0].svt_id].lv,
                                    parser.servants[row[0].svt_id].np_lv), reverse=True)
    supports = {'Buster': (604200,), 'Arts': (504500,), 'Quick': (901400, 503900)}
    ces = sorted(parser.craft_essences.values(), key=lambda c: (c.np_damage_up, c.lv), reverse=True)[:3]
    plans = []
    for meta, affinity in attackers:
        for support in supports[meta.card_color]:
            if support not in available:
                continue
            for ce in ces:
                rec = base.model_copy(deep=True)
                rec.battle_mode = 'rotation'
                rec.party_servant_ids = {1: meta.svt_id, 2: support, 3: npc['svt']['id'], 4: oberon}
                rec.slot1_svt_id, rec.slot1_dps, rec.slot1_class = meta.svt_id, meta.name, meta.class_name
                rec.slot1_affinity = affinity
                rec.slot2_support, rec.slot3_friend_support, rec.slot4_backline_support = SERVANT_TACTICAL_DB[support].name, npc['svt']['name'], '奥伯龙'
                rec.slot1_ce_detail = {**ce.model_dump(), 'is_owned':True, 'effect_summary':ce.effect_summary()}
                rec.party_ce_details = {1: rec.slot1_ce_detail}
                rec.slot1_ce = ce.name
                rec.direction, rec.direction_name = meta.card_color, '客将首发单波宝具'
                own_skills = dict.fromkeys([*meta.buff_skills, meta.self_charge_skill, meta.secondary_charge_skill])
                skills = [SkillAction(servant=1, skill=n, target=1) for n in own_skills if n]
                skills.extend(SkillAction(servant=slot, skill=n, target=1) for slot in (2,4) for n in (1,2,3))
                turn = TurnDirective(np_servant=1, skills=skills, master_skills=[
                    MasterSkillAction(skill=3, swap=[3,4]), MasterSkillAction(skill=1)])
                rec.strategy = TeamStrategy(id='npc_one_wave_burst', name=rec.direction_name,
                    match_servants=[meta.name,rec.slot2_support], mystic_code_id=20, turns={1:turn})
                plans.append(rec)
    return plans


def npc_break_candidates(base, parser, quest, npc):
    """伊什塔尔负责首尾，按中间敌人的职阶搭配单体打手。"""
    from src.strategy.interlude import stage_gauge_hp
    from src.strategy.battle_plans import MasterSkillAction
    stages = quest['stages']
    if not quest.get('isNpcOnly'):
        return []
    if len(stages) == 3 and len(stages[1]['enemies']) == 1 and stages[1]['enemies'][0]['svt']['className'] == 'caster':
        attacker, charge, middle_skills = 401400, 20, (1, 2, 3)
    elif len(stages) == 2 and len(stage_gauge_hp(stages[1])) == 2:
        attacker, charge, middle_skills = 605100, 50, (1, 3)
    else:
        return []
    ishtar, oberon = 202000, 2800100
    if any(s not in parser.servants or parser.servants[s].in_storage for s in (ishtar,attacker,oberon)):
        return []
    ces = list(parser.craft_essences.values())
    def ready_ce(sid, charge):
        append = parser.servants[sid].get_append_np_charge()
        return sorted((c for c in ces if c.initial_np + charge + append >= 100),
                      key=lambda c:(c.np_damage_up,c.card_buff_rate if c.card_buff_color == 'Buster' else 0,c.lv),reverse=True)
    plans = []
    for start in ready_ce(ishtar,20)[:2]:
        for middle in [c for c in ready_ce(attacker,charge) if c.ce_id != start.ce_id][:2]:
            rec = base.model_copy(deep=True)
            rec.battle_mode = 'rotation'
            rec.party_servant_ids = {1:ishtar,2:attacker,3:npc['svt']['id'],4:oberon}
            rec.slot1_svt_id,rec.slot1_dps,rec.slot1_class = ishtar,SERVANT_TACTICAL_DB[ishtar].name,'Archer'
            rec.slot2_support,rec.slot3_friend_support,rec.slot4_backline_support = parser.servants[attacker].name,npc['svt']['name'],'奥伯龙'
            rec.party_ce_details = {i:{**c.model_dump(),'is_owned':True,'effect_summary':c.effect_summary()}
                                    for i,c in ((1,start),(2,middle))}
            rec.slot1_ce_detail,rec.slot1_ce,rec.slot2_ce = rec.party_ce_details[1],start.name,middle.name
            rec.direction,rec.direction_name = 'Buster','限定助战光炮与单体轮换'
            def skills(actions):
                return [SkillAction(servant=s,skill=k,target=t) for s,k,t in actions]
            rec.strategy = TeamStrategy(id='npc_mixed_break',name=rec.direction_name,match_servants=[rec.slot1_dps,rec.slot2_support],
                mystic_code_id=20,turns={
                    1:TurnDirective(np_servant=1,skills=skills([(1,1,1),(4,1,1)]),master_skills=[MasterSkillAction(skill=3,swap=[3,4])]),
                    2:TurnDirective(np_servant=2,skills=skills([(1,3,1), *[(2,k,2) for k in middle_skills]])),
                    3:TurnDirective(np_servant=1,skills=skills([(1,2,1),(4,2,1),(4,3,1)]),master_skills=[MasterSkillAction(skill=1)])})
            plans.append(rec)
    return plans


def npc_reinforcement_candidates(base, parser, quest, npc):
    """首发 NPC 占一个槽位，两个自有打手分担增援，奥伯龙在关底换入。"""
    from src.strategy.battle_plans import MasterSkillAction
    if 2800100 not in parser.servants:
        return []
    stages = quest['stages']
    enemies = stages[0]['enemies']
    if len(stages) == 1 and len(enemies)>3:
        last = min(3,(len(enemies)+2)//3)
        final_enemies = enemies
    elif 2 <= len(stages) <= 3:
        from src.strategy.interlude import stage_gauge_hp
        last = sum(max(1,len(stage_gauge_hp(stage))) for stage in stages)
        if last > 3:
            return []
        final_enemies = stages[-1]['enemies']
    else:
        return []
    leader = max(final_enemies,key=lambda e:e['hp'])
    cls = leader['svt']['className'].capitalize()
    opener_class = max(enemies[:3],key=lambda e:e['hp'])['svt']['className'].capitalize()
    owned = [m for sid,m in SERVANT_TACTICAL_DB.items() if sid in parser.servants and m.role in ('dps_aoe', 'dps_st')
             and not parser.servants[sid].in_storage and parser.servants[sid].lv>=60 and sid not in (201300,504400,304800)]
    builder = AutoTeamBuilder(parser)
    final_classes = {e['svt']['className'].capitalize() for e in final_enemies}
    finishers = sorted((m for m in owned if m.role == 'dps_aoe' or len(final_enemies) == 1),
                       key=lambda m:(min(builder.calc_class_affinity(m.class_name,c) for c in final_classes),
                       builder.calc_class_affinity(m.class_name,cls),
                       m.role == 'dps_st',
                       parser.servants[m.svt_id].np_lv,parser.servants[m.svt_id].lv),reverse=True)
    openers = sorted((m for m in owned if m.role == 'dps_aoe'),key=lambda m:(builder.calc_class_affinity(m.class_name,opener_class),
                     m.max_self_charge if last==3 else parser.servants[m.svt_id].np_lv,
                     parser.servants[m.svt_id].lv),reverse=True)
    ces = list(parser.craft_essences.values())
    if not ces:
        return []
    plans = []
    # 奥伯龙二技能给第二波打手 50% NP，同样要试算能自充另外 50% 的光炮。
    charge_threshold = 50 if last == 3 else 100
    first_choices = openers[:4] + [m for m in openers[4:] if builder._get_dps_actual_self_charge(parser.servants[m.svt_id],m)>=charge_threshold]
    neutral = [m for m in finishers if builder.calc_class_affinity(m.class_name,cls)==1]
    final_choices = list(finishers[:4])
    if len(stages) > 1 or quest.get('isNpcOnly'):
        # 奥伯龙在关底提供红卡和宝威增益，纳入能携带零初始 NP 礼装的红卡打手。
        buster = [m for m in finishers if m.card_color == 'Buster' and
                  builder._get_dps_actual_self_charge(parser.servants[m.svt_id],m) +
                  parser.servants[m.svt_id].get_append_np_charge() >= 30]
        final_choices = buster[:4] + [m for m in final_choices if m not in buster[:4]]
    if neutral and neutral[0] not in final_choices:
        final_choices.append(neutral[0])
    for final in final_choices:
        for first in first_choices:
            if first.svt_id==final.svt_id:
                continue
            if last==2:
                start_choices=[c for c in ces if c.initial_np+20+builder._get_dps_actual_self_charge(parser.servants[first.svt_id],first)
                               +parser.servants[first.svt_id].get_append_np_charge()>=100]
                if not start_choices:
                    continue
                start_ce=max(start_choices,key=lambda c:(c.np_damage_up,c.lv))
            else:
                start_ce=max(ces,key=lambda c:(c.initial_np,c.lv))
            charge_opener = last==3 and builder._get_dps_actual_self_charge(parser.servants[first.svt_id],first)<100
            choices = [c for c in ces if c.ce_id!=start_ce.ce_id and
                       c.initial_np+(20 if charge_opener else 70)+builder._get_dps_actual_self_charge(parser.servants[final.svt_id],final)
                       +parser.servants[final.svt_id].get_append_np_charge()>=100]
            if not choices:
                continue
            end_ce=max(choices,key=lambda c:(c.np_damage_up,c.lv))
            rec=base.model_copy(deep=True)
            rec.battle_mode='rotation'
            rec.party_servant_ids={1:final.svt_id,2:first.svt_id,3:npc['svt']['id'],4:2800100}
            rec.slot1_svt_id,rec.slot1_dps,rec.slot1_class=final.svt_id,final.name,final.class_name
            rec.slot1_affinity=builder.calc_class_affinity(final.class_name,cls)
            rec.slot2_support,rec.slot3_friend_support,rec.slot4_backline_support=first.name,npc['svt']['name'],'奥伯龙'
            rec.party_ce_details={i:{**ce.model_dump(),'is_owned':True,'effect_summary':ce.effect_summary()}
                                  for i,ce in ((1,end_ce),(2,start_ce))}
            rec.slot1_ce_detail=rec.party_ce_details[1]
            rec.slot1_ce,rec.slot2_ce=end_ce.name,start_ce.name
            rec.direction,rec.direction_name=final.card_color,'指定 NPC 助战双打手换人'
            turns={i:TurnDirective(np_servant=1 if i==last else 2) for i in range(1,last+1)}
            for slot,meta,attack_turn in ((1,final,last),(2,first,1)):
                for skill in dict.fromkeys([*meta.buff_skills,meta.self_charge_skill,meta.secondary_charge_skill]):
                    if skill:
                        when=2 if slot==2 and last==3 and skill==meta.self_charge_skill and start_ce.initial_np+20+parser.servants[first.svt_id].get_append_np_charge()>=100 else attack_turn
                        turns[when].skills.append(SkillAction(servant=slot,skill=skill,target=slot))
            swap_turn = 1
            turns[swap_turn].master_skills.append(MasterSkillAction(skill=3,swap=[3,4]))
            turns[swap_turn].skills.append(SkillAction(servant=4,skill=1,target=1))
            if charge_opener:
                turns[2].skills.append(SkillAction(servant=4,skill=2,target=2))
            else:
                turns[last].skills.append(SkillAction(servant=4,skill=2,target=1))
            turns[last].skills.append(SkillAction(servant=4,skill=3,target=1))
            turns[last].master_skills.append(MasterSkillAction(skill=1))
            rec.strategy=TeamStrategy(id=f'npc_{final.svt_id}_{first.svt_id}',name=rec.direction_name,
                                      match_servants=[final.name,first.name],mystic_code_id=20,turns=turns)
            plans.append(rec)
    return plans


def rotation_candidates(base, parser, quest, limit=3, *, expanded=False):
    stages = quest.get("stages", [])
    if not 1 <= len(stages) <= 3 or any(not s.get("enemies") for s in stages):
        return []
    if not expanded and max(e["hp"] for s in stages for e in s["enemies"]) > 60000:
        return []
    builder = AutoTeamBuilder(parser)
    owned, normal_owned = [], []
    for sid, profile in parser.servants.items():
        meta = SERVANT_TACTICAL_DB.get(sid)
        if not meta or meta.role == "support" or sid in (201300, 504400) or profile.lv < 40 or profile.in_storage:
            continue
        if meta.role == 'dps_st' and any(len(stage['enemies']) != 1 for stage in stages):
            continue
        charge = builder._get_dps_actual_self_charge(profile, meta) + profile.get_append_np_charge()
        if meta.secondary_charge_skill:
            charge += meta.secondary_max_charge * profile.skills[meta.secondary_charge_skill - 1] // 10
        equipment = [ce for ce in parser.craft_essences.values() if ce.initial_np + charge >= 100]
        normal_owned.append((sid, profile, meta, charge, equipment))
        # Melusine's large charge requires a specific ascension transition.
        # The imported profile has no ascension field, so do not assume it.
        if sid != 304800 and (charge >= 100 or equipment):
            owned.append((sid, profile, meta, charge, equipment))
    def affinity(meta, stage):
        return min(builder.calc_class_affinity(meta.class_name, e["svt"]["className"].capitalize())
                   for e in stage["enemies"])

    owned.sort(key=lambda row: (min(affinity(row[2], s) for s in stages), row[1].np_lv, row[1].lv), reverse=True)
    owned = owned[:10 if expanded else 6]
    borrowed = [SERVANT_TACTICAL_DB[sid] for sid in (2300500, 501200, 1101500)]
    ranked = []
    for first, second in permutations(owned, 2):
        for friend in borrowed:
            metas = {1: first[2], 2: second[2], 3: friend}
            np_levels = {1: first[1].np_lv, 2: second[1].np_lv, 3: 1}
            def order_score(order):
                affinities = [affinity(metas[slot], stage) for slot, stage in zip(order, stages)]
                # 同克制关系时，把高宝具等级的自有打手留给高血量波次。
                # 这只是试算顺序；最终伤害仍必须经 Laplace 校验。
                burst = sum(a * (1 + .2 * (np_levels[slot] - 1)) * max(e["hp"] for e in stage["enemies"])
                            for a, slot, stage in zip(affinities, order, stages))
                return sum(affinities), burst
            best_order = max(permutations((1, 2, 3)), key=lambda order:
                order_score(order))
            score = sum(affinity(metas[slot], stage) for slot, stage in zip(best_order, stages))
            score += (first[1].np_lv + second[1].np_lv) * 0.04
            ranked.append((score, first, second, friend, best_order, False))
    ranked.sort(key=lambda row: row[0], reverse=True)
    # Spend the bounded trials on different owned pairs before trying another
    # borrower for the same pair (a conditional charge may fail in simulation).
    groups = {}
    for row in ranked:
        pair = tuple(sorted((row[1][0], row[2][0])))
        group = groups.setdefault(pair, [])
        if not any(r[3].svt_id == row[3].svt_id for r in group):
            group.append(row)
    ranked = [group[i] for i in range(3) for group in groups.values() if i < len(group)]
    # A normal-card team does not need starting NP. Try one such team even when
    # the account has no two independently charged DPS; the engine must prove it.
    if max(e["hp"] for s in stages for e in s["enemies"]) <= 5000 and len(normal_owned) >= 2:
        normal_owned.sort(key=lambda row: (min(affinity(row[2], s) for s in stages), row[1].lv), reverse=True)
        ranked.insert(0, (0, normal_owned[0], normal_owned[1], borrowed[0], (1, 2, 3), True))
        limit += 1
    results, seen = [], set()
    for _, first, second, friend, order, normal_seed in ranked:
        # 角斗士第一战由自有尼托独立开宝具；空闲的助战槽使用术呆，并重新验证整队。
        if ((quest.get('id'), quest.get('phase')) == (91700501, 1)
                and first[0] == 501200 and order[:len(stages)] == (1,) and not normal_seed):
            friend = SERVANT_TACTICAL_DB[504500]
        identity = (tuple(sorted((first[0], second[0]))), friend.svt_id, normal_seed)
        if identity in seen:
            continue
        seen.add(identity)
        assigned = {}
        used = set()
        for slot, row in ((1, first), (2, second)):
            if normal_seed or row[3] >= 100:
                continue
            candidates = sorted((c for c in row[4] if c.ce_id not in used),
                                key=lambda c: (c.initial_np, c.card_buff_rate + c.np_damage_up, c.lv), reverse=True)
            if not candidates:
                break
            ce = candidates[0]
            assigned[slot] = {**ce.model_dump(), "is_owned": True, "effect_summary": ce.effect_summary()}
            used.add(ce.ce_id)
        else:
            rec = base.model_copy(deep=True)
            rec.battle_mode = "rotation"
            rec.party_servant_ids = {1: first[0], 2: second[0], 3: friend.svt_id}
            rec.party_ce_details = assigned
            rec.slot1_svt_id = first[0]
            rec.slot1_dps = first[1].name
            rec.slot1_class = first[2].class_name
            rec.slot1_affinity = min(affinity(first[2], s) for s in stages)
            rec.slot1_ce_detail = assigned.get(1, {})
            rec.slot1_ce = assigned[1]["name"] if 1 in assigned else "空礼装（不计礼装加成）"
            rec.slot2_support = second[2].name
            rec.slot2_ce = assigned[2]["name"] if 2 in assigned else "空礼装（不计礼装加成）"
            rec.slot3_friend_support = f"助战 {friend.name}"
            rec.slot4_backline_support = "任意后排蹭羁绊从者 (无需换人)"
            rec.direction = "MultiDPS"
            rec.direction_name = "三打手轮换宝具 / 低血量技能普攻候选"
            rec.mystic_code = "不使用御主技能"
            rec.direction_reason = "按实际敌人 HP 尝试三打手轮换，普攻只在最低浮动、无暴击且任意发牌均可清场时采用。"
            turns = {}
            for turn, slot in enumerate(order[:len(stages)], 1):
                meta = {1: first[2], 2: second[2], 3: friend}[slot]
                skill_numbers = list(dict.fromkeys(meta.buff_skills +
                    [s for s in (meta.self_charge_skill, meta.secondary_charge_skill) if s]))
                if normal_seed:
                    skill_numbers = []
                skill_numbers = [s for s in skill_numbers if not (meta.svt_id == 404200 and s == 3)]
                turns[turn] = TurnDirective(skills=[SkillAction(servant=slot, skill=s, target=slot) for s in skill_numbers],
                                             np_servant=slot)
            rec.strategy = TeamStrategy(id=f"rotation_{first[0]}_{second[0]}_{friend.svt_id}_{base.target_quest_id}",
                name="三打手轮换 / 普攻候选", match_servants=[rec.slot1_dps, rec.slot2_support], turns=turns)
            results.append(rec)
            if len(results) >= limit:
                break
    return results
