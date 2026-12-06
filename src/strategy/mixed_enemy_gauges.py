"""从公开关卡的首发与换条引用还原敌方 HUD 槽位。"""

from itertools import zip_longest


def _script(enemy, wave):
    script = enemy['enemyScript']
    front = enemy['deck'] == 'enemy'
    allowed = {'appear', 'shift'} if front else {'shiftClear', 'deathType'}
    if (set(script) - allowed or ('appear' in script and script['appear'] is not True)
            or ('shiftClear' in script and script['shiftClear'] != [])
            or ('deathType' in script and script['deathType'] != 'escape')
            or enemy.get('infoScript') or enemy.get('originalInfoScript')):
        raise ValueError(f"第{wave}波 NPC {enemy['npcId']} 有不支持的敌方脚本：{script}")
    # Atlas 会把末条的 kill=1 解码为逃离演出，把 shiftClear=[0] 解码为空状态列表。
    raw = {}
    for key, value in script.items():
        if key == 'deathType':
            raw['kill'] = 1
        elif key == 'shiftClear':
            raw[key] = [0]
        else:
            raw[key] = value
    if enemy['originalEnemyScript'] != raw:
        raise ValueError(f"第{wave}波 NPC {enemy['npcId']} 的原始敌方脚本与已验证字段不符")
    return script


def mixed_gauge_turns(quest, *, expected_field_ais=None):
    """每回合击破所有在场当前血条时的布局；每项 slots 按右、中、左排列。

    换条记录的 deckId 是换条数据表中的编号，实际位置继承引用它的首发槽。
    这里只描述预期 HUD。每回合的清场和破条伤害须由调用方另行验证。
    """
    if expected_field_ais is not None and len(expected_field_ais) != len(quest['stages']):
        raise ValueError('逐波场地 AI 预期与关卡波数不符')
    turns = []
    has_shift = False
    for wave, stage in enumerate(quest['stages'], 1):
        fields = [] if expected_field_ais is None else expected_field_ais[wave - 1]
        raw = {'aiFieldIds': fields} if fields else {}
        if (stage['wave'] != wave or stage['fieldAis'] != fields
                or stage['originalScript'] != raw or stage.get('aiAllocations') or stage['call']):
            raise ValueError(f'第{wave}波的波次或场地脚本未获支持')
        fronts = {}
        shifts = {}
        shift_deck = set()
        for enemy in stage['enemies']:
            deck, slot, npc, hp = (enemy[k] for k in ('deck', 'deckId', 'npcId', 'hp'))
            if type(hp) is not int or hp <= 0 or type(npc) is not int or npc <= 0 or type(slot) is not int:
                raise ValueError(f'第{wave}波的槽位、NPC 或 HP 无效：{slot}, {npc}, {hp}')
            if deck not in ('enemy', 'shift'):
                raise ValueError(f'第{wave}波的敌方卡组 {deck} 未获支持')
            script = _script(enemy, wave)
            if deck == 'enemy':
                if slot not in (1, 2, 3) or slot in fronts:
                    raise ValueError(f'第{wave}波首发槽{slot}重复或超出三个 HUD 槽')
                refs = script['shift'] if 'shift' in script else []
                if not isinstance(refs, list) or any(type(ref) is not int or ref <= 0 for ref in refs):
                    raise ValueError(f'第{wave}波 NPC {npc} 的换条引用格式错误')
                fronts[slot] = (npc, hp, refs)
            else:
                if npc in shifts or slot < 1 or slot in shift_deck:
                    raise ValueError(f'第{wave}波换条 NPC {npc} 或换条卡组编号 {slot} 不唯一')
                shifts[npc] = hp
                shift_deck.add(slot)

        if not fronts:
            raise ValueError(f'第{wave}波没有首发敌人')
        if any(npc in shifts for npc, _, _ in fronts.values()):
            raise ValueError(f'第{wave}波的换条 NPC 与首发 NPC 身份冲突')
        bars = [[], [], []]
        for slot, (_, hp, refs) in fronts.items():
            bars[slot - 1].append(hp)
            for ref in refs:
                if ref not in shifts:
                    raise ValueError(f'第{wave}波首发槽{slot}的换条 NPC {ref} 缺失或被多次引用')
                bars[slot - 1].append(shifts.pop(ref))
                has_shift = True
        if shifts:
            raise ValueError(f'第{wave}波有未绑定首发槽的换条 NPC：{sorted(shifts)}')
        turns.extend({'wave': wave, 'slots': list(slots)} for slots in zip_longest(*bars))
    if not has_shift:
        raise ValueError('关卡未包含换条 NPC')
    return turns


def verify_np_turns(steps, turns, np_slots):
    """核实每个 HUD 槽、同次攻击的实际目标和致死伤害；破条回合不能误报波次结束。"""
    from src.strategy.laplace import LaplaceError
    if not turns or len(steps) != len(turns) or len(np_slots) != len(turns):
        raise LaplaceError('混合换条的原生步骤、预期布局和宝具行动数不一致')
    for i,(step,turn) in enumerate(zip(steps,turns,strict=True),1):
        next_wave = turns[i]['wave'] if i < len(turns) else turn['wave']
        wave_finished = i == len(turns) or next_wave != turn['wave']
        hps = [hp for hp in turn['slots'] if hp is not None]
        targets = [(e['name'],e['hp']) for e in step['enemies']]
        hits = step['damage']
        if ((step['turn'],step['wave'],step['wave_after']) != (i,turn['wave'],next_wave)
                or step['enemy_slots'] != turn['slots'] or [hp for _,hp in targets] != hps
                or [(hit['target'],hit['hp']) for hit in hits] != targets
                or any(not hit['damage'] >= hit['hp'] for hit in hits)
                or step['attack_mode'] != 'np' or step['np_servant'] != np_slots[i-1]
                or not step['np_before_attack'] >= 100 or step['instant_death_clear']
                or step['cleared'] is not wave_finished):
            raise LaplaceError(f'混合换条第{i}回合的场上血条、宝具伤害或清场结果不符')
