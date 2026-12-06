"""Acquire locally exported account snapshots from an explicit device or directory."""
import hashlib
import math
import stat
import subprocess
import tempfile
import threading
import time
from copy import deepcopy
from pathlib import Path
from typing import Any, Callable

from src.core.path_helper import get_root_dir
from src.parser.chaldea_acquisition import prepare_import_payload


CHALDEA_DEVICE_BACKUPS = (
    "/sdcard/Android/data/cc.narumi.chaldea/files/user/userdata.json",
    "/sdcard/Download/userdata.json",
)
ALLOWED_WATCH_EXTENSIONS = (".json", ".har", ".txt", ".dat", ".gz")
_DEVICE_DIRS = ("/sdcard/Download/", "/sdcard/Documents/", "/sdcard/Android/data/cc.narumi.chaldea/")
DEFAULT_WATCH_DIR = get_root_dir() / ".app_profile" / "chaldea_inbox"


def _import(raw, import_fn, region, user_index):
    prepared, summary = prepare_import_payload(raw, target_region=region, user_index=user_index,
                                                require_full_roster=True)
    profile = import_fn(prepared)
    if profile is None:
        if summary.get("source_type") == "chaldea_backup":
            raise ValueError("Chaldea 备份中当前选中的账号没有已持有从者或概念礼装记录（请先在 Chaldea App 中导入数据或标记已持有从者）")
        raise ValueError("未解析到已持有的从者或概念礼装记录，未写入档案")
    return summary, profile


def sync_from_device_chaldea(adb_path: str, serial: str, import_fn: Callable[[Any], Any], *,
                             region: str = "CN", remote_file: str | None = None,
                             user_index: int | None = None, runner=subprocess.run) -> dict[str, Any]:
    if not isinstance(serial, str) or not serial.strip():
        raise ValueError("请指定 Android 设备序列号")
    remotes = CHALDEA_DEVICE_BACKUPS
    if remote_file is not None:
        if (not remote_file.startswith(_DEVICE_DIRS) or ".." in remote_file.split("/")
                or remote_file.endswith(("/", "/."))):
            raise ValueError("请选择允许目录内的设备导出文件")
        remotes = (remote_file,)
    device = [adb_path, "-s", serial]
    try:
        check = runner([*device, "shell", "echo", "fgomaa"], capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"{serial} ADB shell 校验失败：{exc}") from exc
    if check.returncode or check.stdout.strip() != b"fgomaa":
        raise RuntimeError(f"{serial} ADB shell 不可用：{check.stderr!r} {check.stdout!r}")
    with tempfile.TemporaryDirectory() as tmp:
        local = Path(tmp) / "export"
        for remote in remotes:
            result = runner([*device, "pull", remote, str(local)], capture_output=True, timeout=45)
            if result.returncode:
                message = (result.stdout + result.stderr).decode(errors="replace")
                if "does not exist" in message or "No such file" in message:
                    continue
                raise RuntimeError(f"{serial} 拉取 {remote} 失败：{message}")
            if not local.is_file():
                raise ValueError(f"设备路径并非导出文件：{remote}")
            summary, profile = _import(local.read_bytes(), import_fn, region, user_index)
            return dict(success=True, source=remote, summary=summary, profile=profile)
    raise FileNotFoundError(f"{serial} 未找到导出文件：{', '.join(remotes)}")


def scan_import_directory(directory: Path, import_fn: Callable[[Any], Any], *, region: str = "CN",
                          user_index: int | None = None,
                          processed_hashes: set[str] | None = None) -> dict[str, Any]:
    candidates = []
    errors = []
    for path in Path(directory).iterdir():
        if path.suffix.lower() not in ALLOWED_WATCH_EXTENSIONS:
            continue
        try:
            info = path.lstat()
        except OSError as exc:
            errors.append(dict(file=str(path), error=str(exc)))
            continue
        if stat.S_ISREG(info.st_mode):
            candidates.append((info.st_mtime_ns, path))
    for _, path in sorted(candidates, reverse=True):
        try:
            raw = path.read_bytes()
        except OSError as exc:
            errors.append(dict(file=str(path), error=str(exc)))
            continue
        digest = hashlib.sha256(raw).hexdigest()
        if processed_hashes is not None and digest in processed_hashes:
            continue
        try:
            summary, profile = _import(raw, import_fn, region, user_index)
        except ValueError as exc:
            errors.append(dict(file=str(path), error=str(exc)))
            continue
        if processed_hashes is not None:
            processed_hashes.add(digest)
        result = dict(imported=True, file=str(path), sha256=digest, summary=summary, profile=profile)
        if errors:
            result["errors"] = errors
        return result
    return dict(imported=False, errors=errors)


class AccountAcquisitionManager:
    def __init__(self):
        self._lock = threading.Lock()
        self._import_lock = threading.Lock()
        self._thread = None
        self._processed = {}
        self._state = dict(watching=False, watch_dir=None, region=None, last_scan_at=None,
                           last_import_at=None, last_import_file=None, last_summary=None,
                           last_error=None, syncing=False, processed_count=0)

    def status(self):
        with self._lock:
            return deepcopy(self._state)

    def _record_import(self, path, summary):
        self._state.update(last_import_at=time.time(), last_import_file=path, last_summary=deepcopy(summary))

    def start_watch(self, directory=DEFAULT_WATCH_DIR, import_fn=None, region="CN", interval_sec=3.0):
        if not callable(import_fn):
            raise ValueError("需要入库回调")
        if not math.isfinite(interval_sec) or interval_sec <= 0:
            raise ValueError("扫描间隔必须为有限正数")
        directory = Path(directory).resolve()
        region = region.strip().upper()
        if not region:
            raise ValueError("区服不能为空")
        if directory == DEFAULT_WATCH_DIR:
            directory.mkdir(parents=True, exist_ok=True)
        if not directory.is_dir():
            raise NotADirectoryError(str(directory))
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise RuntimeError("目录监控正在运行")
            processed = self._processed.setdefault((directory, region), set())
            self._stop = threading.Event()
            self._thread = threading.Thread(target=self._watch, daemon=True, name="chaldea-inbox",
                                            args=(directory, import_fn, region, interval_sec, processed, self._stop))
            self._thread.start()
            self._state.update(watching=True, watch_dir=str(directory), region=region,
                               processed_count=len(processed), last_error=None)

    def _watch(self, directory, import_fn, region, interval, processed, stop):
        try:
            while not stop.is_set():
                with self._import_lock:
                    if stop.is_set():
                        break
                    with self._lock:
                        self._state["last_scan_at"] = time.time()
                    result = scan_import_directory(directory, import_fn, region=region, processed_hashes=processed)
                    with self._lock:
                        self._state.update(last_error=result.get("errors") or None, processed_count=len(processed))
                        if result["imported"]:
                            self._record_import(result["file"], result["summary"])
                stop.wait(interval)
        except Exception as exc:
            # An unhandled worker failure ends monitoring and is observable through status().
            with self._lock:
                self._state["last_error"] = f"{directory}: {type(exc).__name__}: {exc}"
        finally:
            with self._lock:
                self._state["watching"] = False

    def stop_watch(self):
        with self._lock:
            thread = self._thread
            if thread is None:
                return
            self._stop.set()
        if thread is not threading.current_thread():
            thread.join()

    def run_device_sync(self, adb_path, serial, import_fn, *, region="CN", remote_file=None,
                        user_index=None, runner=subprocess.run):
        region = region.strip().upper()
        with self._lock:
            if self._state["syncing"]:
                raise RuntimeError("设备同步正在运行")
            self._state["syncing"] = True
            if not self._state["watching"]:
                self._state["region"] = region
        try:
            with self._import_lock:
                result = sync_from_device_chaldea(adb_path, serial, import_fn, region=region,
                                                  remote_file=remote_file, user_index=user_index, runner=runner)
                with self._lock:
                    self._record_import(result["source"], result["summary"])
                    self._state["last_error"] = None
                return result
        except Exception as exc:
            with self._lock:
                self._state["last_error"] = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            with self._lock:
                self._state["syncing"] = False
