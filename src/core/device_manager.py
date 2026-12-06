"""
Device Manager - 智能设备探测与连接管理模块
支持自动寻找 adb 路径、扫描常见模拟器进程与动态端口、一键检测与连接。
"""

from __future__ import annotations
import os
import json
from tempfile import NamedTemporaryFile
import shutil
import subprocess
import re
import threading
import time
from pathlib import Path
from typing import List, Optional, Dict, Tuple
from pydantic import BaseModel
from src.core.atomic_io import replace_file


class DeviceInfo(BaseModel):
    serial: str
    state: str
    model: str = "Unknown"
    product: str = "Unknown"
    resolution: str = "Unknown"
    is_emulator: bool = False


def is_emulator_serial(serial: str) -> bool:
    return serial.startswith(("127.0.0.1:", "emulator-"))


class DeviceManager:
    """Android 设备与模拟器管理器"""

    # 常见模拟器默认默认安装路径与端口预设
    COMMON_EMULATOR_PORTS = [
        16384, 16416, 16417, 16448, 16480,  # MuMu 12
        7555,                         # MuMu 6 / 旧版
        5555, 5556, 5557,             # 雷电模拟器 / BlueStacks
        21503, 21513,                 # 逍遥模拟器
        62001, 62025, 62026,          # 夜神模拟器
    ]

    COMMON_SEARCH_DIRS = [
        r"D:\MuMuPlayer",
        r"C:\Program Files\Netease\MuMuPlayer-12.0",
        r"C:\Program Files\MuMuPlayer-12.0",
        r"D:\leidian\LDPlayer9",
        r"C:\leidian\LDPlayer9",
        r"C:\Program Files\Microvirt\MEmu",
        r"C:\Program Files\Nox\bin",
    ]

    def __init__(self, custom_adb_path: Optional[str] = None, *, selection_path: Optional[Path] = None):
        self.adb_path = self.find_adb(custom_adb_path)
        self.selected_serial = ''
        self._selection_path = selection_path
        self._selection_invalid = False
        if selection_path is not None:
            try:
                saved = json.loads(selection_path.read_text(encoding='utf-8'))['selected_serial']
                if not isinstance(saved, str) or not saved.strip():
                    raise ValueError('empty serial')
                self.selected_serial = saved
            except FileNotFoundError:
                pass
            except (OSError, ValueError, KeyError, TypeError):
                self._selection_invalid = True
        self._connection_lock = threading.RLock()
        self._health = {}
        self._last_scan = float('-inf')

    def _responsive(self, serial, *, fresh=False):
        key = (self.adb_path, serial)
        cached = self._health.get(key)
        if not fresh and cached and time.monotonic() - cached[0] < (3 if cached[1] else 30):
            return cached[1]
        code, output = self.run_adb(['-s', serial, 'shell', 'echo', 'FGOMAA_CONNECTED'], timeout=2)
        healthy = code == 0 and output.strip() == 'FGOMAA_CONNECTED'
        self._health[key] = (time.monotonic(), healthy)
        return healthy

    def get_available_devices(self, *, auto_connect=True):
        """所有入口共用：ADB 列表在线且 shell 可响应才可用于任务。"""
        with self._connection_lock:
            def available():
                return [d for d in self.get_connected_devices(auto_connect=False, include_resolution=False)
                        if d.state == 'device' and self._responsive(d.serial)]
            devices = available()
            if auto_connect and not any(d.is_emulator for d in devices) and time.monotonic() - self._last_scan >= 10:
                self._last_scan = time.monotonic()
                self.scan_and_connect_emulators()
                self._health.clear()
                devices = available()
            devices.sort(key=lambda d: d.serial != self.selected_serial)
            return devices

    def _accept_explicit_device(self, device, explicit):
        path = self._selection_path
        if path is not None and explicit:
            path.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as tmp:
                temporary = Path(tmp.name)
            try:
                temporary.write_text(json.dumps({'selected_serial': device.serial}), encoding='utf-8')
                replace_file(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
        self._selection_invalid = False
        self.selected_serial = device.serial
        return device

    def select_device(self, serial='', *, require_explicit=False):
        """保留明确选择；只重连同一地址，绝不改投另一台设备。"""
        with self._connection_lock:
            requested = serial or self.selected_serial
            if self._selection_invalid and not serial:
                raise ValueError('保存的设备选择无法读取，请在设置中重新选择目标设备')
            if require_explicit and not serial:
                raise ValueError('请选择一个明确的在线设备')
            if requested:
                if self._responsive(requested, fresh=True):
                    device = next((d for d in self.get_connected_devices(auto_connect=False, include_resolution=False)
                                   if d.serial == requested and d.state == 'device'), None)
                    if device:
                        return self._accept_explicit_device(device, bool(serial))
                # adb connect 仅适用于 TCP 设备；USB/模拟器序列号不传给 connect。
                if re.fullmatch(r'(?:localhost|127\.0\.0\.1|\d{1,3}(?:\.\d{1,3}){3}):\d+', requested):
                    self.run_adb(['connect', requested], timeout=2)
                    if self._responsive(requested, fresh=True):
                        device = next((d for d in self.get_connected_devices(auto_connect=False, include_resolution=False)
                                       if d.serial == requested and d.state == 'device'), None)
                        if device:
                            return self._accept_explicit_device(device, bool(serial))
                raise RuntimeError(f'所选设备 {requested} 未连接或无响应，请刷新设备列表并重新选择；未切换到其他设备')
            devices = self.get_available_devices()
            if not devices:
                raise RuntimeError('未检测到可响应的在线设备，请启动模拟器并刷新连接')
            if len(devices) > 1:
                raise ValueError('检测到多个可用设备，请先明确选择目标设备')
            self.selected_serial = devices[0].serial
            return devices[0]

    def find_adb(self, preferred_path: Optional[str] = None) -> str:
        """寻找可用的 adb.exe 路径"""
        # 1. 优先使用用户指定路径
        if preferred_path and Path(preferred_path).exists():
            return str(preferred_path)

        # 2. 检查系统环境变量 PATH
        which_adb = shutil.which("adb")
        if which_adb:
            return which_adb

        # 3. 常见模拟器安装路径搜索
        for base_dir in self.COMMON_SEARCH_DIRS:
            p = Path(base_dir)
            if p.exists():
                for adb_candidate in p.rglob("adb.exe"):
                    return str(adb_candidate)

        return "adb"  # 兜底默认

    def run_adb(self, args: List[str], timeout: int = 5) -> Tuple[int, str]:
        """执行 adb 命令"""
        cmd = [self.adb_path] + args
        try:
            creationflags = 0
            startupinfo = None
            if os.name == 'nt':
                creationflags = subprocess.CREATE_NO_WINDOW
                startupinfo = subprocess.STARTUPINFO()
                startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                startupinfo.wShowWindow = 0

            res = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="ignore",
                timeout=timeout,
                creationflags=creationflags,
                startupinfo=startupinfo
            )
            return res.returncode, res.stdout.strip()
        except Exception as e:
            return -1, str(e)

    def scan_and_connect_emulators(self) -> None:
        """利用 socket 极速探测本地处于监听状态的模拟器端口并尝试连接"""
        import socket
        for port in self.COMMON_EMULATOR_PORTS:
            addr = f"127.0.0.1:{port}"
            # 先用 socket 探测端口是否可达 (0.05秒超时)，避免 adb connect 阻塞
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                    s.settimeout(0.05)
                    if s.connect_ex(("127.0.0.1", port)) == 0:
                        self.run_adb(["connect", addr], timeout=2)
            except Exception:
                continue

    def get_connected_devices(self, auto_connect: bool = True, *, include_resolution: bool = True) -> List[DeviceInfo]:
        """获取所有当前已连接的设备列表"""
        if auto_connect:
            self.scan_and_connect_emulators()

        code, out = self.run_adb(["devices", "-l"])
        if code != 0:
            return []

        devices: List[DeviceInfo] = []
        lines = out.splitlines()

        for line in lines[1:]:  # 跳过第一行 "List of devices attached"
            line = line.strip()
            if not line or line.startswith("*"):
                continue

            parts = line.split()
            if len(parts) >= 2:
                serial = parts[0]
                state = parts[1]

                # 解析 model 与 product
                model_match = re.search(r"model:(\S+)", line)
                product_match = re.search(r"product:(\S+)", line)

                model = model_match.group(1) if model_match else "Unknown"
                product = product_match.group(1) if product_match else "Unknown"
                is_emulator = is_emulator_serial(serial)

                # 获取分辨率 (仅对在线 device 查询)
                resolution = "Unknown"
                if include_resolution and state == "device":
                    _, size_out = self.run_adb(["-s", serial, "shell", "wm", "size"])
                    res_match = re.search(r"(\d+x\d+)", size_out)
                    if res_match:
                        resolution = res_match.group(1)

                devices.append(DeviceInfo(
                    serial=serial,
                    state=state,
                    model=model,
                    product=product,
                    resolution=resolution,
                    is_emulator=is_emulator
                ))

        # 先选可操作的连接，再优先选 MuMu 和其他模拟器。
        devices.sort(key=lambda d: (
            d.state != "device",
            d.serial not in ("127.0.0.1:16416", "127.0.0.1:16417"),
            not d.is_emulator,
        ))

        return devices


if __name__ == "__main__":
    manager = DeviceManager()
    print(f"找到 ADB 路径: {manager.adb_path}")
    print("正在扫描并识别已连接设备...")
    devs = manager.get_connected_devices(auto_connect=True)
    if not devs:
        print("未检测到任何已连接的设备或运行中的模拟器。")
    else:
        print(f"成功识别到 {len(devs)} 台设备:")
        for idx, d in enumerate(devs, 1):
            print(f"  [{idx}] 序列号/地址: {d.serial}")
            print(f"      状态: {d.state}")
            print(f"      机型: {d.model} ({d.product})")
            print(f"      分辨率: {d.resolution}")
            print(f"      是否模拟器: {'是' if d.is_emulator else '否'}")
