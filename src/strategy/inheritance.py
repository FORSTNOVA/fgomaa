"""「被继承之物」开场。转录实际战斗个体，不把普通曼迪卡尔多视为剧情客将。"""

from collections import Counter


# (skill, AI node, source). The order is before the first player action.
OPENINGS = {
    1: [(965276, 803915, 'advice')],
    2: [(965250, 804000, 'enemy_full'), (965277, 803925, 'advice')],
    3: [(965260, 803725, 'boss'), (965278, 803935, 'advice')],
    4: [(965261, 803735, 'boss'), (965279, 803945, 'advice')],
    5: [(965262, 803745, 'boss'), (965281, 803955, 'advice')],
}


def opening_skills(quest):
    from src.strategy.interlude import inheritance_guest
    npc = inheritance_guest(quest)
    if 'detail' not in npc or npc['detail'] is None:
        raise ValueError('曼迪卡尔多缺少实际参战快照，无法验证6010')
    guest_traits = {t['id'] for t in npc['detail']['traits']} - {t['id'] for t in npc['svt']['traits']}
    if guest_traits != {6010}:
        raise ValueError('曼迪卡尔多的战斗个体专属特性已变化')
    stage, = quest['stages']
    rules = OPENINGS[quest['phase']]
    if [a['id'] for a in stage['fieldAis']] != [node for _, node, source in rules if source != 'boss']:
        raise ValueError('被继承之物的开场场地与阶段不符')
    for _, node, source in rules:
        if source == 'boss' and (len(stage['enemies']) != 1 or stage['enemies'][0]['ai']['aiId'] != node):
            raise ValueError('被继承之物的首领与开场技能不符')
    return [skill_id for skill_id, _, _ in rules]


def verify_opening(data, team, trace):
    from src.strategy.laplace import LaplaceError
    quest = data['quest']
    phase = quest['phase']
    skills = {s['id']: s for s in data['base_skills']}
    expected_ids = opening_skills(quest)
    effects = [e for e in trace if e['type'] == 'inheritance_effect']
    casts = [e for e in trace if e['type'] == 'skill' and e['skill_id'] in expected_ids]
    if ([e['skill_id'] for e in effects] != expected_ids or [c['skill_id'] for c in casts] != expected_ids
            or not all(c['activated'] for c in casts)):
        raise LaplaceError('被继承之物开场漏施、重复或施放顺序不符')
    enemies = quest['stages'][0]['enemies']
    participants = {('player', a['party_slot']): a['svt_id'] for a in team}
    participants.update({('enemy', e['deckId']): e['svt']['id'] for e in enemies})
    guest_slot, = [a['party_slot'] for a in team if a.get('is_npc') and a['svt_id'] == 403900]
    if guest_slot not in (1, 2, 3):
        raise LaplaceError('曼迪卡尔多未在首发')
    for effect, cast, (skill_id, node, source) in zip(effects, casts, OPENINGS[phase]):
        timing, turn = ('wave_start', 0) if source == 'boss' else ('field:turnStart', 1)
        if any((e['node'], e['timing'], e['wave'], e['turn']) != (f'{node}:1', timing, 1, turn)
               for e in (effect, cast)):
            raise LaplaceError('被继承之物的开场时机或来源节点不符')
        boss = enemies[0] if source == 'boss' else None
        if (effect['source_npc'], effect['source_slot']) != ((boss['npcId'], boss['deckId']) if boss else (None, None)):
            raise LaplaceError('被继承之物开场施加者不符')
        expected_buffs = Counter()
        for func in skills[skill_id]['functions']:
            target, traits = {'advice': ('ptAll', [6010]), 'enemy_full': ('enemyFull', []),
                              'boss': ('self', [])}[source]
            if func['funcTargetType'] != target or [v['id'] for v in func['functvals']] != traits:
                raise LaplaceError('被继承之物开场作用对象配置已变化')
            vals = func['svals'][0]
            if func['funcType'] == 'hastenNpturn' and skill_id == 965262:
                if (vals['Value'], effect['charge_before'], effect['charge_after']) != (10, 0, boss['chargeTurn']):
                    raise LaplaceError('李书文开场充能未从零达到满格')
            elif func['funcType'] in ('addStateShort', 'addState'):
                buff, = func['buffs']
                expected_buffs[(buff['id'], vals['Value'], vals['Turn'], vals['Count'])] += 1
            else:
                raise LaplaceError('被继承之物出现尚未核验的开场技能效果')
        actual = effect['participants']
        if (len(actual) != len(participants) or
                {(p['side'], p['slot']): p['svt_id'] for p in actual} != participants):
            raise LaplaceError('被继承之物开场参与者或候补不完整')
        for p in actual:
            guest = (p['side'], p['slot']) == ('player', guest_slot)
            if p['has_marker'] != guest:
                raise LaplaceError('6010专属特性归属不符')
            applies = guest if source == 'advice' else p['side'] == 'enemy'
            if Counter(map(tuple, p['buffs'])) != (expected_buffs if applies else Counter()):
                raise LaplaceError('被继承之物开场受益者、技能效果值、持续时间或次数不符')
