"""贝奥武夫第二幕间：前两阶段用两名打手击破末波血条。"""

from src.strategy.battle_plans import MasterSkillAction, SkillAction, TeamStrategy, TurnDirective
from src.strategy.auto_team_builder import AutoTeamBuilder
from src.strategy.mixed_enemy_gauges import mixed_gauge_turns, verify_np_turns


LAYOUTS = {
    1: ((17473,36243,17473), (None,66989,None), (64728,63288,None), (86304,None,None)),
    2: ((21647,21647,27760), (None,71831,None), (53440,63105,None), (64128,75726,None)),
}
NP_SLOTS = {1: (2,2,1,1), 2: (2,1,1,2)}
# NPC 对应的公开模型、行动 AI 和普通职阶被动。附加被动独立检查。
NPCS = {
    800630: (9940330,105370,()), 800631: (9940330,105370,()), 800632: (9933400,1000000,()),
    800633: (200300,802080,(34250,20550)), 800634: (200300,802080,(34250,20550)),
    800635: (603200,802000,(50351,83650,80350,62350)),
    800636: (9932300,105370,()), 800637: (9932300,1000000,()), 800638: (9935600,105250,()),
    800639: (300400,800450,(34350,88550,62550)), 800640: (300400,800450,(34350,88550,62550)),
    800641: (401300,105340,(34450,88550)), 800642: (401300,105340,(34450,88550)),
}
WAVE_NPCS = {1: ((800630,800631,800630), (800632,), (800633,800635,800634)),
             2: ((800636,800636,800637), (800638,), (800639,800641,800640,800642))}


def schedule(quest):
    phase = quest['phase']
    if quest['id'] != 91702002 or phase not in LAYOUTS:
        raise ValueError('此四回合方案仅支持贝奥武夫第二幕间第1、2阶段；第3阶段海格力斯有四次50%战续')
    if (quest['type'] != 'friendship' or quest['flags'] or quest['restrictions'] or quest['isNpcOnly']
            or quest['supportServants'] or quest['extraDetail']):
        raise ValueError('贝奥武夫第二幕间的关卡规则或出击限制已变化')
    turns = mixed_gauge_turns(quest)
    if ([t['wave'] for t in turns] != [1,2,3,3]
            or tuple(tuple(t['slots']) for t in turns) != LAYOUTS[phase]):
        raise ValueError('贝奥武夫第二幕间的敌方波次、换条位置或 HP 已变化')
    for stage, npc_ids in zip(quest['stages'], WAVE_NPCS[phase], strict=True):
        enemies = sorted(stage['enemies'], key=lambda e:(e['deck'] != 'enemy', e['deckId']))
        if tuple(e['npcId'] for e in enemies) != npc_ids:
            raise ValueError(f"第{stage['wave']}波的敌人或换条身份已变化")
        for e in enemies:
            passive = e['classPassive']
            actual = (e['svt']['id'], e['ai']['aiId'], tuple(s['id'] for s in passive['classPassive']))
            if (actual != NPCS[e['npcId']] or passive['addPassive'] or passive['appendPassiveSkillIds']
                    or passive['appendPassiveSkillLvs'] or e['adjustHp']):
                raise ValueError(f"敌方 NPC {e['npcId']} 的模型、AI、HP修正或被动不在已核验范围内")
    return turns


def candidates(base, parser, phase):
    if phase not in LAYOUTS:
        raise ValueError('贝奥武夫四回合候选仅适用第1、2阶段')
    owned = (202000,2300500,2800100)
    ce_ids = (9404940, 9400340 if phase == 1 else 9405300)
    if (any(sid not in parser.servants or parser.servants[sid].in_storage for sid in owned)
            or any(cid not in parser.craft_essences for cid in ce_ids)):
        return []
    rec = base.model_copy(deep=True)
    rec.laplace = {}
    ishtar, earth, oberon = (parser.servants[sid].name for sid in owned)
    rec.battle_mode, rec.direction, rec.slot1_class = 'rotation', 'Buster', 'Archer'
    rec.slot1_affinity = AutoTeamBuilder.calc_class_affinity('Archer', base.enemy_class)
    rec.mystic_code = '迦勒底战斗服'
    rec.direction_name = '地球姬与伊什塔尔连续四发宝具'
    rec.direction_reason = '两名打手轮流释放宝具，末波两回合分别击破首条与换条。'
    rec.slot1_svt_id, rec.slot1_dps, rec.slot2_support = owned[0], ishtar, earth
    rec.slot3_friend_support, rec.slot4_backline_support = '助战 光之高扬斯卡娅', oberon
    rec.party_servant_ids = {1:owned[0], 2:owned[1], 3:604200, 4:owned[2]}
    ces = [parser.craft_essences[cid] for cid in ce_ids]
    rec.party_ce_details = {slot:{**ce.model_dump(), 'is_owned':True, 'effect_summary':ce.effect_summary()}
                            for slot,ce in enumerate(ces,1)}
    rec.slot1_ce_detail, rec.slot1_ce, rec.slot2_ce = rec.party_ce_details[1], ces[0].name, ces[1].name
    def cast(slot, skill, target=None):
        return SkillAction(servant=slot, skill=skill, target=target)
    swap = MasterSkillAction(skill=3, swap=[3,4])
    buff = MasterSkillAction(skill=1)
    if phase == 1:
        actions = [
            ([cast(3,3,2),cast(4,1),cast(2,1)], [swap]),
            ([cast(2,2),cast(1,1),cast(1,3)], []),
            ([cast(2,3,2)], []),
            ([cast(1,2,1),cast(4,2,1),cast(4,3,1)], [buff]),
        ]
    else:
        actions = [
            ([cast(3,1,2)], []),
            ([cast(3,3,1),cast(4,1),cast(2,1),cast(2,3),cast(1,1),cast(1,3)], [swap]),
            ([cast(1,2),cast(4,2,1)], []),
            ([cast(2,2),cast(4,3,2)], [buff]),
        ]
    turns = {i:TurnDirective(skills=skills,master_skills=master,np_servant=NP_SLOTS[phase][i-1])
             for i,(skills,master) in enumerate(actions,1)}
    rec.strategy = TeamStrategy(id='beowulf_double_core_four_np', name=rec.direction_name, mystic_code_id=20,
                                match_servants=[ishtar,earth], turns=turns)
    return [rec]


def verify(steps, turns):
    from src.strategy.laplace import LaplaceError
    layout = tuple(tuple(t['slots']) for t in turns)
    phase = next((p for p,expected in LAYOUTS.items() if layout == expected), None)
    if phase is None or len(steps) != 4 or [t['wave'] for t in turns] != [1,2,3,3]:
        raise LaplaceError('贝奥武夫第二幕间须按四个已核验的布局清场')
    verify_np_turns(steps, turns, NP_SLOTS[phase])
