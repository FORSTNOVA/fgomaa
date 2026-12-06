"""
FGO Live Controller - 实机/模拟器 ADB 触控与视讯控制模块 (MAA 原生架构升级版)
采用 MAA 同款的 In-Memory Raw Screencap 内存原始像素流技术，彻底消除磁盘 IO 与 broken PNG 错误。
"""

from __future__ import annotations
import sys
import time
import struct
import threading
import subprocess
from pathlib import Path
from typing import Optional, Tuple, List, Callable, Any
import random
import re

import cv2
import numpy as np
from PIL import Image

# 保证独立运行与包导入正常
root_dir = Path(__file__).resolve().parent.parent.parent
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))

from src.core import task_scope
from src.core.device_manager import DeviceManager
from src.strategy.anchor_verifier import AnchorVerifier
from src.strategy.first_clear_replay import active_replay


def _swap_name_key(name):
    return re.sub(r"[\s·.・•．×✕✖]+", "", name) if name is not None else None


def _name_line(words):
    parts = []
    for box, text, score in words:
        name = "".join(text.split()).strip("×✕✖")
        if score >= .45 and any(char.isalpha() for char in name):
            parts.append((min(x for x, _ in box), min(y for _, y in box),
                          max(y for _, y in box), name, score))
    if not parts:
        return None
    _, tops, bottoms, names, scores = zip(*sorted(parts))
    if max(tops) >= min(bottoms):
        return None
    name = "".join(names)
    if len(parts) > 1 and not re.search(r"[\u3040-\u30ff\u3400-\u9fff]", name):
        return None
    return name, min(scores)


class FGOController:
    """FGO 实机触控与图像捕获控制器 (MAA 级 Raw Screencap)"""

    BASE_WIDTH = 1920
    BASE_HEIGHT = 1080
    _device_capture_locks = {}
    CAPTURE_TIMEOUT = 12

    def __init__(
        self,
        device_serial: Optional[str] = None,
        adb_path: Optional[str] = None,
        log_callback: Optional[Callable[[str], None]] = None,
        cancel_event: Optional[Any] = None
    ):
        device_mgr = DeviceManager(custom_adb_path=adb_path)
        self.adb_path = device_mgr.adb_path
        self.log_cb = log_callback or (lambda msg: print(f"[{time.strftime('%H:%M:%S')}] {msg}"))
        self.cancel_event = cancel_event
        self.last_np_followup_colors: tuple[str, ...] = ()

        if not device_serial:
            self.device_serial = device_mgr.select_device().serial
        else:
            self.device_serial = device_serial

        # 预览与作战各建一个控制器，同一设备的截图管道须串行使用。
        self._screencap_lock = self._device_capture_locks.setdefault(self.device_serial, threading.Lock())
        with self._screencap_lock:
            self.width, self.height = self._get_screen_size()
        self._last_frame: Optional[Image.Image] = None
        self._last_frame_time: float = 0.0
        self._cache_ttl: float = 0.25  # 250ms 内重复请求直接走高速内存缓存

    @staticmethod
    def _run_cmd(cmd: List[str], timeout: Optional[float] = None, text: bool = False) -> subprocess.CompletedProcess:
        """执行系统子进程命令，在 Windows 下静默无窗运行，彻底杜绝弹出任何控制台/PowerShell窗口"""
        if task_scope.before_device_command is not None:
            task_scope.before_device_command(cmd)
        creationflags = 0
        startupinfo = None
        if sys.platform == "win32":
            creationflags = subprocess.CREATE_NO_WINDOW
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = 0  # SW_HIDE

        return subprocess.run(
            cmd,
            capture_output=True,
            timeout=timeout,
            text=text,
            creationflags=creationflags,
            startupinfo=startupinfo,
            errors="ignore" if text else None
        )

    def log(self, msg: str):
        self.log_cb(msg)

    def _get_screen_size(self) -> Tuple[int, int]:
        from io import BytesIO
        result = self._run_cmd([self.adb_path, "-s", self.device_serial, "exec-out", "screencap", "-p"], timeout=self.CAPTURE_TIMEOUT)
        result.check_returncode()
        with Image.open(BytesIO(result.stdout)) as frame:
            return frame.size

    def display_profile(self):
        w, h = self.width, self.height
        if h > w:
            mode = '竖屏'
        elif abs(w / h - 16 / 9) < .015:
            mode = '标准 16:9'
        elif w / h > 16 / 9:
            mode = '宽屏'
        else:
            mode = '窄屏'
        return dict(width=w, height=h, mode=mode)

    def centered_x(self, fraction):
        field = min(self.width, self.height * 16 / 9)
        return round((self.width / 2 + (fraction - .5) * field) * self.BASE_WIDTH / self.width)

    def _scale_coord(self, x: int, y: int) -> Tuple[int, int]:
        real_x = int(x * self.width / self.BASE_WIDTH)
        real_y = int(y * self.height / self.BASE_HEIGHT)
        return real_x, real_y

    def _safe_sleep(self, duration: float) -> None:
        """支持取消事件的高响应度分段休眠，彻底消除关闭后残余点击"""
        end_time = time.time() + duration
        while time.time() < end_time:
            if self.cancel_event is not None and self.cancel_event.is_set():
                break
            time.sleep(min(0.08, max(0.01, end_time - time.time())))

    def click(self, x: int, y: int, delay_after: float = 0.5) -> None:
        """真实发送 ADB 触控点击 (支持外部停止信号立即熔断)"""
        self._combat_ready_frame = None
        self._last_input_at = time.monotonic()
        if self.cancel_event is not None and self.cancel_event.is_set():
            return
        rx, ry = self._scale_coord(x, y)
        cmd = [self.adb_path, "-s", self.device_serial, "shell", "input", "tap", str(rx), str(ry)]
        self._run_cmd(cmd)
        if delay_after > 0:
            self._safe_sleep(delay_after)

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 300) -> None:
        """真实发送 ADB 滑动 (支持外部停止信号立即熔断)"""
        self._combat_ready_frame = None
        self._last_input_at = time.monotonic()
        if self.cancel_event is not None and self.cancel_event.is_set():
            return
        rx1, ry1 = self._scale_coord(x1, y1)
        rx2, ry2 = self._scale_coord(x2, y2)
        cmd = [
            self.adb_path, "-s", self.device_serial, "shell", "input", "swipe",
            str(rx1), str(ry1), str(rx2), str(ry2), str(duration_ms)
        ]
        self._run_cmd(cmd)
        self._safe_sleep(0.5)

    def press_back(self) -> None:
        """模拟点击 Android 返回键"""
        self._combat_ready_frame = None
        self._last_input_at = time.monotonic()
        cmd = [self.adb_path, "-s", self.device_serial, "shell", "input", "keyevent", "4"]
        self._run_cmd(cmd)
        time.sleep(0.5)

    # ==================== MAA 规范：内存级极速 Raw Screencap 与消抖检测 ====================

    def screencap(self, force_fresh: bool = False, wait_still: bool = False, *, require_capture: bool = False) -> Image.Image:
        """
        MAA 同款内存无损截屏 (ScreencapRaw)
        1. 纯内存管道读取原始未压缩 RGBA 数据流，零磁盘 IO；
        2. 全局互斥锁 + 高速缓存保护，杜绝多线程资源抢占与 broken PNG 错误；
        3. 速度提升 4~5 倍 (仅需 200ms)；
        4. 支持 wait_still 自动消抖动等待画面静止。
        """
        if wait_still:
            return self.wait_for_still()

        now = time.time()
        # 1. 检查高速缓存
        if not force_fresh and self._last_frame and (now - self._last_frame_time < self._cache_ttl):
            return self._last_frame

        with self._screencap_lock:
            # 双重检验，避免锁排队后重复读取
            if not force_fresh and self._last_frame and (time.time() - self._last_frame_time < self._cache_ttl):
                return self._last_frame

            try:
                # 优先采用 MAA ScreencapRaw 原始像素流模式 (不带 -p 选项)
                cmd = [self.adb_path, "-s", self.device_serial, "exec-out", "screencap"]
                res = self._run_cmd(cmd, timeout=self.CAPTURE_TIMEOUT)
                raw_data = res.stdout

                if res.returncode == 0 and len(raw_data) >= 16:
                    w, h, fmt = struct.unpack("<III", raw_data[:12])
                    expected_payload = w * h * 4
                    # 检查字节长度是否完整
                    if len(raw_data) >= 16 + expected_payload:
                        img = Image.frombytes("RGBA", (w, h), raw_data[16:16 + expected_payload])
                        self._last_frame = img
                        self._last_frame_time = time.time()
                        return img
            except Exception as e:
                self.log(f"[截屏警告] Raw模式捕获异常，尝试安全回退: {e}")

            # 优雅兜底机制：若 Raw 模式未成功，使用带锁的内存 PNG 模式
            try:
                cmd_fallback = [self.adb_path, "-s", self.device_serial, "exec-out", "screencap", "-p"]
                res = self._run_cmd(cmd_fallback, timeout=self.CAPTURE_TIMEOUT)
                data = res.stdout
                if res.returncode == 0 and data.startswith(b"\x89PNG"):
                    import io
                    if data[4:8] != b"\r\n\x1a\n":
                        data = data.replace(b"\r\r\n", b"\r\n").replace(b"\r\n", b"\n")
                    img = Image.open(io.BytesIO(data))
                    img.load()
                    self._last_frame = img
                    self._last_frame_time = time.time()
                    return img
            except Exception as e2:
                self.log(f"[截屏错误] 内存截屏兜底失败: {e2}")

            if require_capture:
                raise RuntimeError(f"无法从 {self.device_serial} 获取截图")

            # 极端异常情况下，若有上一帧有效画面直接返回，保证系统绝不崩溃
            if self._last_frame:
                return self._last_frame

            # 若完全无帧，返回黑色安全图像
            black_fallback = Image.new("RGBA", (self.width, self.height), (0, 0, 0, 255))
            return black_fallback

    def wait_for_still(
        self,
        timeout: float = 2.5,
        min_still_duration: float = 0.20,
        check_interval: float = 0.12,
        diff_threshold: float = 0.012,
        roi: Optional[Tuple[int, int, int, int]] = None
    ) -> Image.Image:
        """
        MAA 同款画面消抖动/静止检测 (Frame Stability / Debounce)
        连续采样计算相邻帧之间的像素差异 (MAE)，当在 min_still_duration 时间内
        波动均低于 diff_threshold 时，判定画面已经完全稳定（动画/滚动/弹窗过渡结束），
        立即返回稳定的高清帧。彻底避免在界面转场过渡阶段识别导致的乱序与误判。
        """
        start_time = time.time()
        prev_img = self.screencap(force_fresh=True)
        still_start: Optional[float] = None

        while time.time() - start_time < timeout:
            if self.cancel_event is not None and self.cancel_event.is_set():
                return prev_img
            self._safe_sleep(check_interval)

            curr_img = self.screencap(force_fresh=True)
            is_stable, diff = AnchorVerifier.is_frame_stable(prev_img, curr_img, threshold=diff_threshold, roi=roi)

            now = time.time()
            if is_stable:
                if still_start is None:
                    still_start = now
                elif (now - still_start) >= min_still_duration:
                    return curr_img
            else:
                still_start = None

            prev_img = curr_img

        return prev_img

    def click_and_verify(
        self,
        x: int,
        y: int,
        verify_fn: Callable[[], bool],
        timeout: float = 3.0,
        interval: float = 0.4,
        max_retries: int = 2,
        jitter: int = 3
    ) -> bool:
        """
        MAA / Sense-Act-Verify 闭环动作校验器：
        执行点击后，绝不盲目假定成功，而是通过 verify_fn 实时校验状态流转是否发生。
        若在 interval 内未满足条件，自动附加 ±jitter 像素微扰进行重试重发。
        """
        if self.cancel_event is not None and self.cancel_event.is_set():
            return False

        for attempt in range(max_retries + 1):
            cur_x = x if attempt == 0 else x + random.randint(-jitter, jitter)
            cur_y = y if attempt == 0 else y + random.randint(-jitter, jitter)

            self.click(cur_x, cur_y, delay_after=0.1)

            # 轮询验证回调是否达成
            wait_end = time.time() + interval
            while time.time() < wait_end:
                if self.cancel_event is not None and self.cancel_event.is_set():
                    return False
                if verify_fn():
                    return True
                self._safe_sleep(0.08)

        return False

    # ==================== 真实日常业务实机操作 ====================

    def dismiss_popups(self, times: int = 4) -> None:
        """真实清理每日签到、公告与更新提示弹窗"""
        self.log(f"正在实机清理弹窗公告 (连续尝试 {times} 次点击关闭)...")
        for _ in range(times):
            self.click(1650, 950, delay_after=0.6)
            self.click(960, 950, delay_after=0.6)

    def claim_giftbox(self) -> None:
        """真实领取礼物盒全部物品"""
        self.log("正在实机点击主界面【礼物盒】图标 (1780, 200)...")
        self.click(1780, 200, delay_after=1.5)
        self.log("正在点击【全部领取】按钮 (1380, 930)...")
        self.click(1380, 930, delay_after=1.0)
        self.log("正在点击确认领取 (960, 850)...")
        self.click(960, 850, delay_after=0.8)
        self.log("返回主界面...")
        self.click(1650, 950, delay_after=0.5)
        self.press_back()
        time.sleep(1.0)

    def summon_free_fp(self) -> None:
        """真实进行每日免费友情 10 连"""
        self.log("正在点击底栏【召唤】按钮 (1150, 1000)...")
        self.click(1150, 1000, delay_after=2.0)
        self.log("正在点击友情池【免费召唤10次】按钮 (960, 750)...")
        self.click(960, 750, delay_after=1.0)
        self.log("正在点击【确认召唤】按钮 (1150, 750)...")
        self.click(1150, 750, delay_after=1.5)
        self.log("正在快速跳过抽卡出目动画...")
        for _ in range(8):
            self.click(1600, 950, delay_after=0.4)
        self.log("抽卡完毕，点击返回...")
        self.press_back()
        time.sleep(1.0)

    def enter_chaldea_gate_and_quest(self) -> None:
        """真实进入迦勒底之门并选择顶部极级日常本"""
        self.log("正在点击主界面【迦勒底之门】入口 (1400, 300)...")
        self.click(1400, 300, delay_after=2.0)
        self.log("正在点击日常极级副本 (1000, 320)...")
        self.click(1000, 320, delay_after=1.5)

    def select_first_support(self) -> None:
        """真实在助战列表选择第 1 位助战好友 (安全点击从者卡片区域 700, 380，避开礼装图标)"""
        self.log("进入助战选择界面，正在选择第 1 位助战好友 (700, 380)...")
        self.click(700, 380, delay_after=2.0)

    def start_quest(self) -> None:
        """真实在出击确认界面点击右下角金色【开始任务】大按钮"""
        self.log("出击确认就绪，正在点击右下角金色【开始任务】大按钮 (1680, 980)...")
        self.click(1680, 980, delay_after=1.0)

    def _read_skill_dialog(self, frame):
        from src.strategy.screen_detector import ScreenDetector
        replay = active_replay(self)
        if not (replay and replay.current and AnchorVerifier.is_skill_target_dialog_open(frame)):
            return ScreenDetector.read_combat_dialog(frame)
        title = replay.target_title(frame)
        if title and replay.reference and title == replay.reference.target_title:
            replay.current.target_title = title
            return [([[844,263],[1080,263],[1080,316],[844,316]], "请选择对象", 1.0)]
        words = ScreenDetector.read_combat_dialog(frame)
        if title and not any(any(error in text for error in ("无法使用技能","能量不足","技能使用","关闭","取消")) for _,text,_ in words):
            if any(text.replace(" ", "") == "请选择对象" and score >= .65
                   and 844 <= sum(p[0] for p in box)/4 <= 1080
                   and 263 <= sum(p[1] for p in box)/4 <= 316 for box,text,score in words):
                replay.current.target_title = title
        return words

    def wait_for_combat_command_ready(
        self,
        timeout: float = 6.0,
        target_idx: Optional[int] = None,
        initial: Optional[Tuple[Image.Image, Optional[List]]] = None,
        allow_skill_dialogs: bool = True,
        self_skill_slot: Optional[Tuple[int, int]] = None,
    ) -> bool:
        """
        基于用户准则【前置界面确认 -> 执行动作 -> 获取新截图 -> 验证动作结果】的战斗指令就绪闭环：
        明确的错误提示直接失败。确认只点一次，留出弹窗退场、目标选择及动画的时间。
        遗留确认窗超时后，仅在关闭并验证原本就绪的无指定目标技能进入冷却时允许恢复。
        """
        start_t = time.time()
        deadline = start_t + timeout
        hard_deadline = deadline + 12.0
        confirm_sent = False
        first_post_confirm_frame = False
        target_attempts = 0
        star_attempts = 0
        np_type_selected = False
        self._combat_ready_frame = None
        pending = initial
        replay = active_replay(self)
        replaying = replay is not None and replay.reference is not None
        next_dialog_check = time.monotonic() + 1.2 if replaying else 0.0
        waited_for_animation = False

        while time.time() < min(deadline, hard_deadline):
            if self.cancel_event is not None and self.cancel_event.is_set():
                return False
            if pending is None:
                frame = self.screencap(force_fresh=True, require_capture=True)
                check_ocr = None
            else:
                frame, check_ocr = pending
                pending = None

            # 优先检查是否存在【无法使用技能/能量不足】次级弹窗并严格闭环清理
            try:
                from src.strategy.screen_detector import ScreenDetector
                if check_ocr is None:
                    # 动画期间不必每帧OCR。可疑遮罩或攻击按钮出现时立即核对，
                    # 其余画面按时间兜底；错误/确认/目标弹窗仍优先于就绪判断。
                    if (not isinstance(frame, Image.Image)
                            or AnchorVerifier.may_have_combat_modal(frame)
                            or AnchorVerifier.is_attack_button_ready(frame)
                            or time.monotonic() >= next_dialog_check):
                        check_ocr = self._read_skill_dialog(frame)
                        next_dialog_check = time.monotonic() + (1.6 if replaying else .8)
                    else:
                        check_ocr = []
                has_err = any("无法使用技能" in t or "能量不足" in t for _, t, _ in check_ocr)
                if has_err:
                    sub_close = ScreenDetector.find_text_coordinate(check_ocr, "关闭", region=(600, 650, 1320, 950)) or (960, 845)
                    self.log(f"  [技能闭环] 检测到技能无法使用弹窗，点击【关闭】({sub_close})...")
                    self.click(sub_close[0], sub_close[1], delay_after=0.55)
                    
                    # 动作后获取新截图，验证错误遮罩已关闭
                    after_err_frame = self.screencap(force_fresh=True)
                    if isinstance(after_err_frame, Image.Image) and after_err_frame.size != (1920, 1080):
                        after_err_frame = after_err_frame.resize((1920, 1080))
                    after_ocr = ScreenDetector.run_ocr(after_err_frame)
                    
                    # 若底层残留【技能使用】确认框，点击【取消】(637, 635)
                    if any("技能使用" in t or "取消" in t for _, t, _ in after_ocr):
                        cancel_pos = ScreenDetector.find_text_coordinate(after_ocr, "取消", region=(400, 500, 800, 750)) or (637, 635)
                        self.log(f"  [技能闭环] 安全点击【取消】({cancel_pos}) 退出底层技能确认框...")
                        self.click(cancel_pos[0], cancel_pos[1], delay_after=0.55)
                        # 再次获取新截图验证确认框已关闭
                        fresh_f = self.screencap(force_fresh=True)
                        if AnchorVerifier.is_attack_button_ready(fresh_f):
                            self.log("  [技能闭环] 指令阶段已恢复就绪！")
                    return False
            except Exception as exc:
                self.log(f"[技能识别停止] 弹窗识别失败：{exc}")
                return False

            dialog_text = ''.join(t.replace(' ', '') for _, t, score in check_ocr if score >= .55)
            if '宝具卡' in dialog_text and '何种类型' in dialog_text:
                current = ScreenDetector.find_text_coordinate(check_ocr, '现在的类型', region=(810, 795, 1110, 900))
                if not allow_skill_dialogs or not current or '阿斯塔蒂' not in dialog_text:
                    self.log('[技能停止] 未确认阿斯塔蒂宝具当前为中央蓝卡，保留选择画面。')
                    return False
                if not np_type_selected:
                    self.log('[技能闭环] 金星驱动保留当前蓝卡宝具，与冲浪方案一致。')
                    self.click(current[0], 590, delay_after=.55)
                    np_type_selected = True
                else:
                    self._safe_sleep(.18)
                continue

            if (AnchorVerifier.is_skill_target_dialog_open(frame)
                    and any("请选择对象" in text.replace(" ", "") for _, text, _ in check_ocr)):
                if not allow_skill_dialogs:
                    self.log("[技能前置停止] 有遗留目标选择框，不能确认未知技能。")
                    return False
                target_attempts += 1
                if target_attempts > 2:
                    self.log("  [技能闭环] 目标框连续未关闭，停止本次技能。")
                    return False
                t_idx = 1 if target_idx is None else target_idx
                positions = AnchorVerifier.skill_target_positions(frame)
                if not 1 <= t_idx <= len(positions):
                    self.log(f"  [技能停止] 目标窗未确认完整立绘布局或方案指定的{t_idx}号位，保留现场。")
                    return False
                from src.strategy.auto_party_assembler import stage_point
                tx, ty = stage_point(self, *positions[t_idx - 1])
                self.log(f"  [技能闭环] 已确认{len(positions)}人目标窗，选定{t_idx}号位从者 ({tx}, {ty})。")
                self.click(tx, ty, delay_after=0.55)
                # 动作后获取新截图验证目标框已关闭
                deadline = min(hard_deadline, time.time() + timeout)
                continue

            if (AnchorVerifier.is_skill_confirm_dialog_open(frame)
                    or any("技能使用" in text for _, text, _ in check_ocr)):
                if not allow_skill_dialogs:
                    self.log("[技能前置停止] 有遗留技能确认框，不能把未知技能计作本次释放。")
                    return False
                if not confirm_sent:
                    self.log("  [技能闭环] 检测到【技能使用】确认框，点击【决定】(1260, 615)...")
                    self.click(1260, 615, delay_after=0.55)
                    confirm_sent = first_post_confirm_frame = True
                    deadline = min(hard_deadline, time.time() + timeout)
                else:
                    # 确认后的一帧可能仍有标题。只等新帧，不重放输入。
                    self._safe_sleep(0.18)
                continue

            if AnchorVerifier.is_star_choice_dialog_open(frame):
                if not allow_skill_dialogs:
                    self.log("[技能前置停止] 检测到暴击星追加效果选择弹窗，停止继续操作。")
                    return False
                if star_attempts >= 2:
                    self.log("[技能停止] 两次选择不消耗后，暴击星弹窗仍未关闭。")
                    return False
                if not ScreenDetector.has_star_choice_text(check_ocr):
                    self.log("[技能停止] 暴击星弹窗文字未确认，保留当前画面。")
                    return False
                from src.strategy.auto_party_assembler import stage_point
                pos = ScreenDetector.find_text_coordinate(check_ocr, "不消耗", region=(700, 560, 1220, 720))
                x, y = pos or (960, 638)
                self.click(*stage_point(self, x, y), delay_after=0.55)
                star_attempts += 1
                confirm_sent = first_post_confirm_frame = True
                deadline = min(hard_deadline, time.time() + timeout)
                continue

            if AnchorVerifier.is_attack_button_ready(frame):
                self._safe_sleep(0.12)
                self._combat_ready_frame = frame
                return True

            waited_for_animation = True
            if first_post_confirm_frame:
                first_post_confirm_frame = False
            else:
                self._safe_sleep(0.22)

        # OCR/截图可能跨过截止时间；在清理前只补核验一张真正的新就绪帧。
        # 仅等待过动画且无任何模态时放行；调用方仍须检查本次技能的冷却消耗。
        if self.cancel_event is not None and self.cancel_event.is_set():
            return False
        try:
            from src.strategy.screen_detector import ScreenDetector
            final_frame = self.screencap(force_fresh=True, require_capture=True)
            if confirm_sent and AnchorVerifier.is_star_choice_dialog_open(final_frame):
                self.log("[技能停止] 等待超时，暴击星选择窗仍在。")
                return False
            if ((waited_for_animation or target_attempts > 0 or (confirm_sent and self_skill_slot)) and AnchorVerifier.is_attack_button_ready(final_frame)
                    and not AnchorVerifier.may_have_combat_modal(final_frame)):
                self._combat_ready_frame = final_frame
                return True
            if isinstance(final_frame, Image.Image) and final_frame.size != (1920, 1080):
                final_frame = final_frame.resize((1920, 1080))
            final_ocr = ScreenDetector.run_ocr(final_frame)
            if confirm_sent and not any("无法使用技能" in t or "能量不足" in t for _, t, _ in final_ocr):
                if any(t.replace(" ", "") == "技能使用" for _, t, _ in final_ocr):
                    cancel = ScreenDetector.find_text_coordinate(final_ocr, "取消", region=(400, 500, 800, 750))
                    if cancel:
                        self.log("  [技能闭环] 等待后确认窗仍存在，点击已识别的【取消】并复核技能冷却。")
                        self.click(*cancel, delay_after=0.6)
                        if self_skill_slot and not (self.cancel_event and self.cancel_event.is_set()):
                            after = self.screencap(force_fresh=True, require_capture=True)
                            if (AnchorVerifier.is_attack_button_ready(after)
                                    and not AnchorVerifier.may_have_combat_modal(after)
                                    and not AnchorVerifier.is_skill_ready(after, *self_skill_slot)):
                                self._combat_ready_frame = after
                                self.log(f"  [技能复核] {self_skill_slot[0]}号位第{self_skill_slot[1]}技能已进入冷却，战斗指令已就绪。")
                                return True
        except Exception:
            pass

        # 未能证明目标技能生效时停止。
        return False

    def _take_combat_ready_frame(self):
        """仅交接刚完成就绪核验的同一帧，动作会使它失效；不跨操作缓存。"""
        frame=getattr(self,'_combat_ready_frame',None)
        self._combat_ready_frame=None
        return frame if isinstance(frame,Image.Image) else self.screencap(force_fresh=True)

    def _skill_preflight(self, target_idx):
        if self.cancel_event is not None and self.cancel_event.is_set():
            return False
        replay = active_replay(self)
        handoff = getattr(self, "_replay_skill_handoff", None)
        self._replay_skill_handoff = None
        if (replay and replay.reference and handoff and handoff[0] is replay.current
                and 0 <= time.monotonic() - handoff[1] <= .35
                and handoff[2] == getattr(self, "_last_input_at", None)):
            self._combat_ready_frame = handoff[3]
            return True
        return self.wait_for_combat_command_ready(timeout=4.0, target_idx=target_idx or 1, allow_skill_dialogs=False)

    def cast_servant_skill(self, servant_idx: int, skill_idx: int, target_idx: Optional[int] = None) -> bool:
        """
        基于 FGA 标准 1080p 坐标与冷却/确认弹窗/目标框三重闭环释放从者技能：
        1. 确认当前处于可释放技能的指令阶段 (自动清理任何未关闭的确认框/目标框)；
        2. 视觉检测该技能图标是否已转好冷却 (Off-Cooldown)，若处于冷却中则立即跳过；
        3. 点击技能图标 (x, 870)；
        4. 闭环处理【技能使用 -> 决定】与【请选择对象 -> 核对立绘布局并选定目标从者】，
           并等待技能动画结束且右下角【攻击】按钮重新亮起后再返回，返回是否成功释放。
        """
        base_x = {
            1: [111, 243, 375],
            2: [588, 720, 852],
            3: [1064, 1196, 1328]
        }
        if servant_idx not in base_x or not (1 <= skill_idx <= 3):
            return False

        # 1. 确保当前处于可释放技能的指令阶段
        if not self._skill_preflight(target_idx):
            self.log(f"  [技能等待超时] 当前未处于指令就绪态，暂缓释放 {servant_idx}号位第{skill_idx}技能")
            return False

        # 2. 检查技能是否处于冷却中 (剩余 X 暗色遮罩)
        pre_frame = self._take_combat_ready_frame()
        skill_ready=AnchorVerifier.is_skill_ready(pre_frame,servant_idx,skill_idx)
        if not skill_ready:
            pre_frame = self.screencap(force_fresh=True)
            skill_ready=AnchorVerifier.is_skill_ready(pre_frame,servant_idx,skill_idx)
        if not skill_ready:
            self.log(f"  [技能冷却跳过] {servant_idx} 号位从者第 {skill_idx} 技能尚在冷却中 (CD未转好)，跳过...")
            return False

        x = base_x[servant_idx][skill_idx - 1]
        self.log(f"  [实机操作] 正在释放 {servant_idx} 号位从者第 {skill_idx} 技能 (坐标: {x}, 870)...")
        self.click(x, 870, delay_after=0.62)

        # 只发送一次技能点击。再次点已生效的技能可能打开冷却详情，其标题也是“技能使用”。
        mid_frame = self.screencap(force_fresh=True, require_capture=True)
        pending = ((mid_frame, None) if (AnchorVerifier.is_attack_button_ready(mid_frame)
                    or AnchorVerifier.is_skill_confirm_dialog_open(mid_frame)
                    or AnchorVerifier.is_skill_target_dialog_open(mid_frame)
                    or AnchorVerifier.is_star_choice_dialog_open(mid_frame)) else None)
        if (pending and AnchorVerifier.is_attack_button_ready(mid_frame)
                and AnchorVerifier.is_skill_ready(mid_frame, servant_idx, skill_idx)):
            words = self._read_skill_dialog(mid_frame)
            pending = (mid_frame, words)
            if (not words and not AnchorVerifier.is_skill_confirm_dialog_open(mid_frame)
                    and not AnchorVerifier.is_skill_target_dialog_open(mid_frame)):
                # 可能仍是点击前的指令画面；给游戏机会处理输入，再从新帧判断。
                self._safe_sleep(0.25)
                pending = None
        success = self.wait_for_combat_command_ready(
            timeout=10.0, target_idx=target_idx or 1, initial=pending,
            self_skill_slot=(servant_idx, skill_idx) if target_idx is None else None)
        if not success:
            return False
        final_frame=self._take_combat_ready_frame()
        skill_consumed=not AnchorVerifier.is_skill_ready(final_frame,servant_idx,skill_idx)
        if not skill_consumed:
            # 按钮亮起与CD遮罩可能差一帧；补一张新截图，不重放技能。
            final_frame=self.screencap(force_fresh=True, require_capture=True)
            skill_consumed=(AnchorVerifier.is_attack_button_ready(final_frame)
                            and not AnchorVerifier.is_skill_ready(final_frame,servant_idx,skill_idx))
        # 指令按钮可能短暂亮起，目标选择框晚于按钮出现。只完成已发技能的选人，不重点击技能。
        if not skill_consumed and target_idx in (1, 2, 3):
            handled_target = False
            for attempt in range(3):
                if self.cancel_event is not None and self.cancel_event.is_set():
                    return False
                if attempt:
                    self._safe_sleep(.3)
                    final_frame = self.screencap(force_fresh=True, require_capture=True)
                if not handled_target and AnchorVerifier.is_skill_target_dialog_open(final_frame):
                    dialog = self._read_skill_dialog(final_frame)
                    if any("请选择对象" in t.replace(" ", "") for _, t, _ in dialog):
                        if not self.wait_for_combat_command_ready(timeout=10, target_idx=target_idx,
                                                                  initial=(final_frame, dialog)):
                            return False
                        handled_target = True
                        final_frame = self._take_combat_ready_frame()
                if (AnchorVerifier.is_attack_button_ready(final_frame)
                        and not AnchorVerifier.is_skill_target_dialog_open(final_frame)
                        and not AnchorVerifier.is_skill_confirm_dialog_open(final_frame)
                        and not AnchorVerifier.is_skill_ready(final_frame,servant_idx,skill_idx)):
                    skill_consumed = True
                    break
        if not skill_consumed:
            self.log(f"  [技能未生效] {servant_idx}号位第{skill_idx}技能未进入冷却，停止后续操作。")
            return False
        replay = active_replay(self)
        if (replay and replay.reference and AnchorVerifier.is_attack_button_ready(final_frame)
                and not AnchorVerifier.may_have_combat_modal(final_frame)):
            self._replay_skill_handoff = (replay.current, time.monotonic(), self._last_input_at, final_frame)
        return True

    def _wait_for_master_panel(self, timeout=2.5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.cancel_event is not None and self.cancel_event.is_set():
                return None
            frame = self.screencap(force_fresh=True, require_capture=True)
            if AnchorVerifier.is_master_skill_panel_open(frame):
                return frame
            self._safe_sleep(0.12)
        return None

    def _wait_for_order_change(self, timeout=4.0):
        """换人必须看到专用窗口；未知弹窗、技能失败均不盲点槽位。"""
        from src.strategy.auto_party_assembler import stage_point, to_stage_image
        from src.strategy.screen_detector import ScreenDetector
        deadline = time.monotonic() + timeout
        confirmed = False
        while time.monotonic() < deadline:
            if self.cancel_event is not None and self.cancel_event.is_set():
                return False
            frame = self.screencap(force_fresh=True, require_capture=True)
            if isinstance(frame, Image.Image):
                frame = to_stage_image(frame)
            ocr = ScreenDetector.run_ocr(frame)
            texts = [text.replace(' ', '') for _, text, score in ocr if score >= .5]
            if any('无法使用' in text or '能量不足' in text for text in texts):
                return False
            has_title = any('首发成员' in text and '候补成员' in text and '交换' in text for text in texts)
            if not has_title:
                header = sorted((sum(p[0] for p in box) / 4, text.replace(' ', ''))
                                for box, text, score in ocr if box is not None and score >= .5
                                and 500 <= sum(p[0] for p in box) / 4 <= 1450
                                and 210 <= sum(p[1] for p in box) / 4 <= 280)
                joined = ''.join(text for _, text in header)
                has_title = '首发成员和候补成员' in joined and '想要交换的成员' in joined
            has_button = any(ScreenDetector.find_text_coordinate(
                [(box, text, score)], label, region=(650, 850, 1270, 1030)) is not None
                for box, text, score in ocr if score >= .5
                for label in ('进行更替', '开始更换'))
            if has_title and has_button:
                return frame
            joined = ''.join(texts)
            if (not confirmed and AnchorVerifier.is_skill_confirm_dialog_open(frame)
                    and ('技能使用' in joined or ('决定' in joined and '取消' in joined))):
                self.click(*stage_point(self, 1260, 615), delay_after=.12)
                confirmed = True
                deadline = time.monotonic() + timeout
            self._safe_sleep(.12)
        return False

    @staticmethod
    def _swap_name(frame, slot, *, in_dialog):
        from src.strategy.auto_party_assembler import to_stage_image
        from src.strategy.screen_detector import ScreenDetector

        if not isinstance(frame, Image.Image):
            return None
        frame = to_stage_image(frame)
        if in_dialog:
            x = 90 + (slot - 1) * 300
            box = (x, 786, x + 240, 831)
            # 保留整行周围的上下文，短名「亚瑟」在紧裁切放大时会漏字。
            labels = [row for row in ScreenDetector.run_ocr(frame) if
                      box[0] <= sum(p[0] for p in row[0])/4 <= box[2] and
                      box[1] <= sum(p[1] for p in row[0])/4 <= box[3]]
            label = _name_line(labels)
            if label and label[1] >= .65:
                return label[0]
        else:
            x = 243 + (slot - 1) * 477
            box = (x, 1036, x + 224, 1080)
        crop = frame.crop(box).convert("RGB")
        low, high = crop.convert("L").getextrema()
        if low == high:
            return None

        def detect(image):
            enlarged = image.resize((image.width * 2, image.height * 2))
            return _name_line(ScreenDetector.run_ocr(enlarged))

        first = detect(crop)
        if first and first[1] >= .65:
            return first[0]
        pixels = np.asarray(crop)
        if in_dialog and first and first[0] == "雏罂":
            # 两字短名在整槽文字检测中置信度低。核对姓名条的全部白色笔画，排除邻槽或附加字。
            from src.core.path_helper import get_resource_path
            with Image.open(get_resource_path("data/templates/cn_swap_yu_name.png")) as glyphs:
                expected = np.asarray(glyphs.convert("1"))
            ink = pixels.min(axis=2) > 175
            ys, xs = np.where(ink)
            if xs.size:
                actual = ink[ys.min():ys.max()+1, xs.min():xs.max()+1]
                if (actual.shape == expected.shape and abs(int(xs.min()) - 12) <= 3
                        and abs(int(ys.min()) - 10) <= 2
                        and np.count_nonzero(actual & expected) >= .93 * np.count_nonzero(actual | expected)):
                    return first[0]
        padded = cv2.copyMakeBorder(pixels, 12, 12, 12, 12, cv2.BORDER_REPLICATE)
        second = detect(Image.fromarray(padded))
        if second and second[1] >= .55:
            if first and first[1] >= .55:
                return first[0] if _swap_name_key(first[0]) == _swap_name_key(second[0]) else None
            if second[1] >= .65:
                return second[0]
        candidates = {_swap_name_key(line[0]) for line in (first, second) if line and line[1] >= .55}
        rows, _ = ScreenDetector.get_ocr().text_recognizer([pixels])
        if len(rows) == 1:
            text, score = rows[0]
            name = "".join(text.split()).strip("×✕✖")
            if (score >= .55 and any(char.isalpha() for char in name)
                    and (not candidates or _swap_name_key(name) in candidates)):
                return name
        return None

    @staticmethod
    def _swap_cards_distinct(order_frame, slot_a, slot_b):
        from src.strategy.auto_party_assembler import to_stage_image

        if not isinstance(order_frame, Image.Image):
            return False
        frame = to_stage_image(order_frame)

        def portrait(slot):
            left = 120 + (slot - 1) * 300
            return np.asarray(frame.crop((left, 360, left + 180, 620)).convert("L"))

        first, second = portrait(slot_a), portrait(slot_b)
        if not np.ptp(first) or not np.ptp(second):
            return False
        return cv2.matchTemplate(first, second, cv2.TM_CCOEFF_NORMED)[0, 0] < .90

    @staticmethod
    def _front_support_badge(frame, slot):
        """在单个前排槽区分国服「+助战」白牌、完整露出的画面和遮挡。"""
        from src.strategy.auto_party_assembler import to_stage_image
        from src.strategy.screen_detector import ScreenDetector

        x = AnchorVerifier.SKILL_X_COORDS[slot][1]
        stage = to_stage_image(frame)
        plate = np.asarray(stage.crop((x + 60, 582, x + 204, 625)).convert("RGB"))
        white = (plate.min(axis=2) > 200) & (np.ptp(plate, axis=2) < 42)
        thirds = white.reshape(43, 3, 48).mean(axis=(0, 2))
        if min(thirds) > .45:
            glyphs = np.asarray(stage.crop((x + 59, 584, x + 187, 623)).convert("RGB"))
            rows, _ = ScreenDetector.get_ocr().text_recognizer([glyphs])
            if len(rows) == 1 and rows[0][0].replace("＋", "+").strip() == "+助战" and rows[0][1] >= .65:
                return True
        # 白牌的左、中、右三段均须露出底下的画面纹理。残牌、纯色遮挡不证明自有。
        texture = np.abs(np.diff(plate.mean(axis=2), axis=0)).reshape(42, 3, 48).mean(axis=(0, 2))
        if max(thirds) < .12 and min(texture) > 4:
            return False
        return None

    def _wait_for_master_response(self, skill_idx, timeout=2.5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.cancel_event is not None and self.cancel_event.is_set():
                return None
            frame = self.screencap(force_fresh=True, require_capture=True)
            if (AnchorVerifier.is_skill_confirm_dialog_open(frame)
                    or AnchorVerifier.is_skill_target_dialog_open(frame)
                    or not AnchorVerifier.is_attack_button_ready(frame)
                    or (AnchorVerifier.is_master_skill_panel_open(frame)
                        and not AnchorVerifier.is_master_skill_ready(frame, skill_idx))):
                return frame
            self._safe_sleep(.12)
        return None

    def cast_master_skill(self, skill_idx: int, target_idx: Optional[int] = None, swap: Optional[Tuple[int, int] | List[int]] = None,
                          *, expected_swap_names: Optional[Tuple[str, str]] = None) -> bool:
        """核对面板、换人窗口与技能冷却，以实际画面结束等待。"""
        if type(skill_idx) is not int or skill_idx not in (1, 2, 3):
            return False
        if target_idx is not None and (type(target_idx) is not int or target_idx not in (1, 2, 3)):
            return False
        if swap is not None and (len(swap) != 2 or any(type(i) is not int for i in swap)
                                 or swap[0] not in (1, 2, 3) or swap[1] not in (4, 5, 6)):
            return False
        if not self._skill_preflight(target_idx):
            return False
        before_swap = self._take_combat_ready_frame()
        old_face = AnchorVerifier.front_portrait(before_swap, swap[0]) if swap else None
        frame = before_swap
        if not AnchorVerifier.is_master_skill_panel_open(frame):
            self.log('  [御主技能] 展开技能面板并等待图标就绪。')
            self.click(1790, 470, delay_after=.12)
            frame = self._wait_for_master_panel()
        if frame is None or not AnchorVerifier.is_master_skill_ready(frame, skill_idx):
            self.log('  [御主技能停止] 面板未展开或目标技能未冷却。')
            return False
        skill_x = (1360, 1490, 1610)[skill_idx - 1]
        self.click(skill_x, 470, delay_after=.12)
        pending = None
        if swap is not None:
            # 窗口标题会先于六张卡片出现。仅重读窗口，不重放换人技能。
            for _ in range(3):
                order_frame = self._wait_for_order_change()
                if not order_frame:
                    self.log('  [换人停止] 未确认换人标题和【进行更替】按钮，不点击从者。')
                    return False
                incoming = self._swap_name(order_frame, swap[1], in_dialog=True)
                outgoing = self._swap_name(order_frame, swap[0], in_dialog=True)
                if (incoming and outgoing and (_swap_name_key(incoming) != _swap_name_key(outgoing)
                                               or self._swap_cards_distinct(order_frame, *swap))):
                    break
                self._safe_sleep(.2)
            else:
                self.log("  [换人停止] 未能区分换人窗口中的两名从者，不提交换人。")
                return False
            if expected_swap_names is not None and (outgoing, incoming) != expected_swap_names:
                self.log(f'  [换人停止] 方案要求{expected_swap_names}，窗口实际为{(outgoing, incoming)}，请人工接管。')
                return False
            same_name = _swap_name_key(outgoing) == _swap_name_key(incoming)
            previous_badge = self._front_support_badge(before_swap, swap[0]) if same_name else None
            from src.strategy.auto_party_assembler import stage_point
            x_map = {1:210, 2:510, 3:810, 4:1110, 5:1410, 6:1710}
            self.log(f'  [御主技能] 换人 {swap[0]} → {swap[1]}，等待更换完成。')
            self.click(*stage_point(self, x_map[swap[0]], 540), delay_after=.18)
            self.click(*stage_point(self, x_map[swap[1]], 540), delay_after=.18)
            self.click(*stage_point(self, 960, 950), delay_after=.12)
        else:
            response = self._wait_for_master_response(skill_idx)
            if response is None:
                self.log('  [御主技能停止] 点击后未确认弹窗、动画或冷却变化。')
                return False
            pending = (response, None)
        # 换人涉及退场、进场和重新发牌；上限覆盖较慢动画，就绪后仍立即返回。
        if not self.wait_for_combat_command_ready(timeout=25.0 if swap is not None else 10.0,
                                                   target_idx=target_idx or 1, initial=pending):
            self.log('  [御主技能停止] 未在时限内确认动画结束和指令就绪。')
            return False
        frame = self._take_combat_ready_frame()
        if not AnchorVerifier.is_master_skill_panel_open(frame):
            self.click(1790, 470, delay_after=.12)
            frame = self._wait_for_master_panel()
        if frame is None or AnchorVerifier.is_master_skill_ready(frame, skill_idx):
            self.log('  [御主技能停止] 未确认技能进入冷却，不继续后续指令。')
            return False
        if swap is not None:
            for attempt in range(3):
                if self.cancel_event is not None and self.cancel_event.is_set():
                    return False
                if attempt:
                    frame = self.screencap(force_fresh=True, require_capture=True)
                if not AnchorVerifier.is_attack_button_ready(frame):
                    continue
                new_face = AnchorVerifier.front_portrait(frame, swap[0])
                evidence = None
                if AnchorVerifier.portrait_changed(old_face, new_face):
                    evidence = "头像变化"
                elif previous_badge is not None and min(old_face.std(), new_face.std()) >= 18:
                    current_badge = self._front_support_badge(frame, swap[0])
                    if current_badge is not None and current_badge != previous_badge:
                        evidence = "助战标记切换"
                if evidence and _swap_name_key(self._swap_name(frame, swap[0], in_dialog=False)) == _swap_name_key(incoming):
                    self.log(f"  [换人核验] 前排{swap[0]}号位已由【{outgoing}】换成【{incoming}】，已核对{evidence}与姓名。")
                    break
            else:
                self.log(f"  [换人停止] 未确认【{incoming}】出现在前排{swap[0]}号位。")
                return False
        return True

    def open_command_cards(self) -> Optional[Image.Image]:
        if self.cancel_event is not None and self.cancel_event.is_set():
            return None
        before = self.screencap(force_fresh=True, require_capture=True)
        if (not AnchorVerifier.is_attack_button_ready(before) or any(
                word in text.replace(" ", "") for _, text, _ in self._read_skill_dialog(before)
                for word in ("请选择对象", "技能使用", "无法使用技能", "能量不足", "进行更替", "取消", "关闭",
                             "不消耗", "消耗暴击星", "追加效果"))):
            self.log("  [选卡停止] 未确认战斗指令就绪，保留当前画面。")
            return None
        self._attack_portraits = tuple(AnchorVerifier.front_portrait(before, slot) for slot in (1, 2, 3))
        self.log("  [实机操作] 点击攻击，等待指令界面切换至选卡托盘。")
        self.click(1725, 900, delay_after=.35)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if self.cancel_event is not None and self.cancel_event.is_set():
                return None
            frame = self.screencap(force_fresh=True, require_capture=True)
            if AnchorVerifier.is_card_select_back_button_present(frame):
                return frame
            self._safe_sleep(.1)
        self.log("  [选卡停止] 点击攻击后未确认托盘，不重复点击。")
        return None

    def play_recorded_cards(self, chain, color_priority) -> bool:
        """整数表示已核对的宝具槽位，None 表示按实机卡色优先级补一张普通卡。"""
        self.last_np_followup_colors = ()
        np_slots = [slot for slot in chain if slot is not None]
        if len(chain) != 3 or len(set(np_slots)) != len(np_slots) or any(
                slot not in (1, 2, 3) for slot in np_slots):
            return False
        if self.open_command_cards() is None:
            return False
        self._safe_sleep(.55)
        frame = self.screencap(force_fresh=True)
        if not AnchorVerifier.is_card_select_back_button_present(frame):
            return False
        colors = AnchorVerifier.detect_command_card_colors(frame)
        if len(colors) != 5 or any(color not in color_priority for color in colors):
            return False
        normal = iter(sorted(zip(colors, [225, 562, 975, 1350, 1762]),
                             key=lambda row: color_priority.index(row[0])))
        self.log(f"[录制选卡] 实机手牌 {colors}，优先级 {color_priority}")
        for slot in chain:
            if self.cancel_event is not None and self.cancel_event.is_set():
                return False
            if slot is None:
                self.click(next(normal)[1], 750, delay_after=.28)
            else:
                self.click({1:700, 2:960, 3:1220}[slot], 320, delay_after=.28)
        return True

    def select_attack_and_np(
        self,
        np_servant_idx: Optional[int] = 1,
        preferred_color: Optional[str] = "Arts",
        allow_support_np: bool = False,
        *, first_np_region: Optional[str] = None,
    ) -> bool:
        """打开放置区，按当前路线选宝具和同色指令卡。"""
        self.last_np_followup_colors = ()
        card_frame = self.open_command_cards()
        if card_frame is None:
            return False
        if self.cancel_event is not None and self.cancel_event.is_set():
            return False
        # 1. 激活指定主核打手宝具卡 (默认仅点选 np_servant_idx，不乱开辅助拐宝具)
        np_coords = {1: 700, 2: 960, 3: 1220}
        if first_np_region is not None:
            from src.core.path_helper import get_resource_path
            from src.strategy.auto_party_assembler import to_stage_image
            resource, first_marked = {
                'CN': ('data/templates/cn_first_np_selected.png', AnchorVerifier.cn_first_np_marked),
                'JP': ('data/jp_battle_ui/first_np_selected.png', AnchorVerifier.first_np_marked),
            }[first_np_region]
            with Image.open(get_resource_path(resource)) as marker:
                template = np.array(marker.convert('L'))
            if np_servant_idx not in np_coords or first_marked(to_stage_image(card_frame),np_servant_idx,template):
                self.log('  [选卡停止] 目标宝具槽或首卡初始状态未确认。')
                return False
        if np_servant_idx is not None:
            if np_servant_idx not in np_coords:
                return False
            target_np_x = np_coords[np_servant_idx]
            self.log(f"  [实机操作] 激活 {np_servant_idx} 号位宝具卡 ({target_np_x}, 320)...")
            self.click(target_np_x, 320, delay_after=0.28)
            if first_np_region is not None:
                for _ in range(7):
                    if self.cancel_event is not None and self.cancel_event.is_set():
                        return False
                    selected = to_stage_image(self.screencap(force_fresh=True,require_capture=True))
                    if (AnchorVerifier.is_card_select_back_button_present(selected)
                            and first_marked(selected,np_servant_idx,template)):
                        break
                    self._safe_sleep(.25)
                else:
                    self.log(f'  [选卡停止] 未确认{np_servant_idx}号位宝具成为首卡，保留现场供人工接管。')
                    return False
        if allow_support_np and np_servant_idx is not None:
            for idx, x_pos in np_coords.items():
                if idx != np_servant_idx:
                    self.click(x_pos, 320, delay_after=0.18)

        # 2. 识别 5 张指令卡色卡，优先选择与体系匹配的色卡凑齐同色 Chain (特别是蓝卡队凑 3 蓝链全队 +20% NP)
        card_xs = [225, 562, 975, 1350, 1762]
        if card_frame is not None and preferred_color is not None:
            try:
                # Back按钮出现时卡面可能还在展开，判色须使用当前帧。
                card_frame = self.screencap(force_fresh=True)
                if not AnchorVerifier.is_card_select_back_button_present(card_frame):
                    return False
                colors = AnchorVerifier.detect_command_card_colors(card_frame)
                paired = list(zip(card_xs, colors))
                paired.sort(key=lambda item: (0 if item[1] == preferred_color else 1))
                ordered_xs = [item[0] for item in paired]
                color_desc = ", ".join(f"C{i+1}:{c}" for i, c in enumerate(colors))
                self.log(f"  [智能选卡] 指令卡色卡识别: [{color_desc}] -> 优先点选 {preferred_color} 卡凑齐色卡链...")
            except Exception as exc:
                self.log(f"[选卡停止] 无法核对实机手牌：{exc}")
                return False
        else:
            ordered_xs = card_xs

        selected = 0
        needed = 3 if np_servant_idx is None else 2
        for cx in ordered_xs[:needed]:
            if self.cancel_event is not None and self.cancel_event.is_set():
                break
            self.click(cx, 750, delay_after=0.20)
            selected += 1
        if selected == needed and np_servant_idx is not None and preferred_color is not None:
            self.last_np_followup_colors = tuple(color for _, color in paired[:needed])
        return selected == needed


    def handle_battle_settlement(self, wait_seconds: int = 18) -> None:
        """真实等待宝具播放并跳过战斗胜利结算面板"""
        self.log(f"正在等待宝具动画与战斗胜利 (等待 {wait_seconds} 秒)...")
        time.sleep(wait_seconds)

        self.log("战斗结束，正在实机连续点击跳过战利品掉落、羁绊升级与御主经验面板...")
        for _ in range(12):
            self.click(1600, 900, delay_after=0.5)
            self.click(960, 900, delay_after=0.2)

        self.log("结算点击完成！")

    def claim_master_missions(self) -> None:
        """真实领取御主任务奖励"""
        self.log("正在点击【御主任务】面板入口 (1700, 400)...")
        self.click(1700, 400, delay_after=1.5)
        self.log("正在点击【一键领取】奖励按钮 (1600, 920)...")
        self.click(1600, 920, delay_after=1.0)
        self.log("点击确认关闭弹窗...")
        self.click(960, 850, delay_after=0.5)
        self.press_back()
        time.sleep(1.0)
