"""国服幕间：实机列表选关、剧情推进和阶段结算证据。"""
import re
import time
from collections import Counter
from pathlib import Path
import cv2
import numpy as np
from PIL import Image

from src.strategy import rank_up
from src.strategy.screen_detector import GameScreen

WAR = 1003
LABEL = '幕间物语'


class SkippableQuestError(ValueError):
    """幕间分支或特殊编队限制等可安全跳过并继续后续列表关卡的异常。"""


def mixed_gauge_interlude(quest_id, phase):
    if quest_id == 91702002 and phase in (1, 2):
        from src.strategy import beowulf_second_interlude
        return beowulf_second_interlude
    if (quest_id, phase) == (91702302, 2):
        from src.strategy import raikou_second_interlude
        return raikou_second_interlude
    return None


def supported(entry):
    phases = entry['phases']
    return (entry['kind'] == 'friendship' and entry['after_clear'] == 'close'
            and entry['consume_type'] == 'ap' and bool(phases)
            and phases == list(range(1, max(phases) + 1))
            and 'branch' not in entry['flags'])


def has_list_card(entry):
    # 这些剧情分支共用各自主线的三阶段卡片，不会单独出现在列表中。
    return entry['kind'] == 'friendship' and entry['id'] not in (91404791, 91603791, 91603792)


def public_cards(bindings):
    return [dict(quest_id=key, game_id=e['id'], war_id=e['war_id'], name=e['name'],
                 war=e['war'], spot=e['spot'], kind=e['kind'], phase=e['phase'],
                 phases=e['phases'], ap=e['ap'], flags=e.get('flags', []),
                 supported=supported(e))
            for key, e in bindings.items() if has_list_card(e)]


def top_open_card(engine, entries, *, skip_ids=(), skip_unsupported=True):
    return rank_up.top_open_card(engine, entries, label=LABEL, skip_ids=skip_ids, skip_unsupported=skip_unsupported)


def inheritance_guest(quest):
    rules = [(r['restriction']['id'], r['restriction']['type'], r['restriction']['rangeType'],
              r['restriction']['targetVals'], r['restriction']['targetVals2']) for r in quest['restrictions']]
    expected = [(91000049, 'individuality', 'notEqual', [603600], []),
                (91000050, 'fixedSupportPosition', 'equal', [1, 2, 3], [])]
    guests = quest['supportServants']
    if (quest['phase'] not in range(1, 6) or not quest['isNpcOnly'] or sorted(rules) != expected
            or 'supportSelectAfterScript' not in quest['flags']
            or {'supportOnlyBattle', 'supportOnlyForceBattle', 'noSupportList'}.intersection(quest['flags'])
            or len(guests) != 1 or guests[0]['svt']['id'] != 403900
            or guests[0]['npcSvtFollowerId'] != 800173 or guests[0]['releaseConditions']
            or len(guests[0]['equips']) > 1 or 'hideSupport' in guests[0]['flags']):
        raise ValueError('被继承之物的暗匿者李书文禁用、前排限制或唯一剧情曼迪卡尔多已变化')
    return guests[0]


def excluded_servant(quest):
    if quest.get('id') == 91603602:
        inheritance_guest(quest)
        return 603600
    rows = quest.get('restrictions')
    if not rows or len(rows) != 1 or 'restriction' not in rows[0]:
        return None
    rule = rows[0]['restriction']
    # individuality 也能指向特性。这里只接受已核对的单一从者禁用规则。
    sid = {91000007: 102900, 91000016: 600500, 91000031: 403200, 91000040: 602100, 91000145: 404300}.get(rule['id'])
    if (sid is not None and rule['type'] == 'individuality' and rule['rangeType'] == 'notEqual'
            and rule['targetVals'] == [sid] and not rule['targetVals2']):
        return sid
    return None


def gauge_hit_points(quest):
    """单敌人、一面、顺序换血条；保留实际敌人条目顺序以外的 ID 绑定。"""
    if len(quest['stages']) != 1:
        return []
    return stage_gauge_hp(quest['stages'][0])


def yan_qing_forms(quest):
    stage, = quest['stages']
    bars = stage_gauge_hp(stage)
    first, = [e for e in stage['enemies'] if e['deck']=='enemy']
    enemies = {e['npcId']:e for e in stage['enemies']}
    forms = [first, *(enemies[sid] for sid in first['enemyScript']['shift'])]
    expected = [(800652,9938850,'berserker',106672),(800653,602600,'assassin',231624),
                (800654,9100114,'rider',109112)]
    if ([(e['npcId'],e['svt']['id'],e['svt']['className'],e['hp']) for e in forms] != expected
            or bars != [e['hp'] for e in forms] or stage['fieldAis']):
        raise ValueError('某位侠客之死末段敌方形态、职阶或血条顺序已变化')
    return [dict(npc_id=e['npcId'],svt_id=e['svt']['id'],class_id=e['svt']['classId'],
                 class_name=e['svt']['className'],hp=e['hp'], ai_id=e['ai']['aiId'],
                 np_id=e['noblePhantasm']['noblePhantasmId'],
                 active_skills=[e['skills'][f'skillId{i}'] for i in (1,2,3)])
            for e in forms]


def reinforcement_batches(quest):
    """普通增援每次最多三名；波次序号可连续重复。"""
    if quest.get('type') != 'friendship':
        return []
    batches = []
    for wave, stage in enumerate(quest['stages'], 1):
        enemies = stage['enemies']
        if (quest.get('id'), quest.get('phase'), wave) == (911100501, 2, 1):
            fields = [{'day':0, 'id':802180}]
            if stage['fieldAis'] != fields or stage['originalScript'] != {'aiFieldIds':fields}:
                return []
        elif stage.get('fieldAis') or stage.get('originalScript'):
            return []
        if (not enemies or stage.get('aiAllocations') or stage.get('call') or any(
                    e['deck'] != 'enemy' or set(e['enemyScript']) - {'appear', 'deathType'}
                    or ('deathType' in e['enemyScript'] and e['enemyScript']['deathType'] != 'escape')
                    for e in enemies)):
            return []
        for start in range(0, len(enemies), 3):
            batches.append({'wave': wave, 'hp': sorted(e['hp'] for e in enemies[start:start + 3])})
    return batches if len(batches) > len(quest['stages']) else []


def cleared_reinforcement_batches(steps, batches):
    if len(steps) != len(batches) or not steps or not steps[-1]['cleared']:
        return False
    for index, (step, expected) in enumerate(zip(steps, batches)):
        if (step['wave'] != expected['wave'] or step['attack_mode'] != 'np'
                or sorted(enemy['hp'] for enemy in step['enemies']) != expected['hp']
                or sorted(hit['hp'] for hit in step['damage']) != expected['hp']
                or any(hit['damage'] < hit['hp'] for hit in step['damage'])):
            return False
        if index + 1 < len(steps):
            next_wave = batches[index + 1]['wave']
            if step['wave_after'] != next_wave or (
                    next_wave == step['wave'] and not step.get('reinforcements_arrived')):
                return False
    return True


def stage_gauge_hp(stage):
    enemies = stage['enemies']
    front = [e for e in enemies if e.get('deck') == 'enemy']
    if len(front) != 1:
        return []
    shifts = front[0].get('enemyScript', {}).get('shift', [])
    if not 1 <= len(shifts) <= 2:
        return []
    bars = {e['npcId']: e['hp'] for e in enemies if e.get('deck') == 'shift'}
    if len(enemies) != len(shifts)+1 or set(bars) != set(shifts):
        return []
    return [front[0]['hp'], *(bars[n] for n in shifts)]


def taigong_reinforcements(stage):
    enemies = stage['enemies']
    front = [e for e in enemies if e['deck'] == 'enemy']
    shifts = [e for e in enemies if e['deck'] == 'shift']
    return (len(enemies) == 7 and len(front) == 6 and len(shifts) == 1
            and [e['deckId'] for e in front] == [1,2,3,4,5,6]
            and front[0]['npcId'] == 801208 and front[0]['ai']['aiId'] == 808920
            and front[0]['enemyScript']['shift'] == [801209]
            and shifts[0]['npcId'] == 801209 and shifts[0]['ai']['aiId'] == 808930
            and all(not e['enemyScript'].get('shift') for e in front[1:]))


def danzo_gauge_turns(quest):
    """中位忌灵转为段藏；三处 HP 依次对应敌方 deck 1、2、3。"""
    expected = [
        [(800303,'enemy',1,50120), (800303,'enemy',2,58797), (800303,'enemy',3,50120)],
        [(800303,'enemy',1,68011), (800304,'enemy',2,86895), (800303,'enemy',3,68011),
         (800305,'shift',1,220050)],
    ]
    actual = [[(e['npcId'], e['deck'], e['deckId'], e['hp']) for e in s['enemies']] for s in quest['stages']]
    if actual != expected or any(s.get('fieldAis') or s.get('aiAllocations') for s in quest['stages']):
        raise ValueError('以刃断其心的敌方槽位、HP或场地配置变化，停止出击')
    enemies = quest['stages'][1]['enemies']
    shifted = [e['enemyScript'].get('shift', []) for s in quest['stages'] for e in s['enemies']]
    if shifted != [[],[],[],[],[800305],[],[]] or enemies[-1]['ai']['aiId'] != 801050:
        raise ValueError('以刃断其心的中位破条或段藏 AI 变化，停止出击')
    return [{'wave':1, 'slots':[50120,58797,50120]}, {'wave':2, 'slots':[68011,86895,68011]},
            {'wave':2, 'slots':[None,220050,None]}]


def verify_gauge_turn(gauges, expected_turn, wave, turn, ocr, *, image=None, followup_hp=None, card_colors=()):
    if wave != 1 or turn != expected_turn or not 1 <= turn <= len(gauges):
        raise ValueError(f'换血条战斗进度不符：第{wave}波第{turn}回合，预期第{expected_turn}回合')
    hp = gauges[turn-1]
    if followup_hp is None:
        allowed = [hp]
    else:
        card_ids = {'Arts': '1', 'Buster': '2', 'Quick': '3'}
        key = '+'.join(card_ids[color] for color in card_colors)
        if key not in followup_hp:
            raise ValueError(f'未核实上一回合宝具后的两张指令卡颜色：{card_colors}')
        allowed = followup_hp[key]
    spellings = {text for value in allowed for text in
                 (str(value), format(value, ','), format(value, ',').replace(',', '.'))}
    if any(rank_up.clean(text) in spellings and score >= .65
           and 0 <= sum(p[1] for p in box)/4 <= 235 for box, text, score in ocr):
        return
    if image is not None:
        frame = image if image.size == (1920, 1080) else image.resize((1920, 1080))
        # 单体首领可能占据中间或右侧敌方槽位，两处均核对完整 HP。
        for left in (543, 918):
            crop = frame.crop((left, 56, left + 180, 103)).convert('RGB')
            result, _ = rank_up.ScreenDetector.get_ocr().text_recognizer(
                np.asarray(crop.resize((crop.width * 3, crop.height * 3))))
            if len(result) == 1 and result[0][1] >= .65 and rank_up.clean(result[0][0]) in spellings:
                return
    raise ValueError(f'未从敌方血条核对第{turn}回合的 {allowed} HP，保留战斗现场')


ENEMY_SLOT_ORIGINS = (750, 375, 0)  # 1920×1080 指令画面从右到左的 A/B/C 槽。


def _enemy_hp_value(label, confidence):
    text = label.strip().replace('，', ',')
    if confidence >= .60 and re.fullmatch(r'[1-9][0-9]*|[1-9][0-9]{0,2}([,.])[0-9]{3}(?:\1[0-9]{3})*', text):
        return int(text.replace(',', '').replace('.', ''))
    return None


def _slot_has_red_bar(image, x):
    pixels = np.asarray(image.crop((x+145, 58, x+205, 74)).convert('RGB'))
    red = (pixels[:,:,0] > 135) & (pixels[:,:,1] < 38) & (pixels[:,:,2] < 95)
    return red.mean() >= .80


def _enemy_hud_slots(image):
    crops = [image.crop((1314, 54, 1458, 118)).convert('RGB')]
    for x in ENEMY_SLOT_ORIGINS:
        crops.append(image.crop((x+89, 1, x+168, 29)).convert('RGB'))
        raw_hp = image.crop((x+159, 58, x+335, 97)).convert('RGB')
        rgb = np.asarray(raw_hp)
        # 保留原图和提取的白色笔画两份证据；若读到不同数字，则该槽未获确认。
        low = rgb.min(axis=2)
        white = (low > 145) & (rgb.max(axis=2) - low < 55)
        crops.extend((raw_hp, Image.fromarray(white.astype(np.uint8) * 255).convert('RGB')))
    readings, _ = rank_up.ScreenDetector.get_ocr().text_recognizer(
        [np.asarray(c.resize((c.width*2, c.height*2))) for c in crops])
    (remaining, remaining_score), *slots = readings
    physical_slots = []
    for x, (level, level_score), raw_hp, white_hp in zip(ENEMY_SLOT_ORIGINS, slots[::3], slots[1::3], slots[2::3], strict=True):
        hp_values = {_enemy_hp_value(*raw_hp), _enemy_hp_value(*white_hp)} - {None}
        if len(hp_values) > 1:
            raise ValueError(f'敌方槽位 {ENEMY_SLOT_ORIGINS.index(x)+1} 的 HP 识别结果冲突：{sorted(hp_values)}')
        hp = next(iter(hp_values)) if hp_values else None
        has_level = level_score >= .60 and re.fullmatch(r'等级\d+', level.strip())
        physical_slots.append((bool(_slot_has_red_bar(image, x) or has_level), hp))
    return physical_slots, remaining, remaining_score


def _local_enemy_hud(image):
    slots, remaining, remaining_score = _enemy_hud_slots(image)
    # 普通增援接口保留场上人数及未读全的标记；混合破条另行核对每个物理位置。
    actual = [hp if occupied else None for occupied, hp in slots if occupied or hp is not None]
    return actual, remaining, remaining_score


def verify_mixed_gauge_turn(engine, schedule, expected_turn, wave, turn, quest_id, phase):
    image = engine._last_screen_image
    evidence = engine.first_clear_observation_dir / f'{quest_id}_phase{phase}_wave{wave}_turn{turn}_slots_{time.time_ns()}.png'
    image.save(evidence)
    if turn != expected_turn or not 1 <= turn <= len(schedule) or schedule[turn-1]['wave'] != wave:
        raise ValueError(f'多敌破条实机第{wave}波第{turn}回合与模拟进度不符；截图 {evidence}')
    expected = schedule[turn-1]['slots']
    slots, remaining, score = _enemy_hud_slots(image)
    # 命中半个证据（只有等级/血条或只有数字）不能代表空槽或完整血量。
    wanted = [(hp is not None, hp) for hp in expected]
    count = sum(hp is not None for hp in expected)
    if slots != wanted or (count < 3 and (score < .60 or remaining.strip() != f'还剩{count}名')):
        raise ValueError(f'多敌破条第{wave}波第{turn}回合右中左预期{expected}，实读{slots}，'
                         f'敌方单位{remaining!r}；截图 {evidence}')
    engine.log(f'[多敌破条] 第{wave}波第{turn}回合右中左槽已核对 {expected}；截图 {evidence}')
    return evidence


def verify_mixed_gauge_front(engine, directive, labels, ocr, evidence):
    """敌方行动结束后，在本回合第一条指令前核对仍要使用的己方槽位。"""
    from src.core.path_helper import get_resource_path
    from src.strategy.servant_picker import CLASS_LABELS

    required = {directive.np_servant}
    required.update(skill.servant for skill in directive.skills)
    required.update(action.target for action in (*directive.skills, *directive.master_skills) if action.target)
    incoming = set()
    for master in directive.master_skills:
        if master.swap:
            outgoing, reserve = master.swap
            required.add(outgoing)
            incoming.add(reserve)

    items = rank_up.words(ocr)
    class_labels = set(CLASS_LABELS.values())
    with Image.open(get_resource_path('data/templates/combat_grand_archer_crest.png')) as icon:
        archer_crest = np.asarray(icon.convert('L'))
    confirmed = []
    for actor in sorted(required - incoming):
        slot = engine.party_slot_to_screen_slot[actor]
        if slot not in (1, 2, 3):
            raise ValueError(f'破条后演员{actor}映射至{slot}号位，需人工核对；截图 {evidence}')
        expected_name, expected_class = labels[str(actor)]
        x0 = (slot-1)*477
        classes = {text for x,y,text in items if x0+24 <= x <= x0+161 and 1036 <= y <= 1080
                   and text in class_labels}
        band = engine._last_screen_image.crop((x0+23,1040,x0+173,1080)).convert('RGB')
        readings, _ = rank_up.ScreenDetector.get_ocr().text_recognizer(
            [np.asarray(band.resize((band.width*3, band.height*3)))])
        (local_class, score), = readings
        if score >= .55 and local_class in class_labels:
            classes.add(local_class)
        # 冠位弓兵的徽记跨到两字职阶栏，用已核验过的弓徽记确认同一物理槽。
        crest = np.asarray(engine._last_screen_image.crop((x0+25,943,x0+169,1050)).convert('L'))
        crest_score = cv2.minMaxLoc(cv2.matchTemplate(crest,archer_crest,cv2.TM_CCOEFF_NORMED))[1]
        if crest_score >= .96:
            classes.add(CLASS_LABELS['archer'])
        name = engine.ctrl._swap_name(engine._last_screen_image, slot, in_dialog=False)
        expected_label = CLASS_LABELS[expected_class]
        if (name is None or re.sub(r'[:;：；]', ':', name) != re.sub(r'[:;：；]', ':', expected_name)
                or classes != {expected_label}):
            raise ValueError(f'破条后前排{slot}号位预期{CLASS_LABELS[expected_class]} {expected_name}，'
                             f'实读{sorted(classes)} {name!r}，请人工接管；截图 {evidence}')
        confirmed.append(f'{slot}号位 {expected_name}（{expected_label}）')
    engine.log('[多敌破条] 已核实本回合所需前排：' + '、'.join(confirmed))


def _yan_qing_center_icon(image):
    from PIL import Image
    from src.core.path_helper import get_resource_path

    # 仅比较金框菱形中央的职阶图案，避开等级、敌名、条数与血量。
    center = ENEMY_SLOT_ORIGINS[1]
    patch = np.asarray(image.crop((center+32, 31, center+101, 100)).convert('L'))
    with Image.open(get_resource_path('data/templates/yan_qing_center_classes.png')) as atlas:
        templates = np.asarray(atlas.convert('L'))
    scores = []
    for i, cls in enumerate(('berserker', 'assassin', 'rider')):
        glyph = templates[:, i*63:(i+1)*63]
        score = cv2.minMaxLoc(cv2.matchTemplate(patch, glyph, cv2.TM_CCOEFF_NORMED))[1]
        scores.append((score, cls))
    scores.sort(reverse=True)
    (best, cls), (second, _) = scores[:2]
    return cls, best, best-second


def verify_enemy_form(engine, forms, wave, turn, quest_id, phase):
    """燕青三条均占初始 deck 2：核实同一物理槽的血量与生效职阶，并记录国服显示名。"""
    from src.strategy.servant_picker import CLASS_LABELS

    schedule = [{'wave':1, 'slots':[None,form['hp'],None]} for form in forms]
    evidence = verify_mixed_gauge_turn(engine,schedule,engine.current_combat_turn,wave,turn,quest_id,phase)
    center = ENEMY_SLOT_ORIGINS[1]
    image = engine._last_screen_image
    crops = [image.crop((center+8,99,center+126,138)).convert('RGB'),
             image.crop((center+82,24,center+335,57)).convert('RGB')]
    rows,_ = rank_up.ScreenDetector.get_ocr().text_recognizer(
        [np.asarray(c.resize((c.width*2,c.height*2))) for c in crops])
    (actual, score),(name, name_score) = rows
    expected_class = forms[turn-1]['class_name']
    expected = CLASS_LABELS[expected_class]
    icon_evidence = ''
    if (quest_id, phase) == (91602601, 3):
        icon, similarity, margin = _yan_qing_center_icon(image)
        conflicting_text = score >= .60 and actual.strip() in CLASS_LABELS.values() and actual.strip() != expected
        if icon != expected_class or similarity < .94 or margin < .12 or conflicting_text:
            raise ValueError(f'燕青中位预期{expected}，图标最接近{CLASS_LABELS[icon]}（{similarity:.3f}，'
                             f'次高差{margin:.3f}），文字{actual!r}（{score:.2f}）；截图 {evidence}')
        icon_evidence = f'，中位图标相似度{similarity:.3f}（文字{actual!r}，{score:.2f}）'
    elif actual.strip() != expected or score < .60:
        raise ValueError(f'换条后中位敌方预期{expected}，实读{actual!r}（{score:.2f}），请人工核对；截图 {evidence}')
    shown = f'，屏幕姓名「{name}」' if name_score >= .65 else '，屏幕姓名未读清'
    engine.log(f'[敌方换形] 第{turn}回合中位{expected}，HP {forms[turn-1]["hp"]}{shown}{icon_evidence}；截图 {evidence}')
    return evidence


def verify_constantine_hud(engine, steps, phase, expected_turn, wave, turn):
    image = engine._last_screen_image
    folder = engine.first_clear_observation_dir
    folder.mkdir(exist_ok=True)
    evidence = folder / f'91404701_phase{phase}_wave{wave}_turn{turn}_hp_{time.time_ns()}.png'
    image.save(evidence)
    if (not 1 <= turn <= len(steps) or turn != expected_turn or
            (steps[turn-1]['wave'], steps[turn-1]['turn']) != (wave, turn) or
            (phase == 2 and (wave, turn) != (1, 1))):
        raise ValueError(f'致不灭之物 P{phase} 实机第{wave}波第{turn}回合与模拟不符；截图 {evidence}')

    actual, remaining, remaining_score = _local_enemy_hud(image)
    if None in actual:
        raise ValueError(f'致不灭之物 P{phase} 敌方血条未完整识别：{actual}；截图 {evidence}')

    step = steps[turn-1]
    if 'enemy_hp_variants' in step:
        expected = step['enemy_hp_variants']
        matched = sorted(actual) in expected
    else:
        expected = [enemy['hp'] for enemy in step['enemies']]
        matched = actual == expected
    # P1 数字含未登场增援，P2 首波没有增援，额外核对“还剩N名”。
    if phase == 2:
        matched = matched and remaining_score >= .60 and remaining.strip() == f'还剩{len(actual)}名'
    if not matched:
        raise ValueError(f'致不灭之物 P{phase} 第{wave}波第{turn}回合敌方与模拟不符：'
                         f'预期 HP {expected}，实读 {actual}，敌方单位 {remaining!r}；截图 {evidence}')
    engine.log(f'[致不灭之物] 已核对 P{phase} 第{wave}波第{turn}回合全部 {len(actual)} 条敌方 HP {actual}；截图 {evidence}')


def verify_reinforcements(steps, expected_turn, wave, turn, ocr, *, engine=None, first_hp_is_upper_bound=False,
                          constantine_phase=None, exact_batch=False):
    if constantine_phase == 1:
        verify_constantine_hud(engine, steps, constantine_phase, expected_turn, wave, turn)
        return
    if turn != expected_turn or not 1 <= turn <= len(steps) or steps[turn-1]['wave'] != wave:
        raise ValueError('实机增援波次、回合与原生模拟不符')
    step = steps[turn-1]
    expected = [e['hp'] for e in step['enemies']]
    for attempt in range(4):
        image = engine._last_screen_image if engine is not None else None
        tokens = [(sum(p[0] for p in box)/4, _enemy_hp_value(text, score)) for box, text, score in ocr
                  if 58 <= sum(p[1] for p in box)/4 <= 100]
        actual = []
        for x in ENEMY_SLOT_ORIGINS:
            slot = [hp for cx, hp in tokens if x+159 <= cx <= x+335]
            has_bar = image is not None and _slot_has_red_bar(image, x)
            if len(slot) == 1 and (image is None or has_bar):
                actual.append(slot[0])
            elif slot or has_bar:
                actual.append(None)
        if _matches_reinforcements(actual, step, first_hp_is_upper_bound, exact_batch):
            return
        if image is not None:
            actual, _, _ = _local_enemy_hud(image)
            if _matches_reinforcements(actual, step, first_hp_is_upper_bound, exact_batch):
                return
        if engine is None or attempt == 3:
            break
        time.sleep(.5)
        screen, detail = engine.get_current_screen()
        if screen != GameScreen.BATTLE_COMBAT or (detail['wave'], detail['turn']) != (wave, turn):
            raise ValueError('核对增援血条时实机战斗状态发生变化')
        ocr = detail['ocr_results']
    raise ValueError(f'未从实机血条核对本回合的增援敌人：预期 {expected}，实读 {actual}')


def _matches_reinforcements(actual, step, first_hp_is_upper_bound, exact_batch=False):
    if None in actual:
        return False
    if 'enemy_hp_variants' in step:
        return sorted(actual) in step['enemy_hp_variants']
    expected = [enemy['hp'] for enemy in step['enemies']]
    if exact_batch:
        return Counter(expected) == Counter(actual)
    if 'opening_shot_damage' in step or first_hp_is_upper_bound:
        if len(actual) != 3 or actual[1:] != expected[1:]:
            return False
        low, high = (0, expected[0]-1) if first_hp_is_upper_bound else step['opening_shot_damage']
        damage = expected[0] - actual[0]
        return damage == 0 or low <= damage <= high
    # 普通增援必须读全模拟列出的 HP 及其出现次数，不绑定敌槽顺序。
    return Counter(expected) <= Counter(actual)


def target_edison(engine):
    """在敌方模型上切换目标，血条上的名字按钮会打开状态详情。"""
    for attempt in range(4):
        screen, details = engine.get_current_screen()
        if screen != GameScreen.BATTLE_COMBAT:
            raise ValueError('选择爱迪生时未处于战斗指令画面')
        labels = details['ocr_results']
        name = rank_up.ScreenDetector.find_text_coordinate(labels, '爱迪生', (0, 0, 1130, 95))
        if name is not None:
            column = name[0] // 375
            sprite_x = (160, 425, 660)[column]
            if rank_up.ScreenDetector.find_text_coordinate(labels, '目标', (sprite_x-95, 160, sprite_x+95, 455)):
                engine.log('[首领击破] 已核对爱迪生头顶的目标标记。')
                return
            if attempt == 0:
                engine.ctrl.click(sprite_x, 485, delay_after=.4)
        time.sleep(.4)
    raise ValueError('未从爱迪生实名血条及头顶标记核对到攻击目标')


def _check_party_rules(quest, owned_ids):
    if quest.get('id') == 91602102 and quest['phase'] in (1,3):
        if excluded_servant(quest) != 602100 or quest['isNpcOnly']:
            raise ValueError('酒吞幕间的禁用或助战规则已变化')
        return
    if quest.get('id') == 91600502 and quest['phase'] in (1, 2):
        if excluded_servant(quest) != 600500 or quest['isNpcOnly']:
            raise ValueError('浅眠梦幻曲的杰克禁用规则已变化，停止编队并保留当前阶段。')
        # 可持有杰克。模拟核对实际编队，出击界面再核对包括候补在内的六个槽位。
        return
    if quest.get('id') == 91503402 and quest['phase'] == 1:
        raise ValueError('「三只镇尼的报告」须用示巴与大卫两人首发。已停在出击前，请核对游戏预设队，按实机手牌与敌方充能逐回合接手。')
    if quest.get('id') == 91503601 and quest['phase'] in (1, 2, 3):
        raise ValueError(f'「吱吱嘎嘎第一届史上最强机器人大赛」第{quest["phase"]}阶段限阿维斯布隆单骑。已停在出击前，请核对游戏预设客将与场地，按实机手牌及敌方状态逐回合接手。')
    if quest.get('isNpcOnly') and required_npc(quest) is None:
        raise SkippableQuestError('幕间阶段存在特殊编队限制，需要专用模拟方案')
    if quest.get('restrictions'):
        if required_npc(quest) is not None:
            return
        excluded = excluded_servant(quest)
        if excluded is None or owned_ids is None or excluded in owned_ids:
            raise SkippableQuestError('幕间阶段存在特殊编队限制，需要专用模拟方案')


def required_npc(quest):
    if (quest.get('id'), quest.get('phase')) == (91603702, 3):
        guests = [(s['script']['eventDeckIndex'], s['svt']['id'], s['npcSvtFollowerId'])
                  for s in quest['supportServants']]
        if (not quest['isNpcOnly'] or 'supportOnlyBattle' not in quest['flags']
                or sorted(guests) != [(1, 105000, 800188), (2, 404200, 800189)]):
            raise ValueError('「爱神大人不工作」的剧情双人编成已变化，请核对本阶段。')
        raise ValueError('「爱神大人不工作」第3阶段仅限剧情巴格斯特、哈贝特洛特。'
                         '请核实游戏预设双人队，按实机手牌、敌方行动及第三波场地效果接管。')
    if quest.get('id') == 91603602:
        return inheritance_guest(quest)
    if {'supportOnlyBattle', 'supportOnlyForceBattle'}.intersection(quest.get('flags', ())):
        raise SkippableQuestError('本阶段仅限关卡助战出击，常规前排队友无法出场，需要专用模拟方案')
    rows = quest.get('restrictions')
    if quest.get('isNpcOnly') and not rows:
        if 'flags' not in quest or 'supportServants' not in quest or 'noSupportList' in quest['flags']:
            return None
        guests = [s for s in quest['supportServants'] if not s['releaseConditions']]
        if len(guests) == 1 and len(guests[0]['equips']) <= 1:
            return guests[0]
        if (len(guests) > 1 and len(guests) == len(quest['supportServants'])
                and all('hideSupport' in s['flags'] for s in guests)):
            gold = [s for s in guests if s['svt']['rarity'] >= 4]
            if len(gold) == 1 and len(gold[0]['equips']) <= 1:
                return gold[0]
        if (len(guests) > 1 and len(guests) == len(quest['supportServants'])
                and all(len(s['equips']) <= 1 and 'hideSupport' not in s['flags']
                        for s in guests)
                and len({s['svt']['name'] for s in guests}) == len(guests)):
            # 可选客将的列表顺序可能随区服变化；模拟和实机选择同一位实名客将。
            return min(guests, key=lambda s: s['svt']['id'])
        named = [s for s in guests if 'hideSupport' not in s['flags']]
        if (0 < len(named) < len(guests) == len(quest['supportServants'])
                and len({s['svt']['name'] for s in named}) == len(named)):
            eligible = [s for s in named if len(s['equips']) <= 1]
            if eligible:
                return max(eligible, key=lambda s: (s['svt']['rarity'], -s['svt']['id']))
    if not rows or len(rows) != 1:
        return None
    rule = rows[0].get('restriction')
    if not rule or (rule['type'], rule['rangeType']) != ('mySvtOrNpc','equal') or rule['targetVals2'] != [1] or len(rule['targetVals']) != 1:
        return None
    eligible = [s for s in quest['supportServants'] if s['svt']['id'] == rule['targetVals'][0]
                and 'isMySvtOrNpc' in s['followerFlags'] and not s['releaseConditions']]
    if len(eligible) != 1 or len(eligible[0]['equips']) > 1:
        raise SkippableQuestError('无法唯一确定强制前排 NPC 的配置')
    return eligible[0]


def phase_is_story(entry, phase, data, *, owned_ids=None):
    """空敌人数据不能当作剧情；阶段本身必须存在且明确没有战斗。"""
    if not supported(entry) or phase not in entry['phases']:
        raise SkippableQuestError('幕间分支或阶段布局尚未适配')
    quest = data.get('CN', 'quest', entry['id'], phase)
    _check_party_rules(quest, owned_ids)
    if quest.get('stages'):
        if any(not stage.get('enemies') for stage in quest['stages']):
            jp = data.get('JP', 'quest', entry['id'], phase)
            _check_party_rules(jp, owned_ids)
            if not jp.get('stages') or any(not stage.get('enemies') for stage in jp['stages']):
                raise ValueError('幕间战斗敌方数据不完整')
            quest = jp
        if (entry['id'], phase) == (91701402, 1):
            from src.strategy.nightingale_interlude import schedule
            schedule(quest)
            return False
        if (entry['id'],phase) == (91601901,2):
            danzo_gauge_turns(quest)
            return False
        mixed_gauge = mixed_gauge_interlude(entry['id'], phase)
        if mixed_gauge is not None:
            mixed_gauge.schedule(quest)
            return False
        for stage in quest['stages']:
            if (any(e.get('enemyScript', {}).get('shift') for e in stage['enemies']) and not stage_gauge_hp(stage)
                    and not ((entry['id'], phase) == (91404301, 1) and taigong_reinforcements(stage))):
                raise SkippableQuestError('幕间换血条配置无法与该波敌人逐一核对')
        return False
    # className 可列出整关后续战斗的职阶。纯剧情以本阶段的标记和脚本绑定为准。
    scripts = quest['scripts']
    phase_scripts = [row['scripts'] for row in quest.get('phaseScripts', []) if row['phase'] == phase]
    if ('noBattle' not in quest['flags'] or not scripts
            or (quest['className'] not in ([], ['unknown']) and phase_scripts != [scripts])):
        raise ValueError('缺少战斗数据且未确认纯剧情，停止推进')
    return True


def _button(ocr, labels, region):
    left, top, right, bottom = region
    points = [(round(x), round(y)) for x, y, text in rank_up.words(ocr)
              if text in labels and left <= x <= right and top <= y <= bottom]
    if len(points) > 1:
        raise ValueError('幕间按钮不唯一，保留现场')
    return points[0] if points else None


def _story_choice_rows(image):
    frame = np.asarray(image.convert('RGB').resize((1920, 1080)))
    # 选项的青色上沿与蓝色下沿横跨整个按钮。中部会被长正文占据。
    red, green, blue = frame[155:870, 335:1585:8].astype(np.int16).transpose(2, 0, 1)

    def edges(mask):
        rows = np.flatnonzero(mask.mean(axis=1) > .91)
        return [155 + (int(band[0]) + int(band[-1])) // 2
                for band in np.split(rows, np.flatnonzero(np.diff(rows) > 1) + 1)
                if 3 <= len(band) <= 12]

    # 背景可能出现与按钮平行的亮线。两条边都应紧贴同一个黑色按钮内部。
    dark_interior = np.maximum(np.maximum(red, green), blue) < 50
    top_edge = (blue > 170) & (green > 145) & (blue-red > 15)
    top_edge[-9:] = False
    top_edge[:-9] &= dark_interior[9:]
    tops = edges(top_edge)
    bottom_edge = (blue > 130) & (blue-green > 42) & (green-red > 10) & (red < 125)
    bottom_edge[:9] = False
    bottom_edge[9:] &= dark_interior[:-9]
    bottoms = edges(bottom_edge)
    return [(top + bottom) // 2 for top in tops for bottom in bottoms if 120 <= bottom-top <= 140]


def _quote_story_skip(ocr, image):
    """黑底引言不显示记录/自动；以正文、跳过按钮和右下交叠的进度菱形共同确认。"""
    lines = [(sum(x for x, _ in box)/4, sum(y for _, y in box)/4, text, score)
             for box, text, score in ocr]
    buttons = [(round(x), round(y)) for x, y, text, score in lines
               if text == '跳过' and score >= .55 and 1700 <= x <= 1860 and 20 <= y <= 100]
    quote = any(360 < x < 1500 and 230 < y < 740 and score >= .65
                and re.search(r'[“「『"].{4,}', text) for x, y, text, score in lines)
    if len(buttons) != 1 or not quote:
        return None
    frame = np.asarray(image.convert('L').resize((1920, 1080)))
    if (frame[::8, ::8] < 20).mean() < .90:
        return None
    # 两个交叠的空心菱形形成三个竖直相邻的孔，中央孔较窄。
    mark = (frame[936:1055, 1770:1900] > 155).astype(np.uint8)
    contours, hierarchy = cv2.findContours(mark, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    for idx, contour in enumerate(contours):
        _, _, width, height = cv2.boundingRect(contour)
        if not (32 <= width <= 52 and 50 <= height <= 84):
            continue
        holes = sorted((cv2.boundingRect(child) for child, rel in zip(contours, hierarchy[0])
                        if rel[3] == idx and cv2.contourArea(child) > 60), key=lambda box: box[1])
        if len(holes) == 3:
            xs = [x + w / 2 for x, _, w, _ in holes]
            if max(xs) - min(xs) <= 5 and holes[1][2] < min(holes[0][2], holes[2][2]):
                return buttons[0]
    return None


def narrative_action(details, *, allow_reward=True, image=None, route=None):
    """只返回当前画面上明确的剧情/奖励按钮，不使用坐标猜测。"""
    ocr = details['ocr_results']
    text = ''.join(t for _, t, score in ocr if score >= .65).replace(' ', '')
    if route == (91404701, 2):
        stealth = _button(ocr, ('悄悄隐匿潜入。', '悄悄隐匿潜入'), (710, 270, 1210, 370))
        assault = _button(ocr, ('堂堂正正突击。', '堂堂正正突击'), (710, 455, 1210, 555))
        if stealth and assault:
            return 'story', stealth
        if stealth or assault:
            raise ValueError('致不灭之物的两个路线选项未读全，保留剧情选择画面')
    # 浅色背景上的「跳过」对比度低，用选项边框、行距和正文共同核验剧情画面。
    if image is not None and any(
        t == '跳过' and score >= .55 and 1640 < box[0][0] < 1840 and 0 <= box[0][1] < 105
        for box, t, score in ocr
    ):
        centers = _story_choice_rows(image)
        if (1 <= len(centers) <= 3 and all(165 <= b-a <= 205 for a,b in zip(centers,centers[1:]))
                and not any(s in text for s in ('是否跳过','确认跳过'))):
            for middle in centers:
                if any(label and 600<x<1320 and abs(y-middle)<23 for x,y,label in rank_up.words(ocr)):
                    if route == (91404701, 2) and len(centers) > 1:
                        raise ValueError('致不灭之物的分支选项未与潜入路线核对，保留现场')
                    return 'story', (960, middle)
    if '跳过' in text and any(s in text for s in ('是否', '确认跳过', '跳过剧情', '跳过故事')):
        for label in ('确定', '确认', '是'):
            point = _button(ocr, (label,), (960, 450, 1800, 1030))
            if point is not None:
                return 'story', point
        if image is not None and '是否跳过该段剧情' in text:
            recognize = rank_up.ScreenDetector.get_ocr().text_recognizer
            for x, expected in ((678, '否'), (1241, '是')):
                crop = image.crop((x - 32, 805, x + 32, 873)).convert('RGB')
                result, _ = recognize(np.asarray(crop))
                if len(result) != 1 or result[0][0] != expected or result[0][1] < .4:
                    raise ValueError('剧情跳过确认框的是否按钮未通过局部核验')
            return 'story', (1241, 839)
        raise ValueError('已识别剧情跳过确认框，但未确认按钮')
    if '跳过' in text and any(s in text for s in ('记录', '自动', 'LOG', 'AUTO')):
        point = _button(ocr, ('跳过',), (1400, 0, 1920, 220))
        if point is not None:
            return 'story', point
    if image is not None and (point := _quote_story_skip(ocr, image)):
        return 'story', point
    # 整屏可能漏掉跳过；记录和自动的已知位置也能定位需要交叉核对的控件。
    labels = {t for _, t, _ in ocr}
    if image is not None and ('跳过' in labels or {'记录', '自动'} <= labels):
        controls = (('跳过', (1741,37,1831,84)), ('记录', (1810,841,1861,872)),
                    ('自动', (1810,933,1862,969)))
        crops = [np.asarray(image.crop(box).convert('RGB')) for _, box in controls]
        readings, _ = rank_up.ScreenDetector.get_ocr().text_recognizer(crops)
        if len(readings) == len(controls) and all(
                value == expected and score >= .45
                for (value, score), (expected, _) in zip(readings,controls,strict=True)):
            return 'story', (1786, 60)
    profile_reward = (any(s in text for s in ('资料已更新', '从者资料更新'))
                      and not any(s in text for s in ('从者币', '追加可在个人空间中播放的语音', '羁绊等级提升')))
    quartz_reward = any(700 < x < 1220 and 740 < y < 845
                        and re.fullmatch(r'获得圣晶石[×xX]([1-9]\d*)!?', label)
                        for x, y, label in rank_up.words(ocr))
    if allow_reward and (profile_reward or quartz_reward or ('任务完成' in text and '获得报酬' in text) or
                         any(s in text for s in ('技能获得强化', '宝具获得强化', '幕间物语通关',
                                                'QUESTCLEAR', 'SKILLPOWERUP', 'NPPOWERUP'))):
        for label in ('下一步', '关闭', '确定', '点击屏幕', '点击画面', '请点击游戏界面'):
            point = _button(ocr, (label,), (0, 0, 1920, 1080))
            if point is not None:
                return 'reward', point
        if image is not None and any(s in text for s in ('技能获得强化', '宝具获得强化')):
            prompt = image.crop((748,967,1177,1057)).convert('RGB')
            result, _ = rank_up.ScreenDetector.get_ocr().text_recognizer(np.asarray(prompt))
            if len(result) == 1 and result[0][0] == '请点击游戏界面' and result[0][1] >= .65:
                return 'reward', (960, 1010)
        return 'waiting_reward', None
    return None


def handle_narrative(engine, details, plan, *, allow_reward=True):
    route = (plan.game_id, plan.phase)
    action = narrative_action(details, allow_reward=allow_reward, image=engine._last_screen_image, route=route)
    for _ in range(5):
        if action != ('waiting_reward', None):
            break
        if engine.is_cancelled():
            raise RuntimeError('任务已取消')
        time.sleep(.5)
        _, details = engine.get_current_screen()
        action = narrative_action(details, allow_reward=allow_reward, image=engine._last_screen_image, route=route)
    if action == ('waiting_reward', None):
        raise ValueError('已识别幕间结算，等待动画后仍未确认继续按钮')
    if action is None:
        return False
    kind, point = action
    if engine.is_cancelled():
        raise RuntimeError('任务已取消')
    folder = getattr(engine, 'first_clear_observation_dir', None)
    if folder is not None:
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        engine._last_screen_image.save(folder / f'{plan.game_id}_phase{plan.phase}_{kind}_{time.time_ns()}.png')
    engine.log(f'[幕间{ "剧情" if kind == "story" else "结算" }] 点击当前画面确认的按钮 {point}')
    engine.ctrl.click(*point, delay_after=1.2)
    if kind == 'reward':
        engine.interlude_reward_receipt = (plan.game_id, plan.phase)
    return True


def run_story(engine, entry, plan):
    rank_up.inspect(engine, entry, enter_phase=plan.phase, expected_cost=plan.ap_per_run)
    engine.last_quest_started = True
    acted = False
    for attempt in range(120):
        if engine.is_cancelled():
            raise RuntimeError('任务已取消')
        screen, details = engine.get_current_screen()
        items = rank_up.words(details['ocr_results'])
        if rank_up.rank_list(items, LABEL) or rank_up.interlude_return(items):
            if not acted:
                if attempt < 8:
                    time.sleep(.5)
                    continue
                raise ValueError('未确认剧情播放或结算就返回列表，不能记录完成')
            return
        if screen in (GameScreen.BATTLE_COMBAT, GameScreen.SUPPORT_SELECT, GameScreen.PARTY_CONFIRM,
                      GameScreen.BATTLE_CARD_SELECT):
            raise ValueError('纯剧情资料与实机战斗界面不一致，保留现场')
        if handle_narrative(engine, details, plan):
            acted = True
        elif screen in (GameScreen.LOADING, GameScreen.UNKNOWN):
            time.sleep(.5)
        else:
            raise ValueError(f'幕间剧情出现未适配页面 {screen.value}，保留现场')
    raise ValueError('幕间剧情未在时限内返回列表，保留现场')


def verify_after(engine, entry, phase, cards):
    index = entry['phases'].index(phase)
    if index + 1 < len(entry['phases']):
        observed = rank_up.inspect(engine, entry)
        if observed['next_phase'] != entry['phases'][index + 1]:
            raise ValueError('幕间结算后阶段未准确前进')
        return observed
    if getattr(engine, 'interlude_reward_receipt', None) == (entry['id'], phase):
        _, details = engine.get_current_screen()
        items = rank_up.words(details['ocr_results'])
        if rank_up.rank_list(items, LABEL) or rank_up.interlude_return(items):
            return dict(quest_id=entry['id'], next_phase=None, completed=True,
                        completed_phases=len(entry['phases']), source='verified_interlude_reward_and_return')
    # 部分任务没有专属奖励页，核对目标卡已经从列表消失。
    for _ in range(2):
        if rank_up.top_open_card(engine, cards, label=LABEL, absent_id=entry['id']) is not None:
            raise ValueError('幕间最终阶段结算后目标卡仍存在，不能记录整关完成')
    return dict(quest_id=entry['id'], next_phase=None, completed=True,
                completed_phases=len(entry['phases']), source='verified_interlude_return_and_absence')
