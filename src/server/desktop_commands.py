"""Desktop command transport. Requests and binary responses stay inside the process."""
import json
import logging
import os
from pathlib import Path
import re
import sys
from email.message import Message
from io import BytesIO
from threading import Lock, RLock
from urllib.parse import parse_qs, urlsplit

from src.core.atomic_io import replace_file
from src.core.interlude_pause import request_file
from src.server import web_server as backend
from src.server.accounts import read_json, write_json


class DesktopSession:
    def __init__(self, path):
        self.path = path
        self.lock = RLock()
        self.selection = read_json(path) if path.exists() else {"region": "CN", "account": ""}
        self.interlude = DesktopInterlude.from_process(path)

    def request(self, method, path, body):
        if not path.startswith("/api/") or method not in ("GET", "POST"):
            raise ValueError(f"未知桌面命令 {method} {path}")
        request = DesktopCommand(self, path, body)
        url = urlsplit(path)
        if self.interlude is not None and method == "GET" and url.path == "/api/logs":
            self.interlude.poll(request, parse_qs(url.query))
        elif url.path == "/api/exit":
            busy = desktop_busy()
            request._send_json({"success": not busy, "message": "请先停止运行中的任务或采集" if busy else "正在退出"}, 409 if busy else 200)
        elif method == "GET":
            request.do_GET()
        else:
            request.do_POST()
        return request.status, request.response_headers, request.wfile.getvalue()


def desktop_busy():
    with backend._account_states_lock:
        states = [backend.state, *backend._account_states.values()]
    if backend._jp_state is not None:
        states.append(backend._jp_state)
    return backend.accounts.any_busy() or any(
        st.is_running or st.capturer.is_listening or st.acquisition_mgr.status()["watching"]
        or st.acquisition_mgr.status()["syncing"] for st in states
    )


class DesktopCommand(backend.MAARequestHandler):
    def __init__(self, session, path, body):
        self.session = session
        with session.lock:
            self.selection = session.selection.copy()
        self.path = path
        self.headers = Message()
        self.headers["Content-Length"] = str(len(body))
        self.headers["Content-Type"] = "application/json"
        self.rfile = BytesIO(body)
        self.wfile = BytesIO()
        self.response_headers = []
        self.selection_changed = {}

    def _account_id(self):
        return self.selection["account"]

    def _region(self):
        return self.selection["region"]

    def trusted_account_action(self):
        return True

    def send_response(self, code):
        self.status = code

    def send_header(self, name, value):
        if name == "Set-Cookie":
            from http.cookies import SimpleCookie
            cookie = SimpleCookie(value)
            fields = {"fgomaa_region": "region", "fgomaa_account": "account"}
            for item in cookie.values():
                self.selection_changed[fields[item.key]] = item.value
        else:
            self.response_headers.append((name, value))

    def end_headers(self):
        if self.selection_changed:
            with self.session.lock:
                merged = {**self.session.selection, **self.selection_changed}
                write_json(self.session.path, merged)
                self.session.selection = merged


class DesktopInterlude:
    """One explicit GUI launch. A page acknowledges its own first task-log batch."""

    def __init__(self, account, name, serial, exclude_sieg):
        self.selection = {"account": account, "region": "CN"}
        self.name = name
        self.serial = serial
        self.exclude_sieg = exclude_sieg
        self.pending = True
        self.waiting_for_catalog = False
        self.run_id = None
        self.first_view = None
        self.first_cursor = None
        self.confirmed = False
        self.first_manual_row_cursor = None
        self.manual_offer = None
        self.manual_consumed = False
        self.active_command = None
        self.poll_lock = Lock()

    @classmethod
    def from_process(cls, path):
        args = sys.argv[1:]
        if args[:1] != ["--start-cn-interlude"]:
            return None
        exe = Path(sys.executable).resolve()
        if (not getattr(sys, "frozen", False) or exe.name.lower() != "fgo-maa.exe"
                or path.resolve() != exe.parent / ".app_profile" / "desktop_selection.json"
                or "FGOMAA_ACCOUNT_ROOT" in os.environ):
            raise ValueError("幕间启动参数仅适用于发布版桌面主窗口")
        if (len(args) not in (4, 5) or not re.fullmatch("[0-9a-f]{32}", args[1])
                or not args[2].strip() or not args[3].strip()
                or (len(args) == 5 and args[4] != "--exclude-lv1-sieg")):
            raise ValueError("用法：--start-cn-interlude <账号ID> <账号名> <设备序列号> [--exclude-lv1-sieg]")
        logging.info("GUI interlude armed pid=%d", os.getpid())
        return cls(args[1], args[2], args[3], len(args) == 5)

    def poll(self, request, query):
        view = query.get("view", [])
        with self.poll_lock:
            if self.pending and len(view) == 1:
                # Keep the selection fixed through acceptance of the normal run request.
                with request.session.lock:
                    try:
                        self.start(request.session)
                    except (OSError, ValueError, RuntimeError) as error:
                        self.pending = False
                        logging.error("GUI interlude rejected pid=%d: %s", os.getpid(), error)
                        _, selected, _ = request._resolve_state()
                        selected.add_log(f"桌面幕间任务未启动：{error}", "error")
            if self.active_command is not None:
                with request.session.lock:
                    self.active_command.pause_if_requested()
                    if request.selection == self.selection and request.session.selection == self.selection:
                        self.active_command.collect_manual_log()
            request.do_GET()
            if (self.run_id is None or len(view) != 1
                    or request.selection != self.selection or request.status != 200):
                return
            manual_pending = (self.first_manual_row_cursor is not None and not self.manual_consumed
                              and self.active_command.state.quest_report.get("run_id") == self.run_id)
            if self.confirmed and not manual_pending:
                return
            data = json.loads(request.wfile.getvalue())
            if manual_pending:
                end = data["next_cursor"]
                if self.manual_offer is None:
                    # The returned log slice ends at end (inclusive), even after ring rollover.
                    if end - len(data["logs"]) < self.first_manual_row_cursor <= end:
                        self.manual_offer = (view[0], end)
                        logging.info("GUI interlude manual offered pid=%d run=%s view=%r next_cursor=%d",
                                     os.getpid(), self.run_id, view[0], end)
                elif view[0] == self.manual_offer[0] and query.get("since") == [str(self.manual_offer[1])]:
                    self.manual_consumed = True
                    logging.info("GUI interlude manual consumed pid=%d run=%s view=%r since=%d",
                                 os.getpid(), self.run_id, view[0], self.manual_offer[1])
            if self.confirmed:
                return
            if self.first_cursor is None:
                if any(row["text"] == self.start_message for row in data["logs"]):
                    self.first_view = view[0]
                    self.first_cursor = data["next_cursor"]
                    logging.info("GUI interlude logs offered pid=%d run=%s next_cursor=%d",
                                 os.getpid(), self.run_id, self.first_cursor)
            elif view[0] == self.first_view and query.get("since") == [str(self.first_cursor)]:
                self.confirmed = True
                logging.info("GUI interlude logs consumed pid=%d run=%s since=%d",
                             os.getpid(), self.run_id, self.first_cursor)

    def start(self, session):
        if session.selection != self.selection:
            raise ValueError("已选区服或账号 ID 与启动参数不一致")
        account = self.selection["account"]
        profile = backend.accounts.get_profile(account)
        if (profile["id"], profile["region"], profile["name"]) != (account, "CN", self.name):
            raise ValueError("账号档案的 ID、区服或账号名与启动参数不一致")
        state = backend.account_state(account)
        if state.device_mgr.selected_serial != self.serial:
            raise ValueError("工作台已选设备与启动参数不一致")
        options = {"war_ids": [1003], "max_quests": None, "ap_budget": None,
                   "refill_apple": "none", "max_apples": 0}
        body = json.dumps({"device_serial": self.serial, "options": options}).encode()
        command = DesktopInterludeCommand(session, body, state, self)
        command.do_POST()
        result = json.loads(command.wfile.getvalue())
        if command.status == 409 and result.get("reason") == "catalog_sync":
            if not self.waiting_for_catalog:
                self.waiting_for_catalog = True
                logging.info("GUI interlude waiting for catalog pid=%d", os.getpid())
            return
        if command.status != 200 or not result["success"]:
            raise RuntimeError(result["message"])
        self.active_command = command
        self.pending = False

    @property
    def start_message(self):
        return f"桌面幕间任务已启动（{self.run_id}）"


class BoundDesktopCommand(DesktopCommand):
    def __init__(self, session, path, body, state):
        super().__init__(session, path, body)
        self.state = state

    def _resolve_state(self):
        return self.state.region, self.state, self.state.account_id


class DesktopInterludeCommand(BoundDesktopCommand):
    def __init__(self, session, body, state, startup):
        super().__init__(session, "/api/quests/first-clear/run", body, state)
        self.startup = startup
        self.paused = False
        self.manual_log_offset = 0
        self.manual_log_failed = False

    def collect_manual_log(self):
        """Called by a selected GUI poll under the session lock, including after a stop."""
        run = self.startup.run_id
        if self.manual_log_failed or run is None or self.state.quest_report.get("run_id") != run:
            return
        path = self.session.path.parent / "quest_runs" / run / "manual.log"
        try:
            if self.manual_log_offset == 0 and not path.exists():
                return  # The writer creates the file when takeover starts.
            with path.open("rb") as stream:
                if self.manual_log_offset > os.fstat(stream.fileno()).st_size:
                    raise ValueError("已读取的文件被截短")
                stream.seek(self.manual_log_offset)
                # The GUI's log ring holds 300 rows. Let other views and automation
                # publish between batches when opening an existing takeover log.
                for _ in range(100):
                    raw = stream.readline()
                    if not raw.endswith(b"\n"):
                        break
                    encoding = "utf-8-sig" if self.manual_log_offset == 0 else "utf-8"
                    line = raw.rstrip(b"\r\n").decode(encoding)
                    match = re.fullmatch(r"((?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]) (\S.*)", line)
                    if not match:
                        raise ValueError("需要 HH:MM:SS、空格及非空记录")
                    cursor = self.state.add_log("[人工接管] " + match[2], timestamp=match[1])
                    if self.manual_log_offset == 0:
                        self.startup.first_manual_row_cursor = cursor
                    self.manual_log_offset = stream.tell()
        except (ValueError, OSError) as error:
            self.manual_log_failed = True
            self.state.add_log(f"人工接管日志读取停止（{run}，字节 {self.manual_log_offset}）：{error}", "error")

    def pause_if_requested(self):
        """Caller holds the session lock shared with the worker's stage transitions."""
        if self.paused or not self.state.is_running or self.startup.run_id is None:
            return
        report = self.state.quest_report
        if report["status"] != "simulating" or report["run_id"] != self.startup.run_id:
            return
        marker = request_file(self.session.path.parent, report["run_id"])
        claimed = marker.with_suffix(".received")
        try:
            replace_file(marker, claimed)
        except FileNotFoundError:
            return
        with claimed.open("rb") as handle:
            matches = handle.read(33) == self.startup.run_id.encode("ascii")
        if (not matches or self.session.selection != self.startup.selection
                or self.state.device_mgr.selected_serial != self.startup.serial):
            logging.warning("GUI interlude pause rejected pid=%d run=%s: request or selection changed",
                            os.getpid(), self.startup.run_id)
            return
        stop = BoundDesktopCommand(self.session, "/api/stop", b"{}", self.state)
        stop.do_POST()
        result = json.loads(stop.wfile.getvalue())
        if stop.status != 200 or not result["success"]:
            raise RuntimeError(f"幕间模拟暂停请求失败：{result['message']}")
        self.paused = True
        logging.info("GUI interlude pause accepted pid=%d run=%s status=simulating",
                     os.getpid(), self.startup.run_id)

    def _quest_run_inputs(self, state):
        parser, publish = super()._quest_run_inputs(state)
        if self.startup.exclude_sieg and 503800 in parser.servants and parser.servants[503800].lv == 1:
            del parser.servants[503800]

        def update(report):
            with self.session.lock:
                if self.startup.run_id is None:
                    run = report["run_id"]
                    if not re.fullmatch("[0-9a-f]{32}", run):
                        raise ValueError("幕间运行目录 ID 无效")
                    self.startup.run_id = run
                    state.add_log(self.startup.start_message)
                publish(report)
                self.pause_if_requested()
                if self.paused and report["status"] in ("simulating", "navigating"):
                    raise RuntimeError("已在出击前的幕间模拟阶段请求停止")

        return parser, update
