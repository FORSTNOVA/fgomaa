"""Windows desktop entry point for FGOMAA and its account workers."""
import errno
import logging
import msvcrt
import os
import sys
import threading
from importlib.machinery import PathFinder
from pathlib import Path

if getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(sys.executable).parent))
    if PathFinder in sys.meta_path:
        sys.meta_path.remove(PathFinder)
        sys.meta_path.insert(0, PathFinder)

from src.core.path_helper import get_install_dir, get_resource_path


def _enable_high_dpi():
    """Declare Per-Monitor V2 DPI awareness before any WinForms/WebView2 window is created."""
    if sys.platform != "win32":
        return
    import ctypes
    try:
        user32 = ctypes.windll.user32
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext.restype = ctypes.c_bool
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def main():
    _enable_high_dpi()
    root = get_install_dir()
    profile = root / ".app_profile"
    profile.mkdir(exist_ok=True)
    if sys.argv[1:] == ["--account-worker"]:
        from src.server.account_worker import main as worker
        return worker()
    log_path = profile / "desktop.log"
    logging.basicConfig(filename=log_path, encoding="utf-8", level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    if sys.stdout is None or sys.stderr is None:
        output = log_path.open("a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = output
        if sys.stderr is None:
            sys.stderr = output

    with (profile / "desktop_window.lock").open("a+b") as handle:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            if error.errno != errno.EACCES:
                raise
            import ctypes
            user32 = ctypes.windll.user32
            from ctypes import wintypes
            user32.FindWindowW.restype = wintypes.HWND
            hwnd = user32.FindWindowW(None, "FGO MAA Assistant")
            if hwnd:
                user32.ShowWindow(wintypes.HWND(hwnd), 9)
                user32.SetForegroundWindow(wintypes.HWND(hwnd))
            return 0
        run_window(profile)
    return 0


def run_window(profile):
    from src.server.desktop_commands import DesktopSession, desktop_busy
    from src.server.web_server import state
    from src.strategy.quest_catalog import catalog_sync
    import clr
    from System import Action, Array, Boolean, Byte, Func, String
    folder = get_resource_path("runtime/desktop")
    with os.add_dll_directory(str(folder)):
        import ctypes
        loader = ctypes.WinDLL(str(folder / "WebView2Loader.dll"))
        for name in ("Microsoft.Web.WebView2.Core", "Microsoft.Web.WebView2.WinForms", "FgoDesktop"):
            clr.AddReference(str(folder / (name + ".dll")))
        from FgoDesktop import Reply, Window
        session = DesktopSession(profile / "desktop_selection.json")

        def dispatch(method, path, body):
            status, headers, content = session.request(method, path, bytes(body))
            if path == "/api/region":
                logging.info("桌面窗口已读取区服配置，状态码 %s", status)
            reply = Reply()
            reply.Status = status
            reply.Headers = "\r\n".join(f"{name}: {value}" for name, value in headers)
            reply.Body = content
            return reply

        stop = threading.Event()
        def refresh_catalog():
            while not stop.is_set():
                with state.task_lock:
                    if not state.is_running:
                        catalog_sync().start(log=lambda text: state.add_log(text, "info"))
                stop.wait(300)
        threading.Thread(target=refresh_catalog, daemon=True).start()
        try:
            Window.Run(str(get_resource_path("web")), str(profile / "desktop_view"),
                       Func[String,String,Array[Byte],Reply](dispatch),
                       Func[Boolean](desktop_busy), Action[String](logging.error))
        finally:
            stop.set()


if __name__ == "__main__":
    raise SystemExit(main())
