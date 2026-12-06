"""白奇美拉破条只验首回合确实不能行动的两发蓝宝具路线。"""
from src.strategy.auto_team_builder import AutoTeamBuilder
from src.strategy.battle_plans import MasterSkillAction, SkillAction, TeamStrategy, TurnDirective
from src.strategy.laplace import LaplaceError, UnsupportedGuestAI


def check_stage(quest, npc):
    if (npc is not None or quest['restrictions'] or quest['flags'] or len(quest['stages']) != 1):
        raise UnsupportedGuestAI('黑狼第三阶段的编队或战斗条件已变更')
    stage = quest['stages'][0]
    forms = [(e['deck'], e['deckId'], e['npcId'], e['svt']['id'], e['svt']['className'],
              e['ai']['aiId'], e['hp'], e['enemyScript']) for e in stage['enemies']]
    if (stage['fieldAis'] != [{'day': 0, 'id': 802190}] or stage.get('aiAllocations') or forms != [
            ('enemy', 2, 800726, 9933400, 'ruler', 802110, 116455, {'appear': True, 'shift': [800727]}),
            ('shift', 1, 800727, 9933400, 'ruler', 802120, 203840, {'shiftClear': []})]):
        raise UnsupportedGuestAI('黑狼第三阶段的奇美拉、换条或场地已变化')


def candidate(base, parser):
    galatea, caster, ce = 703900, 504500, 9408260
    if ce not in parser.craft_essences or any(s not in parser.servants or parser.servants[s].in_storage
                                             for s in (galatea, caster)):
        return None
    rec = AutoTeamBuilder(parser).recommend_for_quest(quest_id=base.target_quest_id,
        enemy_classes={'ruler': 1}, dps_id=galatea, ce_id=ce)
    rec.battle_mode = 'loop'
    rec.party_servant_ids = {1: galatea, 2: caster, 3: caster}
    rec.party_ce_details = {1: rec.slot1_ce_detail}
    rec.slot2_support, rec.slot3_friend_support = '阿尔托莉雅·Caster', '助战 阿尔托莉雅·Caster'
    rec.slot4_backline_support = ''
    def skill(slot, num, target=None):
        return SkillAction(servant=slot, skill=num, target=target)
    rec.direction_name = '伽拉忒亚双术呆两连发，战斗服眩晕跨条'
    rec.strategy = TeamStrategy(id='lobo_p3_galatea', name=rec.direction_name, mystic_code_id=20,
        match_servants=[rec.slot1_dps, rec.slot2_support], turns={
            1: TurnDirective(np_servant=1, skills=[skill(2,1),skill(2,3,1),skill(3,3,1),
                skill(1,1),skill(1,2),skill(1,3)], master_skills=[MasterSkillAction(skill=2)]),
            2: TurnDirective(np_servant=1, skills=[skill(3,1),skill(2,2,1),skill(3,2,1)],
                master_skills=[MasterSkillAction(skill=1)])})
    return rec


def verify(steps, trace):
    expected = {'npc_id':800727,'slot':2,'hp':203840,'skill_id':980005,'buff_id':178,'can_attack':False}
    if (len(steps) != 2 or steps[0].get('break_gandr') != expected
            or steps[0]['break_gandr']['can_attack'] is not False):
        raise LaplaceError('缺少黑狼换条后Gandr仍有效且不能行动的原生证明')
    events = [(e['turn'],e['timing'],e['node'],e['action']) for e in trace if e['type']=='presentation']
    if len(trace) != 2 or events != [(t,'field:turnStart','802190:2','none') for t in (1,2)]:
        raise LaplaceError('黑狼场地未在两个回合分别确认无效果')
    for turn,(step,hp) in enumerate(zip(steps,(116455,203840)),1):
        if (step['turn'] != turn or step['wave'] != 1 or step['enemy_slots'] != [None,hp,None]
                or step['np_servant'] != 1 or step['np_before_attack'] < 100 or len(step['damage']) != 1
                or step['damage'][0]['hp'] != hp or step['damage'][0]['damage'] < hp):
            raise LaplaceError(f'黑狼第{turn}回合中槽血量、充能或宝具击破未证实')
