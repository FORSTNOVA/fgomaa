"""「题材与○○的问题」第二节以玛尔达第二形态的实际剧情胜利为准。"""
from src.strategy.auto_team_builder import AutoTeamBuilder
from src.strategy.battle_plans import SkillAction, TeamStrategy, TurnDirective
from src.strategy.laplace import LaplaceError


PHASE = (912500602, 2)
OPENING_HP = 405108


def check_phase(quest, enemy_sample):
    for source in (quest, enemy_sample):
        if ((source['id'], source['phase']) != PHASE or source['spotId'] != 99003 or source['warId'] != 1003
                or source['isNpcOnly'] or source['restrictions'] or source['flags'] != ['supportSelectAfterScript']
                or [(s['svt']['id'], s['npcSvtFollowerId']) for s in source['supportServants']] != [(2500200, 800251)]
                or [s['scriptId'] for s in source['scripts']] != ['9125060220', '9125060221']
                or len(source['stages']) != 1 or source['stages'][0]['fieldAis'] or source['stages'][0].get('aiAllocations')):
            raise LaplaceError('梵高第二节的关卡绑定、编队或场地已变化')
    enemies = enemy_sample['stages'][0]['enemies']
    forms = [(e['deck'], e['deckId'], e['npcId'], e['svt']['id'], e['svt']['className'], e['hp'],
              e['ai']['aiId'], e['enemyScript'].get('shift', [])) for e in enemies]
    if forms != [('enemy', 2, 801135, 401900, 'rider', OPENING_HP, 808400, [801136, 801137]),
                 ('shift', 1, 801136, 401900, 'rider', 457380, 301140, []),
                 ('shift', 2, 801137, 401900, 'rider', 457380, 1000000, [])]:
        raise LaplaceError('梵高第二节的玛尔达首条、换条顺序或形态 AI 已变化')


def candidate(base, parser):
    attacker, koyan, black_grail = 605100, 604200, 9400480
    if (black_grail not in parser.craft_essences
            or any(s not in parser.servants or parser.servants[s].in_storage for s in (attacker, koyan))):
        return None
    rec = AutoTeamBuilder(parser).recommend_for_quest(quest_id=base.target_quest_id, enemy_classes={'rider': 1},
                                                      dps_id=attacker, ce_id=black_grail)
    rec.party_servant_ids = {1: attacker, 2: koyan, 3: koyan}
    rec.party_ce_details = {1: rec.slot1_ce_detail}
    rec.slot2_support, rec.slot3_friend_support, rec.slot4_backline_support = '光之高扬斯卡娅', '助战 光之高扬斯卡娅', ''
    rec.battle_mode = 'loop'
    rec.direction_name = '河上彦斋击破玛尔达首条'
    rec.strategy = TeamStrategy(id='van_gogh_martha_break', name=rec.direction_name, mystic_code_id=20,
        match_servants=[rec.slot1_dps, rec.slot2_support], turns={1: TurnDirective(np_servant=1,
            skills=[SkillAction(servant=slot, skill=num, target=1)
                    for slot, num in [(1,1), (1,3), (2,1), (2,3), (3,3)]])})
    return rec


def verify(payload, steps, trace):
    collections = payload['data']['ai_data']['collections']
    first = collections['svt:808400']
    first_states = {808400, 808401, 808402, 808403}
    if any(row['id'] not in first_states or row['avals'][0] not in first_states | {0}
           for row in first['mainAis'] + first['relatedAis']):
        raise LaplaceError('玛尔达首条 AI 出现了跨形态的思考跳转')
    rules = collections['svt:301140']['mainAis']
    if len(rules) != 1:
        raise LaplaceError('玛尔达第二形态的敌方回合开始事件已变化')
    row = rules[0]
    if (row['id'], row['idx'], row['actNum'], row['cond'], row['condNegative'], row['vals'],
            row['probability'], row['aiAct']['type'], row['aiAct']['script']) != (
            301140, 1, 'reactionEnemyturnStart', 'none', False, [], 100, 'battleEnd', {}):
        raise LaplaceError('玛尔达第二形态缺少无条件剧情胜利节点')
    second = payload['data']['quest']['stages'][0]['enemies'][1]
    if trace != [dict(type='outcome', wave=1, turn=1, timing='enemy_start', actor=second['name'],
                      node='301140:1', result='won')]:
        raise LaplaceError('未实证玛尔达换条后的敌方回合开始事件 301140:1 结束战斗')
    if len(steps) != 1:
        raise LaplaceError('玛尔达剧情胜利须在首次宝具击破后发生')
    step = steps[0]
    if (step['turn'] != 1 or step['wave'] != 1 or step['attack_mode'] != 'np' or step['np_before_attack'] < 100
            or step['enemy_slots'] != [None, OPENING_HP, None] or not step['cleared'] or step['instant_death_clear']
            or len(step['damage']) != 1 or step['damage'][0]['hp'] != OPENING_HP
            or step['damage'][0]['damage'] < OPENING_HP):
        raise LaplaceError('玛尔达首条的初始槽位、充能或最低宝具伤害不符')
