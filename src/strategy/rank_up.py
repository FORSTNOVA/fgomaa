"""迦勒底之门的一次性从者强化任务。"""
import re
import time
import unicodedata
from collections import Counter
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from src.strategy.ap_recovery import current_ap
from src.strategy.screen_detector import GameScreen, ScreenDetector

WAR = 1001
OCR_MOUTH_PREFIXES = ('岐岐', '吱吱')
SHUTEN_TITLE = '醉为我,狂为我,激昂嗤笑亦为我'
# 地图标题的同一根罗马竖笔会被局部 OCR 读作「丨」或「丨~」。行末实物仍须逐笔确认。
FRAN_STEM = r'11月寂[寥寒骞]之夜的往事'
FRAN_TITLE = re.compile(FRAN_STEM + r'([I1!丨]{1,3})~?')


def clean(text):
    normalized = ''.join(unicodedata.normalize('NFKC', text).split()).translate(str.maketrans('〔〕【】', '[][]'))
    # 金色标题末尾的省略号会被 OCR 拆成数量不定的句点和间隔号。
    normalized = re.sub(r'[.·]{2,}$', '…', normalized)
    # This unit's Roman II is lost or read as 1 on the gold quest banner.
    # Both the 号机 designation and the quest number must still match the catalog.
    normalized = re.sub(r'机械伊丽亲(?:II|I|11|1)?号机', '机械伊丽亲II号机', normalized)
    normalized = re.sub(r'诸葛孔明\[?埃尔梅罗(?:II|I|11|1)?世\]?', '诸葛孔明[埃尔梅罗II世]', normalized)
    normalized = normalized.replace('膜生院祈荒', '瞑生院祈荒')
    normalized = normalized.replace('阿斯克勒底俄斯', '阿斯克勒庇俄斯')
    if normalized == 'DieWalkure':
        normalized = 'DieWalküre'
    if normalized in ('湟的堂·吉诃德一行', '仿湟的堂·吉诃德一行'):
        normalized = '彷徨的堂·吉诃德一行'
    # OCR may split one closing bracket into two on the highlighted last-played card.
    return re.sub(r'\]{2,}', ']', normalized)


def is_rank(entry):
    phases = entry.get('phases')
    return (entry.get('war_id') == WAR and entry.get('kind') == 'event'
            and entry.get('after_clear') == 'close' and entry.get('consume_type') == 'ap'
            and phases in ([1], [1, 2, 3], [1, 2, 3, 4, 5])
            and entry.get('name', '').startswith('强化关卡'))


def title_counts(entries):
    return Counter(clean(e['name']) for e in entries if e.get('war_id') == WAR)


def public_cards(bindings):
    return [dict(quest_id=key, game_id=e['id'], war_id=WAR, name=e['name'], war=e['war'],
                 spot=e['spot'], kind=e['kind'], phase=e['phase'], phases=e.get('phases'), ap=e.get('ap'),
                 supported=is_rank(e))
            for key,e in bindings.items() if e.get('war_id') == WAR]


def unavailable(entry, parser, counts, ledger=None):
    if not getattr(parser, 'quest_records_complete', False):
        return '请先导入完整任务记录'
    if counts[clean(entry['name'])] != 1:
        return '同名强化关卡尚不能唯一核对从者身份'
    now = time.time()
    if now < entry['opened_at'] or 0 < entry['closed_at'] <= now:
        return '关卡不在开放时间内'
    def cleared(qid):
        obs = ledger.observation(qid) if ledger else None
        return bool((obs and obs['completed']) or parser.quest_records.get(qid, {}).get('clearNum', 0) > 0)
    if cleared(entry['id']):
        return '已完成首次攻略'
    for cond in entry['release_conditions']:
        kind, target, value = cond['type'], cond['targetId'], cond['value']
        servant = parser.servants.get(target)
        if kind == 'svtGet' and servant and value == 0:
            continue
        if kind == 'svtLimit' and servant and servant.ascension is not None and servant.ascension >= value:
            continue
        if kind == 'date' and target == 0 and value <= now:
            continue
        if kind == 'questClear' and value == 0 and cleared(target):
            continue
        if kind == 'questClearPhase' and (cleared(target) or parser.quest_records.get(target, {}).get('questPhase', 0) >= value):
            continue
        return '缺少从者、再临或前置任务开放依据'
    return ''


def words(ocr):
    return [(sum(p[0] for p in b)/4, sum(p[1] for p in b)/4, clean(t))
            for b, t, s in ocr if s >= .65]


def list_label(entry):
    return '幕间物语' if entry['kind'] == 'friendship' else '强化任务'


def rank_list(items, label='强化任务'):
    return any(t == label and x > 1450 and y < 110 for x, y, t in items) and any(
        t == '关闭' and x < 320 and y < 120 for x, y, t in items)


def interlude_return(items):
    return next(((round(x),round(y)) for x,y,t in items
                 if t == '前往幕间物语' and 35<x<300 and 145<y<255), None)


def _quick_text_centers(items):
    rows = []
    for x, button_y, text in items:
        if text != '前往故事的舞台' or not 1150<x<1650:
            continue
        center = round(button_y - 102)
        if 145 < center < 935:
            rows.append(center)
    return rows


def _quick_rows(image, items):
    """幕间快捷卡共用浅金奖励边框和棕色底板。锁卡的整张卡片亮度减半。"""
    stage = image if image.size == (1920, 1080) else image.resize((1920, 1080))
    rim = np.asarray(stage.crop((1668, 0, 1757, 1080)).convert('RGB'), dtype=np.int16)
    rows = []
    for opened, scale in ((True, 1), (False, .5)):
        rim_color = np.array([255, 247, 211]) * scale
        ys = np.flatnonzero((np.abs(rim-rim_color).max(axis=2) < 12).mean(axis=1) > .85)
        for band in np.split(ys, np.flatnonzero(np.diff(ys) > 1) + 1):
            if not 1 <= len(band) <= 6:
                continue
            y = round(band.mean()) - 26
            if not 145 < y < 935:
                continue
            # 两块不含文字的底板区，同亮度的普通阶段卡和金色灵基解放卡均不匹配。
            for x, dy, color in ((1500, 48, (159, 94, 41)), (1640, 96, (122, 65, 29))):
                patch = np.asarray(stage.crop((x-3, y+dy-3, x+4, y+dy+4)).convert('RGB'))
                if np.max(np.abs(np.median(patch, axis=(0, 1)) - np.array(color) * scale)) >= 13:
                    break
            else:
                rows.append((y, opened))
    for center in _quick_text_centers(items):
        if not any(abs(center-y) < 12 for y, _ in rows):
            raise ValueError('幕间快捷卡的奖励边框与底板亮度未确认，保留现场')
    for y, opened in rows:
        if y < 170:  # 顶端渐变遮住标题，重叠滚动时再核对完整行。
            continue
        if not _quick_link(stage, items, y):
            raise ValueError('幕间快捷卡未读到同行的前往故事的舞台入口')
        title = ''.join(t for _, t in sorted((x, t) for x, h, t in items if 1050 < x < 1720 and abs(h-y) < 18))
        locked = (title.endswith(('开放', '解锁')) and
                  re.search(r'通关|再临|[牵羁]绊|牵LV|达到|获得|持有|完成', title, re.IGNORECASE) is not None)
        if not opened and not locked:
            raise ValueError(f'暗色幕间快捷卡未读到同行的开放条件：{title}')
        if opened and locked:
            raise ValueError(f'幕间快捷卡亮度与同行开放条件矛盾：{title}')
    return sorted(rows)


def _repeats_shortcut_title(items, shortcut_rows, x, y, title):
    # 同一快捷卡的地点行可能重复标题，例如「虎狼」。地点行在标题下约 52px。
    return any(t == title and abs(x-x0) < 24 and 43 <= y-y0 <= 63
               and any(abs(y0-h) < 18 for h in shortcut_rows)
               for x0, y0, t in items)


def _quick_link(image, items, title_y):
    for x, y, text in items:
        if text == '前往故事的舞台' and 1150 < x < 1650 and abs(y-title_y-102) < 12:
            return round(x), round(y)
    # 只读金色大字所在的一行，避开下方轮播活动和右侧奖励数量。
    stage = image if image.size == (1920, 1080) else image.resize((1920, 1080))
    box = (1185, title_y+73, 1575, title_y+132)
    crop = stage.crop(box).convert('RGB')
    [(text, score)], _ = ScreenDetector.get_ocr().text_recognizer([np.asarray(crop)])
    if score >= .65 and clean(text) == '前往故事的舞台':
        return (box[0]+box[2])//2, (box[1]+box[3])//2
    return None


def _selected_map_spot(image, ocr, name):
    # 章节地图将选定节点居中于左侧，相邻节点与卡片内文字不作为该地点的证据。
    labels = [(box,clean(text),score) for box,text,score in ocr
              if 460 <= sum(p[0] for p in box)/4 <= 600 and 705 <= sum(p[1] for p in box)/4 <= 755]
    stage = image if image.size == (1920,1080) else image.resize((1920,1080))
    if not labels:
        # 全屏检测器在较暗的节点上有时不产生文本框。放大同一节点，仅采用居中的标题。
        crop = stage.crop((375,697,685,765)).resize((620,136))
        labels = [([(375+x/2,697+y/2) for x,y in box],clean(text),score)
                  for box,text,score in ScreenDetector.run_ocr(crop)
                  if 170 <= sum(p[0] for p in box)/4 <= 450 and 16 <= sum(p[1] for p in box)/4 <= 116]
    if len(labels) != 1:
        return False
    box, text, score = labels[0]
    if text != clean(name):
        return False
    if score >= .60:
        return True
    xs,ys = zip(*box)
    crop = stage.crop((int(min(xs))-5,int(min(ys))-4,int(max(xs))+5,int(max(ys))+4)).convert('RGB')
    [(focused,confidence)], _ = ScreenDetector.get_ocr().text_recognizer([np.asarray(crop)])
    return confidence >= .60 and clean(focused) == text


def _map_fade(image):
    # 跳图白帘与黑屏几乎覆盖全屏；常态地图及弹窗保留明显的深浅对比。
    thumbnail = np.asarray(image.resize((64,36)).convert('RGB'))
    return (thumbnail.min(axis=2) > 225).mean() > .98 or (thumbnail.max(axis=2) < 16).mean() > .98


def _shuten_chi_matches(sample, min_score):
    from src.core.path_helper import get_resource_path
    with Image.open(get_resource_path('data/templates/quest_titles/quest_title_shuten_chi.png')) as template:
        return cv2.matchTemplate(sample, np.asarray(template), cv2.TM_CCOEFF_NORMED).max() >= min_score


def _story_start_point(image, labels, name):
    body = [t for x,y,t in labels if 710 < x < 1220 and 380 < y < 600 and '该任务没有战斗' in t]
    title = [t for x,y,t in labels if 840 < x < 1080 and 140 < y < 250]
    start = [(int(x),int(y)) for x,y,t in labels if 1020 < x < 1480 and 770 < y < 920 and t == '任务开始']
    expected = clean(name)
    if (expected == SHUTEN_TITLE and title in (['醉为我,狂为我,次激昂笑亦为我'], ['醉为我,狂为我,激昂笑亦为我'])):
        frame = image if image.size == (1920,1080) else image.resize((1920,1080))
        # 蓝底标题中，逗号后的背景纹理会被认作「次」。只重读这一行的白色字面。
        line = np.asarray(frame.crop((536,170,1386,234)).convert('L'))
        glyphs = cv2.cvtColor((line > 170).astype('uint8') * 255, cv2.COLOR_GRAY2RGB)
        [(focused, score)], _ = ScreenDetector.get_ocr().text_recognizer([glyphs])
        sample = np.asarray(frame.crop((1096,166,1170,238)).convert('L'))
        small = cv2.resize(sample, (37,36), interpolation=cv2.INTER_AREA)
        if score >= .75 and clean(focused) == '醉为我,狂为我,激昂笑亦为我' and _shuten_chi_matches(small, .82):
            title = [SHUTEN_TITLE]
    if len(body) != 1 or title != [expected] or len(start) != 1:
        raise ValueError('无战斗任务确认窗的标题或开始按钮与当前幕间不符')
    return start[0]


def _row_title(image, y):
    frame = image if image.size==(1920,1080) else image.resize((1920,1080))
    # 已经由卡片定位出单行标题。再做文本框检测会在金色背景上把一个标题截成几段。
    crop = frame.crop((1161, y-17, 1658, y+22)).convert('RGB')
    result, _ = ScreenDetector.get_ocr().text_recognizer(
        np.asarray(crop.resize((crop.width * 2, crop.height * 2))))
    if len(result) != 1:
        return ''
    title = clean(result[0][0])
    if title == '他' and result[0][1] < .65:
        from src.core.path_helper import get_resource_path
        gray = np.asarray(crop.convert('L'))
        with Image.open(get_resource_path('data/templates/quest_titles/quest_title_he.png')) as template:
            match = cv2.matchTemplate(gray[:, :43], np.asarray(template), cv2.TM_CCOEFF_NORMED)
        # 单字标题的识别置信度约为 0.50。核对字形，且标题尾部不能有其他文字笔画。
        strokes = cv2.morphologyEx(gray[:, 43:], cv2.MORPH_TOPHAT, np.ones((7, 7), np.uint8))
        if match.max() >= .95 and np.count_nonzero(strokes > 38) < 8:
            return title
    if result[0][1] < .65:
        return ''
    if title in ('梦,亦或是恩仇的呼声', '墨梦,亦或是恩仇的呼声'):
        from src.core.path_helper import get_resource_path
        path = get_resource_path('data/templates/quest_titles/quest_title_dantes_e.png')
        with Image.open(path) as template:
            glyph = np.asarray(template.convert('L'))
        beginning = np.asarray(crop.convert('L'))[:, :41]
        if cv2.matchTemplate(beginning,glyph,cv2.TM_CCOEFF_NORMED).max() >= .95:
            return '噩梦,亦或是恩仇的呼声'
    if title == '醉为我,狂为我,激昂笑亦为我':
        # 全行 OCR 漏「嗤」；只核对「昂」「笑」之间这个字的完整笔画。
        sample = np.asarray(crop.convert('L'))[:,285:325]
        if _shuten_chi_matches(sample, .95):
            return SHUTEN_TITLE
    if title.startswith('驰骋吧,初始的') and title.endswith('制霸'):
        from src.core.path_helper import get_resource_path
        path = get_resource_path('data/templates/quest_titles/quest_title_alexander.png')
        with Image.open(path) as template:
            glyphs = np.asarray(template.convert('L'))
        sample = np.asarray(crop.convert('L'))[:,195:274]
        if cv2.matchTemplate(sample, glyphs, cv2.TM_CCOEFF_NORMED).max() >= .95:
            return '驰骋吧,初始的蹂躏制霸'
    gray = np.asarray(crop.convert('L'))
    if title.startswith(OCR_MOUTH_PREFIXES):
        # OCR 混淆「岐」与「吱」。两个口字旁各有一个高而窄的封闭内孔，
        # 山字旁没有；检查两枚字的相同笔画，保留其余完整标题供目录精确匹配。
        _, _, spaces, _ = cv2.connectedComponentsWithStats((gray[:, :65] < 185).astype(np.uint8))
        holes = sorted((x, top, h) for x, top, w, h, area in spaces[1:]
                       if 4 <= top <= 15 and 2 <= w <= 4 and 14 <= h <= 19 and area >= .8*w*h)
        if not any(11 <= x <= 17 and 27 <= x2-x <= 30 and abs(t2-top) <= 1 and abs(h2-h) <= 1
                   for x, top, h in holes for x2, t2, h2 in holes):
            return ''
        title = '吱吱' + title[2:]
    # OCR 会漏掉金色卡片末尾的「……」。只还原实际可见的六个等距亮点。
    _, _, stats, _ = cv2.connectedComponentsWithStats((gray > 195).astype(np.uint8))
    tail = sorted((x, y, w, h) for x, y, w, h, area in stats[1:] if area >= 8)[-6:]
    if (len(tail) == 6 and all(2 <= w <= 6 and 2 <= h <= 6 and 10 <= y <= 23 for _, y, w, h in tail)
            and max(p[1] for p in tail) - min(p[1] for p in tail) <= 2
            and all(7 <= right[0] - left[0] <= 12 for left, right in zip(tail, tail[1:]))):
        title = title.rstrip('.·…') + '…'
    return title


def _focused_row_title(image, y, full):
    focused = _row_title(image, y)
    if FRAN_TITLE.fullmatch(full) or FRAN_TITLE.fullmatch(focused):
        full_read = FRAN_TITLE.fullmatch(full)
        local_read = FRAN_TITLE.fullmatch(focused)
        if not full_read or not (local_read or re.fullmatch(FRAN_STEM, focused)):
            return ''
        from src.core.path_helper import get_resource_path
        stage = image if image.size == (1920,1080) else image.resize((1920,1080))
        line = np.asarray(stage.crop((1161,y-17,1658,y+22)).convert('L'))
        with Image.open(get_resource_path('data/templates/quest_titles/quest_title_fran_liao.png')) as template:
            if cv2.matchTemplate(line[:,90:130], np.asarray(template), cv2.TM_CCOEFF_NORMED).max() < .94:
                return ''
        # 从「事」之后读到行末，序号必须由等高的连续竖笔组成。额外字、断裂或裁切均不算。
        ink = (line[:,263:] > 185).astype('uint8')
        _, _, components, _ = cv2.connectedComponentsWithStats(ink)
        bars = sorted(tuple(map(int, component)) for component in components[1:])
        # 副笔边缘的抗锯齿偶尔多占一列，只要求每笔有两列贯穿全高的实心笔画。
        if not all(2 <= top <= 10 and 2 <= w <= 4 and 20 <= h <= 24
                   and np.count_nonzero(ink[top:top+h, x:x+w].sum(axis=0) >= h-1) >= 2
                   for x,top,w,h,_ in bars):
            return ''
        if (len(bars) == 1 and 12 <= bars[0][0] <= 14 and len(full_read[1]) == 1
                and local_read and len(local_read[1]) == 1):
            return '11月寂寥之夜的往事I'
        # 真Ⅱ位于单笔Ⅰ的两侧。列表可能全行分成III、局部漏号；地图则可能全行漏一笔而局部读对II。
        if (len(bars) == 2 and 9 <= bars[0][0] <= 11 and 15 <= bars[1][0] <= 17
                and 5 <= bars[1][0]-bars[0][0] <= 7 and abs(bars[1][1]-bars[0][1]) <= 1
                and abs(bars[1][3]-bars[0][3]) <= 1
                and (len(full_read[1]) >= 2 or (local_read and len(local_read[1]) == 2))):
            return '11月寂寥之夜的往事II'
        return ''
    if full.startswith(OCR_MOUTH_PREFIXES) or focused.startswith(OCR_MOUTH_PREFIXES):
        if not full.startswith(OCR_MOUTH_PREFIXES) or focused != '吱吱' + full[2:]:
            return ''
    return focused


def _other_catalog_family(full, focused, target, by_name):
    """只证明这一整行属于与目标无关的一组目录项，不返回可执行的关卡 ID。"""
    observed_number = re.compile(r'[I1!]{1,3}$')
    numbered = bool(observed_number.search(full) and observed_number.search(focused))
    a, b = (observed_number.sub('', t) if numbered else t for t in (full, focused))
    if len(a) != len(b) or len(a) < 9 or any(t.endswith('…') for t in (a, b)):
        return []
    candidates = []
    stems = set()
    for name, cards in by_name.items():
        numeral = re.search(r'(?<=[\u3400-\u9fff])I{1,3}$', name)
        if numbered and numeral is None:
            continue
        stem = name[:numeral.start()] if numbered else name
        if len(stem) != len(a):
            continue
        uncertain = [i for i, char in enumerate(stem) if a[i] != char or b[i] != char]
        if len(uncertain) > 1:
            continue
        # 两个独立读数可能把同一字都误读成形近字。仅当完整正文相符、
        # 二者对末尾编号各有读数且不同，才以整族而不是某一编号排除。
        if uncertain and a == b and not (numbered and full != focused):
            continue
        # 按实际疑字位置取连续的目录正文。首/末字有误时，需要另一侧足够长；
        # 中部有误时，允许两段共同证明。标点不计入有效字数。
        index = uncertain[0] if uncertain else len(stem)
        left, right = stem[:index], stem[index+1:]
        left_chars, right_chars = (sum(c.isalnum() for c in s) for s in (left, right))
        if max(left_chars, right_chars) < 7 and min(left_chars, right_chars) < 3:
            continue
        if any(s[i:i+3].isalnum() and s[i:i+3] in target
               for s in (left, right) for i in range(len(s)-2)):
            return []
        if len(cards) != 1:
            return []
        stems.add(stem)
        candidates.append(name)
    return candidates if len(stems) == 1 else []


def _title_rows(items, name, image=None):
    matches = []
    shortcut_rows = _quick_text_centers(items)
    for x, y, t in items:
        if not (1100 < x < 1700 and 145 <= y <= 932):
            continue
        fragments = sorted(w for w in items if 1100 < w[0] < 1700 and abs(w[1]-y) < 11)
        title = ''.join(text for _, _, text in fragments)
        if FRAN_TITLE.fullmatch(title) and image is not None:
            title = _focused_row_title(image, round(y), title)
        if title == clean(name) and not title.startswith(OCR_MOUTH_PREFIXES):
            if _repeats_shortcut_title(items, shortcut_rows, x, y, title):
                continue
            matches.append(round(sum(h for _, h, _ in fragments) / len(fragments)))
    if not matches and image is not None:
        row_centers = {y for y, opened in _visual_rows(image) if opened}
        row_centers.update(shortcut_rows)
        for y in row_centers:
            if 145 <= y <= 932:
                full = ''.join(t for x, h, t in sorted(items) if 1100 < x < 1700 and abs(h-y) < 18)
                if _focused_row_title(image, y, full) == clean(name):
                    matches.append(y)
    return sorted(set(matches))


def card_y(items, name, image=None):
    rows = _title_rows(items,name,image)
    return rows[0] if len(rows)==1 else None


@lru_cache(maxsize=1)
def _duplicate_titles(revision):
    from src.strategy.interlude import has_list_card
    from src.strategy.quest_catalog import quest_bindings
    groups={}
    for entry in quest_bindings().values():
        if entry.get('war_id')==WAR or has_list_card(entry):
            groups.setdefault(clean(entry['name']),{})[entry['id']]=entry
    return {name:list(by_id.values()) for name,by_id in groups.items() if len(by_id)>1}


@lru_cache(maxsize=256)
def _rank_level(qid,phase,revision):
    from src.strategy.laplace import PublicData
    value=PublicData().get('CN','quest',qid,phase).get('recommendLv')
    return int(value) if str(value).isdigit() else None


@lru_cache(maxsize=1)
def _portrait_matcher():
    from src.strategy.auto_party_assembler import AutoPartyAssembler
    return AutoPartyAssembler()


def _identify_row(image,ocr,items,y,peers,revision):
    candidates=[]
    for entry in peers:
        try:
            observation=_progress_at_row(image,ocr,items,entry,y)
        except ValueError:
            continue
        candidates.append((entry,observation['next_phase']))
    if len(candidates)==1:
        return candidates[0][0]['id']
    levels = [int(t[2:]) for x,h,t in items if 1650<x<1795 and abs(h-y)<35 and re.fullmatch(r'等级\d+',t)]
    if len(levels)==1:
        compatible=[]
        for entry,phase in candidates:
            level=entry.get('recommend_lv')
            if not str(level).isdigit():
                try:
                    level=_rank_level(entry['id'],phase,revision)
                except (ValueError,OSError,RuntimeError):
                    level=None
            if not str(level).isdigit() or int(level)==levels[0]:
                compatible.append((entry,phase))
        candidates=compatible
        if len(candidates)==1:
            return candidates[0][0]['id']
    scores=[]
    matcher=_portrait_matcher()
    for entry,_ in candidates:
        servant_ids={c['targetId'] for c in entry['release_conditions'] if c['type'] in ('svtGet','svtLimit')}
        if len(servant_ids)!=1:
            return None
        _,score,_=matcher.match_servant_in_region(image,servant_ids.pop(),(943,y-40,1158,y+165),
                                                  [1.2,1.35,1.5,1.6,1.7,1.8,1.9,2,2.1,2.2,2.3,2.4])
        if score<=0:
            return None
        scores.append((score,entry['id']))
    scores.sort(reverse=True)
    if len(scores)>=2 and scores[0][0]>=.76 and scores[0][0]-scores[1][0]>=.08:
        return scores[0][1]
    return None


def _entry_y(image,ocr,entry):
    from src.strategy.quest_catalog import catalog_sync
    items=words(ocr)
    revision=catalog_sync().snapshot().get('revision','')
    peers=[e for e in _duplicate_titles(revision).get(clean(entry['name']), []) if e['kind']==entry['kind']]
    if not peers:
        return card_y(items,entry['name'],image)
    rows=_title_rows(items,entry['name'],image)
    target=entry.get('id',entry.get('game_id'))
    verified=[y for y in rows if _identify_row(image,ocr,items,y,peers,revision)==target]
    return verified[0] if len(verified)==1 else None


def progress(image, ocr, entry):
    items = words(ocr)
    y = _entry_y(image,ocr,entry)
    on_map = entry['kind']=='friendship' and interlude_return(items) is not None
    if (not on_map and not rank_list(items, list_label(entry))) or y is None:
        raise ValueError('未唯一识别强化任务列表、目标标题或同名从者身份')
    return _progress_at_row(image,ocr,items,entry,y)


def _progress_at_row(image,ocr,items,entry,y):
    headers = [(round(x), round(h)) for x,h,t in items if t == '任务进行度' and 1320 < x < 1570 and y+40 < h < y+110]
    costs = [int(t[2:]) for x,h,t in items if 1120 < x < 1340 and y+60 < h < y+160 and re.fullmatch(r'AP\d+',t)]
    local = []
    if not headers or not costs:
        frame=image if image.size==(1920,1080) else image.resize((1920,1080))
        left,top,right,bottom=1140,y+40,1575,y+148
        crop=frame.crop((left,top,right,bottom))
        local=words(ScreenDetector.run_ocr(crop.resize((crop.width*2,crop.height*2))))
        local=[(left+x/2,top+h/2,t) for x,h,t in local]
        if not headers:
            headers=[(round(x),round(h)) for x,h,t in local if t=='任务进行度' and 1320<x<1570 and y+40<h<y+110]
        if not costs:
            costs=[int(t[2:]) for x,h,t in local if 1120<x<1340 and y+60<h<y+160 and re.fullmatch(r'AP\d+',t)]
    if not costs and any(t == 'APO' for x,h,t in (*items, *local) if 1120 < x < 1340 and y+60 < h < y+160):
        banners = ('消耗AP0!', '消耗APO!')
        if entry.get('kind') == 'friendship':
            banners += ('限时消耗AP0!', '限时消耗APO!', '开放条件缓和中')
        if any(t.startswith(banners) for x,h,t in items if 1370 < x < 1810 and y+140 < h < y+195):
            costs = [0]
    if len(headers) != 1 or len(costs) != 1 or not 0 <= costs[0] <= entry['ap']:
        raise ValueError('强化关卡的阶段栏或 AP 未通过核对')
    x,h = headers[0]
    rgb = np.asarray(image.convert('RGB').resize((1920,1080)))
    roi = cv2.cvtColor(rgb[h+6:h+76,x-230:x+175],cv2.COLOR_RGB2HSV)
    compact = len(entry['phases']) == 8
    if compact:
        roi = roi[18:55]
    gray = (roi[:,:,1]<80)&(roi[:,:,2]>60)&(roi[:,:,2]<190)
    blue = (roi[:,:,0]>=95)&(roi[:,:,0]<=120)&(roi[:,:,1]>100)&(roi[:,:,2]>140)
    _,labels,stats,_ = cv2.connectedComponentsWithStats((gray|blue).astype('uint8'))
    arrows = []
    for i,(left,top,w,height,area) in enumerate(stats[1:],1):
        if compact:
            if not (38<=w<=49 and height==37 and 820<=area<=1180):
                continue
        elif not (40<=w<=58 and 55<=height<=70 and 1100<=area<=2400):
            continue
        ratio = np.count_nonzero(blue & (labels==i))/int(area)
        if .25 < ratio < .75:
            raise ValueError('强化阶段标记颜色不明确')
        arrows.append((int(left+w//2) if compact else int(left),ratio>=.75))
    arrows.sort()
    states = [done for _,done in arrows]
    count = int(sum(states))
    phases = entry['phases']
    if (len(arrows)!=len(phases) or count==len(phases) or states!=[True]*count+[False]*(len(phases)-count)
            or any(not ((28<=b[0]-a[0]<=36) if compact else (33<=b[0]-a[0]<=45)) for a,b in zip(arrows,arrows[1:]))):
        raise ValueError('强化关卡箭头数量、间距或进度不匹配')
    return dict(quest_id=entry['id'], next_phase=phases[count], completed=False, completed_phases=count,
                card_ap=costs[0], available_ap=current_ap(ocr,image)[0])


def _visual_rows(image):
    """以卡片右侧的进度底板定位行；亮、暗底板在实机约相差一倍亮度。"""
    rgb = np.asarray(image.convert('RGB').resize((1920, 1080)), dtype=np.int16)
    strip = rgb[:, 1525:1625]
    rows = []
    for color, opened in (((206, 190, 165), True), ((103, 95, 83), False)):
        mask = (np.max(np.abs(strip - color), axis=2) < 18).mean(axis=1) > .58
        mask[:145] = False
        ys = np.flatnonzero(mask)
        for band in np.split(ys, np.flatnonzero(np.diff(ys) > 5) + 1):
            if len(band) >= 48:
                rows.append((int(band[0]) - 58, opened))
    return sorted(rows)


_SEAL_PREFIX = '灵基解放关卡'


def _seal_quest_row(image, y, items, title, matches):
    # 幕间目录也收录灵基解放。金色、奖励和进度底板均不足以区分两种任务。
    tokens = sorted((x, t) for x, h, t in items if 1164 <= x <= 1540 and y+30 <= h <= y+52)
    subtitle = ''.join(t for _, t in tokens).casefold()
    if not (title.startswith(_SEAL_PREFIX) or 'break' in subtitle or 'seal' in subtitle):
        return False
    if (len(matches) != 1 or matches[0]['kind'] != 'friendship' or matches[0]['war_id'] != 1003
            or not re.fullmatch(_SEAL_PREFIX + r'\s+\S.*', matches[0]['name'])
            or clean(matches[0]['name']) != title):
        raise ValueError(f'灵基解放关卡未唯一确认本行目录标题：{title}')
    frame = image if image.size == (1920, 1080) else image.resize((1920, 1080))
    strip = np.asarray(frame.crop((1164, y+21, 1540, y+59)).convert('RGB'))
    [(focused, score)], _ = ScreenDetector.get_ocr().text_recognizer([strip])
    if 'interlude' in subtitle or score < .75 or clean(focused).casefold() != 'breaktheseal':
        raise ValueError(f'未确认「{title}」同行灵基解放副标题：{focused}')
    return True


def _empty_list(items):
    return any(850 < x < 1840 and 160 < y < 900 and
               any(label in text for label in ('没有可进行的任务', '没有可进行的关卡', '当前没有关卡',
                                               '暂无关卡', '暂无可进行的任务', '没有符合条件的任务', '没有可显示的任务'))
               for x, y, text in items)


def _page_key(image):
    # 标题、人物和进度底板随列表一起移动；排除左侧活动倒计时。
    return np.asarray(image.convert('L').resize((1920, 1080)).crop((965, 170, 1660, 880)).resize((48, 72)),
                      dtype=np.int16)


def _same_page(a, b):
    return a is not None and np.mean(np.abs(a - b)) < 2.0


def _thumb_bounds(image):
    # 右侧滑块为白芯金边，限定在列表轨道，避免把菜单按钮认作滑块。
    rgb = np.asarray(image.convert('RGB').resize((1920, 1080)), dtype=np.int16)
    edge = rgb[:,1902]
    ys = np.flatnonzero((edge[:,0]-edge[:,2] > 60) & (rgb[:,1885].min(axis=1) > 205))
    ys = ys[(ys >= 145) & (ys < 940)]
    bands = [g for g in np.split(ys, np.flatnonzero(np.diff(ys)>2)+1) if len(g) >= 22]
    return (int(bands[0][0]), int(bands[0][-1])) if len(bands)==1 else None


def open_list(engine, label="强化任务"):
    """逐帧确认大厅、门内栏目和强化列表，入口导航使用独立的有限次数预算。"""
    direction = 'down'
    previous_options = {}
    stationary = 0
    wait_phase = None
    phase_frames = 0
    wait_frames = 0
    step = 0
    max_steps = 48
    while step < max_steps:
        if engine.is_cancelled():
            raise RuntimeError('任务已取消')
        screen, details = engine.get_current_screen()
        items = words(details.get('ocr_results', []))
        texts = ''.join(details.get('all_texts', [])).replace(' ', '')
        if screen in (GameScreen.SERVER_RETRY, GameScreen.MAINTENANCE, GameScreen.SUPPORT_UNAVAILABLE,
                      GameScreen.POPUP_DIALOG):
            raise ValueError(f'任务导航遇到 {screen.value} 弹窗，已保留现场')
        intro = (details.get('loading_phase') == 'servant_intro'
                 or (any(t == '从者' and y < 150 for x, y, t in items) and '职阶' in texts))
        advance = (ScreenDetector.find_text_coordinate(details['ocr_results'], '请点击游戏界面', (400,880,1520,1080))
                   if intro else None)
        title = '清除缓存' in texts and '区服选择' in texts
        start = ScreenDetector.find_text_coordinate(details['ocr_results'], '点击屏幕') if title else None
        if rank_list(items, label):
            engine.log(f'[任务导航] 已确认进入{label}列表。')
            return
        back = interlude_return(items) if label=='幕间物语' else None
        if screen in (GameScreen.BATTLE_COMBAT, GameScreen.BATTLE_CARD_SELECT, GameScreen.BATTLE_RESULT,
                      GameScreen.PARTY_CONFIRM, GameScreen.SUPPORT_SELECT, GameScreen.CONTINUE_QUEST):
            raise ValueError('当前为战斗或出击相关界面，请先继续当前任务；已保留现场')
        if screen in (GameScreen.LOADING, GameScreen.UNKNOWN) and not (advance or start or back):
            if details.get('loading_phase') == 'servant_intro':
                phase = '从者介绍'
            elif any(marker in texts for marker in ('重连中', '连接中')):
                phase = '连接'
            elif screen == GameScreen.LOADING:
                phase = '转场'
            elif title or '欢迎回来' in texts:
                phase = '登录'
            else:
                phase = '未识别'
            wait_frames += 1
            phase_frames = phase_frames + 1 if wait_phase == phase else 1
            wait_phase = phase
            if phase == '未识别' and phase_frames > 12:
                raise ValueError('任务导航未能确认当前界面，已保留现场')
            if phase_frames > 28 or wait_frames > 84:
                raise ValueError(f'任务导航加载停滞：{phase}连续{phase_frames}帧，合计等待{wait_frames}帧，已保留现场')
            time.sleep(.6)
            continue
        wait_phase = None
        step += 1
        if advance:
            engine.log('[任务导航] 已确认从者介绍页，点击继续。')
            engine.ctrl.click(*advance,delay_after=2)
            continue
        if start:
            engine.log('[任务导航] 已确认游戏标题画面，点击进入终端。')
            engine.ctrl.click(*start,delay_after=3)
            continue
        if back:
            engine.ctrl.click(*back, delay_after=1.5)
            continue
        gate = any(x > 1450 and y < 115 and t == '迦勒底之门' for x,y,t in items)
        if gate or screen == GameScreen.MAIN_MENU:
            button_label = label if gate else '迦勒底之门'
            buttons = [(round(x),round(y)) for x,y,t in items if t == button_label and x>900 and 150<y<930]
            engine.log(f'[任务导航 {step}/{max_steps}] 当前为{"迦勒底之门" if gate else "终端大厅"}，寻找【{button_label}】入口。')
            if len(buttons) == 1:
                engine.log(f'[任务导航] 点击已识别的【{button_label}】入口 {buttons[0]}，等待新画面确认。')
                engine.ctrl.click(*buttons[0], delay_after=1.2)
                previous_options = {}
                stationary = 0
                continue
            if len(buttons) > 1:
                raise ValueError('任务导航入口文字不唯一，已保留现场')
            if gate:
                options = {t:y for x,y,t in items if 1050<x<1700 and 150<y<930 and
                           t in ('每日任务','幕间物语','强化任务','体验关卡','魔术礼装任务','获得灵基关卡')}
                shared = previous_options.keys() & options.keys()
                stopped = shared and all(abs(previous_options[t]-options[t])<12 for t in shared)
                stationary = stationary+1 if stopped else 0
                previous_options = options
                if stationary >= 2:
                    if direction == 'up':
                        raise ValueError(f'已检查迦勒底之门栏目，未找到{label}入口')
                    direction = 'up'
                    stationary = 0
                start,end = (790,350) if direction == 'down' else (350,790)
                engine.log(f'[任务导航] 当前可见栏目：{"、".join(options) or "未完整识别"}；向{"下" if direction=="down" else "上"}查找{label}入口。')
                engine.ctrl.swipe(1450,start,1450,end,duration_ms=650)
            else:
                # 大厅入口位于章节轮播顶部，沿用大厅回顶手势。
                engine.ctrl.swipe(1450,320,1450,835,duration_ms=380)
            continue
        if screen == GameScreen.BOTTOM_MENU:
            engine.log('[任务导航] 当前为底部菜单，先回到终端大厅。')
            if engine._navigate_bottom_menu(screen,details,GameScreen.MAIN_MENU):
                continue
            raise ValueError('未确认返回终端大厅')
        # 用当前帧左上角的真实返回按钮退出功能子页面。
        close = [(round(x),round(y)) for x,y,t in items if x<320 and y<120 and t in ('关闭','返回','管理室')]
        if screen in (GameScreen.CHALDEA_GATE, GameScreen.MENU_SECTION, GameScreen.REGIONAL_MAP,
                      GameScreen.MAIN_RECORD, GameScreen.SUMMON_SCREEN, GameScreen.CRAFT_ESSENCE_SELECT,
                      GameScreen.SERVANT_SELECT, GameScreen.GIFT_BOX, GameScreen.MASTER_MISSIONS,
                      GameScreen.DAVINCI_WORKSHOP) and len(close)==1:
            engine.log(f'[任务导航] 当前为 {screen.value}，点击已识别的返回按钮，重新确认上级界面。')
            engine.ctrl.click(*close[0],delay_after=1.2)
            continue
        raise ValueError(f'当前界面 {screen.value} 尚未确认{label}导航路径，已保留现场')
    raise ValueError(f'寻找{label}入口达到导航上限，已保留现场')


def top_open_card(engine, entries, *, label="强化任务", absent_id=None, skip_ids=(), skip_unsupported=False):
    """进入强化列表，回到顶端，逐屏核验；未知亮卡绝不略过或计入完成。"""
    open_list(engine, label)
    callback = getattr(engine,'quest_progress_callback',None)
    if callback:
        callback('selecting')
    engine.log(f'[列表选关] 从{label}顶部查找第一张亮色卡片。')
    by_name = {}
    for entry in entries:
        by_name.setdefault(clean(entry['name']), []).append(entry)
    if absent_id is not None:
        targets = {name for name, cards in by_name.items() if any(c['game_id'] == absent_id for c in cards)}
        if len(targets) != 1:
            raise ValueError(f'目录未唯一绑定定点核验目标 {absent_id}')
        target_title = targets.pop()
        if label == '幕间物语' and target_title.startswith(_SEAL_PREFIX):
            raise ValueError(f'灵基解放关卡不属于幕间物语定点核验目标：{target_title}')
    skipped = set(skip_ids or ())
    logged_skips = set()
    previous = None
    empty_seen = False
    seeking_top = True
    stationary = 0
    jumped = False
    previous_thumb = None
    previous_rows = None
    for _ in range(max(80, len(entries)*2 + 30)):
        if engine.is_cancelled():
            raise RuntimeError('任务已取消')
        img = engine.ctrl.screencap(force_fresh=True, require_capture=True)
        screen, _, details = ScreenDetector.detect(img)
        items = words(details.get('ocr_results', []))
        if not rank_list(items, label):
            raise ValueError(f'扫描中离开了{label}列表')
        rows = _visual_rows(img)
        if label == '幕间物语':
            shortcuts = _quick_rows(img, items)
            shortcut_rows = {y for y, _ in shortcuts}
            rows = sorted(set(rows) | set(shortcuts))
            for x, y, title in sorted(items, key=lambda item: item[1]):
                if (1100 < x < 1700 and 170 <= y <= 800 and not any(abs(y-h) < 18 for h, _ in rows)
                        and (title in by_name or FRAN_TITLE.fullmatch(title))):
                    if _repeats_shortcut_title(items, shortcut_rows, x, y, title):
                        continue
                    raise ValueError(f'幕间卡「{title}」未确认阶段底板或前往故事的舞台入口')
        if not rows and _empty_list(items):
            if empty_seen:
                return None
            empty_seen = True
            time.sleep(.4)
            continue
        empty_seen = False
        if not rows:
            raise ValueError('未识别强化卡片或空列表提示，不能判定已全部通关')
        page = _page_key(img)
        bounds = _thumb_bounds(img)
        thumb = bounds[0] if bounds else None
        row_positions = tuple((y // 8, opened) for y, opened in rows)
        still = (_same_page(previous, page) or
                 (bounds is not None and bounds == previous_thumb and row_positions == previous_rows))
        stationary = stationary + 1 if bounds == previous_thumb and still else 0
        previous, previous_thumb, previous_rows = page, bounds, row_positions
        if seeking_top and stationary < 2:
            if not jumped and thumb is not None and thumb > 240:
                engine.ctrl.swipe(1885, thumb+25, 1885, 147, duration_ms=650)
                jumped = True
            else:
                engine.ctrl.swipe(1470, 270, 1470, 875, duration_ms=340)
            time.sleep(.65)
            continue
        if seeking_top:
            if thumb is not None and thumb > 160:
                raise ValueError('列表未回到顶端，请检查滚动状态')
            seeking_top = False
            stationary = 0
        for x,y,t in items:
            if 1100 < x < 1700 and 150 < y < 930 and t.startswith('强化关卡') and not any(
                    opened and abs(y-row_y)<18 for row_y,opened in rows):
                raise ValueError('强化标题与亮色卡片位置不一致，保留现场')
        if label == '幕间物语' and absent_id is None:
            last_played = [h for x,h,t in items if 900<x<1100 and '上次执行' in t]
            rows.sort(key=lambda row: not any(abs(row[0]-h)<32 for h in last_played))
        for y, opened in rows:
            # _visual_rows 按下方进度底板定位；y < 170 时标题栏 [y-14, y+14] 的上沿落入顶部渐变裁剪区（下缘约 156..160）。
            if not 170 <= y <= 932:
                continue  # 边缘的残缺卡随下一次重叠滚动进入完整视野
            if opened:
                labels = sorted((x,t) for x,h,t in items if 1100<x<1700 and abs(h-y)<18)
                title = ''.join(t for _,t in labels)
                needs_glyphs = title.startswith(OCR_MOUTH_PREFIXES) or FRAN_TITLE.fullmatch(title)
                matches = [] if needs_glyphs else by_name.get(title, [])
                if not matches:
                    focused = _focused_row_title(img, y, title)
                    if (label == '幕间物语' and (title.startswith(_SEAL_PREFIX) or focused.startswith(_SEAL_PREFIX))
                            and title and title != focused):
                        raise ValueError(f'灵基解放关卡标题两次识别不一致：「{title}」「{focused}」')
                    if focused in by_name:
                        title, matches = focused, by_name[focused]
                if label == '幕间物语' and _seal_quest_row(img, y, items, title, matches):
                    skip_key = (title, matches[0]['game_id'])
                    if skip_key not in logged_skips:
                        engine.log(f'[幕间列表] 已核实「{title}」为灵基解放关卡，继续查找幕间物语。')
                        logged_skips.add(skip_key)
                    continue
                if not matches and absent_id is not None:
                    others = _other_catalog_family(title, focused, target_title, by_name)
                    if others and not any(name.startswith(_SEAL_PREFIX) for name in others):
                        engine.log(f'[定点核验] 两次识别「{title}」「{focused}」对应其他目录项：{"、".join(others)}。')
                        continue
                    raise ValueError(f'定点核验未唯一匹配或排除目标：整行「{title}」，局部「{focused}」')
                if len(matches) > 1 and all(card['supported'] for card in matches):
                    from src.strategy.quest_catalog import catalog_sync
                    revision=catalog_sync().snapshot().get('revision','')
                    peers=[e for e in _duplicate_titles(revision).get(title,[]) if list_label(e)==label]
                    matched_id=_identify_row(img,details['ocr_results'],items,y,peers,revision)
                    matches=[card for card in matches if card['game_id']==matched_id]
                    if matches:
                        engine.log(f"[强化同名核验] 根据本行阶段、推荐等级或从者头像确认 {matched_id}。")
                elif len(matches) > 1 and absent_id is None and skip_unsupported and any(not card['supported'] for card in matches):
                    skip_key = (title, tuple(card.get('game_id') for card in matches))
                    if skip_key not in logged_skips:
                        logged_skips.add(skip_key)
                        engine.log(f"[{label}跳过] 跳过含分支或未适配规则的关卡：【{title}】。")
                    continue
                if len(matches) != 1 or (absent_id is None and not matches[0]['supported'] and not skip_unsupported):
                    raise ValueError(f'顶部亮色{label}卡标题未唯一匹配可模拟的公开关卡：{title or "未识别"}')
                card = matches[0]
                gid = card.get('game_id')
                if absent_id is None and ((skip_unsupported and not card['supported']) or gid in skipped):
                    skip_key = (title, gid)
                    if skip_key not in logged_skips:
                        logged_skips.add(skip_key)
                        reason = '已标记特殊编队限制跳过' if gid in skipped else '分支或未适配规则'
                        engine.log(f"[{label}跳过] 跳过【{title}】({reason})，继续查找后续关卡。")
                    continue
                if absent_id is None or gid == absent_id:
                    return card
            elif not any(1050<x<1720 and abs(h-y)<24 and any(k in t for k in ('开放','解锁','開放'))
                       for x,h,t in items):
                raise ValueError('暗色强化卡未读到解锁条件，保留现场')
        if stationary >= 2:
            if bounds is not None and bounds[1] < 864:
                raise ValueError('列表尚未滚动到底，不能判定强化任务已清完')
            if any(opened and y > 932 for y,opened in rows):
                raise ValueError('列表底部存在无法完整核验的亮色强化卡')
            return None
        engine.ctrl.swipe(1470, 760, 1470, 415, duration_ms=700)
        time.sleep(.55)
    raise ValueError('强化列表未能验证顶端或末端，保留现场')


def _wait_for_linked_card(engine, entry):
    deadline = time.monotonic()+35
    for _ in range(48):
        if engine.is_cancelled():
            raise RuntimeError('任务已取消')
        if time.monotonic() >= deadline:
            break
        image = engine.ctrl.screencap(force_fresh=True,require_capture=True)
        if not _map_fade(image):
            screen, _, details = ScreenDetector.detect(image)
            ocr = details['ocr_results']
            items = words(ocr)
            on_map = interlude_return(items) is not None
            if on_map and _selected_map_spot(image,ocr,entry['spot']) and _entry_y(image,ocr,entry) is not None:
                engine.log(f"[幕间导航] 已确认{entry['spot']}地图上的实际关卡【{entry['name']}】。")
                return entry
            if not (rank_list(items,'幕间物语') or on_map or screen in
                    (GameScreen.UNKNOWN, GameScreen.LOADING, GameScreen.REGIONAL_MAP)):
                break
        time.sleep(.5)
    raise ValueError(f"点击【{entry['name']}】快捷入口后未确认{entry['spot']}的实际关卡，保留现场")


def find_card(engine, entries):
    """从当前位置搜索，先回顶后向下，只有精确标题才返回。"""
    label = list_label(entries[0])
    open_list(engine, label)
    direction = 'up'
    seen = set()
    waiting = 0
    for _ in range(110):
        if engine.is_cancelled():
            raise RuntimeError('任务已取消')
        image = engine.ctrl.screencap(force_fresh=True, require_capture=True)
        screen, _, details = ScreenDetector.detect(image)
        items = words(details.get('ocr_results', []))
        on_map = label=='幕间物语' and interlude_return(items) is not None
        if rank_list(items, label) or on_map:
            visible = [(y,entry) for entry in entries if (y:=_entry_y(image,details.get('ocr_results',[]),entry)) is not None]
            if visible:
                y, target = min(visible,key=lambda pair:pair[0])
                if not on_map and label=='幕间物语':
                    pane = any(opened and abs(h-y)<18 for h,opened in _visual_rows(image))
                    progress_label = any(t=='任务进行度' and 1320<x<1570 and y+40<h<y+110 for x,h,t in items)
                    if not (pane or progress_label):
                        shortcuts = _quick_rows(image,items)
                        point = (_quick_link(image,items,y)
                                 if any(opened and abs(h-y)<18 for h,opened in shortcuts) else None)
                        if point:
                            engine.log(f"[幕间导航] 点击【{target['name']}】的「前往故事的舞台」，等待{target['spot']}。")
                            engine.ctrl.click(*point, delay_after=1)
                            return _wait_for_linked_card(engine,target)
                        elif waiting >= 4:
                            raise ValueError(f"【{target['name']}】未确认阶段底板或章节快捷入口，保留现场")
                        else:
                            waiting += 1
                            time.sleep(.35)
                        continue
                return target
            if on_map:
                engine.ctrl.click(*interlude_return(items), delay_after=1.5)
                continue
            signature = tuple((round(y/12),t) for x,y,t in items if 1100<x<1700 )
            if signature and signature in seen:
                if direction=='down':
                    break
                direction='down'
                seen.clear()
            seen.add(signature)
            top = direction=='up'
            engine.ctrl.swipe(1470,340 if top else 790,1470,790 if top else 340,duration_ms=380)
        elif screen == GameScreen.LOADING:
            time.sleep(.5)
        else:
            break
    raise ValueError('未能在迦勒底之门唯一核对目标强化关卡，保留现场')


def inspect(engine, entry, *, enter_phase=None, expected_cost=None):
    find_card(engine, [entry])
    previous = None
    last_error = None
    for _ in range(5):
        if engine.is_cancelled():
            raise RuntimeError('任务已取消')
        image = engine.ctrl.screencap(force_fresh=True,require_capture=True)
        raw = image
        if isinstance(image, Image.Image) and image.size != (1920, 1080):
            image = image.resize((1920, 1080))
        ocr = ScreenDetector.run_ocr(image)
        try:
            observed = progress(image,ocr,entry)
        except ValueError as exc:
            previous=None
            last_error=exc
            engine.log(f'[强化复核] 当前帧未读全，重新截图核对：{exc}')
            time.sleep(.35)
            continue
        if previous and (previous['next_phase']!=observed['next_phase'] or previous['card_ap']!=observed['card_ap']
                         or not previous['available_ap']<=observed['available_ap']<=previous['available_ap']+1):
            raise ValueError('两帧强化卡片阶段或 AP 不一致')
        if previous:
            break
        previous = observed
    else:
        raise ValueError('未连续两帧确认强化卡片阶段或 AP') from last_error
    folder = getattr(engine,'first_clear_observation_dir',None)
    if folder:
        dest=Path(folder)/f"{entry['id']}_{time.time_ns()}.png"
        dest.parent.mkdir(parents=True,exist_ok=True)
        raw.save(dest)
        observed['image']=str(dest)
    if enter_phase is not None:
        if (enter_phase!=observed['next_phase'] or expected_cost!=observed['card_ap']
                or observed['available_ap']<observed['card_ap'] or engine.is_cancelled()):
            raise ValueError('出击前强化阶段或体力不匹配')
        engine.ctrl.click(1460,_entry_y(image,ocr,entry),delay_after=1.5)
        branch_notice_confirmed = False
        for _ in range(10):
            if engine.is_cancelled():
                break
            screen,details=engine.get_current_screen()
            if screen in (GameScreen.SUPPORT_SELECT, GameScreen.PARTY_CONFIRM):
                return observed
            if entry['kind'] == 'friendship':
                from src.strategy.interlude import narrative_action
                labels = words(details['ocr_results'])
                prompt = ''.join(t for x,y,t in labels if 550 < x < 1380 and 340 < y < 600)
                branch_notice = ('战斗内容会随着' in prompt and '剧情选择而发生变化' in prompt)
                if (branch_notice or '战斗前进行编队' in prompt) and '是否开始关卡' in prompt:
                    if branch_notice and (entry['id'], enter_phase) != (91404701, 2):
                        raise ValueError('此阶段的剧情分支未与作战方案核对，保留开始确认界面')
                    if branch_notice and branch_notice_confirmed:
                        time.sleep(.4)
                        continue
                    recognize = ScreenDetector.get_ocr().text_recognizer
                    for box, expected in (((603,812,707,878), '取消'), ((1197,812,1320,878), '开始')):
                        crop = engine._last_screen_image.crop(box).convert('RGB')
                        result, _ = recognize(np.asarray(crop))
                        if len(result) != 1 or result[0][0] != expected or result[0][1] < .6:
                            raise ValueError(f'幕间战前编队确认框未核对到「{expected}」按钮')
                    engine.ctrl.click(1259,845, delay_after=1)
                    if branch_notice:
                        branch_notice_confirmed = True
                        continue
                    return observed
                if any('该任务没有战斗' in t for _, _, t in labels):
                    start = _story_start_point(engine._last_screen_image, labels, entry['name'])
                    engine.ctrl.click(*start, delay_after=1)
                    return observed
                if narrative_action(details, image=engine._last_screen_image, route=(entry['id'], enter_phase)) is not None:
                    return observed
            if screen not in (GameScreen.LOADING,GameScreen.UNKNOWN):
                break
            time.sleep(.4)
        raise ValueError('任务点击后未确认进入助战、编队或幕间剧情')
    return observed
