"""Coordinate restarts of the packaged Windows desktop client."""
from contextlib import contextmanager
import logging
import os
from pathlib import Path
import subprocess
import sys


@contextmanager
def desktop_startup():
    if os.name != 'nt' or not getattr(sys,'frozen',False) or Path(sys.executable).name.lower() != 'fgo-maa.exe':
        yield
        return
    import msvcrt
    directory = Path(sys.executable).parent / '.app_profile'
    directory.mkdir(parents=True,exist_ok=True)
    with (directory/'desktop_start.lock').open('a+b') as handle:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:
            logging.info('另一个客户端正在启动。')
            raise SystemExit(0)
        try:
            helper = Path(__file__).with_name('desktop_instance.ps1')
            result = subprocess.run(
                ['powershell.exe','-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass',
                 '-File',str(helper),'-Mode','BeforeLaunch','-BackendPid',str(os.getpid()),
                 '-Executable',sys.executable],
                capture_output=True,creationflags=subprocess.CREATE_NO_WINDOW,timeout=50)
            if result.returncode == 23:
                logging.info('已有执行中的 FGO-MAA，继续使用原窗口。')
                raise SystemExit(0)
            if result.returncode:
                raise RuntimeError('旧客户端状态未核实，未启动第二个窗口：'
                                   +result.stderr.decode(errors='replace')[-900:])
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(),msvcrt.LK_UNLCK,1)
