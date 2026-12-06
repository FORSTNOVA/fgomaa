"""南丁第二幕间。固定客将岩窟王，末波中位敌人单独换条。"""
from src.strategy.battle_plans import MasterSkillAction, SkillAction, TeamStrategy, TurnDirective


def schedule(quest):
    expected = [
        [(800689, 12419), (800689, 12761), (800689, 22979)],
        [(800690, 28863), (800689, 26593), (800690, 30847)],
        [(800690, 46768), (800691, 101646), (800689, 37119), (800692, 130688)],
    ]
    stages = quest['stages']
    if (not quest['isNpcOnly'] or quest['restrictions'] or quest['flags']
            or [(g['svt']['id'], g['npcSvtFollowerId']) for g in quest['supportServants']] != [(1100200, 800097)]
            or [[(e['npcId'], e['hp']) for e in s['enemies']] for s in stages] != expected):
        raise ValueError('南丁第二幕间的剧情客将、三波敌表或血条配置已变化')
    for wave, stage in enumerate(stages, 1):
        if stage['fieldAis'] != [{'day': 0, 'id': 802130}] or stage.get('aiAllocations'):
            raise ValueError('南丁第二幕间的场地AI已变化')
        for i, e in enumerate(stage['enemies']):
            shift = wave == 3 and i == 3
            expected_script = {'shiftClear': []} if shift else (
                {'appear': True, 'shift': [800692]} if (wave, i) == (3, 1) else {})
            if ((e['deck'], e['deckId']) != (('shift', 1) if shift else ('enemy', i + 1))
                    or e['svt']['className'] != 'saber' or e['enemyScript'] != expected_script or e['ai']['aiId'] != 105340):
                raise ValueError('南丁第二幕间的敌方槽位、行动或中位破条关系变化')
    return [{'wave': i, 'slots': [hp for _, hp in rows[:3]]} for i, rows in enumerate(expected, 1)] + [
        {'wave': 3, 'slots': [None, expected[2][3][1], None]}]


def candidates(base, parser, npc):
    ishtar, earth, oberon = 202000, 2300500, 2800100
    if (any(sid not in parser.servants or parser.servants[sid].in_storage for sid in (ishtar, earth, oberon))
            or any(ce not in parser.craft_essences for ce in (9404940, 9400340))):
        return []
    rec = base.model_copy(deep=True)
    rec.battle_mode, rec.direction, rec.slot1_class, rec.slot1_affinity = 'rotation', 'Buster', 'Archer', 2
    rec.slot1_svt_id, rec.slot1_dps = ishtar, parser.servants[ishtar].name
    rec.slot2_support, rec.slot3_friend_support = parser.servants[earth].name, npc['svt']['name']
    rec.slot4_backline_support = parser.servants[oberon].name
    rec.party_servant_ids = {1: ishtar, 2: earth, 3: npc['svt']['id'], 4: oberon}
    ces = [parser.craft_essences[c] for c in (9404940, 9400340)]
    rec.party_ce_details = {slot: {**ce.model_dump(), 'is_owned': True, 'effect_summary': ce.effect_summary()}
                            for slot, ce in enumerate(ces, 1)}
    rec.slot1_ce_detail, rec.slot1_ce, rec.slot2_ce = rec.party_ce_details[1], ces[0].name, ces[1].name
    def cast(slot, skill, target=None):
        return SkillAction(servant=slot, skill=skill, target=target)
    rec.direction_name = '地球姬前两波，伊什塔尔连续击破中位两管'
    rec.strategy = TeamStrategy(id='nightingale_mixed_shift', name=rec.direction_name, mystic_code_id=20,
        match_servants=[rec.slot1_dps, rec.slot2_support], turns={
            1: TurnDirective(np_servant=2, skills=[cast(4, 1), cast(1, 1)], master_skills=[MasterSkillAction(skill=3, swap=[3, 4])]),
            2: TurnDirective(np_servant=2, skills=[cast(2, 2), cast(2, 1), cast(1, 3)]),
            3: TurnDirective(np_servant=1, skills=[cast(2, 3)]),
            4: TurnDirective(np_servant=1, skills=[cast(1, 2), cast(4, 2, 1), cast(4, 3, 1)],
                             master_skills=[MasterSkillAction(skill=1)]),
        })
    return [rec]


def verify(steps, turns, trace):
    """只将实际施加、实际扣血且与下一回合三槽完全一致的结果交给实机。"""
    from src.strategy.laplace import LaplaceError
    if len(steps) != 4 or not steps[-1]['cleared']:
        raise LaplaceError('南丁第二幕间须在四回合清场')
    effects = [e for e in trace if e['type'] == 'nightingale_field']
    if [(e['wave'], e['turn'], e['wave_turn']) for e in effects] != [(1,1,1), (2,2,1), (3,3,1), (3,4,2)]:
        raise LaplaceError('南丁第二幕间的逐波、逐回合场地轨迹缺失')
    shifts = [e for e in trace if e['type'] == 'nightingale_shift']
    if (len(shifts) != 1 or (shifts[0]['wave'], shifts[0]['turn'], shifts[0]['slot'], shifts[0]['npc'],
            shifts[0]['hp'], shifts[0]['maximum']) != (3,3,2,800692,130688,130688)):
        raise LaplaceError('南丁末波中位敌人没有在第三回合转为第二条血')
    curse = [value for buff, value in shifts[0]['buffs'] if buff == 125]
    dots = [e for e in trace if e['type'] == 'nightingale_dot']
    final_hp = shifts[0]['hp']
    if curse:
        if (len(dots) != 1 or curse != [500] or dots[0]['curse_params'] != curse or
                (dots[0]['wave'], dots[0]['turn'], dots[0]['slot'], dots[0]['npc'], dots[0]['before'],
                 dots[0]['damage'], dots[0]['after']) != (3,3,2,800692,final_hp,sum(curse),final_hp-sum(curse))):
            raise LaplaceError('没有证实南丁中位第二管实际受到的回合末诅咒伤害')
        final_hp = dots[0]['after']
    elif dots:
        raise LaplaceError('南丁中位第二管没有诅咒，但出现未解释的持续伤害')
    if final_hp != turns[3]['slots'][1]:
        raise LaplaceError(f'南丁末波第二管实机开场为 {turns[3]["slots"][1]} HP，原生结算为 {final_hp} HP')
    for event, turn in zip(effects, turns):
        enemies = [s for s in event['actors'] if s['side'] == 'enemy']
        if [(s['slot'], s['hp']) for s in enemies] != [
                (slot, hp) for slot, hp in enumerate(turn['slots'], 1) if hp is not None]:
            raise LaplaceError('南丁指令画面各槽位的敌方血量与场地轨迹不符')
        # The four retained command screens show neither enemy status icon.
        if any(s['buffs'] for s in event['actors']):
            raise LaplaceError(f'南丁第 {event["turn"]} 回合开场的降防或诅咒状态与实机不符')
    if any(e['type'] == 'skill' and e['skill_id'] == 962460 and e['activated'] for e in trace):
        raise LaplaceError('未编入南丁，但其专用场地技能实际发动')
    observed = []
    for index, (step, turn) in enumerate(zip(steps, turns), 1):
        slots = [None, final_hp, None] if index == 4 else turn['slots']
        if ((step['turn'], step['wave'], step['attack_mode']) != (index, turn['wave'], 'np')
                or step['np_servant'] != (2 if index <= 2 else 1)
                or step['enemy_slots'] != slots or step['np_before_attack'] < 100
                or [h['hp'] for h in step['damage']] != [hp for hp in slots if hp is not None]
                or any(h['damage'] < h['hp'] for h in step['damage'])):
            raise LaplaceError('南丁第二幕间实际起始血量、逐敌直伤或宝具充能不符')
        observed.append({'wave': turn['wave'], 'slots': slots})
    return observed
