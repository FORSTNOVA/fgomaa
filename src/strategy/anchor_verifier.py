"""
Anchor & Stability Verifier for FGO Automation (MAA & FGA Hybrid Architecture)
借鉴 MAA 帧稳定性判定 (Frame Stability / Debounce) 与 FGA ROI 颜色锚点 (HSV Color Anchors)
提供毫秒级、零误判的画面稳定判定、战斗选卡 Back 校验、出击金色按钮校验、
技能冷却就绪感知、从者实时 NP 百分比提取与 Wave/Turn 轮数精确提取。
"""

from __future__ import annotations
import re
from functools import lru_cache
from typing import Optional, Tuple, List, Dict
import cv2
import numpy as np
from PIL import Image
from src.core.path_helper import get_resource_path


@lru_cache(maxsize=1)
def _blocked_skill_labels():
    labels = []
    for name in ('cn_skill_seal', 'cn_skill_incapacitated'):
        with Image.open(get_resource_path(f'data/ui/{name}.png')) as image:
            labels.append(np.array(image.convert('L')))
    return labels


class AnchorVerifier:
    """高精度画面稳定性与界面物理锚点校验器"""

    BASE_WIDTH = 1920
    BASE_HEIGHT = 1080

    WAVE_PATTERN = re.compile(r"(?<!\d)(?:BATTLE|WAVE|Wave|场次)?\s*([1-5])\s*/\s*([1-5])(?!\d)", re.IGNORECASE)
    TURN_PATTERN = re.compile(r"(\d{1,2})\s*回合")
    NP_PERCENT_PATTERN = re.compile(r"(?<![\d.])(\d{1,3})\s*%(?!\d)")

    # FGA 标准前排 1~3 号位从者 9 个技能图标中心 X 坐标 (Y=870)
    SKILL_X_COORDS: Dict[int, List[int]] = {
        1: [111, 243, 375],
        2: [588, 720, 852],
        3: [1064, 1196, 1328],
    }
    COMMAND_CARD_X_COORDS: List[int] = [192, 576, 960, 1344, 1728]

    @staticmethod
    def _normalize_image(img: Image.Image) -> np.ndarray:
        """统一转换为 1920x1080 RGB numpy 数组"""
        if img.size != (AnchorVerifier.BASE_WIDTH, AnchorVerifier.BASE_HEIGHT):
            img = img.resize((AnchorVerifier.BASE_WIDTH, AnchorVerifier.BASE_HEIGHT), Image.BILINEAR)
        return np.array(img.convert("RGB"))

    @staticmethod
    def _crop_array(img: Image.Image, box: Tuple[int, int, int, int]) -> np.ndarray:
        """固定锚点只转换其ROI，避免每个按钮重复复制整张1080p图像。"""
        if img.size != (AnchorVerifier.BASE_WIDTH, AnchorVerifier.BASE_HEIGHT):
            img = img.resize((AnchorVerifier.BASE_WIDTH, AnchorVerifier.BASE_HEIGHT), Image.BILINEAR)
        return np.array(img.crop(box).convert('RGB'))

    @staticmethod
    def first_np_marked(frame, position, template):
        x = (610,960,1310)[position-1]
        ink = (template[:82,:51] > 218).astype('uint8')
        area = np.asarray(frame.crop((x-62,238,x+28,357)).convert('L'))
        return cv2.matchTemplate((area > 204).astype('uint8'),ink,cv2.TM_CCOEFF_NORMED).max() > .78

    @staticmethod
    def cn_first_np_marked(frame, position, template):
        x = (610, 960, 1310)[position-1]
        area = np.asarray(frame.crop((x-90, 267, x+110, 364)).convert('L'))
        ink = (area > 193).astype('uint8')
        result = cv2.matchTemplate(ink, template, cv2.TM_CCOEFF_NORMED)
        _, score, _, (left, top) = cv2.minMaxLoc(result)
        if score < .85:
            return False
        # 「行动」为顺序章共有文字，同一匹配位置还须独立读到第三字「一」。
        height, width = template.shape
        ordinal = ink[top:top+height, left+110:left+width]
        return cv2.matchTemplate(ordinal, template[:,110:], cv2.TM_CCOEFF_NORMED)[0,0] > .85

    @classmethod
    def compute_frame_diff(
        cls,
        img1: Image.Image,
        img2: Image.Image,
        roi: Optional[Tuple[int, int, int, int]] = None
    ) -> float:
        """
        计算两帧画面的归一化像素平均绝对差 (Mean Absolute Error, MAE)
        返回: 0.0 (完全静态) ~ 1.0 (完全不同)
        """
        arr1 = cls._normalize_image(img1)
        arr2 = cls._normalize_image(img2)

        if roi:
            x1, y1, x2, y2 = roi
            arr1 = arr1[y1:y2, x1:x2]
            arr2 = arr2[y1:y2, x1:x2]

        # 降采样为轻量灰度图加速计算 (< 2ms)
        h, w = arr1.shape[:2]
        if w > 320 or h > 180:
            scale_w = min(320, w)
            scale_h = max(1, int(h * (scale_w / w)))
            gray1 = cv2.resize(cv2.cvtColor(arr1, cv2.COLOR_RGB2GRAY), (scale_w, scale_h))
            gray2 = cv2.resize(cv2.cvtColor(arr2, cv2.COLOR_RGB2GRAY), (scale_w, scale_h))
        else:
            gray1 = cv2.cvtColor(arr1, cv2.COLOR_RGB2GRAY)
            gray2 = cv2.cvtColor(arr2, cv2.COLOR_RGB2GRAY)

        diff = cv2.absdiff(gray1, gray2)
        mae = float(np.mean(diff)) / 255.0
        return mae

    @classmethod
    def is_frame_stable(
        cls,
        img1: Image.Image,
        img2: Image.Image,
        threshold: float = 0.012,
        roi: Optional[Tuple[int, int, int, int]] = None
    ) -> Tuple[bool, float]:
        """
        判定画面是否处于绝对静止稳定状态 (消抖动)
        若差值低于 threshold，返回 (True, diff)，表明动画已播放完毕、界面已就绪
        """
        diff = cls.compute_frame_diff(img1, img2, roi=roi)
        return (diff < threshold, diff)

    @classmethod
    def has_card_portraits(cls, img: Image.Image, *, require_border=True) -> bool:
        """选卡时普通卡面横排在五个固定位置；允许部分卡被封印或动画遮挡。"""
        strip = cls._crop_array(img, (0, 650, 1920, 785))
        visible = 0
        for x in range(0, 1920, 384):
            # 卡面左侧的直边；忽略右侧随卡色、立绘而变化的装饰。
            edge = strip[6:82, x+62:x+99].astype(np.int16)
            r, g, b = edge.transpose(2, 0, 1)
            gold = (r > 135) & (g > 95) & (r-b > 38) & (g-b > 25)
            silver = (edge.min(axis=2) > 155) & (np.ptp(edge, axis=2) < 38)
            if require_border and (gold | silver).mean(axis=0).max() < .78:
                continue
            face = cv2.cvtColor(strip[:, x+110:x+255], cv2.COLOR_RGB2GRAY)
            if face.std() >= 18 and cv2.Canny(face, 60, 140).mean() >= 3:
                visible += 1
                if visible >= 3:
                    return True
        return False

    @classmethod
    def is_card_select_back_button_present(cls, img: Image.Image) -> bool:
        """
        基于 FGA 标准校验战斗中选卡阶段右下角【返回 / Back】蓝色按钮是否存在
        重要排他条件：
        1. 若当前右下角圆形【攻击】按钮与右侧【御主技能】按钮仍在屏幕上 (即 is_attack_button_ready 为 True)，
           则必为指令阶段 (BATTLE_COMBAT)，绝非选卡阶段！
        2. 选卡阶段时御主技能按钮已隐藏；背景也可能呈蓝色，此时独立复核右下角返回文字。
        """
        if cls.is_attack_button_ready(img):
            return False

        arr = cls._normalize_image(img)
        roi = arr[940:1050, 1620:1890]
        hsv = cv2.cvtColor(roi, cv2.COLOR_RGB2HSV)

        lower_blue = np.array([95, 85, 85], dtype=np.uint8)
        upper_blue = np.array([132, 255, 255], dtype=np.uint8)
        mask = cv2.inRange(hsv, lower_blue, upper_blue)

        blue_ratio = float(np.count_nonzero(mask)) / mask.size
        if blue_ratio < 0.12:
            return False
        # 技能演出、换波特效也可单独命中蓝色；两种尺度都须读到按钮文字。
        from src.strategy.screen_detector import ScreenDetector
        crop = Image.fromarray(arr).crop((1768, 1000, 1855, 1048))
        for scale in (1, 2):
            result, _ = ScreenDetector.get_ocr().text_recognizer(
                np.array(crop.resize((crop.width * scale, crop.height * scale))))
            if (len(result) != 1 or re.sub(r'\s+', '', result[0][0]) not in ('返回', 'Back')
                    or float(result[0][1]) < .6):
                return False
        if cls.has_card_portraits(img):
            return True
        # 伊吹童子的卡面边框会被立绘遮住。独立核对五个固定卡位的实际卡种文字。
        if not cls.has_card_portraits(img, require_border=False):
            return False
        crops = [arr[808:908, x-84:x+84] for x in (194,578,962,1346,1730)]
        labels,_ = ScreenDetector.get_ocr().text_recognizer(crops)
        return len(labels)==5 and sum(t in ('力击','技击','迅击','Buster','Arts','Quick') and float(s)>=.55
                                      for t,s in labels)>=3

    @classmethod
    def is_start_quest_button_present(cls, img: Image.Image) -> bool:
        """
        基于 FGA 标准校验出击编队确认界面右下角【开始任务】金色大按钮是否存在
        ROI: [1550, 940, 1890, 1060]
        金色/黄色 HSV 范围: H [15, 38], S > 90, V > 110
        """
        arr = cls._normalize_image(img)
        roi = arr[940:1060, 1550:1890]
        hsv = cv2.cvtColor(roi, cv2.COLOR_RGB2HSV)

        lower_gold = np.array([15, 90, 110], dtype=np.uint8)
        upper_gold = np.array([38, 255, 255], dtype=np.uint8)
        mask = cv2.inRange(hsv, lower_gold, upper_gold)

        gold_ratio = float(np.count_nonzero(mask)) / mask.size
        return gold_ratio >= 0.15

    @classmethod
    def is_star_choice_dialog_open(cls, img: Image.Image) -> bool:
        """识别三键暴击星选择窗，右键可因星数不足而置灰。"""
        if img.size != (cls.BASE_WIDTH, cls.BASE_HEIGHT):
            img = img.resize((cls.BASE_WIDTH, cls.BASE_HEIGHT), Image.BILINEAR)
        if cls.is_skill_target_dialog_open(img) or cls.is_skill_confirm_dialog_open(img):
            return False
        # 选人立绘会向上延伸，即使过渡帧尚未显示关闭键也能与横条按钮区分。
        for x in (340, 820):
            if cls._crop_array(img, (x, 530, x + 280, 585)).mean() >= 75:
                return False
        for x in (705, 1185):
            gap = cls._crop_array(img, (x, 560, x + 30, 670))
            if gap.mean() >= 55 or np.ptp(gap) >= 80:
                return False
        middle = cls._crop_array(img, (820, 610, 1100, 665))
        return bool(middle.mean() > 165 and np.ptp(middle) > 100
                    and cls._crop_array(img, (340, 610, 620, 665)).mean() > 165
                    and cls._crop_array(img, (1300, 610, 1580, 665)).mean() > 75)

    @classmethod
    def is_skill_confirm_dialog_open(cls, img: Image.Image) -> bool:
        """
        检测局内【技能使用】确认弹窗 (左【取消】660,615 / 右【决定】1260,615) 是否处于打开状态。
        特征：
        - 左按钮区 [588:652, 480:840] 与右按钮区 [588:652, 1080:1440] 呈高亮度银白色 (均值 > 175)；
        - 两按钮中间缝隙及上方背景 [520:652, 935:985] 为深黑半透明底框 (均值 < 45)。
        """
        btn_l = float(cls._crop_array(img, (480, 588, 840, 652)).mean())
        btn_r = float(cls._crop_array(img, (1080, 588, 1440, 652)).mean())
        gap = float(cls._crop_array(img, (935, 520, 985, 652)).mean())
        return btn_l > 175.0 and btn_r > 175.0 and gap < 45.0

    @classmethod
    def is_skill_target_dialog_open(cls, img: Image.Image) -> bool:
        """
        检测局内技能【请选择对象】窗口的标题及关闭键，实际立绘在技能选人时另行核对。
        特征：
        - 窗口右上角带有清晰高亮的银白色【X】关闭按钮 [190:235, 1635:1675] (均值 > 115)；
        - 深色标题栏须有一行亮色标题，或关闭键须具有清晰的深色 X；
        - 且绝非【技能使用】确认弹窗 (is_skill_confirm_dialog_open 为 False)。
        """
        if cls.is_skill_confirm_dialog_open(img):
            return False
        x_btn = float(cls._crop_array(img, (1635, 190, 1675, 235)).mean())
        hdr = float(cls._crop_array(img, (800, 210, 1120, 290)).mean())
        if x_btn <= 115.0:
            return False
        if hdr < 35.0:
            # 暗色战场和远处的亮柱也会命中上述两个亮度框。
            # 核对标题位置确有居中的一行白字，再把它当作遮挡攻击按钮的弹窗。
            title = cls._crop_array(img, (800, 220, 1120, 316))
            ink = (title.min(axis=2) > 180).astype(np.uint8)
            lines = cv2.dilate(ink, np.ones((5, 15), dtype=np.uint8))
            _, _, boxes, _ = cv2.connectedComponentsWithStats(lines)
            if any(150 <= w <= 255 and 28 <= h <= 55 and abs(x + w/2 - 160) <= 45
                   for x, _, w, h, _ in boxes[1:]):
                return True
        # 明亮战场会透过面板。检查右上关闭键本身的深色 X 和银色底，
        # 不依赖标题栏必须全黑；实际点目标时仍须同时读到“请选择对象”。
        icon = cls._crop_array(img, (1635, 212, 1664, 241))
        diagonal = [(2, 2), (26, 2), (2, 26), (26, 26)]
        between = [(2, 14), (26, 14), (14, 2), (14, 26)]
        def intensity(x, y):
            return float(icon[y-2:y+3, x-2:x+3].mean())
        return min(intensity(x,y) for x,y in between) - max(intensity(x,y) for x,y in diagonal) > 65

    @classmethod
    def skill_target_positions(cls, frame):
        """确认目标立绘与中间暗色间隔交错的位置，顺序对应窗口从左到右的出战成员。"""
        from src.strategy.auto_party_assembler import to_stage_image
        stage = to_stage_image(frame)
        region = np.asarray(stage.crop((418, 465, 1502, 680)).convert('L'))
        occupied = []
        for cx in (480, 720, 960, 1200, 1440):
            strip = region[:, cx - 480:cx - 480 + 124]
            bands = [strip[y:y+60] for y in (0, 80, 155)]
            if sum(np.mean(band > 100) >= .20 and band.std() >= 20 for band in bands) >= 2:
                occupied.append(True)
            elif all(np.mean(band > 100) < .10 for band in bands):
                occupied.append(False)
            else:
                return ()
        if occupied == [False, True, False, True, False]:
            return ((724, 540), (1194, 540))
        if occupied == [True, False, True, False, True]:
            return ((500, 560), (960, 560), (1440, 560))
        return ()

    @classmethod
    def front_portrait(cls, frame, slot):
        """取 HUD 半身像中央的脸部区域，避开背景、助战标签和状态图标。"""
        x = cls.SKILL_X_COORDS[slot][1]
        roi = cls._crop_array(frame, (x-55, 617, x+55, 749))
        return cv2.resize(cv2.cvtColor(roi, cv2.COLOR_RGB2GRAY), (40, 48), interpolation=cv2.INTER_AREA)

    @staticmethod
    def portrait_changed(before, after):
        if min(before.std(), after.std()) < 18:
            return False
        return cv2.matchTemplate(after, before, cv2.TM_CCOEFF_NORMED).item() < .83

    @classmethod
    def has_command_portraits(cls, img: Image.Image) -> bool:
        """右上御主立绘的菱形框，加上至少一个前排从者半身像及其下方技能栏。"""
        # 两条斜金边与中间的头像同时存在。无需预设御主性别、服装或发色。
        master = cls._crop_array(img, (1640, 0, 1896, 188))
        r, g, b = master.astype(np.int16).transpose(2, 0, 1)
        gold = (r > 140) & (g > 90) & (r - b > 45) & (g - b > 24)
        distances = np.arange(20, 114, 3)
        ys = 16 + distances[:, None] + np.arange(-6, 7)
        for side in (-1, 1):
            edge = gold[ys, (128 + side * distances)[:, None]]
            if edge.any(axis=1).mean() < .65:
                return False
        if cv2.cvtColor(master[72:176, 82:176], cv2.COLOR_RGB2GRAY).std() < 18:
            return False

        # 空槽、换人、单骑都允许。只在同一槽位同时看到肖像细节和技能图标上边框时通过。
        for xs in cls.SKILL_X_COORDS.values():
            x = xs[1]
            slot = cls._crop_array(img, (x-200, 605, x+200, 835))
            face = cv2.cvtColor(slot[:185, 130:270], cv2.COLOR_RGB2GRAY)
            if face.std() < 18 or cv2.Canny(face, 60, 140).mean() < 3:
                continue
            band = slot[198:230]
            pale = (band.min(axis=2) > 135) & (np.ptp(band, axis=2) < 60)
            if all(pale[:, 200+sx-x-40:200+sx-x+41].mean(axis=1).max() >= .78 for sx in xs):
                return True
        return False

    @classmethod
    def is_attack_button_ready(cls, img: Image.Image) -> bool:
        """
        校验右下角圆形【攻击 / Attack】青蓝色发光按钮与右侧【御主技能】按钮是否同时处于可点击就绪态
        (严格排除【技能使用】确认弹窗、【请选择对象】目标框、选卡阶段、宝具动画中、敌方回合中或技能动画中)
        """
        if (cls.is_star_choice_dialog_open(img) or cls.is_skill_confirm_dialog_open(img)
                or cls.is_skill_target_dialog_open(img)):
            return False

        # 1. 校验圆形【攻击】按钮上半区 [815:915, 1650:1800] 的青蓝色高光与未压暗亮度 (atk_v >= 185)
        roi_atk = cls._crop_array(img, (1650, 815, 1800, 915))
        atk_v = float(roi_atk.max(axis=2).mean())
        if atk_v < 185.0:
            return False

        hsv_atk = cv2.cvtColor(roi_atk, cv2.COLOR_RGB2HSV)
        mask_atk = cv2.inRange(
            hsv_atk,
            np.array([82, 75, 95], dtype=np.uint8),
            np.array([118, 255, 255], dtype=np.uint8)
        )
        cyan_ratio = float(np.count_nonzero(mask_atk)) / mask_atk.size
        if cyan_ratio < 0.42:
            return False

        # 2. 校验右侧【御主技能】蓝色按钮 [435:510, 1745:1840] 同时存在 (选卡界面下该按钮消失)
        roi_mst = cls._crop_array(img, (1745, 435, 1840, 510))
        hsv_mst = cv2.cvtColor(roi_mst, cv2.COLOR_RGB2HSV)
        mask_mst = cv2.inRange(
            hsv_mst,
            np.array([90, 80, 80], dtype=np.uint8),
            np.array([130, 255, 255], dtype=np.uint8)
        )
        mst_ratio = float(np.count_nonzero(mask_mst)) / mask_mst.size
        has_portraits = cls.has_command_portraits(img)
        # 宙斯战用红底白字的阿瑞斯技能替换蓝色御主技能，上一格仍为蓝色战斗菜单。
        special_master_ready = False
        if mst_ratio < .25 and has_portraits:
            r, g, b = roi_mst.astype(np.int16).transpose(2, 0, 1)
            red = ((r - g > 28) & (r - b > 20) & (r > 65)).mean()
            white = (roi_mst.min(axis=2) > 192).mean()
            menu = cls._crop_array(img, (1745, 282, 1840, 348)).astype(np.int16)
            blue_menu = ((menu[:, :, 2] - menu[:, :, 0] > 45) & (menu[:, :, 2] > 85)).mean()
            special_master_ready = red > .65 and .07 < white < .25 and blue_menu > .25
        if (mst_ratio < .25 and not special_master_ready) or not has_portraits:
            # 剧情禁用御主时，御主头像由黑底银边的空菱形替代，战斗菜单仍亮起。
            master = cls._crop_array(img, (1640, 0, 1896, 188))
            center = master[84:162, 88:170]
            if center.max(axis=2).mean() > 48 or np.ptp(center, axis=2).mean() > 4:
                return False
            offsets = np.arange(16, 95, 2)[:, None]
            for side in (-1, 1):
                edge = master[14 + offsets + np.arange(-5, 6), 128 + side * offsets]
                if (edge.min(axis=2) > 175).any(axis=1).mean() < .9:
                    return False
            menu = cls._crop_array(img, (1745, 282, 1840, 348)).astype(np.int16)
            if ((menu[:,:,2] - menu[:,:,0] > 45) & (menu[:,:,2] > 85)).mean() < .25:
                return False
        # 冷却技能详情窗背后的头像和攻击键仍可见，灰色“决定”也须拦截。
        left = cls._crop_array(img, (480, 588, 840, 652))
        right = cls._crop_array(img, (1080, 588, 1440, 652))
        gap = cls._crop_array(img, (935, 520, 985, 652))
        return not (left.mean() > 175 and gap.mean() < 45 and 75 < right.mean() < 160
                    and (np.ptp(right, axis=2) < 30).mean() > .72)

    @classmethod
    def may_have_combat_modal(cls, img: Image.Image) -> bool:
        """保守排除中央遮罩；只用于决定是否必须做弹窗 OCR，不用于点击。"""
        if (cls.is_star_choice_dialog_open(img) or cls.is_skill_confirm_dialog_open(img)
                or cls.is_skill_target_dialog_open(img)):
            return True
        arr = cls._crop_array(img, (450, 300, 1470, 900))
        # 确认/关闭按钮可能存在于仍露出攻击按钮的弹窗上（包括置灰按钮）。
        # 宽银白按钮或连续暗色面板任一命中即回退 OCR；背景误命中只影响速度。
        small = cv2.resize(arr, (204, 120))
        hi, lo = small.max(axis=2), small.min(axis=2)
        pale_rows = ((lo > 145) & ((hi - lo) < 60)).mean(axis=1) > .38
        dark_rows = (hi < 75).mean(axis=1) > .75
        return (bool(np.any(np.convolve(pale_rows.astype(int), np.ones(3), 'valid') == 3))
                or bool(np.any(np.convolve(dark_rows.astype(int), np.ones(6), 'valid') == 6)))

    @classmethod
    def detect_ready_skills(cls, img: Image.Image) -> Dict[Tuple[int, int], bool]:
        """
        检测前排 1~3 号位从者共 9 个技能图标的实时冷却就绪状态 (Off-Cooldown vs On-Cooldown)。
        FGO 渲染引擎特性：
        - 处于冷却中 (剩余 X) 或封印中的技能图标，上半区 [830:885, x-30:x+30] 被施加 50% 黑色半透明遮罩，
          导致像素最大亮度严格 <= 135 (95%分位 <= 130)；
        - 已转好可释放 (Ready) 的技能图标无遮罩，边框与高光像素 95% 分位 >= 170 (实测 245~255)。
        返回: {(servant_idx, skill_idx): True/False}
        """
        arr = cls._normalize_image(img)
        ready_map: Dict[Tuple[int, int], bool] = {}

        for s_idx, xs in cls.SKILL_X_COORDS.items():
            for sk_idx, x in enumerate(xs, 1):
                box = arr[830:885, x - 30 : x + 30]
                p95 = float(np.percentile(box, 95))
                std_val = float(np.std(box))
                ready_map[(s_idx, sk_idx)] = (p95 >= 170.0 and std_val >= 25.0)

        return ready_map

    @classmethod
    def is_skill_ready(cls, img: Image.Image, servant_idx: int, skill_idx: int) -> bool:
        """检查单个从者技能 (servant_idx 1..3, skill_idx 1..3) 当前是否已冷却完毕可点击"""
        xs = cls.SKILL_X_COORDS.get(servant_idx)
        if not xs or not (1 <= skill_idx <= 3):
            return False
        x = xs[skill_idx - 1]
        box = cls._crop_array(img, (x - 30, 830, x + 30, 885))
        p95 = float(np.percentile(box, 95))
        std_val = float(np.std(box))
        if p95 < 170.0 or std_val < 25.0:
            return False
        # 封印遮罩上的白字也能通过亮度判定；只匹配字形，不依赖底层技能图案。
        label = cls._crop_array(img, (x-35, 832, x+35, 886))
        letters = (label.min(axis=2) > 145).astype(np.uint8) * 255
        return all(cv2.matchTemplate(letters, text, cv2.TM_CCOEFF_NORMED).max() < .80
                   for text in _blocked_skill_labels())

    @classmethod
    def is_master_skill_panel_open(cls, img: Image.Image) -> bool:
        """三枚独立方形边框同时出现，才允许点击展开的御主技能。"""
        for x in (1360, 1495, 1625):
            # 图标上框有贯穿整行的亮边和暗线，白沙或云层也可能满足单纯的亮度条件。
            top = cls._crop_array(img, (x-36,405,x+36,435)).astype(np.int16).mean(axis=2)
            if np.median(np.abs(top[3:] - top[:-3]), axis=1).max() < 90:
                return False
            # 下边框会被“剩余13”等冷却文字截断，核对上边与左右上半边。
            for box, axis in (((x-40,410,x+40,430), 1),
                              ((x-60,435,x-40,475), 0),
                              ((x+40,435,x+60,475), 0)):
                crop = cls._crop_array(img, box).astype(np.int16)
                pale = (crop.min(axis=2) > 150) & ((crop.max(axis=2)-crop.min(axis=2)) < 70)
                if float(pale.mean(axis=axis).max()) < .72:
                    return False
            if float(np.std(cls._crop_array(img, (x-25,435,x+25,480)))) < 18:
                return False
        return True

    @classmethod
    def is_master_skill_ready(cls, img: Image.Image, skill_idx: int) -> bool:
        if skill_idx not in (1, 2, 3) or not cls.is_master_skill_panel_open(img):
            return False
        x = (1360, 1490, 1625)[skill_idx - 1]
        # 排除边框、下方白色冷却文字，只检测图标内的冷却遮罩。
        crop = cls._crop_array(img, (x - 25, 435, x + 25, 480))
        return float(np.percentile(crop, 95)) >= 170.0

    @classmethod
    def extract_servant_np_percentages(
        cls,
        ocr_results: List[Tuple[List[List[int]], str, float]]
    ) -> Dict[int, int]:
        """
        从 OCR 结果中提取前排 1~3 号位从者当前的实时宝具 NP 百分比 (0 ~ 300)。
        国服 1920x1080 底部 NP 槽文本坐标:
        - 1号位: cx 约 395 (260 <= cx <= 530), cy 约 1002 (960 <= cy <= 1040)
        - 2号位: cx 约 875 (730 <= cx <= 1000), cy 约 1002 (960 <= cy <= 1040)
        - 3号位: cx 约 1350 (1200 <= cx <= 1480), cy 约 1002 (960 <= cy <= 1040)
        """
        np_map: Dict[int, int] = {}
        for box, text, _ in ocr_results:
            ys = [p[1] for p in box]
            xs = [p[0] for p in box]
            cy = sum(ys) / 4.0
            cx = sum(xs) / 4.0
            if not (955 <= cy <= 1042):
                continue

            match = cls.NP_PERCENT_PATTERN.search(text)
            if not match:
                continue

            try:
                val = int(match.group(1))
            except Exception:
                continue
            if not 0 <= val <= 300:
                continue

            if 250 <= cx <= 540:
                np_map[1] = val
            elif 720 <= cx <= 1010:
                np_map[2] = val
            elif 1190 <= cx <= 1490:
                np_map[3] = val

        return np_map

    @classmethod
    def detect_command_card_colors(cls, img: Image.Image) -> List[str]:
        """
        在选卡阶段 (BATTLE_CARD_SELECT) 识别 5 张普通指令卡的色卡类型 ("Arts", "Buster", "Quick")。
        用于优先湊齐蓝卡链 (Arts Chain +20%全队NP) / 红卡链 / 绿卡链，最大化冲浪回收与伤害。
        """
        arr = cls._normalize_image(img)
        colors: List[str] = []
        for x in cls.COMMAND_CARD_X_COORDS:
            # 每张卡下方的卡色徽标位置固定。上方的肖像会随从者变化，伽内什的红棕色头发会淹没蓝卡底色。
            roi = arr[860:930, x - 114 : x + 114]
            hsv = cv2.cvtColor(roi, cv2.COLOR_RGB2HSV)

            # Arts (蓝卡): H in [95, 135]
            arts_mask = cv2.inRange(hsv, np.array([95, 80, 80], dtype=np.uint8), np.array([135, 255, 255], dtype=np.uint8))
            # Quick (绿卡): H in [38, 85]
            quick_mask = cv2.inRange(hsv, np.array([38, 80, 80], dtype=np.uint8), np.array([85, 255, 255], dtype=np.uint8))
            # Buster (红卡): H in [0, 15] or [165, 180]
            b1 = cv2.inRange(hsv, np.array([0, 90, 90], dtype=np.uint8), np.array([15, 255, 255], dtype=np.uint8))
            b2 = cv2.inRange(hsv, np.array([165, 90, 90], dtype=np.uint8), np.array([180, 255, 255], dtype=np.uint8))
            buster_count = int(np.count_nonzero(b1)) + int(np.count_nonzero(b2))
            arts_count = int(np.count_nonzero(arts_mask))
            quick_count = int(np.count_nonzero(quick_mask))

            counts = sorted([(arts_count, "Arts"), (buster_count, "Buster"), (quick_count, "Quick")],
                            reverse=True)
            if counts[0][0] < roi.shape[0] * roi.shape[1] * .04 or counts[0][0] < 1.25 * counts[1][0]:
                raise ValueError(f"第{len(colors)+1}张指令卡的卡色徽标不清晰：{counts}")
            colors.append(counts[0][1])

        return colors

    @classmethod
    def extract_battle_wave(
        cls,
        ocr_results: List[Tuple[List[List[int]], str, float]]
    ) -> Optional[int]:
        """
        从 OCR 结果中提取当前战斗轮数 (战斗场次 1/3, 2/3, 3/3)
        国服 1920x1080 位于顶部偏右区域 (cx ≈ 1361, cy ≈ 39)
        """
        for box, text, _ in ocr_results:
            ys = [p[1] for p in box]
            xs = [p[0] for p in box]
            cy = sum(ys) / 4.0
            cx = sum(xs) / 4.0

            if cy < 210 and cx < 1750:
                match = cls.WAVE_PATTERN.search(text)
                if match:
                    try:
                        wave = int(match.group(1))
                        if 1 <= wave <= int(match.group(2)):
                            return wave
                    except Exception:
                        pass
        return None

    @classmethod
    def extract_battle_turn(
        cls,
        ocr_results: List[Tuple[List[List[int]], str, float]]
    ) -> Optional[int]:
        """
        从 OCR 结果中提取当前战斗总回合数 (如 '6回合' -> 6)
        国服 1920x1080 位于顶部偏右区域 (cx ≈ 1401, cy ≈ 144)
        """
        for box, text, _ in ocr_results:
            ys = [p[1] for p in box]
            xs = [p[0] for p in box]
            cy = sum(ys) / 4.0
            cx = sum(xs) / 4.0

            if cy < 220 and cx > 1000:
                match = cls.TURN_PATTERN.search(text)
                if match:
                    try:
                        turn_num = int(match.group(1))
                        if 1 <= turn_num <= 99:
                            return turn_num
                    except Exception:
                        pass
        return None
