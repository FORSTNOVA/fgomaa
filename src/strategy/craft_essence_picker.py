"""按模拟要求装备概念礼装；实际槽位复核通过后才允许出击。"""

from dataclasses import dataclass
import re
import time
import unicodedata
import urllib.request

import cv2
import numpy as np

from src.core.path_helper import get_resource_path, get_root_dir
from src.strategy.anchor_verifier import AnchorVerifier
from src.strategy.auto_party_assembler import deployment_slots, modal_yes_no_buttons, stage_point, to_stage_image
from src.strategy.screen_detector import GameScreen, ScreenDetector


class EquipmentError(RuntimeError):
    pass


class EquipmentConnectionError(RuntimeError):
    """网络仍阻塞装备操作，不能重新开始选装或重复提交保存。"""


@dataclass(frozen=True)
class EquipmentTarget:
    slot: int
    ce_id: int
    name: str
    level: int
    mlb: bool
    max_level: int
    face_url: str
    servant_id: int | None = None
    rarity: int = 0
    level_bonuses: tuple[int, int] | None = None
    effect_text: str = ""


class CraftEssencePicker:
    MAX_ATTEMPTS = 3  # 共三次完整流程，包含首次。
    COLUMNS = (270, 550, 835, 1120, 1405, 1690)
    SLOT_X = {1: 195, 2: 500, 3: 805, 4: 1115, 5: 1425, 6: 1735}
    LEVEL_LABEL = re.compile(r"(?:等级|Lv\.?|LV\.?)?(\d{1,3})/(\d{1,3})(?:等级)?")

    def __init__(self, controller, log=None):
        self.ctrl = controller
        self.log = log or (lambda text: None)
        self.templates = {}
        self.last_frame = None
        self.required_ce_slots = set(self.SLOT_X)
        self.connection_retries = 0
        self.connection_waits = 0

    def cancelled(self):
        event = self.ctrl.cancel_event
        return event is not None and event.is_set()

    def frame(self):
        if self.cancelled():
            raise EquipmentError("任务已取消")
        img = self.ctrl.wait_for_still(timeout=2.0, min_still_duration=.2, diff_threshold=.012)
        deadline = time.monotonic() + 90
        waiting = False
        next_retry = 0
        while True:
            img = to_stage_image(img)
            self.last_frame = img
            rows = ScreenDetector.run_ocr(img)
            server = ScreenDetector.server_dialog(rows)
            if self.cancelled():
                raise EquipmentError("任务已取消")
            if server is not None:
                screen, info = server
                if screen == GameScreen.MAINTENANCE:
                    raise EquipmentConnectionError(info['reason'])
                if time.monotonic() >= next_retry:
                    if self.connection_retries >= 2:
                        raise EquipmentConnectionError('礼装已重试连接两次，保留当前装备现场')
                    self.connection_retries += 1
                    self.log(f'[礼装重连 {self.connection_retries}/2] 已确认断线正文、退出和重试按钮，点击重试。')
                    self.ctrl.click(*stage_point(self.ctrl,*info['retry_coord']),delay_after=.6)
                    next_retry = time.monotonic() + 4
            else:
                find = ScreenDetector.find_text_coordinate
                if any(find(rows, text, box) for text, box in (
                        ('与服务器连接中断',(640,360,1280,550)), ('是否重试',(640,360,1280,550)),
                        ('重试',(1100,770,1420,925)), ('退出',(500,770,820,925)), ('服务器维护中',(400,120,1520,740)))):
                    raise EquipmentConnectionError('礼装页面的服务器提示未完整确认，保留现场')
                spinner = any(find(rows, text, (1240,955,1900,1080)) for text in ('重连中','连接中'))
                equip_page = (not waiting or self.is_picker(rows) or self.is_party(rows)
                              or self.transfer_prompt(rows) or any(label in text for _,text,_ in rows for label in
                                  ('队伍编制','队伍编成','筛选设定','消耗超过上限','恢复成变更前的状态')))
                if not spinner and equip_page:
                    if self.is_picker(rows):
                        rows = self.read_level_labels(img, rows)
                    return img, rows
            if not waiting:
                waiting = True
                self.connection_waits += 1
                self.log('[礼装等待] 等候网络恢复，重新核对当前页面和原装备槽。')
            if time.monotonic() >= deadline:
                raise EquipmentConnectionError('等待礼装连接恢复超时，保留当前装备现场')
            time.sleep(.6)
            img = self.ctrl.screencap(force_fresh=True,require_capture=True)

    @classmethod
    def read_level_labels(cls, image, rows):
        """等级前缀或末尾句点异常时复读原框，两次读取的等级和上限必须一致。"""
        verified = list(rows)
        for i, (box, text, score) in enumerate(rows):
            token = cls.normalize(text)
            if score < .55 or cls.LEVEL_LABEL.fullmatch(token):
                continue
            if token.startswith('等级'):
                token = token.removesuffix('.')
            fraction = re.fullmatch(r"[\u3400-\u9fff]{1,3}(\d{1,3}/\d{1,3})", token)
            if not fraction:
                continue
            xs, ys = zip(*box)
            if not (170 < sum(xs)/len(xs) < 1820 and 550 <= min(ys) < 1040):
                continue
            crop = image.crop((int(min(xs))-2,int(min(ys))-2,int(max(xs))+2,int(max(ys))+2)).convert('RGB')
            [(focused, confidence)], _ = ScreenDetector.get_ocr().text_recognizer([np.asarray(crop)])
            if confidence >= .65 and cls.normalize(focused) == '等级' + fraction[1]:
                verified[i] = (box, focused, confidence)
        return verified

    @staticmethod
    def normalize(text):
        return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).replace("’", "'").replace("′", "'")

    @classmethod
    def button(cls, ocr, label, region):
        exact = [row for row in ocr if cls.normalize(row[1]) == label]
        return ScreenDetector.find_text_coordinate(exact, label, region=region)

    @classmethod
    def is_picker(cls, ocr):
        return any(cls.normalize(text) in ("概念礼装选择", "选择概念礼装") for _, text, _ in ocr)

    @classmethod
    def is_party(cls, ocr):
        text = " ".join(cls.normalize(row[1]) for row in ocr)
        masked = any(label in text for label in ("筛选设定", "装备概念礼装的变更", "概念礼装选择",
                                                  "详细信息", "概念礼装详情", "取消队伍编制"))
        return not masked and any(cls.button(ocr, label, (1250, 880, 1920, 1080)) is not None
                                  for label in ("开始任务", "战斗开始"))

    def targets(self, rec, parser):
        from src.strategy.laplace import PublicData
        if parser is None or rec is None or not rec.laplace.get("passed"):
            raise EquipmentError("缺少已通过模拟的账号和礼装方案")
        equipment = rec.party_ce_details if rec.battle_mode == "rotation" else {1: rec.slot1_ce_detail}
        if not equipment:
            raise EquipmentError("模拟方案没有明确的礼装数据")
        targets, used = [], set()
        for slot, detail in sorted(equipment.items(), key=lambda row: int(row[0])):
            slot = int(slot)
            ce_id = detail.get("ce_id")
            owned = parser.craft_essences.get(ce_id)
            if slot == 3 or slot not in self.SLOT_X or not owned or not detail.get("is_owned"):
                raise EquipmentError(f"第{slot}号位礼装不属于可装备的自有背包礼装")
            if (owned.lv, owned.is_mlb) != (detail.get("lv"), detail.get("is_mlb")):
                raise EquipmentError("账号礼装等级或满破状态已变化，需重新模拟")
            if ce_id in used:
                raise EquipmentError("不能将未经持有份数验证的同一礼装重复分配")
            used.add(ce_id)
            data = PublicData(cancel_event=self.ctrl.cancel_event).get("CN", "equip", ce_id)
            faces = data.get("extraAssets", {}).get("faces", {}).get("equip", {})
            url = faces.get(str(ce_id), "")
            max_level = data.get("lvMax", 0)
            if not isinstance(max_level, int) or not 1 <= owned.lv <= max_level:
                raise EquipmentError("缺少礼装最大等级的可靠数据")
            if not re.fullmatch(r"https://static\.atlasacademy\.io/CN/Faces/f_\d+\.png", url):
                raise EquipmentError("缺少礼装头像资料")
            ids = rec.party_servant_ids or rec.laplace.get("party_servant_ids", {})
            servant_id = ids.get(slot, ids.get(str(slot)))
            if slot == 1 and not servant_id:
                servant_id = rec.slot1_svt_id
            if servant_id not in parser.servants:
                raise EquipmentError(f"缺少第{slot}号位从者信息，无法核对礼装转移对象")
            bonuses, effect = self.equipment_info(data, owned.lv, owned.is_mlb)
            targets.append(EquipmentTarget(deployment_slots(rec)[slot], ce_id, data["name"], owned.lv, owned.is_mlb, max_level,
                                           url, servant_id, data.get("rarity", 0), bonuses, effect))
        return targets

    @classmethod
    def equipment_info(cls, data, level, mlb):
        hp, atk = data.get("hpGrowth", []), data.get("atkGrowth", [])
        if len(hp) != len(atk) or len(hp) != data.get("lvMax") or not 1 <= level <= len(hp):
            return None, ""
        levels = list(zip(hp, atk))
        pair = levels[level-1]
        if levels.count(pair) != 1:
            return None, ""
        effects = {skill.get("condLimitCount"): cls.normalize(skill["detail"]).split("[最大解放]")[0]
                   for skill in data.get("skills", []) if skill.get("num") == 1 and skill.get("detail")}
        effect = effects.get(4 if mlb else 0, "")
        return pair, effect if effects.get(0) and effects.get(4) and effects[0] != effects[4] else ""

    def equipment_header_matches(self, ocr, target):
        """用名称、属性和技能核对顶部礼装；已装备仍须在重新打开的槽位确认。"""
        if not target.level_bonuses or not self.is_picker(ocr) or not self.name_matches(ocr,target):
            return False
        bonuses = [[], []]
        lines = []
        for box,text,score in ocr:
            if score < .60:
                continue
            x, y = (sum(p[i] for p in box) / len(box) for i in (0,1))
            token = self.normalize(text)
            if 325 <= y <= 370:
                col = 0 if 1400 <= x <= 1590 else 1 if 1640 <= x <= 1840 else None
                value = re.fullmatch(r"\(\+(\d+|\d{1,3}(?:,\d{3})+)\)", token)
                if col is not None and value:
                    bonuses[col].append(int(value[1].replace(",","")))
            elif 410 <= x <= 1350 and 355 <= y <= 510:
                lines.append((round(y/10),x,token))
        if bonuses != [[n] for n in target.level_bonuses]:
            return False
        description = "".join(t for _,_,t in sorted(lines))
        if target.mlb and "[最大解放]" in description:
            return True
        # 末行有时被截断；仍须完整读到仅属于该突破状态的技能正文。
        if not target.effect_text:
            return False
        return (description == target.effect_text or
                (target.mlb and description.startswith(target.effect_text + "[最大解")))

    @classmethod
    def cards(cls, ocr):
        """只读取列表卡片的等级分数；排除顶部从者等级和COST。"""
        cards = []
        seen = set()
        for box, text, score in ocr:
            if score < .55:
                continue
            token = cls.normalize(text)
            match = cls.LEVEL_LABEL.fullmatch(token)
            if not match:
                continue
            x = sum(point[0] for point in box) / len(box)
            y = min(point[1] for point in box)
            if not (170 < x < 1820 and 550 <= y < 1040):
                continue
            column = min(cls.COLUMNS, key=lambda center: abs(center - x))
            top = int(y) - 30
            key = (column, top // 40)
            if key in seen or top + 260 > 1080:
                continue
            seen.add(key)
            level, cap = map(int, match.groups())
            if not 1 <= level <= cap <= 100:
                continue
            cards.append({"level": level, "cap": cap, "roi": (column - 124, top, column + 124, top + 260),
                          "point": (column, top + 130)})
        return cards

    @staticmethod
    def card_matches_stats(card, target):
        return (card["level"] == target.level and card["cap"] <= target.max_level
                and (card["cap"] == target.max_level) == target.mlb)

    def template(self, target):
        if target.ce_id not in self.templates:
            path = get_resource_path("data/templates/equip") / target.face_url.rsplit("/", 1)[-1]
            if not path.exists():
                request = urllib.request.Request(target.face_url, headers={"User-Agent": "FGO-MAA"})
                with urllib.request.urlopen(request, timeout=10) as response:
                    content = response.read()
                raw = cv2.imdecode(np.frombuffer(content, np.uint8), cv2.IMREAD_COLOR)
                if raw is None:
                    raise EquipmentError("礼装头像下载无效")
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
            raw = cv2.imread(str(path))
            if raw is None:
                raise EquipmentError("礼装头像无法读取")
            # 卡面中上部避开顶部等级和下方消耗/解放标记。
            h, w = raw.shape[:2]
            self.templates[target.ce_id] = [
                raw[int(h * .26):int(h * .62), int(w * .16):int(w * .84)],
                raw[int(h * .22):int(h * .36), int(w * .16):int(w * .84)],
            ]
        return self.templates[target.ce_id]

    def face_score(self, img, card, target):
        region = cv2.cvtColor(np.array(img.crop(card["roi"]).convert("RGB")), cv2.COLOR_RGB2BGR)
        best = -1.0
        for template in self.template(target):
            for scale in (1.65, 1.75, 1.85, 1.95, 2.05):
                candidate = cv2.resize(template, None, fx=scale, fy=scale)
                if candidate.shape[0] >= region.shape[0] or candidate.shape[1] >= region.shape[1]:
                    continue
                best = max(best, float(cv2.minMaxLoc(cv2.matchTemplate(region, candidate, cv2.TM_CCOEFF_NORMED))[1]))
        return best

    @classmethod
    def name_matches(cls, ocr, target):
        return any(cls.normalize(text) == cls.normalize(target.name)
                   and 375 <= min(point[0] for point in box) < 1360
                   and 265 <= min(point[1] for point in box) < 355
                   for box, text, score in ocr if score >= .55)

    @classmethod
    def removed_card(cls, ocr, card):
        x1, y1, x2, y2 = card["roi"]
        return cls.button(ocr, "卸除", (x1, y1, x2, y2)) is not None

    @classmethod
    def transfer_prompt(cls, ocr):
        return any("装备概念礼装的变更" in cls.normalize(text) for _, text, _ in ocr)

    @staticmethod
    def transfer_buttons(img):
        """大号单字常被OCR漏检，同时匹配已取证的“否/是”两枚字形。"""
        buttons = modal_yes_no_buttons(img)
        if buttons is None:
            raise EquipmentError("无法同时确认礼装转移的否/是按钮")
        return buttons

    def accept_transfer(self, img, ocr, target):
        from src.strategy.laplace import PublicData

        if target.servant_id is None or not self.button(ocr, "变更后装备的从者", (700, 480, 1220, 535)):
            raise EquipmentError(f"无法确认第{target.slot}号位的礼装转移目标")
        servant = PublicData(cancel_event=self.ctrl.cancel_event).get("CN", "servant", target.servant_id)
        canonical = lambda text: re.sub(r"[\W_]", "", self.normalize(text)).casefold()
        ascension_names = servant["ascensionAdd"]["overWriteServantName"]["ascension"]
        expected = {canonical(name) for name in (servant["name"], *ascension_names.values()) if name}
        # 标准弹窗把目标名放在固定一行；整屏检测会将中间带空格的名字拆开。
        name_strip = np.asarray(img.crop((730, 584, 1190, 646)).convert('RGB'))
        destination, _ = ScreenDetector.get_ocr().text_recognizer([name_strip])
        if len(destination) != 1 or destination[0][1] < .65 or canonical(destination[0][0]) not in expected:
            raise EquipmentError(f"礼装转移目标与第{target.slot}号位从者 ID {target.servant_id} 不符或无法确认")
        yes = self.transfer_buttons(img)[True]
        self.ctrl.click(*stage_point(self.ctrl, *yes), delay_after=.6)

    def release_unused_ce(self, modal):
        close = self.button(modal, "关闭", (700, 750, 1210, 915))
        if close is None:
            raise EquipmentError("队伍消耗超限，未识别提示框关闭按钮")
        self.ctrl.click(*stage_point(self.ctrl, *close), delay_after=.7)
        _, edit = self.frame()
        if self.button(edit, "决定", (1550, 910, 1920, 1080)) is None:
            raise EquipmentError("关闭超限提示后未回到队伍编制页")
        for slot in (6, 5):
            if slot in self.required_ce_slots:
                continue
            x = self.SLOT_X[slot]
            for box, label, score in edit:
                cx, cy = (sum(p[axis] for p in box) / len(box) for axis in (0, 1))
                cost = re.fullmatch(r"\d+\+(\d+)", self.normalize(label))
                if abs(cx - x) < 150 and 880 <= cy <= 930 and score >= .55 and cost and int(cost[1]) > 0:
                    self.ctrl.click(*stage_point(self.ctrl, x, 700), delay_after=.7)
                    _, picker = self.frame()
                    remove = self.button(picker, "卸除", (100, 530, 1840, 1079))
                    if not self.is_picker(picker) or remove is None:
                        raise EquipmentError(f"超限处理未确认第{slot}号位已装备礼装")
                    self.ctrl.click(*stage_point(self.ctrl, *remove), delay_after=.5)
                    _, cleared = self.frame()
                    decide = self.button(cleared, "决定", (1300, 370, 1880, 535))
                    if not self.is_picker(cleared) or decide is None or self.button(cleared, "卸除", (100, 530, 1840, 1079)):
                        raise EquipmentError(f"第{slot}号位礼装卸除未确认")
                    self.ctrl.click(*stage_point(self.ctrl, *decide), delay_after=.7)
                    self.log(f"[队伍消耗] 已卸除模拟未使用的第{slot}号位礼装，释放 {cost[1]} 点消耗。")
                    return
        raise EquipmentError("队伍消耗超限，未找到可卸除的非方案后排礼装")

    def back_to_party(self):
        """只关闭已识别的子页；从不点击开始任务或用盲坐标保存。"""
        saved = False
        initial_waits = self.connection_waits
        for _ in range(7):
            img, ocr = self.frame()
            if self.is_party(ocr):
                return
            joined = " ".join(text for _, text, _ in ocr)
            if "消耗超过上限" in joined and "无法保存" in joined:
                self.release_unused_ce(ocr)
                saved = False
                continue
            if self.transfer_prompt(ocr):
                pos = self.transfer_buttons(img)[False]
            elif any(text in joined for text in ("取消队伍编制", "恢复成变更前的状态")):
                pos = self.button(ocr, "决定", (960, 750, 1550, 1080))
            elif "筛选设定" in joined:
                pos = self.button(ocr, "取消", (800, 880, 1450, 1080))
            elif self.is_picker(ocr) or any(text in joined for text in ("概念礼装", "详细信息", "能力")):
                pos = self.button(ocr, "关闭", (0, 0, 330, 155))
            elif any(text in joined for text in ("队伍编制", "队伍编成", "拖动修改从者配置")):
                if saved:
                    time.sleep(.5)
                    continue
                pos = self.button(ocr, "决定", (1280, 900, 1920, 1080))
                saved = pos is not None
            else:
                pos = None
            if pos is None:
                raise EquipmentError("无法确认返回出击确认页的安全按钮")
            self.ctrl.click(*stage_point(self.ctrl, *pos), delay_after=.7)
        if saved and self.connection_waits != initial_waits:
            raise EquipmentConnectionError('重连后未确认编队保存已返回出击页，保留现场')
        raise EquipmentError("未能返回出击确认页")

    def open_slot(self, slot):
        self.back_to_party()
        self.ctrl.click(*stage_point(self.ctrl, self.SLOT_X[slot], 700), delay_after=.7)
        img, ocr = self.frame()
        if not self.is_picker(ocr):
            raise EquipmentError(f"第{slot}号位未进入概念礼装选择页")
        return img,ocr

    def clear_filters(self, target=None):
        _, ocr = self.frame()
        pos = self.button(ocr, "筛选", (1300, 130, 1590, 250))
        if not self.is_picker(ocr) or pos is None:
            raise EquipmentError("未确认礼装筛选按钮")
        self.ctrl.click(*stage_point(self.ctrl, *pos), delay_after=.5)
        _, ocr = self.frame()
        reset = self.button(ocr, "回到初始设定", (0, 880, 800, 1080))
        if not reset or "筛选设定" not in " ".join(row[1] for row in ocr):
            raise EquipmentError("未确认礼装筛选设定")
        self.ctrl.click(*stage_point(self.ctrl, *reset), delay_after=.4)
        if target is not None and 1 <= target.rarity <= 5:
            from src.strategy.servant_picker import ServantPicker
            filters = ServantPicker(self.ctrl, self)
            if not filters.select_filter_group(f"★{target.rarity}", [f"★{n}" for n in range(1, 6)]):
                raise EquipmentError("礼装稀有度筛选未通过核验")
            self.log(f"  [礼装筛选] 仅显示★{target.rarity}，再核对目标ID、等级与满破。")
        _, ocr = self.frame()
        decide = self.button(ocr, "决定", (1250, 880, 1900, 1080))
        if not decide:
            raise EquipmentError("未确认筛选决定按钮")
        self.ctrl.click(*stage_point(self.ctrl, *decide), delay_after=.5)

    @classmethod
    def static_diff(cls, before, after, ocr):
        rois = [(x1 + 35, y1 + 65, x2 - 30, y1 + 125)
                for card in cls.cards(ocr) for x1, y1, x2, y2 in [card["roi"]]]
        diffs = [AnchorVerifier.compute_frame_diff(before, after, roi=roi) for roi in rois]
        return float(np.median(diffs)) if diffs else 1.0

    def to_top(self, deadline):
        still = 0
        current=self.frame()
        while time.monotonic() < deadline:
            before, ocr = current
            if not self.is_picker(ocr):
                raise EquipmentError("查找期间离开礼装列表")
            position = self.scroll_position(before)
            swipe_x = stage_point(self.ctrl, 1100, 620)[0]
            self.ctrl.swipe(swipe_x, 620, swipe_x, 970, duration_ms=350)
            current=self.frame()
            after, _ = current
            near_top = position is None or position <= .015
            # 大背包的滚动条小于1.5%仍可能遮住首行，必须看见完整首行并确认不再移动。
            first_row = any(540 <= card["roi"][1] <= 600 for card in self.cards(ocr))
            still = still + 1 if near_top and first_row and self.static_diff(before, after, ocr) < .004 else 0
            if still >= 3:
                return
        raise EquipmentError("礼装列表回到顶部超时")

    @staticmethod
    def scroll_position(img):
        pixels = np.array(img.convert("RGB"))[548:1065, 1843:1878]
        light = (pixels.min(axis=2) > 180) & (pixels.max(axis=2).astype(int) - pixels.min(axis=2) < 70)
        rows = np.flatnonzero(light.mean(axis=1) > .35)
        if not len(rows):
            return None
        runs = np.split(rows, np.where(np.diff(rows) > 1)[0] + 1)
        thumb = max(runs, key=len)
        if len(thumb) < 10 or len(thumb) >= len(pixels) - 10:
            return None
        return float(np.clip((thumb[0] - 6) / max(1, len(pixels) - len(thumb) - 12), 0, 1))

    def equipped_target_visible(self,img,ocr,target):
        if not self.is_picker(ocr) or not self.name_matches(ocr,target):return False
        matches=[card for card in self.cards(ocr) if self.removed_card(ocr,card)
                 and self.card_matches_stats(card,target) and self.face_score(img,card,target)>=.80]
        return len(matches)==1

    def find(self, target, verify_only=False, initial=None):
        # 大背包正常翻页不能被三分钟限制误当成“没有目标礼装”。
        deadline = time.monotonic() + 600
        img,ocr=initial if initial is not None else self.frame()
        if not self.is_picker(ocr):raise EquipmentError("查找期间离开礼装列表")
        if initial is not None and self.equipment_header_matches(ocr,target):
            self.log(f"[槽位装备信息] 第{target.slot}号位【{target.name} Lv{target.level}】名称、HP/ATK加成及突破效果一致，直接通过。")
            if not verify_only:self.back_to_party()
            return True
        if self.equipped_target_visible(img,ocr,target):
            self.log(f"[礼装快速核验] 第{target.slot}号位【{target.name}】名称、等级、满破与已装备标记一致，跳过列表回顶和遍历。")
            if not verify_only:self.back_to_party()
            return
        self.clear_filters(target)
        self.to_top(deadline)
        still = 0
        current=self.frame()
        first_image = current[0]
        first_page = []
        pages = 0
        while time.monotonic() < deadline:
            img, ocr = current
            if not self.is_picker(ocr):
                raise EquipmentError("查找期间离开礼装列表")
            pages += 1
            for card in self.cards(ocr):
                stats_match = self.card_matches_stats(card, target)
                face = self.face_score(img, card, target) if stats_match else None
                if pages == 1:
                    first_page.append((card["point"], card["level"], card["cap"], face))
                if face is None or face < .80:
                    continue
                if verify_only:
                    if self.name_matches(ocr, target) and self.removed_card(ocr, card):
                        return
                    continue
                if self.name_matches(ocr, target) and self.removed_card(ocr, card):
                    self.back_to_party()
                    return
                self.ctrl.click(*stage_point(self.ctrl, *card["point"]), delay_after=.5)
                selected, selected_ocr = self.frame()
                if self.transfer_prompt(selected_ocr):
                    self.accept_transfer(selected, selected_ocr, target)
                    selected, selected_ocr = self.frame()
                # 列表边缘可裁掉卸除标记，选中预览的属性与技能仍能独立验证。
                if not self.equipment_header_matches(selected_ocr, target):
                    current = [row for row in self.cards(selected_ocr)
                               if self.removed_card(selected_ocr, row) and self.card_matches_stats(row, target)
                               and self.face_score(selected, row, target) >= .80]
                    if not self.name_matches(selected_ocr, target) or len(current) != 1:
                        raise EquipmentError(f"第{target.slot}号位所选礼装名称、等级或满破未通过复核")
                decide = self.button(selected_ocr, "决定", (1300, 370, 1880, 535))
                if decide is None:
                    raise EquipmentError("未确认礼装装备决定按钮")
                self.ctrl.click(*stage_point(self.ctrl, *decide), delay_after=.7)
                self.back_to_party()
                return
            position = self.scroll_position(img)
            if position is not None and position >= .985:
                break
            swipe_x = stage_point(self.ctrl, 1100, 970)[0]
            self.ctrl.swipe(swipe_x, 970, swipe_x, 770, duration_ms=350)
            current=self.frame()
            after, _ = current
            still = still + 1 if self.static_diff(img, after, ocr) < .004 else 0
            if still >= 3:
                break
        action = "复核已装备" if verify_only else "找到可装备"
        start_position = self.scroll_position(first_image)
        folder = get_root_dir() / ".app_profile/equipment_errors"
        folder.mkdir(parents=True, exist_ok=True)
        evidence = folder / f"{time.time_ns()}_slot{target.slot}_first.png"
        first_image.save(evidence)
        raise EquipmentError(
            f"未能{action}第{target.slot}号位【{target.name} Lv{target.level} {'满破' if target.mlb else '未满破'}】。"
            f"已查{pages}页，首屏滑块{start_position}，各格坐标/等级/上限/同级头像分{first_page}，截图 {evidence}"
        )

    def equip_and_verify(self, targets):
        self.required_ce_slots = {target.slot for target in targets}
        initial_waits = self.connection_waits
        needs_final_check = False
        for target in targets:
            self.log(f"  [自动礼装] 第{target.slot}号位选择【{target.name} Lv{target.level} {'满破' if target.mlb else '未满破'}】")
            initial=self.open_slot(target.slot)
            if self.find(target,initial=initial) is not True:
                needs_final_check = True
        # 所有槽位装备后独立逐槽复核，发现被后来操作挪走的礼装也必须失败。
        if needs_final_check or self.connection_waits != initial_waits:
            for target in targets:
                initial=self.open_slot(target.slot)
                self.find(target, verify_only=True,initial=initial)
                self.back_to_party()
        self.verify_party_cost()

    def verify_party_cost(self):
        _, ocr = self.frame()
        if not self.is_party(ocr):
            raise EquipmentError("礼装核验后未回到出击确认页")
        for _, text, _ in ocr:
            cost = re.search(r"(\d{2,3})\s*/\s*(\d{2,3})", text)
            if cost and int(cost[2]) >= 80 and int(cost[1]) > int(cost[2]):
                raise EquipmentError("装备礼装后队伍COST超限")

    def ensure(self, rec, parser):
        if rec is not None and rec.laplace.get('reused_from_phase') and not self.cancelled():
            try:
                for target in self.targets(rec, parser):
                    img, ocr = self.open_slot(target.slot)
                    if not (self.equipment_header_matches(ocr, target) or self.equipped_target_visible(img, ocr, target)):
                        raise EquipmentError(f"第{target.slot}号位礼装未通过快速核对")
                    self.back_to_party()
                self.verify_party_cost()
                self.log("[首通礼装复用] 已逐槽确认礼装、等级与满破，直接沿用。")
                return True
            except EquipmentError as exc:
                self.log(f"[首通礼装复用] {exc}，重新装备并复核。")
        for attempt in range(1, self.MAX_ATTEMPTS + 1):
            if self.cancelled():
                return False
            self.log(f"[礼装流程 {attempt}/{self.MAX_ATTEMPTS}] 选择、等级/满破核对、装备及出击前复核。")
            try:
                self.equip_and_verify(self.targets(rec, parser))
                self.log("[礼装通过] 全部必需礼装已装备到指定槽位并独立复核。")
                return True
            except EquipmentConnectionError:
                raise
            except Exception as error:
                if self.cancelled():
                    return False
                self.log(f"[礼装失败 {attempt}/{self.MAX_ATTEMPTS}] {error}")
                if self.last_frame is not None:
                    folder = get_root_dir() / ".app_profile/equipment_errors"
                    try:
                        folder.mkdir(parents=True, exist_ok=True)
                        self.last_frame.save(folder / f"{time.time_ns()}_attempt{attempt}.png")
                    except OSError:
                        pass
        self.log("[任务报错] 礼装完整流程累计3次仍失败，禁止出击并中断任务。")
        return False
