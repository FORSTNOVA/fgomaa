"""

In-Game Auto Party Assembler (实机视觉闭环自动编队引擎)

核心职责：

1. 在【助战选择界面 (SUPPORT_SELECT)】自动点击对应职阶筛选项 (术/杀/特)，精准锁定并选择推荐助战拐 (如 C呆 / 杀狐 / 水CBA / 奥伯龙)；

2. 在【出击编队确认界面 (PARTY_CONFIRM)】通过 OpenCV 多尺度头像模板匹配 + OCR 等级感知，自动核验 1 号位 (主核打手)、2 号位 (自出辅助拐) 与 3 号位 (助战拐)；

3. 若当前队伍与智能自配队推荐不一致，自动点进对应槽位进入【从者选择 (SERVANT_SELECT)】，按等级导航并视觉锁定目标从者头像完成一键自动换人编队；

4. 若检测到队伍总 COST 超上限 (如 114/113)，自动卸除 6 号位后排冗余从者释放 COST，确保 100% 顺利出击。

"""

from __future__ import annotations

import re
import json
from io import BytesIO

import time
import unicodedata

import urllib.request

from pathlib import Path

from typing import Optional, Sequence, Tuple, Dict, List, Callable, Any

import cv2

import numpy as np

from PIL import Image

from src.core.path_helper import get_resource_path

from src.strategy.screen_detector import ScreenDetector, GameScreen

from src.strategy.auto_team_builder import AutoTeamRecommendation, SERVANT_TACTICAL_DB


def modal_yes_no_buttons(image):
    """以两边固定区域内的真实字形核对国服大号「否／是」按钮。"""
    buttons = {}
    for label, name, roi in ((False, 'no', (570,795,750,895)), (True, 'yes', (1170,795,1350,895))):
        path = get_resource_path(f'data/templates/equipment_ui/transfer_{name}.png')
        with Image.open(path) as icon:
            template = np.asarray(icon.convert('RGB'))
        region = np.asarray(image.crop(roi).convert('RGB'))
        _, score, _, pos = cv2.minMaxLoc(cv2.matchTemplate(region, template, cv2.TM_CCOEFF_NORMED))
        if score < .90:
            return None
        buttons[label] = (roi[0]+pos[0]+template.shape[1]//2, roi[1]+pos[1]+template.shape[0]//2)
    return buttons


def support_update_prompt(rows):
    # 半透明弹窗后会露出几行助战文字，只核对标题及居中的两行正文。
    lines = [(sum(p[0] for p in box)/4, sum(p[1] for p in box)/4,
              re.sub(r'[\s「」『』“”"。，.？?]', '', text)) for box,text,score in rows if score >= .55]
    return all(any(830 < x < 1090 and low < y < high and t == expected for x,y,t in lines)
               for low,high,expected in ((145,250,'列表更新'),(432,508,'将更新助战选择界面的成员列表'),
                                         (509,570,'是否确认执行')))


def support_scroll_thumb(image):
    """助战右侧固定轨道内的白色双尖滑块，返回两个尖端的舞台纵坐标。"""
    track = np.asarray(image.crop((1868, 256, 1896, 1065)).convert('RGB')).min(axis=2)
    edges = []
    for x in (4, 13, 24):
        bright = np.flatnonzero(track[:, x] > 175)
        if len(bright) < 18 or bright[-1] - bright[0] + 1 != len(bright):
            return None
        edges.append((int(bright[0]), int(bright[-1])))
    left, center, right = edges
    if not all(3 <= side[0] - center[0] <= 13 and 3 <= center[1] - side[1] <= 13
               for side in (left, right)):
        return None
    return center[0] + 256, center[1] + 256


def _centered_x(ctrl, base_x: int) -> int:
    centered_x = getattr(ctrl, "centered_x", None)
    if callable(centered_x):
        val = centered_x(base_x / 1920)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return int(val)
    return base_x


def to_stage_image(pil_img: Image.Image) -> Image.Image:
    """Crop the centered game stage before normalizing its resolution."""
    w, h = pil_img.size
    if w > 0 and h > 0 and w / h > 16 / 9 + 0.05:
        field_w = h * 16.0 / 9.0
        margin = max(0.0, (w - field_w) / 2.0)
        crop_box = (round(margin), 0, round(w - margin), h)
        return pil_img.crop(crop_box).resize((1920, 1080))
    if pil_img.size != (1920, 1080):
        return pil_img.resize((1920, 1080))
    return pil_img


def stage_point(ctrl: Any, x: int, y: int) -> Tuple[int, int]:
    """Map a stage point to controller input coordinates."""
    return _centered_x(ctrl, int(round(x))), int(round(y))


def deployment_slots(rec):
    slots = {i: i for i in range(1, 7)}
    if rec.laplace.get('npc_support') and not rec.laplace.get('npc_support_only'):
        # 限制客将固定在一号位，普通助战移至五号位旁观。
        slots[1], slots[3] = 3, 1
    return slots


class _SupportConnection:
    def __init__(self, ctrl, log):
        self.ctrl = ctrl
        self.log = log
        self.retries = 0

    def check_cancel(self):
        if self.ctrl.cancel_event is not None and self.ctrl.cancel_event.is_set():
            raise RuntimeError('助战查找已取消')

    def fresh(self):
        return to_stage_image(self.ctrl.screencap(force_fresh=True, require_capture=True))

    def resolve(self, image, rows, restored):
        deadline = time.monotonic() + 90
        recovering = False
        next_retry = 0
        for poll in range(90):
            self.check_cancel()
            server = ScreenDetector.server_dialog(rows)
            if server is not None:
                screen, info = server
                if screen == GameScreen.MAINTENANCE:
                    raise RuntimeError(info['reason'])
                if poll >= next_retry:
                    if self.retries >= 2:
                        raise ValueError('助战查找已重试连接两次，服务器仍提示连接中断，保留现场')
                    self.retries += 1
                    recovering = True
                    self.log(f'[助战重连 {self.retries}/2] 点击重试，恢复后继续核对同一职阶与从者。')
                    self.ctrl.click(*stage_point(self.ctrl,*info['retry_coord']),delay_after=.6)
                    next_retry = poll + 3
            else:
                incomplete = any(ScreenDetector.find_text_coordinate(rows, label, region) for label,region in (
                    ('与服务器连接中断',(640,360,1280,550)), ('是否重试',(640,360,1280,550)),
                    ('重试',(1100,770,1420,925)), ('退出',(500,770,820,925)), ('服务器维护中',(400,120,1520,740))))
                if incomplete:
                    raise ValueError('助战页服务器弹窗未完整确认，保留现场')
                connecting = any(ScreenDetector.find_text_coordinate(rows, label, (1200, 950, 1920, 1080))
                                 for label in ('连接中', '重连中'))
                if connecting:
                    if not recovering:
                        self.log('助战连接中，等候当前操作返回。')
                    recovering = True
                elif not recovering or restored(rows):
                    return image, rows
            if poll == 89 or time.monotonic() >= deadline:
                break
            time.sleep(.85)
            image = self.fresh()
            rows = ScreenDetector.run_ocr(image)
        raise ValueError('助战连接等待超时，未确认恢复到当前步骤，保留现场')


class AutoPartyAssembler:

    """实机自动编队与助战筛选执行器"""

    # 1920x1080 下 PARTY_CONFIRM 六个从者槽位的 (x1, y1, x2, y2) 区域与点击中心 (cx, cy)

    SLOT_ROIS: Dict[int, Tuple[int, int, int, int]] = {

        1: (30, 180, 345, 600),

        2: (345, 180, 650, 600),

        3: (650, 180, 955, 600),

        4: (965, 180, 1270, 600),

        5: (1270, 180, 1575, 600),

        6: (1575, 180, 1885, 600),

    }

    SLOT_CLICK_COORDS: Dict[int, Tuple[int, int]] = {

        1: (195, 340),

        2: (500, 340),

        3: (805, 340),

        4: (1115, 340),

        5: (1425, 340),

        6: (1735, 340),

    }

    SLOT_CE_CLICK_COORDS: Dict[int, Tuple[int, int]] = {

        1: (195, 660),

        2: (500, 660),

        3: (805, 660),

        4: (1115, 660),

        5: (1425, 660),

        6: (1735, 660),

    }

    # 1920x1080 下 SUPPORT_SELECT 顶部职阶切换栏坐标

    SUPPORT_CLASS_TAB_COORDS: Dict[str, Tuple[int, int]] = {
        "All": (55, 180),
        "Saber": (165, 180),
        "Archer": (275, 180),
        "Lancer": (385, 180),
        "Rider": (495, 180),
        "Caster": (605, 180),
        "Assassin": (715, 180),
        "Berserker": (825, 180),
        "Extra": (935, 180),
        "Mix": (1045, 180),
    }

    # 已知常用从者的灵衣 (Costume) 头像编号映射表

    KNOWN_SERVANT_COSTUMES: Dict[int, List[int]] = {

        2800100: [28001300, 28001400],  # 奥伯龙 (灵衣: 灵基再临/夏日/白礼服)

        604200: [6042010],              # 光之高扬斯卡娅

        504500: [5045010],              # 阿尔托莉雅·Caster

        704000: [7040010],              # 摩根

        100100: [1001010, 1001020],     # 阿尔托莉雅·Saber

    }

    def __init__(self, log_callback: Optional[Callable[[str], None]] = None):

        self.log_cb = log_callback or (lambda msg: print(msg, flush=True))

        self.faces_dir = get_resource_path("data/templates/faces")

        self.faces_dir.mkdir(parents=True, exist_ok=True)

        self._template_cache: Dict[int, List[np.ndarray]] = {}

    def log(self, msg: str) -> None:

        self.log_cb(msg)

    def _get_servant_face_crops(self, svt_id: int, metadata=None) -> List[np.ndarray]:

        """获取指定从者各灵基阶段 (0~3) 及灵衣阶段的头像中心特征裁剪图 (支持本地缓存与按需拉取)"""

        if svt_id in self._template_cache:

            return self._template_cache[svt_id]

        crops: List[np.ndarray] = []

        target_ids = [f"{svt_id}{stg}" for stg in [0, 1, 2, 3]] + [str(cid) for cid in self.KNOWN_SERVANT_COSTUMES.get(svt_id, [])]

        if metadata is None:
            metadata_path = get_resource_path(f"data/laplace/public/CN/servant/{svt_id}.json")
            if metadata_path.exists():
                metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            else:
                from src.strategy.laplace import LaplaceError, PublicData

                try:
                    metadata = PublicData().get("CN", "servant", svt_id)
                except (LaplaceError, ValueError, OSError, AttributeError, TypeError) as error:
                    self.log(f"从者 {svt_id} 公开资料拉取失败，使用基础及已知灵衣头像：{error}")

        if metadata is not None:
            faces = metadata.get("extraAssets", {}).get("faces", {})
            for url in (*faces.get("ascension", {}).values(), *faces.get("costume", {}).values()):
                match = re.fullmatch(r"https://static\.atlasacademy\.io/CN/Faces/f_(\d+)\.png", url)
                if match and match.group(1) not in target_ids:
                    target_ids.append(match.group(1))

        for icon_id in target_ids:

            p = self.faces_dir / f"f_{icon_id}.png"

            if not p.exists() or p.stat().st_size < 500:

                url = f"https://static.atlasacademy.io/CN/Faces/f_{icon_id}.png"

                try:

                    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})

                    with urllib.request.urlopen(req, timeout=5) as r:

                        data = r.read()

                        if len(data) > 500:

                            p.write_bytes(data)

                except Exception:

                    pass

            if p.exists() and p.stat().st_size >= 500:

                arr = np.frombuffer(p.read_bytes(), np.uint8)

                icon = cv2.imdecode(arr, cv2.IMREAD_COLOR)

                if icon is not None:

                    h, w = icon.shape[:2]

                    # 截取中心面部核心区域，避开四角职阶图标、顶部等级数字与底部消耗数字遮挡

                    crop = icon[int(h * 0.24):int(h * 0.76), int(w * 0.22):int(w * 0.86)]

                    # 排除近乎纯黑或纯色极低对比度特征裁剪图 (如奥伯龙伏提庚全黑背景 stage 3，避免纯色底板假匹配)

                    if float(np.std(crop)) >= 16.0:

                        crops.append(crop)

                    # 已编入并携带礼装时COST会遮住头像下缘，增加避开该区域的面部特征。
                    upper = icon[int(h * 0.24):int(h * 0.64), int(w * 0.22):int(w * 0.86)]
                    if float(np.std(upper)) >= 16.0:
                        crops.append(upper)

        if crops:
            self._template_cache[svt_id] = crops

        return crops

    @staticmethod
    def _rotate_template(crop: np.ndarray, angle: float) -> np.ndarray:
        if abs(angle) < 1e-6:
            return crop
        ch, cw = crop.shape[:2]
        rotation = cv2.getRotationMatrix2D((cw / 2.0, ch / 2.0), angle, 1.0)
        return cv2.warpAffine(crop, rotation, (cw, ch), flags=cv2.INTER_LINEAR,
                              borderMode=cv2.BORDER_REPLICATE)

    def match_servant_in_region(

        self,

        pil_img: Image.Image,

        svt_id: int,

        roi: Optional[Tuple[int, int, int, int]] = None,

        scales: Optional[List[float]] = None,

        threshold: float = 0.72,

        angles: Optional[Sequence[float]] = None,

    ) -> Tuple[bool, float, Tuple[int, int]]:

        """

        在指定屏幕区域内使用多尺度模板匹配寻找目标从者头像

        返回: (是否命中, 最高相似度得分, 屏幕绝对点击坐标 (cx, cy))

        """

        crops = self._get_servant_face_crops(svt_id)

        if not crops:

            return False, 0.0, (0, 0)

        screen_bgr = cv2.cvtColor(np.array(pil_img.convert("RGB")), cv2.COLOR_RGB2BGR)

        ox, oy = 0, 0

        if roi:

            x1, y1, x2, y2 = roi

            ox, oy = x1, y1

            screen_bgr = screen_bgr[y1:y2, x1:x2]

        sh, sw = screen_bgr.shape[:2]

        if scales is None:

            scales = [1.55, 1.70, 1.85, 2.00, 2.15, 2.30]

        best_score = -1.0

        best_pt = (0, 0)

        def scan(candidates):
            nonlocal best_score, best_pt
            for crop in candidates:
                ch, cw = crop.shape[:2]
                for sc in scales:
                    rw, rh = int(cw * sc), int(ch * sc)
                    if rw >= sw or rh >= sh or rw < 20 or rh < 20:
                        continue
                    resized = cv2.resize(crop, (rw, rh))
                    res = cv2.matchTemplate(screen_bgr, resized, cv2.TM_CCOEFF_NORMED)
                    _, max_val, _, max_loc = cv2.minMaxLoc(res)
                    if max_val > best_score:
                        best_score = float(max_val)
                        best_pt = (ox + max_loc[0] + rw // 2, oy + max_loc[1] + rh // 2)

        if angles is None or any(abs(angle) < 1e-6 for angle in angles):
            scan(crops)
            if best_score >= threshold:
                return True, round(best_score, 4), best_pt

        if angles is not None:
            for angle in angles:
                if abs(angle) >= 1e-6:
                    scan(self._rotate_template(crop, angle) for crop in crops)

        return (best_score >= threshold), round(best_score, 4), best_pt

    def verify_slot_has_servant(self, pil_img: Image.Image, slot_idx: int, svt_id: int) -> Tuple[bool, float]:

        """检验 PARTY_CONFIRM 界面的第 slot_idx 号位当前是否为 svt_id 从者"""

        roi = self.SLOT_ROIS.get(slot_idx)

        if not roi:

            return False, 0.0

        stage_img = to_stage_image(pil_img)
        matched, score, _ = self.match_servant_in_region(

            stage_img,

            svt_id=svt_id,

            roi=roi,

            scales=[1.85, 1.95, 2.10, 2.20, 2.35, 2.50],
            angles=(0.0, -8.0, -12.0, -6.0, -10.0, 6.0, 8.0, 10.0, 12.0, -4.0, 4.0, -14.0, 14.0),

            threshold=0.72,

        )

        return matched, score

    @staticmethod

    def resolve_support_servant_id(support_name: str) -> Optional[int]:

        """将推荐的 2 号位辅助拐名称解析为标准国服 svtId"""

        s_low = support_name.lower()

        if "阿尔托莉雅" in s_low or "c呆" in s_low or "术呆" in s_low or "卡斯特" in s_low:

            return 504500

        if "光之高扬斯卡娅" in s_low or "杀狐" in s_low:

            return 604200

        if "奥伯龙" in s_low:

            return 2800100

        if "斯卡蒂(ruler)" in s_low or "水cba" in s_low:

            return 901400

        if "斯卡蒂" in s_low or "cba" in s_low:

            return 503900

        if "孔明" in s_low or "埃尔梅罗" in s_low:

            return 501900

        if "莱妮丝" in s_low or "司马懿" in s_low:

            return 403200

        if "阿瓦隆女士" in s_low or "旧梅" in s_low:

            return 2800300

        if "梅林" in s_low:

            return 500800

        if "暗之高扬斯卡娅" in s_low or "暗狐" in s_low:

            return 2500900

        for sid, meta in SERVANT_TACTICAL_DB.items():

            if meta.name in support_name or support_name in meta.name:

                return sid

        return None

    @staticmethod

    def _extract_visible_levels_in_grid(ocr_results: List[Tuple[List[List[int]], str, float]]) -> List[int]:

        """提取【从者选择】网格中当前可见的从者等级列表 (排除左上角当前已装备槽位卡片)"""

        levels: List[int] = []

        for box, text, _ in ocr_results:

            xs = [p[0] for p in box]

            ys = [p[1] for p in box]

            cx = int(sum(xs) / 4)

            cy = int(sum(ys) / 4)

            if cy < 240:

                continue

            # 排除左上角第一张「选择中」固定卡位 (cx < 420, cy < 550)，避免其低等级干扰列表滚动位置判断

            if cx < 420 and cy < 550:

                continue

            m = re.search(r"等级\s*(\d{1,3})", text)

            if m:

                lv = int(m.group(1))

                if 1 <= lv <= 120:

                    levels.append(lv)

        return levels

    def select_servant_in_picker(

        self,

        ctrl: Any,

        svt_id: int,

        svt_name: str,

        target_lv: int = 90,

    ) -> bool:

        """

        在【从者选择】界面按目标职阶与稀有度筛选，再从顶部逐屏查找到底。

        """

        from src.strategy.servant_picker import ServantPicker

        return ServantPicker(ctrl, self).select(svt_id, svt_name, target_lv)

    @staticmethod
    def verify_slot_level(img, slot_idx, expected_level, ocr=None):
        """队伍页等级位于卡面下方，不能用同角色头像推断等级。"""
        stage_img = to_stage_image(img)
        if ocr is None:
            ocr = ScreenDetector.run_ocr(stage_img)
        x1, _, x2, _ = AutoPartyAssembler.SLOT_ROIS[slot_idx]
        levels = set()
        for box, text, score in ocr:
            x = sum(p[0] for p in box)/len(box)
            y = sum(p[1] for p in box)/len(box)
            if not (x1+20 <= x <= x1+150 and 745 <= y <= 835) or score < .55:
                continue
            match = re.fullmatch(r"(?:等级)?(\d{1,3})(?:级)?",text.replace(" ",""))
            if match:
                levels.add(int(match[1]))
        if levels == {expected_level}:
            return True
        # 等级行的位置固定，直接识别整行，避免文本检测把金色「级」切成数字。
        strip = stage_img.crop((x1 + 35, 783, x1 + 136, 825)).convert("RGB")
        bgr = cv2.cvtColor(np.asarray(strip), cv2.COLOR_RGB2BGR)
        [(label, confidence)], _ = ScreenDetector.get_ocr().text_recognizer([bgr])
        return confidence >= .55 and label.strip() == f"{expected_level}级"

    @staticmethod
    def matches_mystic_code(pil_img: Image.Image, code: Dict[str, Any]) -> bool:
        from src.server.battle_assets import cached_image

        w, h = pil_img.size
        if w <= 0 or h <= 0:
            return False
        scale = 1080.0 / h
        margin_px = max(0.0, (w - h * 16.0 / 9.0) / 2.0)
        x1 = max(0, round(margin_px - 35 / scale))
        y1 = max(0, round(925 / scale))
        x2 = min(w, round(margin_px + 180 / scale))
        corner = pil_img.crop((x1, y1, x2, h))
        roi = np.asarray(corner.resize((max(1, round(corner.width * scale)),
                                        max(1, round(corner.height * scale)))).convert("RGB"))
        for url in code.get("extraAssets", {}).get("item", {}).values():
            with Image.open(BytesIO(cached_image(url))) as icon:
                rgba = np.asarray(icon.convert("RGBA"))
            for size in range(66, min(112, *roi.shape[:2]) + 1, 2):
                template = cv2.resize(rgba, (size, size))
                mask = (template[:, :, 3] > 230).astype("uint8") * 255
                score = cv2.matchTemplate(roi, template[:, :, :3].copy(), cv2.TM_SQDIFF_NORMED, mask=mask)
                if np.any(np.isfinite(score) & (score < 0.05)):
                    return True
        return False

    def verify_mystic_code(self, pil_img: Image.Image, mc_id: int, cancel_event: Any = None) -> Tuple[bool, str]:
        from src.strategy.laplace import LaplaceError, PublicData

        try:
            code = PublicData(cancel_event=cancel_event).get("CN", "MC", mc_id)
        except (LaplaceError, OSError, ValueError) as exc:
            self.log(f"  [御主装备] 无法读取礼装 ID:{mc_id} 的资料：{exc}")
            return False, str(mc_id)
        return self.matches_mystic_code(pil_img, code), str(code.get("name") or mc_id)

    @staticmethod
    def _required_mystic_code_id(rec: AutoTeamRecommendation) -> Optional[int]:
        mc_id = rec.laplace.get("required_mystic_code_id")
        if mc_id is None and rec.strategy and any(t.master_skills for t in getattr(rec.strategy, "turns", {}).values()):
            mc_id = getattr(rec.strategy, "mystic_code_id", None)
        return int(mc_id) if mc_id else None

    def verify_required_mystic_code(self, raw, rec, cancel_event):
        mc_id = self._required_mystic_code_id(rec)
        if mc_id is None:
            return True
        mc_ok, mc_name = self.verify_mystic_code(raw, mc_id, cancel_event=cancel_event)
        if not mc_ok:
            self.log(f"  [编队失败] 当前御主装备与方案所需的【{mc_name} (ID:{mc_id})】不一致或无法确认，请切换御主礼装后重试，停止出击。")
        return mc_ok

    @staticmethod
    def _canonical_mc_name(text: str) -> str:
        return re.sub(r"[\s·•・`~_\-!！?？]+", "", unicodedata.normalize("NFKC", text)).casefold()

    def select_mystic_code_on_confirm_screen(
        self, ctrl: Any, mc_id: int, mc_name: str, initial_ocr: Optional[List] = None,
    ) -> Optional[Image.Image]:
        find = ScreenDetector.find_text_coordinate

        def picker_heading(ocr):
            return (find(ocr, "御主装备", region=(1450, 0, 1920, 160)) is not None
                    or find(ocr, "滑动可更换魔术礼装") is not None)

        def _is_mc_picker(ocr):
            return picker_heading(ocr) or find(ocr, "赋予技能") is not None

        def _read_mc_title(ocr):
            tokens = []
            for box, text, _ in ocr:
                cx, cy = np.mean(box, axis=0)
                if 1120 <= cx <= 1860 and 205 <= cy <= 280:
                    label = self._canonical_mc_name(text)
                    if label and "滑动可更换魔术礼装" not in label and "装备中" not in label:
                        tokens.append((cx, cy, text))
            if not tokens:
                return ""
            line_y = min(tokens, key=lambda token: abs(token[1] - 240))[1]
            return "".join(text for _, cy, text in sorted(tokens) if abs(cy - line_y) <= 12)

        def _close_picker(ocr):
            close = find(ocr, "关闭", region=(0, 0, 420, 160)) or (162, 64)
            ctrl.click(*stage_point(ctrl, *close), delay_after=1.2)

        def cancelled():
            return ctrl.cancel_event is not None and ctrl.cancel_event.is_set()

        def capture(timeout):
            raw = ctrl.wait_for_still(timeout=timeout, min_still_duration=0.15)
            stage = to_stage_image(raw)
            return raw, ScreenDetector.run_ocr(stage)

        def on_confirm_screen(ocr):
            return any(find(ocr, label, region=(1250, 800, 1920, 1080)) for label in ("开始任务", "战斗开始"))

        def close_and_verify(ocr):
            _close_picker(ocr)
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline and not cancelled():
                raw, ocr = capture(1.5)
                if on_confirm_screen(ocr):
                    ok, _ = self.verify_mystic_code(raw, mc_id, cancel_event=ctrl.cancel_event)
                    if ok:
                        return raw
                    for _ in range(2):
                        time.sleep(0.35)
                        if cancelled():
                            return None
                        probe = ctrl.screencap(force_fresh=True)
                        if isinstance(probe, Image.Image) and on_confirm_screen(ScreenDetector.run_ocr(to_stage_image(probe))):
                            ok, _ = self.verify_mystic_code(probe, mc_id, cancel_event=ctrl.cancel_event)
                            if ok:
                                return probe
                    return None
            if not cancelled() and _is_mc_picker(ocr):
                _close_picker(ocr)
            return None

        if cancelled():
            return None
        btn = find(initial_ocr or [], "御主", region=(0, 900, 480, 1080)) or (200, 1005)
        ctrl.click(*stage_point(ctrl, *btn), delay_after=1.4)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not cancelled():
            _, ocr = capture(1.5)
            if picker_heading(ocr):
                break
        else:
            return None

        target = self._canonical_mc_name(mc_name)
        for sx1, sx2 in ((1600, 1050), (1050, 1600)):
            x1, y = stage_point(ctrl, sx1, 350)
            x2, _ = stage_point(ctrl, sx2, 350)
            previous = ""
            unchanged = 0
            for swipes in range(26):
                if cancelled() or not _is_mc_picker(ocr):
                    return None
                title = self._canonical_mc_name(_read_mc_title(ocr))
                if title and title == target:
                    self.log(f"  [御主装备] 已找到【{mc_name} (ID:{mc_id})】，返回编队确认装备。")
                    return close_and_verify(ocr)
                unchanged = unchanged + 1 if title and title == previous else 0
                if unchanged >= 2 or swipes == 25:
                    break
                previous = title
                ctrl.swipe(x1, y, x2, y, duration_ms=300)
                _, ocr = capture(1.6)
        _close_picker(ocr)
        return None

    def assemble_party_on_confirm_screen(

        self,

        ctrl: Any,

        rec: AutoTeamRecommendation,

        chaldea_parser: Optional[Any] = None,

    ) -> bool:

        """

        在【出击编队确认界面 (PARTY_CONFIRM)】执行全自动实机编队：

        1. 校验 1 号位是否为推荐主核打手 (rec.slot1_dps)，若不是则自动点进 1 号位替换；

        2. 校验 2 号位是否为推荐辅助拐 (rec.slot2_support)，若不是则自动点进 2 号位替换；

        3. 校验总 COST 是否超上限 (如 114/113)，若超限则自动卸除 6 号位后排从者释放 COST。

        """

        # 1. 解析 1 号位打手 ID 与等级，以及 2 号位辅助拐 ID 与等级

        dps_id: Optional[int] = rec.party_servant_ids.get(1)

        dps_lv: int = 90

        for candidate in ([] if dps_id else rec.candidate_dps_ranking):
            if candidate.get("name") == rec.slot1_dps:
                dps_id = int(candidate.get("svt_id", 0)) or None
                dps_lv = int(candidate.get("lv", 90))
                break

        if not dps_id:

            for sid, meta in SERVANT_TACTICAL_DB.items():

                if meta.name == rec.slot1_dps:

                    dps_id = sid

                    break

        if chaldea_parser and dps_id and dps_id in chaldea_parser.servants:

            dps_lv = chaldea_parser.servants[dps_id].lv

        sup_id = rec.party_servant_ids.get(2) or self.resolve_support_servant_id(rec.slot2_support)

        sup_lv = 90

        if chaldea_parser and sup_id and sup_id in chaldea_parser.servants:

            sup_lv = chaldea_parser.servants[sup_id].lv

        elif sup_id == 504500:

            sup_lv = 100

        sup4_id: Optional[int] = None

        sup4_lv: int = 90

        if rec.slot4_backline_support and "任意" not in rec.slot4_backline_support:

            sup4_id = (rec.party_servant_ids[4] if 4 in rec.party_servant_ids
                       else self.resolve_support_servant_id(rec.slot4_backline_support))

            if chaldea_parser and sup4_id and sup4_id in chaldea_parser.servants:

                sup4_lv = chaldea_parser.servants[sup4_id].lv

        sup3_id = rec.party_servant_ids.get(3) or self.resolve_support_servant_id(rec.slot3_friend_support)
        if (not dps_id or not sup_id or not sup3_id
                or "/" in rec.slot2_support or "/" in rec.slot3_friend_support
                or (rec.slot4_backline_support and "任意" not in rec.slot4_backline_support
                    and (not sup4_id or "/" in rec.slot4_backline_support))):
            self.log("  [编队失败] 推荐名单未解析为明确的从者 ID，停止编队，不沿用未知阵容。")
            return False
        if ctrl.cancel_event is not None and ctrl.cancel_event.is_set():
            return False

        raw_img = ctrl.wait_for_still(timeout=2.0, min_still_duration=0.2)
        inheritance = rec.laplace.get('quest_id') == 91603602
        if inheritance:
            npc = rec.laplace['npc_support']
            if (not rec.laplace['npc_support_only'] or sup3_id != 403900
                    or (npc['id'], npc['follower_id']) != (403900, 800173)):
                raise ValueError('「被继承之物」的剧情助战身份与已选来源不符')
            raw_img = self.confirm_inheritance_front(ctrl, raw_img, npc)
        mc_id = self._required_mystic_code_id(rec)
        if mc_id is not None:
            mc_ok, mc_name = self.verify_mystic_code(raw_img, mc_id, cancel_event=ctrl.cancel_event)
            if not mc_ok:
                self.log(f"  [御主装备] 当前御主礼装未确认【{mc_name} (ID:{mc_id})】，尝试自动切换...")
                switched = self.select_mystic_code_on_confirm_screen(
                    ctrl, mc_id, mc_name, initial_ocr=ScreenDetector.run_ocr(to_stage_image(raw_img)),
                )
                if switched is None:
                    self.log(f"  [编队失败] 未能切换至方案所需的御主装备【{mc_name} (ID:{mc_id})】，停止出击。")
                    return False
                raw_img = switched
        img = to_stage_image(raw_img)

        # 2. 检查当前 1 号位、2 号位与 4 号位后排从者是否已就位

        slots = deployment_slots(rec)
        dps_slot, guest_slot = slots[1], slots[3]
        slot1_ok, s1_score = self.verify_slot_has_servant(img, dps_slot, dps_id) if dps_id else (True, 1.0)

        # 未识别和其他打手都不等于推荐主核；不能只改名称后沿用旧策略。
        npc = rec.laplace.get('npc_support')
        fixed_guest = npc and not rec.laplace.get('npc_support_only')
        initial_ocr = ScreenDetector.run_ocr(img)
        if inheritance:
            slot3_ok = True  # 确认页初次进入时已核实，保存编队后再用新画面复核。
        elif rec.laplace.get('hidden_guest'):
            slot3_ok = self.hidden_guest_in_slot_three(initial_ocr)
        elif npc and 'transformed_np' in npc:
            if sup3_id != npc['id']:
                raise ValueError(f'方案助战{sup3_id}与关卡变身形态{npc["id"]}不一致')
            self.verify_transformed_party_guest(img, initial_ocr, guest_slot, npc)
            slot3_ok = True
        elif fixed_guest:
            slot3_ok = self.verify_restricted_guest(img, npc)
        else:
            slot3_ok = self.verify_slot_has_servant(img, guest_slot, sup3_id)[0]
        if not slot3_ok:
            self.log(f"  [编队失败] 3号位未确认推荐助战【{rec.slot3_friend_support}】，请重新选择助战，停止出击。")
            return False

        slot2_ok, s2_score = self.verify_slot_has_servant(img, 2, sup_id) if sup_id else (True, 1.0)

        slot4_ok, s4_score = self.verify_slot_has_servant(img, 4, sup4_id) if sup4_id else (True, 1.0)
        initial_img=img
        slot1_ok = slot1_ok and self.verify_slot_level(img,dps_slot,dps_lv,initial_ocr)
        slot2_ok = slot2_ok and self.verify_slot_level(img,2,sup_lv,initial_ocr)
        if sup4_id:
            slot4_ok = slot4_ok and self.verify_slot_level(img,4,sup4_lv,initial_ocr)

        log_str = (

            f">>> [实机自动编队核验] 1号位目标【{rec.slot1_dps}】: {'√ 已就位' if slot1_ok else '× 需替换'} (score={s1_score:.2f}) | "

            f"2号位目标【{rec.slot2_support}】: {'√ 已就位' if slot2_ok else '× 需替换'} (score={s2_score:.2f})"

        )

        if sup4_id:

            log_str += f" | 4号位目标【{rec.slot4_backline_support}】: {'√ 已就位' if slot4_ok else '× 需替换'} (score={s4_score:.2f})"

        self.log(log_str)

        # Special Case: 若 2 号位辅助拐 (如 C呆) 当前恰好在 1 号位，而 1 号位打手 (如 哈贝特洛特) 尚未上场：

        # 先把 1 号位替换为打手 (此时 C呆 被替下)，再点 2 号位把 C呆 编入 2 号位！

        if not slot1_ok and dps_id:

            s1_x, s1_y = stage_point(ctrl, *self.SLOT_CLICK_COORDS[dps_slot])

            self.log(f"  [自动编队] 点击 1 号位槽位 ({s1_x}, {s1_y})，准备换入打手【{rec.slot1_dps}】...")

            ctrl.click(s1_x, s1_y, delay_after=2.2)

            picked = self.select_servant_in_picker(ctrl, svt_id=dps_id, svt_name=rec.slot1_dps, target_lv=dps_lv)

            if not picked:
                self.log(f"  [编队失败] 未能选入推荐打手【{rec.slot1_dps}】，停止任务。")
                return False

            img = to_stage_image(ctrl.wait_for_still(timeout=2.0, min_still_duration=0.2))

            if not self.verify_slot_has_servant(img, dps_slot, dps_id)[0]:
                self.log(f"  [编队失败] 点击后仍未确认1号位【{rec.slot1_dps}】，停止任务。")
                return False

            slot2_ok, s2_score = self.verify_slot_has_servant(img, 2, sup_id) if sup_id else (True, 1.0)
            if sup_id:
                slot2_ok = slot2_ok and self.verify_slot_level(img, 2, sup_lv)

            if sup4_id:

                slot4_ok, s4_score = self.verify_slot_has_servant(img, 4, sup4_id)
                slot4_ok = slot4_ok and self.verify_slot_level(img, 4, sup4_lv)

        if not slot2_ok and sup_id:

            s2_x, s2_y = stage_point(ctrl, *self.SLOT_CLICK_COORDS[2])

            self.log(f"  [自动编队] 点击 2 号位槽位 ({s2_x}, {s2_y})，准备编入辅助拐【{rec.slot2_support}】...")

            ctrl.click(s2_x, s2_y, delay_after=2.2)

            if not self.select_servant_in_picker(ctrl, svt_id=sup_id, svt_name=rec.slot2_support, target_lv=sup_lv):
                self.log(f"  [编队失败] 未能选入2号位【{rec.slot2_support}】，停止任务。")
                return False

            img = to_stage_image(ctrl.wait_for_still(timeout=2.0, min_still_duration=0.2))

            if not self.verify_slot_has_servant(img, 2, sup_id)[0]:
                self.log(f"  [编队失败] 点击后仍未确认2号位【{rec.slot2_support}】，停止任务。")
                return False

            if sup4_id:

                slot4_ok, s4_score = self.verify_slot_has_servant(img, 4, sup4_id)
                slot4_ok = slot4_ok and self.verify_slot_level(img, 4, sup4_lv)

        if not slot4_ok and sup4_id:

            s4_x, s4_y = stage_point(ctrl, *self.SLOT_CLICK_COORDS[4])

            self.log(f"  [自动编队] 点击 4 号位槽位 ({s4_x}, {s4_y})，准备编入后排换人辅助【{rec.slot4_backline_support}】...")

            ctrl.click(s4_x, s4_y, delay_after=2.2)

            if not self.select_servant_in_picker(ctrl, svt_id=sup4_id, svt_name=rec.slot4_backline_support, target_lv=sup4_lv):
                self.log(f"  [编队失败] 未能选入4号位【{rec.slot4_backline_support}】，停止任务。")
                return False

            img = to_stage_image(ctrl.wait_for_still(timeout=2.0, min_still_duration=0.2))

            if not self.verify_slot_has_servant(img, 4, sup4_id)[0]:
                self.log(f"  [编队失败] 点击后仍未确认4号位【{rec.slot4_backline_support}】，停止任务。")
                return False

        # 3. 检查总消耗 COST 是否超上限 (例如 "114/113")

        ocr_res = initial_ocr if img is initial_img else ScreenDetector.run_ocr(img)

        def cost_labels(ocr):
            for box, label, score in ocr:
                x, y = (sum(pt[axis] for pt in box) / 4 for axis in (0, 1))
                if 1360 <= x <= 1660 and 985 <= y <= 1079 and score >= .55:
                    yield label

        for text in cost_labels(ocr_res):

            m_cost = re.search(r"(\d{2,3})\s*/\s*(\d{2,3})", text)

            if m_cost:

                cur_c, max_c = int(m_cost.group(1)), int(m_cost.group(2))

                if cur_c > max_c and max_c >= 80:

                    self.log(f"  [COST 自动平衡] 检测到当前队伍总消耗 ({cur_c}/{max_c}) 超出上限，自动卸除 6 号位后排冗余从者...")

                    s6_x, s6_y = stage_point(ctrl, *self.SLOT_CLICK_COORDS[6])

                    ctrl.click(s6_x, s6_y, delay_after=2.0)

                    rm_img = to_stage_image(ctrl.wait_for_still(timeout=1.6, min_still_duration=0.15))

                    rm_ocr = ScreenDetector.run_ocr(rm_img)

                    rm_pos = ScreenDetector.find_text_coordinate(rm_ocr, "卸除") or (284, 415)

                    ctrl.click(*stage_point(ctrl, *rm_pos), delay_after=2.0)

                    img = to_stage_image(ctrl.wait_for_still(timeout=2.0, min_still_duration=0.2))

                    ocr_res = ScreenDetector.run_ocr(img)

                    break

        # 4. 若因更换从者进入了【队伍编制】编辑子状态 (右下角为蓝色的【决定】按钮)，自动点击【决定】保存并返回【队伍确认】

        joined_after = " ".join(item[1] for item in ocr_res)

        start_labels = ("开始任务", "战斗开始")
        saved_party = False
        if any(k in joined_after for k in ["拖动修改从者配置", "队伍编成", "职阶情报", "决定"]) and not any(k in joined_after for k in start_labels):

            confirm_pos = ScreenDetector.find_text_coordinate(ocr_res, "决定", region=(1280, 900, 1920, 1080)) or (1700, 980)

            self.log(f"  [自动编队保存] 点击右下角【决定】{confirm_pos} 保存编队变更并返回出击确认页...")

            ctrl.click(*stage_point(ctrl, *confirm_pos), delay_after=2.2)
            saved_party = True

        # 保存后重新检查实际槽位，选择器返回成功不代表换人已经生效。
        def cancelled():
            return ctrl.cancel_event is not None and ctrl.cancel_event.is_set()

        def on_confirm_screen(ocr):
            return any(ScreenDetector.find_text_coordinate(ocr, label, region=(1250, 800, 1920, 1080))
                       for label in start_labels)

        if cancelled():
            return False
        raw_final = ctrl.wait_for_still(timeout=2.0, min_still_duration=0.2)
        final_img = to_stage_image(raw_final)
        final_ocr = ScreenDetector.run_ocr(final_img)
        confirm_attempts = 20 if saved_party else 3
        for attempt in range(confirm_attempts):
            if on_confirm_screen(final_ocr):
                break
            if attempt + 1 < confirm_attempts:
                if cancelled():
                    return False
                time.sleep(.5)
                raw_final = ctrl.screencap(force_fresh=True)
                final_img = to_stage_image(raw_final)
                final_ocr = ScreenDetector.run_ocr(final_img)
        else:
            self.log("  [编队失败] 未确认已返回出击确认页，停止任务。")
            return False
        if saved_party and mc_id is not None:
            mc_ok, mc_name = self.verify_mystic_code(raw_final, mc_id, cancel_event=ctrl.cancel_event)
            if not mc_ok:
                # 保存返回时，“开始任务”可能先于左下角御主装备图标出现。
                for _ in range(3):
                    time.sleep(0.35)
                    if cancelled():
                        return False
                    probe = ctrl.screencap(force_fresh=True)
                    probe_img = to_stage_image(probe)
                    probe_ocr = ScreenDetector.run_ocr(probe_img)
                    if on_confirm_screen(probe_ocr):
                        mc_ok, mc_name = self.verify_mystic_code(probe, mc_id, cancel_event=ctrl.cancel_event)
                        if mc_ok:
                            raw_final, final_img, final_ocr = probe, probe_img, probe_ocr
                            break
                else:
                    self.log(f"  [编队失败] 当前御主装备与方案所需的【{mc_name} (ID:{mc_id})】不一致或无法确认，请切换御主礼装后重试，停止出击。")
                    return False
        elif not self.verify_required_mystic_code(raw_final, rec, ctrl.cancel_event):
            return False
        targets = [(dps_slot, dps_id), (2, sup_id)]
        if inheritance:
            self.verify_inheritance_guest(final_img, npc)
        elif rec.laplace.get('hidden_guest'):
            if not self.hidden_guest_in_slot_three(final_ocr):
                raise ValueError('第三位未确认关卡指定的隐藏助战')
        elif npc and 'transformed_np' in npc:
            self.verify_transformed_party_guest(final_img, final_ocr, guest_slot, npc)
        elif fixed_guest:
            if not self.verify_restricted_guest(final_img, npc, final_ocr):
                raise ValueError('最终编队的关卡客将属性未通过复核')
        else:
            targets.append((guest_slot, sup3_id))
            if npc and not self.verify_slot_level(final_img, guest_slot, npc['lv'], final_ocr):
                raise ValueError('助战位 NPC 等级与关卡配置不符')
        if sup4_id:
            targets.append((4, sup4_id))
        for slot, svt_id in targets:
            if not self.verify_slot_has_servant(final_img, slot, svt_id)[0]:
                self.log(f"  [编队失败] 最终核验第{slot}号位与推荐不一致，停止任务。")
                return False
        for slot, level in [(dps_slot,dps_lv),(2,sup_lv)] + ([(4,sup4_lv)] if sup4_id else []):
            if not self.verify_slot_level(final_img,slot,level,final_ocr):
                self.log(f"  [编队失败] 第{slot}号位实际等级与推荐Lv{level}不一致或无法确认，停止出击。")
                return False
        for text in cost_labels(final_ocr):
            cost = re.search(r"(\d{2,3})\s*/\s*(\d{2,3})", text)
            if cost and int(cost.group(2)) >= 80 and int(cost.group(1)) > int(cost.group(2)):
                verified = to_stage_image(ctrl.screencap(force_fresh=True)).crop((1360, 990, 1660, 1078)).resize((516,148))
                readings = [re.fullmatch(r"(\d{2,3})\s*/\s*(\d{2,3})", t.strip())
                            for _, t, score in ScreenDetector.run_ocr(verified) if score >= .55]
                if not any(m and 0 < int(m[1]) <= int(m[2]) and int(m[2]) == int(cost[2]) for m in readings):
                    self.log("  [编队失败] 未能核实 COST 在上限内，停止任务。")
                    return False
        self.log("  [编队通过] 推荐从者槽位核验完成，保持原推荐及对应战斗策略。")
        return True

    @staticmethod
    def gold_guest_border(image, header_y):
        edge = np.asarray(image.crop((65, header_y, 88, header_y + 125)).convert('RGB'), dtype=np.int16)
        r, g, b = edge.transpose(2, 0, 1)
        gold = (r > 135) & (g > 95) & (r - b > 38) & (g - b > 25)
        return np.count_nonzero(gold.mean(axis=0) > .8) >= 2

    def confirm_inheritance_front(self, ctrl, raw_img, npc):
        img = to_stage_image(raw_img)
        words = [(round(sum(p[0] for p in box)/len(box)), round(sum(p[1] for p in box)/len(box)),
                  text.replace(' ', '')) for box, text, score in ScreenDetector.run_ocr(img) if score >= .60]
        def exact(label, left, top, right, bottom):
            return [(x,y) for x,y,text in words if text == label and left <= x <= right and top <= y <= bottom]
        title = exact('助战编制条件', 725, 95, 1195, 192)
        line = exact('请将支援从者设置为首发队员。', 535, 320, 1370, 425)
        close = exact('关闭', 815, 854, 1105, 949)
        if title or line or close:
            if [len(title), len(line), len(close)] != [1, 1, 1]:
                raise ValueError('未完整确认剧情助战首发提示的标题、说明与关闭按钮')
            ctrl.click(*stage_point(ctrl, *close[0]), delay_after=.7)
            raw_img = ctrl.wait_for_still(timeout=2.0, min_still_duration=.2)
            img = to_stage_image(raw_img)
        self.verify_inheritance_guest(img, npc)
        return raw_img

    def verify_inheritance_guest(self, img, npc):
        # 三号卡的列标题、助战标记、等级和属性。相邻格及提示框上的缩略头像均不在这些区域内。
        boxes = ((793,213,932,259), (750,264,941,319), (675,780,810,829),
                 (804,825,944,858), (804,860,944,892))
        crops = [img.crop(box).convert('RGB') for box in boxes]
        rows,_ = ScreenDetector.get_ocr().text_recognizer(
            [cv2.cvtColor(np.asarray(c.resize((c.width*2,c.height*2))),cv2.COLOR_RGB2BGR) for c in crops])
        expected = ['第三', '+助战', f"{npc['lv']}级", str(npc['hp']), str(npc['atk'])]
        if len(rows) != len(expected):
            raise ValueError(f'第三位曼迪卡尔多的栏目、助战标记、等级、HP、ATK需五项读数，实读{len(rows)}项：{rows!r}')
        actual = [text.replace(' ', '') for text,_ in rows]
        for i in (3, 4):
            if re.fullmatch(r'\d{1,3}([,.，]\d{3})+', actual[i]):
                actual[i] = re.sub(r'[,.，]', '', actual[i])
        if (actual != expected or min(score for _,score in rows) < .55
                or not self.verify_slot_has_servant(img, 3, npc['id'])[0]):
            raise ValueError(f'第三位未核实剧情曼迪卡尔多的头像、助战标记与属性，实读{actual}')
        self.log(f"  [剧情助战] 首发第三位已确认曼迪卡尔多 Lv.{npc['lv']}，HP {npc['hp']}、ATK {npc['atk']}。")

    @staticmethod
    def hidden_guest_in_slot_three(ocr):
        find = ScreenDetector.find_text_coordinate
        return bool(find(ocr, '第三', region=(670, 200, 939, 262))
                    and find(ocr, '助战', region=(680, 260, 939, 338))
                    and find(ocr, 'Unknown', region=(665, 370, 939, 535)))

    def verify_transformed_party_guest(self, img, ocr, slot, npc):
        """编队卡不写从者名；核实同槽客将标记、变身职阶、等级、双属性与技能/宝具等级。"""
        from src.strategy.servant_picker import CLASS_LABELS
        x = self.SLOT_CLICK_COORDS[slot][0]
        words = [(round(sum(p[0] for p in box)/len(box)), round(sum(p[1] for p in box)/len(box)),
                  text.replace(' ', '')) for box, text, score in ocr if score >= .55]
        def field(values, x1, x2, y1, y2):
            return any(x + x1 <= cx <= x + x2 and y1 <= cy <= y2 and text in values
                       for cx, cy, text in words)

        if not (field({'+助战', '助战'}, -20, 135, 265, 317)
                and field({CLASS_LABELS[npc['class']]}, -145, -35, 300, 339)
                and self.verify_slot_level(img, slot, npc['lv'], ocr)):
            raise ValueError(f'第{slot}号位未核实变身客将{npc["name"]}的助战标记、职阶与等级')
        for label, key, top in (('生命', 'hp', 826), ('攻击', 'atk', 858)):
            value = str(npc[key])
            grouped = f'{npc[key]:,}'
            spellings = {value, grouped, grouped.replace(',', '.'), grouped.replace(',', '，')}
            if not field(spellings, 0, 135, top, top+31):
                raise ValueError(f'第{slot}号位未核实变身客将{npc["name"]}的{label}{value}')
        band = img.crop((x-119, 609, x+72, 654)).convert('RGB').resize((382, 90))
        bgr = cv2.cvtColor(np.asarray(band), cv2.COLOR_RGB2BGR)
        [(reading, confidence)], _ = ScreenDetector.get_ocr().text_recognizer([bgr])
        expected = '/'.join(map(str, npc['skill_levels'])) + '+' + str(npc['transformed_np']['level'])
        if confidence < .60 or reading.replace(' ', '') != expected:
            raise ValueError(f'第{slot}号位变身客将{npc["name"]}的技能/宝具等级应为{expected}，实读{reading}')

    def verify_restricted_guest(self, img, npc, ocr=None):
        if ocr is None:
            ocr = ScreenDetector.run_ocr(img)
        def field(text, region):
            return ScreenDetector.find_text_coordinate(ocr, text, region=region)
        def stat(value, top):
            grouped = format(value, ',')
            spellings = {str(value), grouped, grouped.replace(',', '.'), grouped.replace(',', '，')}
            return any(text.strip() in spellings
                       and score >= .55 and 165 < sum(p[0] for p in box)/4 < 337
                       and top < sum(p[1] for p in box)/4 < top+34
                       for box, text, score in ocr)
        return bool(field('编队限制', (45, 480, 345, 565)) and field('助战', (145, 255, 345, 335))
                    and self.verify_slot_level(img, 1, npc['lv'], ocr)
                    and stat(npc['hp'], 826) and stat(npc['atk'], 859))

    def verify_excluded_servant(self, img, ocr, rec):
        """在最后一张出击确认图中逐槽证明禁用从者未在队，包括自由后排。"""
        from src.strategy.servant_picker import CLASS_LABELS

        excluded = rec.laplace['excluded_servant_id']
        # 此组已核实为暗匿者、自有从者消耗16；禁用精确绑定从者 ID。
        names = {600500: '开膛手杰克', 602100: '酒吞童子(暗匿者)', 603600: '李书文(暗匿者)'}
        if excluded not in names:
            raise ValueError(f'尚无从者 {excluded} 的实机排除规则')
        excluded_name = names[excluded]
        deployed = deployment_slots(rec)
        planned = {deployed[int(logical)]: sid for logical, sid in rec.laplace['party_servant_ids'].items()}
        if excluded in planned.values():
            raise ValueError(f'推荐阵容包含本关禁用的{excluded_name}')
        labels = [(round(sum(p[0] for p in box)/len(box)), round(sum(p[1] for p in box)/len(box)),
                   text.replace(' ', '')) for box, text, score in ocr if score >= .60]
        if (not any(1490 < x < 1920 and y < 135 and text == '队伍确认' for x, y, text in labels)
                or not any(x > 1500 and y > 930 and text in ('开始任务', '战斗开始') for x, y, text in labels)):
            raise ValueError(f'未确认正式出击编队页，无法核验本关禁用的{excluded_name}')
        allowed_classes = set(CLASS_LABELS.values()) - {CLASS_LABELS['assassin']}
        # 每个参考只含职阶纹章中央图案，六个槽使用同一组模板，不依赖星数、从者头像或槽位序号。
        badge_names = ('狂战士', '魔术师', '身披角色者', '剑士', '复仇者', '枪兵')
        with Image.open(get_resource_path('data/ui/cn_party_class_badges.png')) as strip:
            badges = np.hsplit(np.asarray(strip.convert('L')), len(badge_names))
        gray = np.asarray(img.convert('L'))
        evidence = []
        for slot, ordinal in enumerate(('第一', '第二', '第三', '第四', '第五', '第六'), start=1):
            left, _, right, _ = self.SLOT_ROIS[slot]
            center = (left + right) // 2
            header = next((x for x, y, name in labels if center < x < right
                           and 212 <= y <= 261 and name == ordinal), None)
            empty = any(abs(x - center) < 65 and 415 <= y <= 490 and name == '选择'
                        for x, y, name in labels)
            if empty and header is None and slot not in planned:
                evidence.append('空槽')
                continue
            class_names = {name for x, y, name in labels if left <= x < center and 300 <= y <= 339
                           and name in CLASS_LABELS.values()}
            badge_x = center - 86
            icon = gray[233:291, badge_x - 44:badge_x + 44]
            badge_scores = sorted(((cv2.matchTemplate(icon, badge, cv2.TM_CCOEFF_NORMED).max(), name)
                                   for name, badge in zip(badge_names, badges)), reverse=True)
            best, badge_name = badge_scores[0]
            if best >= .90 and best - badge_scores[1][0] >= .15:
                if class_names and class_names != {badge_name}:
                    raise ValueError(f'第{slot}号位职阶文字与纹章不符，无法排除本关禁用的{excluded_name}')
                evidence.append(badge_name)
                continue
            if header is not None and len(class_names) == 1 and class_names <= allowed_classes:
                evidence.append(class_names.pop())
                continue
            # 自有从者消耗值为“本体+礼装”；助战一律显示0，不能据此排除身份。
            has_cost = any(left < x < center and 890 <= y <= 922 and label == '消耗值'
                           for x, y, label in labels)
            costs = {label for x, y, label in labels if center < x < right
                     and 890 <= y <= 922 and re.fullmatch(r'\d{1,2}\+\d{1,2}', label)}
            if header is not None and has_cost and len(costs) == 1:
                cost = costs.pop()
                if 0 < int(cost.split('+')[0]) < 16:
                    strip = img.crop((header - 56, 888, header + 83, 926)).convert('RGB').resize((278, 76))
                    bgr = cv2.cvtColor(np.asarray(strip), cv2.COLOR_RGB2BGR)
                    [(local, confidence)], _ = ScreenDetector.get_ocr().text_recognizer([bgr])
                    if confidence >= .60 and local.replace(' ', '') == cost:
                        evidence.append(f'自有消耗{cost}')
                        continue
            if slot in planned and self.verify_slot_has_servant(img, slot, planned[slot])[0]:
                evidence.append(f'推荐从者{planned[slot]}')
                continue
            raise ValueError(f'第{slot}号位未确认空槽或其他从者，无法排除本关禁用的{excluded_name}')
        self.log(f'[禁用从者核验] 六格均已排除{excluded_name}：' + ' / '.join(evidence))

    @staticmethod
    def restricted_guest_entry(ocr, guest_name, restricted_name):
        """读一号位空卡上的角色与选择说明，不能跨槽拼接提示。"""
        lines = []
        for box, text, score in ocr:
            x, y = (round(sum(p[i] for p in box)/len(box)) for i in (0, 1))
            if score >= .55 and 50 <= x <= 345 and 400 <= y <= 680:
                lines.append((y, x, re.sub(r'[^\w]', '', text)))
        lines.sort()
        name_keys = {re.sub(r'[^\w]', '', name) for name in (guest_name, restricted_name)}
        for i, (y, x, label) in enumerate(lines):
            if label != '编队限制':
                continue
            for j in range(i + 1, len(lines)):
                if lines[j][2] in name_keys:
                    instruction = ''.join(text for _, _, text in lines[j + 1:])
                    if ('助战中进行选' in instruction or
                            instruction == '请从持有从者或者助战中选择编队'):
                        return x, y
        return None

    @staticmethod
    def guest_class_matches(img, header_y, class_name):
        # 客将头像左上与同屏职阶筛选栏使用相同的职阶纹章，尺寸不同。
        tab_centers = {'saber': 240, 'archer': 340, 'lancer': 443, 'rider': 543,
                       'caster': 644, 'assassin': 746, 'berserker': 846}
        if class_name not in tab_centers:
            raise ValueError(f'尚不能核验变身客将的职阶纹章 {class_name}')
        x = tab_centers[class_name]
        tab = np.asarray(img.crop((x - 35, 155, x + 36, 228)).convert('L'))
        badge = np.asarray(img.crop((86, header_y - 41, 127, header_y + 4)).convert('L'))
        return badge.std() >= 20 and any(cv2.matchTemplate(tab, cv2.resize(badge, (round(41 * scale), round(45 * scale))),
                                     cv2.TM_CCOEFF_NORMED).max() >= .78 for scale in (1.15, 1.25, 1.35, 1.45))

    @staticmethod
    def restricted_guest_row(img, ocr, npc):
        """剧情列表中，姓名、客将标记和等级必须属于同一行。"""
        key = re.sub(r'[^\w]', '', npc['name']).casefold()
        labels = [(round(sum(p[0] for p in box)/len(box)), round(sum(p[1] for p in box)/len(box)),
                   re.sub(r'[^\w]', '', text).casefold()) for box, text, score in ocr if score >= .65]
        rows = [(y, ny) for x, y, title in labels if 330 <= x <= 800 and title == '客将从者'
                for nx, ny, name in labels if 530 <= nx <= 1200 and 52 <= ny - y <= 136 and name == key]
        if len(rows) != 1:
            return None
        y, name_y = rows[0]
        if 'transformed_np' in npc:
            np_info = npc['transformed_np']
            np_label = re.sub(r'[^\w]', '', f"{np_info['name']}等级{np_info['level']}").casefold()
            if (not any(530 <= x <= 1220 and 125 <= ny - y <= 180 and text == np_label
                        for x, ny, text in labels) or not AutoPartyAssembler.guest_class_matches(img, y, npc['class'])):
                return None
        expected = f'等级{npc["lv"]}'
        if not any(100 <= x <= 330 and y - 70 <= ly <= y + 20 and level == expected
                   for x, ly, level in labels):
            # 头像上的等级固定正向。角度分类可能把“等级60”转成“09弥境”。
            strip = img.crop((205, y - 47, 317, y + 8)).convert('RGB').resize((224, 110))
            bgr = cv2.cvtColor(np.asarray(strip), cv2.COLOR_RGB2BGR)
            [(text, score)], _ = ScreenDetector.get_ocr().text_recognizer([bgr])
            if text.replace(' ', '') != expected or score < .55:
                return None
        return 700, name_y

    def select_event_guests(self, ctrl, rec, parser, observation_dir: Path):
        """特殊编队在普通助战选择之后，通过受限槽另选客将。"""
        observation_dir.mkdir(exist_ok=True)
        npc = rec.laplace['npc_support']
        deployed = deployment_slots(rec)
        owned_slots = {deployed[logical]: logical for logical in (2, 1)}
        def find(ocr, label, region):
            return ScreenDetector.find_text_coordinate(ocr, label, region=region)

        def has_start(ocr):
            return any(find(ocr, label, (1500, 930, 1920, 1080)) for label in ('开始任务', '战斗开始'))

        def press(pos):
            ctrl.click(*stage_point(ctrl, *pos), delay_after=1.25)

        connection = _SupportConnection(ctrl, self.log)
        def support_page(labels):
            return find(labels, '助战选择', (1400, 0, 1920, 135))

        def party_page(labels):
            return any(find(labels, title, (1490, 0, 1920, 135))
                       for title in ('队伍确认', '队伍编制', '配置变更'))

        def event_page(labels):
            return (support_page(labels) or party_page(labels) or
                    find(labels, '选择编队来源', (680, 120, 1250, 235)) or
                    find(labels, '编制限制', (760, 76, 1160, 200)) or
                    find(labels, '自动编成执行确认', (530, 80, 1390, 260)))

        def frame(restored=event_page):
            img = connection.fresh()
            return connection.resolve(img, ScreenDetector.run_ocr(img), restored)

        # 普通助战仅在后排，本方案的前四位均有独立核验。
        # 助战选择已由调用方确认。只读第一张卡片的从者名与同行标签，避免动画中的孤立文字触发点击。
        left, top = 340, 300
        for attempt in range(5):
            if ctrl.cancel_event is not None and ctrl.cancel_event.is_set():
                return False
            img, _ = frame(support_page)
            labels = ScreenDetector.run_ocr(img.crop((left, top, 1210, 532)))
            tokens = [(left + round(sum(p[0] for p in box)/4), top + round(sum(p[1] for p in box)/4),
                       text.strip()) for box, text, score in labels if score >= .55]
            names = [(x, y) for x, y, name in tokens
                     if x >= 530 and 390 <= y <= 475 and any(c.isalpha() for c in name)]
            captions = [(y, label) for x, y, label in tokens if 360 <= x <= 495]
            row = next(((x, y) for x, y in names
                        if any((label == '从者' and abs(cy-y) <= 22) or (label == '宝具' and 30 <= cy-y <= 85)
                               for cy, label in captions)), None)
            if row is not None:
                break
            if attempt < 4:
                time.sleep(.5)
        else:
            evidence = observation_dir / f'support_row_{time.time_ns()}.png'
            img.save(evidence)
            raise ValueError(f'普通助战列表未确认首行从者名与标签；识别结果 {tokens}；末帧 {evidence}')
        press(row)
        guest_name = npc['name'].split('〔')[0].replace('·', '')
        def name_matches(text):
            return guest_name in re.sub(r'[^\w]', '', text)

        notice = re.fullmatch(r'请将(.+?)设置为首发队员[。.]?', ''.join(npc.get('restriction_text', '').split()))
        restricted_name = notice[1] if notice and notice[1] in npc['name'] else npc['name']
        picked = False
        confirmed_frames = 0
        waiting_for_notice = True
        for _ in range(18):
            if ctrl.cancel_event is not None and ctrl.cancel_event.is_set():
                return False
            img, ocr = frame()
            words = ' '.join(text for _, text, _ in ocr)
            if self.verify_restricted_guest(img, npc, ocr):
                picked = True
            if ('限制对象从者' in words or
                    ((name_matches(words) or restricted_name in words) and '首发队员' in words and
                     find(ocr, '关闭', (700, 815, 1220, 980)))):
                pos = find(ocr, '关闭', (700, 815, 1220, 980))
                waiting_for_notice = False
                confirmed_frames = 0
            elif (waiting_for_notice and find(ocr, '队伍确认', (1490, 0, 1920, 135))
                  and has_start(ocr) and find(ocr, '编制限', (760, 76, 1160, 200))):
                # 普通助战选定后，限制说明会叠在队伍页上；标题可能早于正文和关闭按钮出现。
                time.sleep(.4)
                continue
            elif '自动编成执行确认' in words or '是否进行自动编队' in words:
                pos = find(ocr, '不进行自动编成', (270, 830, 770, 980))
            elif find(ocr, '选择编队来源', (680, 120, 1250, 235)):
                names = [re.sub(r'[^\w]', '', text) for box, text, score in ocr
                         if score >= .55 and 650 <= sum(p[0] for p in box)/4 <= 1270
                         and 430 <= sum(p[1] for p in box)/4 <= 485]
                if ('选择' + re.sub(r'[^\w]', '', npc['name']) not in names or
                        not find(ocr, '从持有从者中', (410, 650, 940, 770))):
                    raise ValueError('受限槽来源弹窗未确认指定从者与编队来源：' + words)
                pos = find(ocr, '从助战中编队', (985, 650, 1500, 780))
            elif find(ocr, '助战选择', (1400, 0, 1920, 135)):
                pos = self.restricted_guest_row(img, ocr, npc)
                if pos is None:
                    raise ValueError(f'专用助战列表未唯一核实 {npc["name"]} 及同行等级{npc["lv"]}')
            elif (any(find(ocr, label, (1490, 0, 1920, 135))
                      for label in ('队伍确认', '队伍编制', '配置变更'))
                  and (entry := self.restricted_guest_entry(ocr, npc['name'], restricted_name))):
                pos = entry
            elif (picked and any(find(ocr, label, (1490, 0, 1920, 135)) for label in ('队伍编制', '配置变更'))
                  and find(ocr, '决定', (1580, 930, 1920, 1080))):
                if not self.verify_slot_level(img, 1, npc['lv'], ocr):
                    raise ValueError('受限一号位的客将等级与关卡资料不符')
                third = find(ocr, '助战', (675, 250, 950, 330))
                if third:
                    ctrl.swipe(*stage_point(ctrl, 795, 460), *stage_point(ctrl, 1420, 460), duration_ms=750)
                    # 只拖一次。动画期间旧三号位仍有标记，直到第五槽出现助战且第三槽标记消失。
                    for _ in range(8):
                        if ctrl.cancel_event is not None and ctrl.cancel_event.is_set():
                            return False
                        img, ocr = frame()
                        if (find(ocr, '助战', (1270, 250, 1570, 335))
                                and not find(ocr, '助战', (675, 250, 950, 330))):
                            break
                        time.sleep(.4)
                    else:
                        raise ValueError('已将普通助战从三号位拖向五号位，未确认调位生效')
                if not find(ocr, '助战', (1270, 250, 1570, 335)):
                    raise ValueError('未确认普通助战已位于五号位')
                empty = next((slot for slot in owned_slots
                              if find(ocr, '选择', (self.SLOT_ROIS[slot][0], 390, self.SLOT_ROIS[slot][2], 540))), None)
                if empty is not None:
                    logical = owned_slots[empty]
                    sid = rec.party_servant_ids[logical]
                    name = rec.slot1_dps if logical == 1 else rec.slot2_support
                    press(self.SLOT_CLICK_COORDS[empty])
                    if not self.select_servant_in_picker(ctrl, svt_id=sid, svt_name=name, target_lv=parser.servants[sid].lv):
                        raise ValueError('特殊编队无法选入 ' + name)
                    continue
                # “决定”和“开始任务”使用同一坐标。确认保存只点击一次，然后只读等待。
                press(find(ocr, '决定', (1580, 930, 1920, 1080)))
                deadline = time.monotonic() + 90
                for attempt in range(90):
                    if ctrl.cancel_event is not None and ctrl.cancel_event.is_set():
                        return False
                    saved_img, saved = frame(party_page)
                    if (find(saved, '队伍确认', (1490, 0, 1920, 135)) and
                        has_start(saved) and
                        find(saved, '助战', (1270, 250, 1570, 335)) and
                        self.verify_restricted_guest(saved_img, npc, saved)):
                        return True
                    editing = (find(saved, '决定', (1580, 930, 1920, 1080)) and party_page(saved))
                    if time.monotonic() >= deadline or (attempt >= 11 and not editing):
                        break
                    time.sleep(.65)
                raise ValueError('已提交一次特殊编队保存，未确认返回出击页')
            elif picked and has_start(ocr):
                if find(ocr, '助战', (1270, 250, 1570, 335)):
                    if self.verify_restricted_guest(img, npc, ocr):
                        confirmed_frames += 1
                        if confirmed_frames >= 2:
                            return True
                    time.sleep(.7)
                    continue
                pos = find(ocr, '变更', (275, 965, 395, 1060))
            elif not words.strip():
                time.sleep(.4)
                continue
            else:
                raise ValueError('未识别特殊编队步骤：' + words)
            if pos is None:
                raise ValueError('特殊编队未读到当前步骤的操作按钮：' + words)
            press(pos)
        raise ValueError('特殊编队在限定次数内未回到出击确认')

    def select_support_on_support_screen(

        self,

        ctrl: Any,

        rec: Optional[AutoTeamRecommendation],

        initial_ocr: Optional[List[Tuple[List[List[int]], str, float]]] = None,

    ) -> Optional[Tuple[int, int]]:

        """

        在【助战选择界面 (SUPPORT_SELECT)】根据智能自配队方向自动切换职阶 Tab 并视觉/OCR 锁定推荐好友助战拐

        返回: 选中的助战卡片点击坐标 (cx, cy)

        """

        if not rec:

            return (960, 380)

        connection = _SupportConnection(ctrl, self.log)
        fresh = connection.fresh
        check_cancel = connection.check_cancel

        def support_title(rows):
            return ScreenDetector.find_text_coordinate(rows,'助战选择',(1460,0,1900,110))

        def update_body(rows):
            text = ''.join(''.join(t.split()) for box,t,score in rows if score >= .55
                           and 500 < sum(p[0] for p in box)/4 < 1420 and 235 < sum(p[1] for p in box)/4 < 735)
            return re.sub('[「」『』“”"。，.？?]', '', text)

        def read_support(image, rows, updating=False):
            return connection.resolve(image, rows, lambda labels: support_title(labels) or
                                      (updating and support_update_prompt(labels)))

        def read(image, *, updating=False):
            return read_support(image, ScreenDetector.run_ocr(image), updating)

        npc = rec.laplace.get('npc_support')
        if npc:
            target_svt_id = npc['id']
            target_tab = npc['class'].capitalize()
            pref_kws = [npc['name'].split('〔')[0]]
            if rec.laplace.get('npc_support_only'):
                for _ in range(5):
                    image, labels = read(fresh())
                    if rec.laplace.get('hidden_guest'):
                        headers = [(round(sum(p[1] for p in box)/4), text) for box,text,score in labels
                                   if '客将从者' in text and score >= .65]
                        expected_count = rec.laplace['hidden_guest_count']
                        matches = []
                        for y, _ in headers:
                            portrait = ScreenDetector.find_text_coordinate(labels,'Unknown',region=(72,y-22,326,y+116))
                            name = ScreenDetector.find_text_coordinate(labels,'Unknown',region=(530,y+52,1200,y+136))
                            if portrait and name and (expected_count == 1 or self.gold_guest_border(image, y)):
                                matches.append(name)
                        if len(headers) == expected_count and len(matches) == 1:
                            self.log(f'已核对 {expected_count} 位隐藏客将及指定助战行。')
                            return stage_point(ctrl,700,matches[0][1])
                    else:
                        pos = self.restricted_guest_row(image, labels, npc)
                        if pos is not None:
                            self.log(f'限定助战已确认 {npc["name"]} Lv.{npc["lv"]}。')
                            return stage_point(ctrl, *pos)
                    time.sleep(.5)
                expected = '隐藏头像和 Unknown 姓名' if rec.laplace.get('hidden_guest') else f'{npc["name"]}及其等级'
                raise ValueError(f'限定助战列表未确认客将行与{expected}')
        else:
            target_svt_id = rec.party_servant_ids.get(3) or self.resolve_support_servant_id(rec.slot3_friend_support)
            if target_svt_id not in SERVANT_TACTICAL_DB:
                raise ValueError(f'无法确认已推荐助战的从者身份：{rec.slot3_friend_support}')
            meta = SERVANT_TACTICAL_DB[target_svt_id]
            target_tab = meta.class_name if meta.class_name in self.SUPPORT_CLASS_TAB_COORDS else 'Extra'
            names = {2300500:'Archetype', 504500:'卡斯特', 604200:'高扬斯卡娅',
                     503900:'斯卡蒂', 901400:'斯卡蒂'}
            pref_kws = [names.get(target_svt_id, meta.name)]

        def _find_support_in_current_view(img: Image.Image, ocr_res: List[Tuple[List[List[int]], str, float]],
                                          require_name_row: bool) -> Optional[Tuple[int, int]]:

            # 1. 优先通过 OCR 关键字定位助战名称

            # 注意: 点击坐标必须落在从者名字与空白行区域 (x=700 左右)，绝不可点在 x=960~1100 (那是礼装图标，会误弹概念礼装详情卡片)！

            names = ocr_res
            if require_name_row:
                captions = [(sum(p[1] for p in box)/4, text) for box, text, score in ocr_res
                            if score >= .55 and 345 <= sum(p[0] for p in box)/4 <= 500 and text in ('从者', '宝具')]
                names = []
                for box, text, score in ocr_res:
                    x, y = (sum(p[i] for p in box)/4 for i in (0, 1))
                    if score >= .55 and 530 <= x <= 1210 and any(
                            (label == '从者' and abs(cy-y) <= 22) or (label == '宝具' and 30 <= cy-y <= 85)
                            for cy, label in captions):
                        names.append((box, text, score))
            for kw in pref_kws:

                pos = ScreenDetector.find_text_coordinate(names, kw, region=(100, 220, 1800, 960))

                if pos:
                    if npc:
                        row = [text for box,text,score in ocr_res if score >= .5 and
                               abs(sum(p[1] for p in box)/4-pos[1]) < 115]
                        if not any('NPC' in text.upper() or '助战从者' in text or '支援从者' in text for text in row):
                            continue

                    self.log(f"  √ [助战锁定] 按【{rec.direction_name}】需求 OCR 锁定助战【{kw}】(点击从者卡片: 700, {pos[1]})...")

                    return stage_point(ctrl, 700, pos[1])

            # 2. 备选通过 OpenCV 助战头像模板匹配定位

            if npc:
                return None
            matched, score, pt = self.match_servant_in_region(

                img,

                svt_id=target_svt_id,

                roi=(40, 210, 520, 980),

                scales=[1.25, 1.40, 1.55, 1.70, 1.85],

                threshold=0.72,

            )

            if matched:

                self.log(f"  √ [助战锁定] 按【{rec.direction_name}】需求视觉匹配助战头像 (ID:{target_svt_id}, score={score:.2f}, 点击: 700, {pt[1]})...")

                return stage_point(ctrl, 700, pt[1])

            return None

        # 同名不同职阶（如术/狂阿尔托莉雅）不能用筛选前的列表直接选中。
        # 先固定目标职阶，丢弃 initial_ocr，再识别实际筛选结果。

        tab_coord = self.SUPPORT_CLASS_TAB_COORDS.get(target_tab, (605, 180))

        # 带「职阶情报 / 技能显示切换」的新布局在 All 前增加了展开按钮。
        _, labels = read_support(None, initial_ocr) if initial_ocr is not None else read(fresh())
        compact_tabs = any("技能显示" in text or "列表更新" in text for box, text, _ in labels
                           if sum(p[1] for p in box) / 4 < 245)
        if compact_tabs:
            classes = list(self.SUPPORT_CLASS_TAB_COORDS)
            tab_coord = (138 + 101 * classes.index(target_tab), 192)

        if target_svt_id == 504500:
            pref_kws = ["卡斯特", "阿尔托莉雅"]

        self.log(f"  [助战筛选] 先切换顶部【{target_tab}】职阶栏 {tab_coord}，再识别指定助战...")

        def tab_selected(img):
            x, y = tab_coord
            frame = np.asarray(img.convert("RGB"), dtype=np.int16)
            border = frame[y+21:y+50, x-30:x+30]
            return np.count_nonzero((border[:,:,2] > 190) & (border[:,:,2] - border[:,:,0] > 100)) >= 35

        if not compact_tabs:
            ctrl.click(*stage_point(ctrl, *tab_coord), delay_after=1.5)

        def support_frame():
            img, rows = read(to_stage_image(ctrl.wait_for_still(timeout=1.5, min_still_duration=0.15)))
            if not compact_tabs and not connection.retries:
                return img, rows
            for _ in range(3):
                if tab_selected(img):
                    return img, rows
                check_cancel()
                if support_title(rows):
                    ctrl.click(*stage_point(ctrl, *tab_coord), delay_after=.4)
                # 助战首次加载与职阶切换期间不能再次点击，等新帧显示选中边框。
                for _ in range(8):
                    check_cancel()
                    img = fresh()
                    if tab_selected(img):
                        break
                    time.sleep(.4)
                img, rows = read(img)
            if not tab_selected(img):
                raise ValueError(f'未确认助战列表的 {target_tab} 职阶高亮')
            return img, rows

        swipe_x = _centered_x(ctrl, 960)

        def list_signature(ocr):
            return tuple((re.sub(r"\s+", "", text), round(sum(p[1] for p in box) / 32))
                         for box, text, _ in ocr
                         if 350 <= sum(p[0] for p in box) / 4 <= 1150
                         and 260 <= sum(p[1] for p in box) / 4 <= 980)

        def exact(rows, label, region):
            matching = [row for row in rows if row[2] >= .55 and ''.join(row[1].split()) == label]
            return ScreenDetector.find_text_coordinate(matching, label, region)

        def update_button(rows):
            if exact(rows, '助战选择', (1460, 0, 1900, 110)):
                return exact(rows, '列表更新', (1300, 145, 1490, 235))
            return None

        def refresh(point, previous_rows):
            check_cancel()
            ctrl.click(*stage_point(ctrl, *point), delay_after=.6)
            confirmed = False
            for _ in range(10):
                check_cancel()
                image, rows = read(fresh(),updating=True)
                center = update_body(rows)
                if '更新' in center and any(k in center for k in ('秒', '分钟', '稍后', '间隔', '一定时间', '短时间', '过短', '稍候')):
                    raise ValueError(f'助战列表更新受限：{center}')
                prompt = support_update_prompt(rows)
                no = exact(rows, '否', (460, 760, 840, 925))
                yes = exact(rows, '是', (1080, 760, 1440, 925))
                if prompt and not confirmed:
                    if not (no and yes):
                        buttons = modal_yes_no_buttons(image)
                        if buttons:
                            no, yes = buttons[False], buttons[True]
                    if no and yes and abs(no[1]-yes[1]) < 30:
                        check_cancel()
                        ctrl.click(*stage_point(ctrl, *yes), delay_after=.8)
                        confirmed = True
                elif (confirmed and not prompt and not no and not yes and update_button(rows)
                      and tab_selected(image) and exact(rows, '从者', (340, 250, 500, 980))):
                    current = list_signature(rows)
                    if current and current != previous_rows:
                        self.log(f'[助战列表更新] 已确认新名单和 {target_tab} 职阶，重新查找 {target_svt_id}。')
                        return
                time.sleep(.4)
            if not confirmed:
                raise ValueError('未确认助战列表更新正文与否、是按钮，停止更新')
            raise ValueError(f'已确认助战列表更新，但未核对到 {target_tab} 职阶的新名单')

        for attempt in range(2):
            # 职阶可能保留上次滚动位置。更新后先核实顶端，再查同一目标。
            for upwards in (True, False):
                previous, same = None, 0
                previous_top = False
                rail_reads = 0
                for page in range(60):
                    check_cancel()
                    image, rows = support_frame()
                    signature = list_signature(rows)
                    same = same + 1 if signature and signature == previous else 0
                    thumb = support_scroll_thumb(image) if compact_tabs else None
                    rail_top = bool(upwards and thumb and 259 <= thumb[0] <= 264)
                    rail_reads = rail_reads + 1 if rail_top else 0
                    if upwards:
                        title = support_title(rows)
                        servant_label = exact(rows, '从者', (340, 415, 500, 475))
                        np_label = exact(rows, '宝具', (340, 480, 500, 530))
                        focused_np = False
                        if rail_top and title and servant_label and not np_label:
                            # 西行者行的宝具栏在全屏 OCR 中常被漏检；只读从者标签正下方的同一栏。
                            x, y = servant_label
                            crop = image.crop((x-46, y+31, x+40, y+69)).convert('RGB')
                            [(text, confidence)], _ = ScreenDetector.get_ocr().text_recognizer([np.asarray(crop)])
                            focused_np = text.strip() == '宝具' and confidence >= .6
                        at_top = bool(rail_top and title and servant_label and (np_label or focused_np))
                        if page in (0,59) or rail_reads == 6:
                            self.log(f'[助战顶部核对] 第{page+1}帧 {target_tab}，紧凑栏={compact_tabs}，'
                                     f'滑块={thumb}，助战选择={title}，从者={servant_label}，宝具={np_label}，'
                                     f'同栏局部确认宝具={focused_np}，前帧已到顶={previous_top}。')
                    else:
                        at_top = False
                    if thumb is None:
                        boundary = same >= 2
                    elif upwards:
                        boundary = previous_top and at_top
                    else:
                        boundary = same >= 2 and thumb[1] >= 1057
                    if attempt == 0 or not upwards or boundary:
                        found = _find_support_in_current_view(image, rows, require_name_row=bool(attempt or connection.retries))
                        if found:
                            return found
                    if boundary:
                        break
                    if rail_reads == 6:
                        raise ValueError('助战滑块已抵顶，连续六帧未核实首行从者和宝具栏，停止搜索')
                    previous = signature
                    previous_top = at_top
                    check_cancel()
                    if rail_top:
                        # 滑块已到顶，等待首行清晰，期间再次下拉会重新触发回弹。
                        continue
                    elif upwards:
                        ctrl.swipe(swipe_x, 350, swipe_x, 850, duration_ms=400)
                    else:
                        self.log(f'  [助战查找] 继续向下滑动寻找指定助战（第 {page+1} 屏）...')
                        ctrl.swipe(swipe_x, 820, swipe_x, 350, duration_ms=450)
                        time.sleep(.6)
                else:
                    raise ValueError(f'助战列表未确认{"顶部" if upwards else "底部"}，停止搜索')
            if npc or not compact_tabs:
                self.log(f'[助战停止] 已核对 {target_tab} 列表底部，未找到指定助战。')
                return None
            if attempt == 1:
                raise ValueError(f'助战列表更新一次后已再次到底，仍未找到 {target_tab} 助战 {target_svt_id}')
            point = update_button(rows)
            if not point or not tab_selected(image):
                raise ValueError(f'已到助战列表底部，未确认 {target_tab} 职阶与列表更新按钮')
            self.log(f'[助战列表更新] 已完整搜索 {target_tab}，请求更新一次并继续查找 {target_svt_id}。')
            refresh(point, signature)

