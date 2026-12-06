"""源赖光第二幕间第二阶段。普通好友杀狐、双打手，末波仅中位换条。"""

from src.strategy.auto_team_builder import AutoTeamBuilder
from src.strategy.battle_plans import MasterSkillAction, SkillAction, TeamStrategy, TurnDirective
from src.strategy.mixed_enemy_gauges import mixed_gauge_turns, verify_np_turns


LAYOUT = ((14332,14734,15136), (15538,24467,16342), (26978,104892,26168), (None,149847,None))
NPC_WAVES = ((800759,800759,800759), (800759,800760,800759), (800760,800761,800760,800762))
# 模型、有效职阶、行动 AI、优先级、单回合最大行动数。
NPCS = {
    800759: (9939650,'assassin',1000000,1000,2),
    800760: (9939610,'saber',105370,500,3),
    800761: (9941760,'assassin',1000000,1000,3),
    800762: (9941760,'assassin',1000000,1000,3),
}


def _known_passives(enemy):
    p = enemy['classPassive']
    if p['classPassive'] or p['appendPassiveSkillIds'] or p['appendPassiveSkillLvs']:
        return False
    skills = p['addPassive']
    if enemy['npcId'] not in (800761,800762):
        return not skills
    if len(skills) != 1 or skills[0]['id'] != 961253 or len(skills[0]['functions']) != 1:
        return False
    # 污秽神两管的附加被动均只抵抗豚化。
    func = skills[0]['functions'][0]
    return ((func['funcId'],func['funcType'],func['funcTargetType'],func['funcTargetTeam'])
            == (2012,'addState','self','playerAndEnemy')
            and func['svals'] == [{'Rate':5000,'Turn':-1,'Count':-1,'ShowState':-1}]
            and [(b['id'], b['type'], [t['id'] for t in b['ckOpIndv']], b['ckSelfIndv'])
                 for b in func['buffs']] == [(855,'avoidState',[3047],[])])


def schedule(quest):
    if ((quest['id'],quest['phase'],quest['type']) != (91702302,2,'friendship') or quest['flags']
            or quest['restrictions'] or quest['isNpcOnly'] or quest['extraDetail']
            or [(g['npcSvtFollowerId'],g['svt']['id'],g['flags'],g['releaseConditions'])
                for g in quest['supportServants']] != [(800121,700600,[],[])]):
        raise ValueError('赖光第二幕间的阶段、可选剧情助战或出击条件不符')
    turns = mixed_gauge_turns(quest, expected_field_ais=[[{'day':0,'id':802310}],[],[]])
    if [t['wave'] for t in turns] != [1,2,3,3] or tuple(tuple(t['slots']) for t in turns) != LAYOUT:
        raise ValueError('赖光第二幕间的敌方波次、槽位或 HP 已变化')
    for stage, ids in zip(quest['stages'], NPC_WAVES, strict=True):
        enemies = sorted(stage['enemies'], key=lambda e:(e['deck'] != 'enemy',e['deckId']))
        if tuple(e['npcId'] for e in enemies) != ids:
            raise ValueError(f"赖光第二幕间第{stage['wave']}波的敌人或换条身份不符")
        for e in enemies:
            ai = e['ai']
            model = (e['svt']['id'],e['svt']['className'],ai['aiId'],ai['actPriority'],ai['maxActNum'])
            if (model != NPCS[e['npcId']] or ai['minActNum'] != 0 or e['adjustHp'] or not _known_passives(e)):
                raise ValueError(f"赖光第二幕间 NPC {e['npcId']} 的模型、AI、HP或被动已变化")
    return turns


def candidates(base, parser, phase):
    if phase != 2:
        raise ValueError('赖光第二幕间双打手方案仅适用于第二阶段')
    owned = (202000,2300500,2800100)
    ce_ids = (9404940,9400340)
    if (any(sid not in parser.servants or parser.servants[sid].in_storage for sid in owned)
            or any(cid not in parser.craft_essences for cid in ce_ids)):
        return []
    rec = base.model_copy(deep=True)
    rec.laplace = {}
    ishtar, earth, oberon = (parser.servants[sid].name for sid in owned)
    rec.battle_mode, rec.direction, rec.slot1_class = 'rotation', 'Buster', 'Archer'
    rec.slot1_affinity = AutoTeamBuilder.calc_class_affinity('Archer',base.enemy_class)
    rec.direction_name = '地球姬两发，伊什塔尔两发'
    rec.direction_reason = '前两波由地球姬清场，末波由伊什塔尔击破两条血条。'
    rec.mystic_code = '决战用迦勒底制服'
    rec.slot1_svt_id, rec.slot1_dps, rec.slot2_support = owned[0], ishtar, earth
    rec.slot3_friend_support, rec.slot4_backline_support = '助战 光之高扬斯卡娅', oberon
    rec.party_servant_ids = {1:owned[0],2:owned[1],3:604200,4:owned[2]}
    ces = [parser.craft_essences[cid] for cid in ce_ids]
    rec.party_ce_details = {slot:{**ce.model_dump(),'is_owned':True,'effect_summary':ce.effect_summary()}
                            for slot,ce in enumerate(ces,1)}
    rec.slot1_ce_detail,rec.slot1_ce,rec.slot2_ce = rec.party_ce_details[1],ces[0].name,ces[1].name
    def cast(actor, skill, target=None):
        return SkillAction(servant=actor,skill=skill,target=target)
    rec.strategy = TeamStrategy(id='raikou_second_four_np', name=rec.direction_name, mystic_code_id=20,
        match_servants=[ishtar,earth], turns={
            1:TurnDirective(np_servant=2,skills=[cast(3,1,2)]),
            2:TurnDirective(np_servant=2,skills=[cast(3,3,1),cast(4,1),cast(1,1),cast(1,3),cast(2,2)],
                            master_skills=[MasterSkillAction(skill=3,swap=[3,4])]),
            3:TurnDirective(np_servant=1,skills=[cast(2,1),cast(2,3,2)]),
            4:TurnDirective(np_servant=1,skills=[cast(1,2,1),cast(4,2,1),cast(4,3,1)],
                            master_skills=[MasterSkillAction(skill=1)]),
        })
    return [rec]


def verify(steps, turns, trace):
    from src.strategy.laplace import LaplaceError
    if [t['wave'] for t in turns] != [1,2,3,3] or tuple(tuple(t['slots']) for t in turns) != LAYOUT:
        raise LaplaceError('赖光第二幕间的四回合预期布局不符')
    verify_np_turns(steps, turns, (2,2,1,1))
    if len(trace) != 1:
        raise LaplaceError('赖光第二幕间须恰有一次首波场地技能轨迹')
    event = trace[0]
    if (event['type'] != 'skill' or
            (event['wave'],event['turn'],event['timing'],event['node'],event['skill_id'])
            != (1,1,'field:turnStart','802310:1',962647) or event['activated'] is not True
            or event['target'] not in {e['name'] for e in steps[0]['enemies']}):
        raise LaplaceError('赖光第二幕间未在首波第一回合确认场地802310成功施放962647')
