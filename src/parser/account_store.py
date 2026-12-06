"""在同一发布目录的多个客户端之间，按已读取的版本提交账号快照。"""
import hashlib
import os
import uuid
from contextlib import contextmanager
from pathlib import Path

from src.core.atomic_io import replace_file


def read_account(path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def revision(data):
    return hashlib.sha256(data).hexdigest() if data is not None else None


@contextmanager
def _write_lock(path):
    with path.open("a+b") as stream:
        if os.name == "nt":
            import msvcrt
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX)
        yield  # 关闭句柄释放操作系统文件锁，包括进程意外退出时


def _atomic_write(path, data):
    tmp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        tmp.write_bytes(data)
        replace_file(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def commit_account(root, data, expected):
    root = Path(root)
    path = root / "data/user_account.json"
    private = root / ".app_profile/account_backups"
    private.mkdir(parents=True, exist_ok=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _write_lock(private / "write.lock"):
        old = read_account(path)
        old_revision = revision(old)
        if old_revision != expected:
            raise ValueError("磁盘账号已由其他窗口更新。请重新打开客户端，再导入或抓取")
        if old != data:
            if old is not None:
                backup = private / (old_revision + ".json")
                if not backup.exists():
                    _atomic_write(backup, old)
            _atomic_write(path, data)
    return revision(data)
