"""「题材与○○的问题」第四节：泳装武藏与双术呆三波连续宝具。"""
from collections import Counter

from src.strategy.auto_team_builder import AutoTeamBuilder
from src.strategy.battle_plans import SkillAction, TeamStrategy, TurnDirective
from src.strategy.laplace import LaplaceError


PHASE = (912500602, 4)
PARTY = (703600, 504500, 504500, 2800100)
BLACK_GRAIL = 9400480
WAVES = (
    ((801138, 'assassin', 24640), (801140, 'saber', 24867), (801142, 'alterEgo', 25133)),
    ((801140, 'saber', 36230), (801141, 'rider', 36500), (801139, 'berserker', 39956)),
    ((801143, 'assassin', 72837), (801144, 'berserker', 73650), (801145, 'alterEgo', 113851)),
)


def check_phase(region_quest, sample):
    fields = ([{'day': 0, 'id': 808440}], [], [{'day': 0, 'id': 808450}])
    for q in (region_quest, sample):
        if ((q['id'], q['phase']) != PHASE or (q['warId'], q['spotId']) != (1003, 99003)
                or q['flags'] != ['supportSelectAfterScript'] or q['restrictions'] or q['isNpcOnly']
                or [s['scriptId'] for s in q['scripts']] != ['9125060240']
                or [(s['svt']['id'], s['npcSvtFollowerId']) for s in q['supportServants']]
                != [(2500200, 800251), (401900, 800252)] or len(q['stages']) != 3):
            raise LaplaceError('梵高第四节的阶段、助战或波次已变化')
        for n, (stage, field) in enumerate(zip(q['stages'], fields), 1):
            if (stage['wave'] != n or stage['fieldAis'] != field or stage['call'] or stage.get('aiAllocations')
                    or stage['originalScript'] != ({'aiFieldIds': field} if field else {})):
                raise LaplaceError(f'梵高第四节第{n}波的场地或增援已变化')
    for n, (stage, expected) in enumerate(zip(sample['stages'], WAVES), 1):
        enemies = stage['enemies']
        if tuple((e['npcId'], e['svt']['className'], e['hp']) for e in enemies) != expected:
            raise LaplaceError(f'梵高第四节第{n}波的三个敌人或血量已变化')
        for slot, e in enumerate(enemies, 1):
            passive = e['classPassive']
            if ((e['deck'], e['deckId'], e['svt']['id'], e['ai']['aiId']) != ('enemy', slot, 600500, 808410)
                    or e['enemyScript'] != ({'appear': True} if (n, slot) == (3,3) else {})
                    or e['infoScript'] or any(t['id'] == 2500600 for t in e['traits'])
                    or [s['id'] for s in passive['classPassive']] != [50551]
                    or passive['addPassive'] or passive['appendPassiveSkillIds'] or passive['appendPassiveSkillLvs']):
                raise LaplaceError(f'梵高第四节第{n}波第{slot}槽的模型、AI或被动已变化')


def directives():
    opening = [(2,1,None), (2,2,1), (2,3,1), (3,1,None), (3,3,1), (1,2,None), (1,3,None), (3,2,1)]
    return {1: TurnDirective(skills=[SkillAction(servant=s, skill=n, target=t) for s,n,t in opening]),
            2: TurnDirective(), 3: TurnDirective()}


def candidate(base, parser):
    if (any(s not in parser.servants or parser.servants[s].in_storage for s in set(PARTY))
            or BLACK_GRAIL not in parser.craft_essences or not parser.craft_essences[BLACK_GRAIL].is_mlb):
        raise LaplaceError('梵高第四节缺少已验证队伍所需从者或满破黑杯')
    rec = AutoTeamBuilder(parser).recommend_for_quest(
        quest_id=base.target_quest_id, enemy_classes=Counter(c for w in WAVES for _,c,_ in w),
        dps_id=PARTY[0], ce_id=BLACK_GRAIL)
    rec.party_servant_ids = dict(enumerate(PARTY, 1))
    rec.slot2_support, rec.slot3_friend_support = '阿尔托莉雅·Caster', '助战 阿尔托莉雅·Caster'
    rec.slot4_backline_support = '奥伯龙'
    rec.party_ce_details = {1: rec.slot1_ce_detail}
    rec.battle_mode, rec.direction = 'loop', 'Arts'
    rec.direction_name = '泳装武藏双术呆三波宝具'
    rec.strategy = TeamStrategy(id='van_gogh_p4_musashi', name=rec.direction_name, mystic_code_id=20,
                                match_servants=[rec.slot1_dps, rec.slot2_support], turns=directives())
    return rec


def check_request(request):
    team = request['team']
    if ((request['quest_id'], request['phase']) != PHASE or request['battle_mode'] != 'loop'
            or request['allow_facecards'] or request['turn_limit'] != 3 or request['reaction_skills'] != [968997]
            or [(s['party_slot'], s['svt_id'], s['is_friend']) for s in team]
            != [(n, sid, n == 3) for n, sid in enumerate(PARTY, 1)]
            or team[0]['ce']['ce_id'] != BLACK_GRAIL or not team[0]['ce']['is_mlb']
            or any(s.get('ce') for s in team[1:])):
        raise LaplaceError('梵高第四节仅验证指定无梵高队伍、满破黑杯与三回合群体宝具')
    check_turns(request['strategy']['turns'])


def check_turns(turns):
    # _prepare 提供整型回合，原生 JSON 返回字符串。都比较实际执行的完整指令。
    if {int(n): t for n, t in turns.items()} != {n: t.model_dump() for n,t in directives().items()}:
        raise LaplaceError('梵高第四节要求第一回合完成施放、全程不换人，三次宝具均来自武藏')


def verify(payload, result):
    validation = result['validation']
    data = payload['data']
    check_request(payload['request'])
    check_turns(result['compiled_strategy']['turns'])
    check_turns(validation['compiled_strategy']['turns'])
    if (not validation['success'] or not validation['strict'] or validation['dynamic'] or validation['random'] != 900
            or not validation['guards'] or validation['battle_errors'] or len(validation['steps']) != 3):
        raise LaplaceError('未取得最低浮动900的严格三回合结果')
    collections = data['ai_data']['collections']
    if set(collections) != {'field:808440','field:808450','svt:808410'}:
        raise LaplaceError('梵高第四节敌方或场地AI数据不完整')
    fields = []
    for name in ('field:808440', 'field:808450'):
        graph = collections[name]
        for row in graph['mainAis'] + graph['relatedAis']:
            if (row['actNum'] != 'anytime' or row['timing'] != 1 or row['condNegative']
                    or row['probability'] != 100 or row['aiAct']['script']):
                raise LaplaceError('梵高第四节的开场时机或概率已变化')
            act = row['aiAct']
            fields.append((row['id'],row['idx'],row['cond'],row['vals'],act['type'],act.get('skillId'),row['avals']))
    if fields != [
            (808440,1,'checkOpponentAllIndividuality',[2500600],'changeThinking',None,[808441,0]),
            (808440,2,'none',[],'none',None,[0,0]), (808441,1,'none',[],'skillId',968996,[808442,0]),
            (808442,1,'none',[],'none',None,[0,0]), (808450,1,'none',[],'skillId',968997,[808451,0]),
            (808451,1,'none',[],'none',None,[0,0])]:
        raise LaplaceError('梵高身份条件或第三波敌方场地技能已变化')
    enemy_ai = collections['svt:808410']
    enemy_rows = enemy_ai['mainAis'] + enemy_ai['relatedAis']
    if (any(r['actNum'] != 'anytime' or r['condNegative'] or r['aiAct']['script'] for r in enemy_rows)
            or [(r['id'],r['idx'],r['cond'],r['vals'],r['probability'],r['aiAct']['type'],r['avals'])
                for r in enemy_rows] != [
                    (808410,1,'none',[],100,'attack',[0,0]),
                    (808410,2,'actcountThisturn',[0],100,'changeThinking',[808411,0]),
                    (808411,1,'none',[],70,'attack',[808410,0]),
                    (808411,2,'hpLower',[500],10,'skill1',[808412,0]),
                    (808411,3,'checkOpponentBuffIndividuality',[3004],10,'skill2',[808410,0]),
                    (808411,4,'checkPtHpLower',[800],10,'skill3',[808410,0]),
                    (808412,1,'none',[],100,'attack',[0,0]),
                    (808412,2,'actcountThisturn',[0],100,'changeThinking',[808413,0]),
                    (808413,1,'none',[],70,'attack',[808412,0]),
                    (808413,2,'checkOpponentBuffIndividuality',[3004],15,'skill2',[808412,0]),
                    (808413,3,'checkPtHpLower',[800],15,'skill3',[808412,0])]):
        raise LaplaceError('808410及三个关联状态的半血条件、行动或跳转已变化')
    effects = [f for s in data['base_skills'] if s['id'] == 968997 for f in s['functions']]
    if ([(f['funcType'], f['funcTargetType'], [(b['id'],b['type']) for b in f['buffs']]) for f in effects]
            != [('addState','enemyAll',[(144,'upCriticalrate')]), ('addState','enemyAll',[(142,'upCriticaldamage')])]
            or any([(s['Rate'],s['Turn'],s['Count'],s['Value']) for s in f['svals']] != [(1000,-1,-1,200)]
                   for f in effects)):
        raise LaplaceError('968997未确认只对敌方全体永久增加20%暴击率与暴击威力')
    steps = validation['steps']
    trace = validation['reaction_trace']
    if (len(trace) != 2 or trace[0] != dict(type='presentation',wave=1,turn=0,timing='field:waveStart',
                                            node='808440:2',action='none')):
        raise LaplaceError('未确认无梵高开场或出现额外行动')
    field = trace[1]
    if ((field['type'],field['wave'],field['turn'],field['timing'],field['node'],field['skill_id'],field['activated'])
            != ('skill',3,2,'field:waveStart','808450:1',968997,True)
            or field['target'] not in {e['name'] for e in steps[2]['enemies']}):
        raise LaplaceError('未确认第三波808450对敌方发动968997')
    for n, (step, expected) in enumerate(zip(steps,WAVES),1):
        if ((step['turn'],step['wave'],step['wave_after'],step['np_servant'],step['attack_mode'])
                != (n,n,min(3,n+1),1,'np') or not step['cleared'] or step['instant_death_clear']
                or step['np_before_attack'] < 100 or [e['hp'] for e in step['enemies']] != [hp for _,_,hp in expected]
                or len(step['damage']) != 3):
            raise LaplaceError(f'梵高第四节第{n}回合的三槽血量、宝具或清场不符')
        for e, hit in zip(step['enemies'],step['damage']):
            if (hit['target'],hit['hp']) != (e['name'],e['hp']) or hit['damage'] < e['hp']:
                raise LaplaceError(f'梵高第四节第{n}波存在未被同次宝具击破的敌人')
        if n < 3 and (sum(round(hit['np_gain']*100) for hit in step['damage']) < 10000
                      or step['np_after_turn'] < 100):
            raise LaplaceError(f'梵高第四节第{n}波宝具回收未达到100%')
