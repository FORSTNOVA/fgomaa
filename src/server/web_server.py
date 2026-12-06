"""
FGO MAA Desktop Backend Server
提供轻量高效的 RESTful API 与静态文件服务，桥接前端客户端与核心业务模块。
"""

from __future__ import annotations
import sys
import base64
import subprocess
import copy
import json
import time
import io
import os
import threading
from pathlib import Path
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
from typing import List, Dict, Any, Optional

# 根目录加入 sys.path
root_dir = Path(__file__).resolve().parent.parent.parent
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))

from src.core.path_helper import get_resource_path, get_root_dir
from src.core.device_manager import DeviceManager
from src.core.controller import FGOController
from src.parser.account_store import read_account, revision, commit_account
from src.parser.capture_library import CaptureLibrary
from src.parser.chaldea_acquisition import decode_chaldea_source, list_chaldea_backup_users, prepare_import_payload
from src.parser.chaldea_parser import ChaldeaParser, ServantProfile
from src.parser.packet_capturer import FGOPacketCapturer
from src.solver.mission_solver import MasterMissionSolver, MissionRequirement
from src.strategy.battle_plans import BattlePlanManager
from src.strategy.auto_team_builder import AutoTeamBuilder, SERVANT_TACTICAL_DB
from src.strategy.laplace import LaplaceService
from src.strategy.screen_detector import ScreenDetector
from src.workflows.account_acquisition import AccountAcquisitionManager, scan_import_directory
from src.workflows.daily_runner import DailyRunner
from src.workflows.weekly_runner import WeeklyRunner


from src.server.accounts import accounts


class GlobalState:
    """全局运行时状态与日志队列"""
    def __init__(self, region="CN", account_root=None, account_id=""):
        self.acquisition_mgr = AccountAcquisitionManager()
        self.region = region
        self.account_id = account_id
        self.account_root = Path(account_root) if account_root is not None else (
            get_root_dir() if region == "CN" else get_root_dir() / ".app_profile/JP"
        )
        self.device_mgr = accounts.devices
        self.chaldea_parser = ChaldeaParser(region=region)
        self.solver = MasterMissionSolver()
        self.plan_mgr = BattlePlanManager()
        self.logs: List[Dict[str, str]] = []
        self.log_cursor = 0
        self.log_lock = threading.Lock()
        self.is_running = False
        self.task_lock = threading.Lock()
        self.quest_report = None
        self.battle_report = None
        self.manual_report = None
        self.active_manual_id = ''
        self.interactive_report = None
        self.active_interactive_id = ''
        self.cancel_event = threading.Event()
        self.last_heartbeat = time.time()
        self.latest_weekly_solution: Optional[Any] = None
        self._controller: Optional[FGOController] = None
        self._preview_lock = threading.Lock()
        self.capturer = FGOPacketCapturer(
            port=18889,
            log_callback=lambda msg: self.add_log(msg, "info"),
            on_account_captured=self.handle_captured_account,
            on_https_fallback=self.handle_https_fallback,
        )
        self._capture_target = {"region": self.region, "account_id": self.account_id, "account_name": ""}

        self._account_lock = threading.RLock()
        saved = read_account(self.account_root / "data/user_account.json")
        self._account_revision = revision(saved)
        if saved is not None:
            try:
                self.chaldea_parser.parse_data(json.loads(saved))
            except (ValueError, TypeError, KeyError) as exc:
                self.add_log(f"账号文件读取失败，原件已保留：{exc}", "error")

    def default_watch_dir(self) -> Path:
        return get_root_dir() / ".app_profile" / "chaldea_inbox" / self.region.lower()

    def import_account(self, raw_payload, *, captured=False):
        with self._account_lock:
            payload = ChaldeaParser._extract_raw_payload(raw_payload)
            if captured and not (isinstance(payload, dict) and payload.get("_full_roster") is True):
                return None
            if isinstance(payload, dict) and payload.get("_full_roster") is False:
                raise ValueError("这是增量响应，缺少完整从者表，当前账号已保留")
            for document in (raw_payload, payload):
                if isinstance(document, dict) and isinstance(document.get('region'), str) and document['region'].upper() != self.region:
                    raise ValueError("文件标注的区服与当前选择不一致")
            candidate = ChaldeaParser(region=self.region)
            candidate.parse_data(payload)
            if not candidate.servants and (captured or not candidate.craft_essences):
                return None
            old = self.chaldea_parser
            if old.servants and not candidate.servants:
                raise ValueError("文件只含礼装，不能替换已有从者档案")
            if old.quest_records_complete and not candidate.quest_records_complete:
                raise ValueError("缺少完整任务表，未替换现有完整快照")
            if old.snapshot_time and candidate.snapshot_time < old.snapshot_time:
                raise ValueError("快照服务器时间更早或缺失，未覆盖现有账号")
            self.save_current_servants(candidate)
            return candidate

    def handle_captured_account(self, raw_payload):
        payload = ChaldeaParser._extract_raw_payload(raw_payload)
        if not (isinstance(payload, dict) and payload.get("_full_roster") is True):
            return 0, 0
        target = getattr(self, "_capture_target", None) or {
            "region": self.region,
            "account_id": self.account_id,
            "account_name": "",
        }
        target_region = target.get("region") if target.get("region") in ("CN", "JP") else self.region
        target_account_id = (target.get("account_id") or "").strip()
        target_account_name = (target.get("account_name") or "").strip()
        source_url = getattr(self.capturer, "last_capture_url", "") or ""
        meta = capture_library.save_capture(
            raw_payload,
            region=target_region,
            account_id=target_account_id,
            account_name=target_account_name,
            source_url=source_url,
        )
        if target_account_id:
            counts = accounts.action({"action": "import", "id": target_account_id, "account": raw_payload})
            with _account_states_lock:
                st = _account_states.get(target_account_id)
                if st is not None:
                    st.reload_account()
            self.add_log(
                f"[账号快照] 已保存抓包文件 {meta['name']}，并导入「{target_account_name or target_account_id}」"
                f"（{target_region} · 从者 {counts['servants']} / 礼装 {counts['craft_essences']}）。",
                "success",
            )
            return counts["servants"], counts["craft_essences"]

        dest_state = self if (target_region == self.region and not self.account_id) else region_state(target_region)
        candidate = dest_state.import_account(raw_payload, captured=True)
        if candidate is None:
            return meta["servants"], meta["craft_essences"]
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(candidate.snapshot_time)) if candidate.snapshot_time else "未提供"
        self.add_log(
            f"[账号快照] 已保存抓包文件 {meta['name']} 并同步至 {target_region} 默认档案，服务器时间 {stamp}，任务记录 {len(candidate.quest_records)} 条。",
            "success",
        )
        return len(candidate.servants), len(candidate.craft_essences)

    def handle_https_fallback(self, host: str) -> None:
        """当捕获到 :443 HTTPS 加密游戏连接时，自动联动实机画面 OCR 扫描同步从者与概念礼装"""
        time.sleep(1.2)
        try:
            found_svts, found_ces = self.scan_screen_servants_and_ces()
            svt_total = len(self.chaldea_parser.servants)
            ce_total = len(self.chaldea_parser.craft_essences)
            self.capturer.captured_servants_count = svt_total
            self.capturer.captured_ces_count = ce_total
            self.capturer.last_capture_time = time.strftime("%H:%M:%S")
            self.add_log(
                f"√ [抓包&实机联动完成] 已捕获 {host}:443 通信并同步账户数据："
                f"当前已就绪 {svt_total} 骑从者 + {ce_total} 张概念礼装"
                + (f" (新识别: {', '.join(found_svts + found_ces)})" if (found_svts or found_ces) else "")
                + "！已将概念礼装纳入智能配队计算。",
                "success"
            )
        except Exception as e:
            self.add_log(f"[抓包联动提示] 实机辅助扫描跳过: {e}", "warn")

    def scan_screen_servants_and_ces(self) -> Tuple[List[str], List[str]]:
        """对当前实机画面执行 OCR，同时识别并入库从者与概念礼装"""
        ctrl = self.controller
        img = ctrl.screencap(force_fresh=True, require_capture=True)
        ocr_res = ScreenDetector.run_ocr(img)
        all_text = " ".join(item[1] for item in ocr_res)

        with self._account_lock:
            return self._merge_screen_observation(all_text)

    def _merge_screen_observation(self, all_text):
        candidate = copy.deepcopy(self.chaldea_parser)
        aliases = {
            "杀狐": 604200, "高扬斯卡娅": 604200, "光之高扬斯卡娅": 604200,
            "c呆": 504500, "术呆": 504500, "阿尔托莉雅·caster": 504500, "阿尔托莉雅caster": 504500, "阿尔托莉雅·卡斯特": 504500,
            "奥伯龙": 2800100, "水cba": 901400, "斯卡蒂": 901400,
            "摩根": 704000, "狂娜": 703300, "阿周那": 703300,
            "伊吹童子": 704300, "哈贝特洛特": 404200, "达·芬奇": 403500, "达芬奇": 403500,
            "千子村正": 104900, "村正": 104900, "吉尔伽美什": 200200, "伊什塔尔": 202000,
            "妖精骑士兰斯洛特": 304800, "美露莘": 304800, "太空伊什塔尔": 1100900, "仇凛": 1100900,
            "库库尔坎": 2501100, "爱尔奎特": 2300500, "芦屋道满": 1001000, "暗狐": 2500900,
            "诸葛孔明": 501900, "孔明": 501900, "司马懿": 403200, "莱妮丝": 403200, "梅林": 500800, "阿瓦隆女士": 2800300,
        }
        found_svts: List[str] = []
        for kw, sid in aliases.items():
            if kw in all_text.lower():
                meta = SERVANT_TACTICAL_DB.get(sid)
                name = meta.name if meta else candidate._resolve_name(sid)
                if sid not in candidate.servants:
                    prof = ServantProfile(
                        svt_id=sid, name=name, lv=90, np_lv=2,
                        skill_lv1=10, skill_lv2=10, skill_lv3=10,
                        append_skill_lv1=0, append_skill_lv2=10, append_skill_lv3=0
                    )
                    candidate._upsert_servant(prof)
                if name not in found_svts:
                    found_svts.append(name)

        for sid_str, sname in candidate.id_to_name.items():
            clean_sname = sname.split("(")[0]
            if len(clean_sname) >= 2 and clean_sname in all_text:
                sid = int(sid_str)
                if sid not in candidate.servants:
                    prof = ServantProfile(
                        svt_id=sid, name=sname, lv=90, np_lv=2,
                        skill_lv1=10, skill_lv2=10, skill_lv3=10,
                        append_skill_lv1=0, append_skill_lv2=10, append_skill_lv3=0
                    )
                    candidate._upsert_servant(prof)
                if sname not in found_svts:
                    found_svts.append(sname)

        # 同时通过 OCR 识别画面中的概念礼装名称与词条 (初始NP / NP回收 / 色卡性能提升)
        found_ces = candidate.parse_ce_from_ocr_text(all_text)
        if found_svts or found_ces:
            self.save_current_servants(candidate)
        return found_svts, found_ces

    def reload_account(self):
        with self._account_lock:
            saved = read_account(self.account_root / "data/user_account.json")
            rev = revision(saved)
            if rev == self._account_revision:
                return
            self._account_revision = rev
            candidate = ChaldeaParser(region=self.region)
            if saved is not None:
                candidate.parse_data(json.loads(saved))
            self.chaldea_parser = candidate

    def save_current_servants(self, candidate):
        data = json.dumps(candidate.export_data(), ensure_ascii=False, indent=2).encode("utf-8")
        new_revision = commit_account(getattr(self, "account_root", get_root_dir()), data, self._account_revision)
        self._account_revision = new_revision
        self.chaldea_parser = candidate

    @property
    def controller(self) -> Optional[FGOController]:
        device = self.device_mgr.select_device()
        if (self._controller is None or self._controller.device_serial != device.serial
                or self._controller.adb_path != self.device_mgr.adb_path):
            self._controller = FGOController(device_serial=device.serial, adb_path=self.device_mgr.adb_path,
                                             log_callback=self.add_log)
        return self._controller

    def capture_preview(self):
        with self._preview_lock:
            return self.controller.screencap(require_capture=True)

    def add_log(self, text: str, level: str = "info", *, timestamp: str | None = None):
        if timestamp is None:
            timestamp = time.strftime("%H:%M:%S")
        with self.log_lock:
            self.logs.append({
                "time": timestamp,
                "text": text,
                "level": level
            })
            self.log_cursor += 1
            if len(self.logs) > 300:
                self.logs.pop(0)
            return self.log_cursor

    def get_logs_since(self, cursor: int) -> tuple[List[Dict[str, str]], int]:
        with self.log_lock:
            oldest = self.log_cursor - len(self.logs)
            if cursor > self.log_cursor:
                cursor = oldest
            return self.logs[max(0, cursor - oldest):], self.log_cursor


state = GlobalState()
capture_library = CaptureLibrary(get_root_dir() / ".app_profile" / "captured_jsons")
_jp_state = None
_region_lock = threading.Lock()
_account_states: Dict[str, GlobalState] = {}
_account_states_lock = threading.Lock()


def region_state(region):
    global _jp_state
    if region == 'CN':
        return state
    with _region_lock:
        if _jp_state is None:
            _jp_state = GlobalState('JP')
        return _jp_state


def account_state(account_id: str) -> GlobalState:
    profile = accounts.get_profile(account_id)
    with _account_states_lock:
        st = _account_states.get(account_id)
        if st is None or st.region != profile["region"]:
            st = GlobalState(
                region=profile["region"],
                account_root=accounts.folder(account_id),
                account_id=account_id,
            )
            _account_states[account_id] = st
        else:
            st.reload_account()
        return st


CHALDEA_POST_ROUTES = {
    "/api/chaldea/import", "/api/chaldea/inspect", "/api/chaldea/acquire/device",
    "/api/chaldea/acquire/scan", "/api/chaldea/acquire/watch/start", "/api/chaldea/acquire/watch/stop",
}


def acquisition_status(state):
    return {"success": True, "default_watch_dir": str(state.default_watch_dir()), **state.acquisition_mgr.status()}


def import_counts(profile):
    return dict(total=len(profile.servants), ce_total=len(profile.craft_essences),
                mystic_code_total=len(profile.mystic_codes))


def upload_source(body):
    if "account_data_b64" in body:
        encoded = body["account_data_b64"]
        if "account_data" in body or not isinstance(encoded, str):
            raise ValueError("请单独提交 Base64 文件文本")
        return base64.b64decode(encoded, validate=True)
    return body.get("account_data", body)  # Existing clients can post a raw account document.


def import_directory(body, state):
    directory = body.get("watch_dir", "")
    if not isinstance(directory, str):
        raise ValueError("导入目录必须是路径字符串")
    default_dir = state.default_watch_dir()
    path = Path(directory.strip()) if directory.strip() else default_dir
    if path == default_dir:
        path.mkdir(parents=True, exist_ok=True)
    return path


class MAARequestHandler(BaseHTTPRequestHandler):
    """请求处理器"""

    def _quest_run_inputs(self, state):
        def publish(report):
            state.quest_report = report
        return copy.deepcopy(state.chaldea_parser), publish

    def log_message(self, format: str, *args: Any):
        """覆盖默认实现，防止在 PyInstaller --noconsole 模式下因 sys.stderr 为 None 崩溃"""
        pass

    def _send_json(self, data: Any, status: int = 200):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        if getattr(self, 'region_cookie', None):
            self.send_header("Set-Cookie", f"fgomaa_region={self.region_cookie}; Path=/; SameSite=Strict; Max-Age=31536000; HttpOnly")
            self.region_cookie = None
        if getattr(self, 'account_cookie', None) is not None:
            val = self.account_cookie
            if val:
                self.send_header("Set-Cookie", f"fgomaa_account={val}; Path=/; SameSite=Strict; Max-Age=31536000; HttpOnly")
            else:
                self.send_header("Set-Cookie", "fgomaa_account=; Path=/; SameSite=Strict; Max-Age=0; HttpOnly")
            self.account_cookie = None
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if urlparse(self.path).path != "/api/accounts":
            self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(self, content: bytes, content_type: str):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(content)

    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def _region(self):
        from http.cookies import SimpleCookie
        cookies = SimpleCookie()
        cookies.load(getattr(self, "headers", {}).get("Cookie", ""))
        chosen = cookies.get("fgomaa_region")
        return "JP" if chosen and chosen.value == "JP" else "CN"

    def _account_id(self):
        from http.cookies import SimpleCookie
        cookies = SimpleCookie()
        cookies.load(getattr(self, "headers", {}).get("Cookie", ""))
        chosen = cookies.get("fgomaa_account")
        return chosen.value.strip() if chosen and chosen.value else ""

    def _resolve_state(self):
        aid = self._account_id()
        if aid:
            try:
                st = account_state(aid)
                return st.region, st, aid
            except ValueError:
                pass
        region = self._region()
        st = region_state(region)
        return region, st, getattr(st, "account_id", "")

    def do_GET(self):
        region, state, active_account_id = self._resolve_state()
        url = urlparse(self.path)
        path = url.path

        if path == "/api/accounts":
            state.last_heartbeat = time.time()
            region_state("CN").last_heartbeat = state.last_heartbeat
            self._send_json({"accounts": accounts.snapshot(), "active_account_id": active_account_id})
            return
        if path == "/api/chaldea/acquire/status":
            self._send_json(acquisition_status(state))
            return
        if path == "/api/region":
            account_name = ""
            if active_account_id:
                try:
                    account_name = accounts.get_profile(active_account_id).get("name", "")
                except ValueError:
                    account_name = ""
            self._send_json({
                "success": True,
                "region": region,
                "account_id": active_account_id,
                "account_name": account_name,
            })
            return
        # 0. 健康检查与心跳路由
        if path == "/api/ping":
            self._send_json({"status": "ok", "time": time.time()})
            return

        if path == "/api/heartbeat":
            state.last_heartbeat = time.time()
            region_state("CN").last_heartbeat = state.last_heartbeat
            self._send_json({"status": "alive", "time": state.last_heartbeat})
            return

        if path == "/api/stop":
            state.cancel_event.set()
            state.add_log("=== 用户已下发【终止运行】指令，正在停止所有自动化操作 ===", "warn")
            self._send_json({"success": True, "message": "已成功下发终止指令"})
            return

        if path == '/api/battle-asset':
            from src.server.battle_assets import cached_image
            try:
                content = cached_image(parse_qs(url.query).get('url', [''])[0])
                self._send_bytes(content, 'image/png')
            except Exception:
                self._send_json({'success': False, 'message': '素材暂不可用'}, 404)
            return

        if path.startswith('/api/interactive/'):
            from src.server.interactive_api import handle
            handle(self,state,path)
            return

        if path.startswith('/api/manual/'):
            from src.server.manual_api import handle_get
            handle_get(self,state,path,url)
            return

        if path == "/api/battle/catalog":
            from src.workflows.battle_runner import simulation_catalog
            if region == "JP":
                from src.strategy.quest_catalog import catalog_sync
                catalog_sync("JP").start(log=state.add_log)
            self._send_json({"success": True, "quests": simulation_catalog(state.chaldea_parser)})
            return

        if path == "/api/battle/status":
            self._send_json({"success": True, "report": getattr(state, 'battle_report', None)})
            return

        if path == "/api/quests/catalog":
            from src.workflows.quest_runner import quest_catalog
            from src.strategy.quest_catalog import catalog_sync
            self._send_json({"success": True, "quests": quest_catalog(state.chaldea_parser), "sync":catalog_sync(region).status()})
            return

        if path == "/api/quests/first-clear/catalog":
            from src.workflows.first_clear_runner import FirstClearOptions,FirstClearLedger,first_clear_catalog
            try:
                params=parse_qs(urlparse(self.path).query)
                serial=params.get('device_serial',[''])[0]
                wars=[int(v) for v in params.get('war_id',[]) if v]
                options=FirstClearOptions(war_ids=wars)
                if options.war_ids in ([1001], [1003]):
                    self._send_json({'success':True, 'quests':[], 'candidate_count':None, 'screen_driven':True})
                    return
                ledger=FirstClearLedger(state.chaldea_parser,serial)
                rows=first_clear_catalog(state.chaldea_parser,options,ledger)
                self._send_json({'success':True,'quests':rows,'candidate_count':sum(r['supported'] for r in rows)})
            except (ValueError,TypeError) as exc:
                self._send_json({'success':False,'message':str(exc)},400)
            return

        if path == "/api/event/quests":
            from src.strategy.quest_catalog import quest_bindings
            entries = sorted((q for q in quest_bindings("JP").values() if q["event_id"] == 80639),key=lambda q:q["id"])
            rows = [dict(key=f"atlas_jp_{q['id']}@phase={phase}", name=q["name"], phase=phase)
                    for q in entries if 94164000<=q["id"]<=94164012 or 94164100<=q["id"]<=94164108 or 94164600<=q["id"]<=94164606
                    for phase in q["phases"]]
            self._send_json({"quests":rows})
            return

        if path == "/api/accounts/task-log":
            if not active_account_id:
                self._send_json({"message":"请先选择账号档案"},400)
                return
            query = parse_qs(url.query)
            try:
                offset = int(query.get("offset",["0"])[0])
                if offset < 0:
                    raise ValueError("日志位置无效")
                data = accounts.task_log(active_account_id,query.get("run",[""])[0],offset)
            except (ValueError,OSError) as error:
                self._send_json({"message":str(error)},400)
                return
            self._send_json(data)
            return

        if path == "/api/quests/sync/status":
            from src.strategy.quest_catalog import catalog_sync
            self._send_json({"success":True, **catalog_sync(region).status()})
            return

        if path == "/api/quests/status":
            self._send_json({"success": True, "report": state.quest_report})
            return

        # 2. 设备状态查询
        if path == "/api/devices":
            devs = state.device_mgr.get_available_devices()
            res = [{
                "serial": d.serial,
                "model": d.model,
                "resolution": d.resolution,
                "state": d.state,
                "is_emulator": d.is_emulator
            } for d in devs]
            self._send_json({"success": True, "devices": res, "selected_serial": state.device_mgr.selected_serial})
            return

        # 3. 实时截屏视讯流
        if path == "/api/ocr/status":
            try:
                engine = ScreenDetector.get_ocr()
                preview = state.capture_preview()
                started = time.perf_counter()
                rows = ScreenDetector.run_ocr(preview)
                self._send_json({"providers": {
                    "det": engine.text_detector.infer.session.get_providers(),
                    "cls": engine.text_cls.infer.session.get_providers(),
                    "rec": engine.text_recognizer.session.session.get_providers()},
                    "text_regions": len(rows), "elapsed_ms": round((time.perf_counter()-started)*1000)})
            except (RuntimeError, OSError, ValueError, ImportError, AttributeError) as error:
                import logging
                logging.exception('OCR 运行状态检查失败')
                self._send_json({'error': str(error)}, 503)
            return
        if path == "/api/screen":
            try:
                img = state.capture_preview()
                buf = io.BytesIO()
                # 压缩为 JPEG 提高实时传输效率
                img.convert("RGB").save(buf, format="JPEG", quality=75)
                self._send_bytes(buf.getvalue(), "image/jpeg")
            except Exception as e:
                self._send_json({"success": False, "error": str(e)}, 503)
            return

        # 4. 迦勒底从者与概念礼装库摘要
        if path == "/api/chaldea":
            total = len(state.chaldea_parser.servants)
            ce_total = len(state.chaldea_parser.craft_essences)
            max_skills = sum(1 for s in state.chaldea_parser.servants.values() if s.is_all_skills_max())
            max_append2 = sum(1 for s in state.chaldea_parser.servants.values() if s.has_max_append_np())
            supports = state.chaldea_parser.get_core_supports()

            support_list = []
            for nick, prof in supports.items():
                if prof:
                    support_list.append({
                        "nick": nick,
                        "name": prof.name,
                        "lv": prof.lv,
                        "np_lv": prof.np_lv,
                        "skills": prof.skills,
                        "append_np": prof.get_append_np_charge(),
                        "is_max": prof.is_all_skills_max(),
                        "has_max_append": prof.has_max_append_np()
                    })
                else:
                    support_list.append({"nick": nick, "name": "未持有", "owned": False})

            sorted_ces = sorted(
                state.chaldea_parser.craft_essences.values(),
                key=lambda c: (c.initial_np, c.np_gain_rate, c.card_buff_rate, c.np_damage_up, 1 if c.drop_bonus else 0, c.lv),
                reverse=True
            )
            ce_list = [
                {
                    "ce_id": ce.ce_id,
                    "name": ce.name,
                    "lv": ce.lv,
                    "is_mlb": ce.is_mlb,
                    "initial_np": ce.initial_np,
                    "np_gain_rate": ce.np_gain_rate,
                    "np_damage_up": ce.np_damage_up,
                    "card_buff_color": ce.card_buff_color,
                    "card_buff_rate": ce.card_buff_rate,
                    "effect_summary": ce.effect_summary(),
                }
                for ce in sorted_ces
            ]

            self._send_json({
                "success": True,
                "total": total,
                "ce_total": ce_total,
                "snapshot_time": state.chaldea_parser.snapshot_time,
                "quest_record_count": len(state.chaldea_parser.quest_records),
                "max_skills": max_skills,
                "max_append2": max_append2,
                "supports": support_list,
                "craft_essences": ce_list,
            })
            return

        # 5. 3T 战斗预设列表
        if path == "/api/teams":
            teams_res = []
            for tid, t in state.plan_mgr.teams.items():
                teams_res.append({
                    "id": t.id,
                    "name": t.name,
                    "match_servants": t.match_servants,
                    "required_min_np_charge": t.required_min_np_charge,
                    "turns_count": len(t.turns)
                })
            self._send_json({"success": True, "teams": teams_res})
            return

        # 5.5 智能自配队决策接口 (根据账户 JSON 与目标关卡敌人信息动态生成配队)
        if path == "/api/auto_team":
            query = parse_qs(url.query)
            quest = query.get("quest", ["daily_qp_extreme"])[0]
            builder = AutoTeamBuilder(state.chaldea_parser)
            rec = builder.recommend_for_quest(quest)
            LaplaceService().validate(rec, state.chaldea_parser)
            self._send_json({
                "success": True,
                "recommendation": rec.model_dump()
            })
            return

        if path == "/api/laplace/status":
            self._send_json({"success": True, **LaplaceService().status()})
            return

        # 5.6 抓包监听状态查询接口
        if path == "/api/capture/status":
            self._send_json({
                "success": True,
                "target": getattr(state, "_capture_target", {"region": region, "account_id": active_account_id, "account_name": ""}),
                **state.capturer.status()
            })
            return

        # 5.7 抓包 JSON 文件管理接口
        if path == "/api/captures":
            query = parse_qs(url.query)
            filter_region = query.get("region", [""])[0].strip().upper() or None
            if filter_region not in (None, "CN", "JP"):
                self._send_json({"success": False, "message": "区服筛选参数无效"}, 400)
                return
            filter_account = query.get("account_id", ["__ALL__"])[0]
            self._send_json({
                "success": True,
                "captures": capture_library.list_captures(region=filter_region, account_id=filter_account),
            })
            return

        if path == "/api/captures/download":
            cid = parse_qs(url.query).get("id", [""])[0]
            try:
                meta, raw_bytes = capture_library.get_capture(cid)
            except (ValueError, FileNotFoundError) as exc:
                self._send_json({"success": False, "message": str(exc)}, 404)
                return
            safe_name = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in str(meta.get("name") or cid))
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Disposition", f'attachment; filename="{safe_name}.json"')
            self.send_header("Content-Length", str(len(raw_bytes)))
            self.end_headers()
            self.wfile.write(raw_bytes)
            return

        # 6. 增量日志流
        if path == "/api/logs":
            query = parse_qs(url.query)
            try:
                since = max(0, int(query.get("since", [0])[0]))
            except ValueError:
                self._send_json({"success": False, "message": "日志游标无效"}, 400)
                return
            logs, next_cursor = state.get_logs_since(since)
            self._send_json({"success": True, "logs": logs, "next_cursor": next_cursor,
                             "is_running": state.is_running, "background_tasks": accounts.running_tasks()})
            return

        self._send_json({"error": "Not Found"}, 404)

    def _chaldea_post(self, path, body, state):
        region = state.region
        manager = state.acquisition_mgr
        user_index = body.get("user_index")
        if path in ("/api/chaldea/import", "/api/chaldea/inspect"):
            if "response_text" in body:
                if (path != "/api/chaldea/import" or region != "JP"
                        or "account_data" in body or "account_data_b64" in body):
                    raise ValueError("请选择日服并单独提交登录响应正文")
                from src.workflows.jp_chaldea_import import import_response_text
                candidate = import_response_text(body["response_text"], state)
                summary = dict(source_type="toplogin", has_full_roster=True, server_time=candidate.snapshot_time)
            else:
                if path.endswith("/inspect") and not {"account_data", "account_data_b64"}.intersection(body):
                    raise ValueError("缺少待识别的账号数据")
                document = decode_chaldea_source(upload_source(body))
                try:
                    prepared, summary = prepare_import_payload(document, target_region=region, user_index=user_index)
                except ValueError as exc:
                    if path.endswith("/inspect"):
                        self._send_json(dict(success=False, message=str(exc),
                                             backup_users=list_chaldea_backup_users(document)), 400)
                        return
                    raise
                if path.endswith("/inspect"):
                    self._send_json(dict(success=True, summary=summary, backup_users=summary.get("backup_users", [])))
                    return
                candidate = state.import_account(prepared)
            if candidate is None:
                raise ValueError("未解析到有效账号数据，已保留当前账号")
            counts = import_counts(candidate)
            message = f"成功导入 {counts['total']} 名从者 + {counts['ce_total']} 张概念礼装！"
            state.add_log(message, "success")
            try:
                rec = AutoTeamBuilder(candidate).recommend_for_quest("daily_qp_extreme").model_dump() if region == "CN" else None
            except Exception as exc:
                state.add_log(f"账号已保存，配队建议生成失败：{exc}", "warn")
                rec = None
            self._send_json(dict(success=True, **counts, message=message, recommendation=rec, summary=summary))
            return

        if path.endswith("/device"):
            if not state.device_mgr.adb_path or not state.device_mgr.selected_serial:
                self._send_json(dict(success=False, message="请配置 ADB 并选择目标设备"), 503)
                return
            try:
                device = state.device_mgr.select_device()
            except (ValueError, RuntimeError) as exc:
                self._send_json(dict(success=False, message=str(exc)), 503)
                return
            remote = body.get("remote_file")
            if remote is not None and not isinstance(remote, str):
                raise ValueError("设备文件路径必须为字符串")
            res = manager.run_device_sync(str(state.device_mgr.adb_path), device.serial, state.import_account,
                                          region=region, remote_file=remote, user_index=user_index)
            message = f"已从 {device.serial} 同步 {res['source']}"
            state.add_log(message, "success")
            self._send_json(dict(success=True, source=res["source"], summary=res["summary"],
                                 **import_counts(res["profile"]), message=message))
            return

        if path.endswith("/scan"):
            res = scan_import_directory(import_directory(body, state), state.import_account,
                                        region=region, user_index=user_index)
            profile = res["profile"] if res["imported"] else state.chaldea_parser
            message = f"已导入 {res['file']}" if res["imported"] else "未找到可导入的文件"
            self._send_json(dict(success=True, imported=res["imported"], file=res.get("file"),
                                 summary=res.get("summary"), errors=res.get("errors", []),
                                 **import_counts(profile), message=message))
            return

        if path.endswith("/watch/start"):
            def import_watched(payload):
                profile = state.import_account(payload)
                if profile is not None:
                    state.add_log(f"目录监控已导入 {region} 账号，共 {len(profile.servants)} 名从者", "success")
                return profile

            interval = body.get("interval_sec", 3.0)
            if type(interval) not in (int, float):
                raise ValueError("扫描间隔必须为有限正数")
            manager.start_watch(import_directory(body, state), import_watched, region, interval)
        else:
            manager.stop_watch()
        self._send_json(acquisition_status(state))

    def trusted_account_action(self):
        return (self.headers.get("Origin") == "http://"+self.headers.get("Host","")
                and self.headers.get_content_type() == "application/json")

    def do_POST(self):
        region, state, active_account_id = self._resolve_state()
        url = urlparse(self.path)
        path = url.path

        content_length = int(self.headers.get("Content-Length", 0))
        post_data = self.rfile.read(content_length) if content_length > 0 else b"{}"
        try:
            body = json.loads(post_data.decode("utf-8")) if post_data else {}
        except ValueError as exc:
            self._send_json({"success": False, "message": f"请求 JSON 无效：{exc}"}, 400)
            return

        if path == "/api/accounts/select":
            chosen_id = body.get("id", "") if isinstance(body, dict) else ""
            if not chosen_id:
                self.account_cookie = ""
                self._send_json({"success": True, "account_id": "", "region": self._region(), "account_name": ""})
                return
            try:
                profile = accounts.get_profile(chosen_id)
            except ValueError as error:
                self._send_json({"success": False, "message": str(error)}, 400)
                return
            self.account_cookie = chosen_id
            self.region_cookie = profile["region"]
            self._send_json({
                "success": True,
                "account_id": chosen_id,
                "region": profile["region"],
                "account_name": profile["name"],
            })
            return

        if path == "/api/accounts":
            # Only the local desktop page may create or control account workers.
            if not self.trusted_account_action():
                self._send_json({"message":"账号操作仅限本机桌面页面"},403)
                return
            try:
                key = accounts.action(body)
            except (ValueError, KeyError, TypeError, OSError, RuntimeError) as error:
                self._send_json({"message":str(error)},400)
                return
            op = body.get("action")
            if op == "delete":
                with _account_states_lock:
                    _account_states.pop(body.get("id"), None)
                if body.get("id") == active_account_id:
                    self.account_cookie = ""
            elif op in ("acquire", "import"):
                with _account_states_lock:
                    st = _account_states.get(body.get("id"))
                    if st is not None:
                        st.reload_account()
            if op in ("acquire", "import"):
                self._send_json({"success": True, "id": body["id"], "counts": key})
            else:
                self._send_json({"success": True, "id": key})
            return
        if path == "/api/region":
            chosen = body.get("region") if isinstance(body, dict) else None
            if chosen not in ("CN", "JP"):
                self._send_json({"success": False, "message": "请选择国服或日服"}, 400)
                return
            with state.task_lock:
                acq = state.acquisition_mgr.status()
                if state.is_running or state.capturer.is_listening or acq["watching"] or acq["syncing"]:
                    self._send_json({"success": False, "message": "请在任务、抓包和目录监控结束后切换区服"}, 409)
                    return
                self.region_cookie = chosen
                if active_account_id and region != chosen:
                    self.account_cookie = ""
                self._send_json({"success": True, "region": chosen})
            return
        if path == "/api/devices/select":
            serial = body.get("device_serial") if isinstance(body, dict) else None
            with state.task_lock:
                if state.is_running or state.capturer.is_listening:
                    self._send_json({"success": False, "message": "请在任务和抓包结束后切换设备"}, 409)
                    return
                try:
                    if not isinstance(serial, str) or not serial:
                        raise ValueError("请选择目标设备")
                    available = state.device_mgr.get_available_devices(auto_connect=False)
                    if not any(device.serial == serial for device in available):
                        raise ValueError("所选设备当前不可用，请刷新设备列表")
                    device = state.device_mgr.select_device(serial, require_explicit=True)
                except (ValueError, RuntimeError, OSError) as exc:
                    self._send_json({"success": False, "message": str(exc)}, 400)
                    return
            self._send_json({"success": True, "selected_serial": device.serial})
            return

        if path.startswith('/api/interactive/'):
            from src.server.interactive_api import handle
            handle(self,state,path,body)
            return

        if path.startswith('/api/manual/'):
            from src.server.manual_api import handle_post
            handle_post(self,state,path,body)
            return

        if path == "/api/quests/sync":
            if not isinstance(body, dict) or type(body.get("force", False)) is not bool:
                self._send_json({"success":False,"message":"刷新参数无效"},400)
                return
            from src.strategy.quest_catalog import catalog_sync
            with state.task_lock:
                if state.is_running:
                    self._send_json({"success":False,"message":"请等待自动作战结束后再刷新关卡库"},409)
                    return
                started = catalog_sync(region).start(force=body.get("force",False),log=lambda text:state.add_log(text,"info"))
            self._send_json({"success":True,"started":started, **catalog_sync(region).status()})
            return

        if path == "/api/battle/start":
            from src.workflows.battle_runner import BattleRunner, resolve_battle_request
            try:
                request, _ = resolve_battle_request(body, state.chaldea_parser)
            except (ValueError, TypeError) as exc:
                self._send_json({"success": False, "message": str(exc)}, 400)
                return
            with state.task_lock:
                from src.strategy.quest_catalog import catalog_sync
                if state.is_running or (region == "CN" and catalog_sync(region).running):
                    self._send_json({"success": False, "message": "已有任务或关卡库刷新正在运行"}, 409)
                    return
                import copy
                account = copy.deepcopy(state.chaldea_parser)
                state.is_running = True
                state.cancel_event.clear()
            state.battle_report = {"mode":"battle_lab", "status":"starting", "preview_only":not request.auto_battle, "stations":[]}
            def battle_worker():
                try:
                    def update(report):
                        state.battle_report = report
                    report = BattleRunner(account, state.device_mgr,
                        log_callback=lambda msg:state.add_log(msg, "info")).run(
                            request, cancel_event=state.cancel_event, on_progress=update)
                    state.add_log("关卡模拟与作战：" + report.status + ("：" + report.error if report.error else ""),
                                  "success" if report.success else "error")
                except Exception as exc:
                    state.battle_report = {"mode":"battle_lab", "status":"failed", "error":str(exc), "stations":[]}
                    state.add_log("关卡模拟与作战异常：" + str(exc), "error")
                finally:
                    state.is_running = False
            threading.Thread(target=battle_worker, daemon=True).start()
            self._send_json({"success": True, "message": "已开始模拟，通过后自动跳转战斗" if request.auto_battle else "已开始关卡模拟"})
            return

        if path in ("/api/quests/preview", "/api/quests/run", "/api/quests/first-clear/run"):
            from src.workflows.quest_runner import QuestRunner, resolve_queue
            from src.workflows.first_clear_runner import FirstClearRunner,FirstClearOptions
            first_clear=path=="/api/quests/first-clear/run"
            try:
                if not isinstance(body, dict) or not isinstance(body.get("device_serial", ""), str):
                    raise ValueError("请求格式无效")
                if first_clear:
                    if set(body)-{'device_serial','options'} or not body.get('device_serial'):
                        raise ValueError('请选择目标设备并提交有效首通设置')
                    options=FirstClearOptions.model_validate(body.get('options',{}))
                    if options.war_ids not in ([1001], [1003]) and (not state.chaldea_parser.servants or not state.chaldea_parser.quest_records_complete):
                        raise ValueError('请先导入完整的账号与任务记录')
                else:
                    resolve_queue(body.get("queue"), state.chaldea_parser)
            except (ValueError, TypeError) as exc:
                self._send_json({"success": False, "message": str(exc)}, 400)
                return
            with state.task_lock:
                from src.strategy.quest_catalog import catalog_sync
                if state.is_running:
                    self._send_json({"success": False, "reason": "task_running", "message": "已有任务正在运行"}, 409)
                    return
                if region == "CN" and catalog_sync(region).running:
                    self._send_json({"success": False, "reason": "catalog_sync", "message": "关卡库正在刷新"}, 409)
                    return
                state.is_running = True
                state.cancel_event.clear()
            preview = path.endswith("/preview")
            state.quest_report = {"status": "starting", "preview_only": preview, "mode":"first_clear" if first_clear else "repeat", "stations": []}
            def worker():
                try:
                    # Freeze imported account data for this run; later imports apply to the next run.
                    runner_class=FirstClearRunner if first_clear else QuestRunner
                    parser, update = self._quest_run_inputs(state)
                    runner = runner_class(parser, state.device_mgr,
                                         log_callback=lambda msg:state.add_log(msg, "info"))
                    arguments={'device_serial':body.get('device_serial',''),'cancel_event':state.cancel_event,'on_progress':update}
                    if not first_clear:arguments['preview_only']=preview
                    report = runner.run(options if first_clear else body['queue'],**arguments)
                    state.add_log("自动作战" + ("模拟通过" if preview else "队列完成") if report.success
                                  else "自动作战已停止：" + report.error, "success" if report.success else "error")
                except Exception as exc:
                    state.quest_report = {"status": "failed", "error": str(exc), "stations": []}
                    state.add_log("自动作战异常：" + str(exc), "error")
                finally:
                    state.is_running = False
            threading.Thread(target=worker, daemon=True).start()
            self._send_json({"success": True, "message": "已开始自动首通" if first_clear else "已开始模拟" if preview else "已开始自动作战"})
            return

        # 0. 导入用户截取的账户 JSON / HAR / Base64 抓包文件并实时重算配队
        if path in CHALDEA_POST_ROUTES:
            if not isinstance(body, dict):
                self._send_json({"success": False, "message": "请求正文必须为对象"}, 400)
                return
            if body.get("region", region) != region:
                self._send_json({"success": False, "message": "区服已切换，请刷新页面后重试"}, 400)
                return
            try:
                self._chaldea_post(path, body, state)
            except (FileNotFoundError, NotADirectoryError) as exc:
                self._send_json({"success": False, "message": str(exc)}, 404)
            except (ValueError, TypeError, KeyError, IndexError) as exc:
                self._send_json({"success": False, "message": f"解析账户或请求数据失败：{exc}"}, 400)
            except RuntimeError as exc:
                busy = str(exc) in ("设备同步正在运行", "目录监控正在运行")
                self._send_json({"success": False, "message": str(exc)}, 409 if busy else 500)
            except (OSError, subprocess.TimeoutExpired) as exc:
                self._send_json({"success": False, "message": str(exc)}, 500)
            return

        # 0.1 启动内置抓包监听与模拟器自动代理
        if path == "/api/capture/start":
            auto_proxy = body.get("auto_proxy", True)
            target_region = (body.get("target_region") or region).strip().upper()
            if target_region not in ("CN", "JP"):
                self._send_json({"success": False, "message": "请选择有效抓包区服 (CN/JP)"}, 400)
                return
            target_account_id = (body.get("target_account_id") or "").strip()
            target_account_name = ""
            if target_account_id:
                try:
                    profile = accounts.get_profile(target_account_id)
                except ValueError as error:
                    self._send_json({"success": False, "message": str(error)}, 400)
                    return
                target_region = profile["region"]
                target_account_name = profile["name"]
            state._capture_target = {
                "region": target_region,
                "account_id": target_account_id,
                "account_name": target_account_name,
            }
            adb_path = str(state.device_mgr.adb_path) if state.device_mgr.adb_path else None
            try:
                if auto_proxy:
                    serial = state.device_mgr.select_device().serial
                else:
                    serial = None
            except (ValueError, RuntimeError) as error:
                self._send_json({"success": False, "message": str(error)}, 503)
                return
            res = state.capturer.start(adb_path=adb_path, serial=serial, auto_set_proxy=auto_proxy,
                                       local_only=body.get("local_only") is True)
            res["target"] = state._capture_target
            self._send_json(res)
            return

        # 0.1.5 抓包 JSON 文件管理（应用到区服或账号、更新元数据、删除）
        if path == "/api/captures/apply":
            cid = (body.get("id") or "").strip()
            target_region = (body.get("region") or region).strip().upper()
            target_account_id = (body.get("account_id") or "").strip()
            try:
                meta, raw_bytes = capture_library.get_capture(cid)
                raw_obj = json.loads(raw_bytes.decode("utf-8"))
                if target_account_id:
                    profile = accounts.get_profile(target_account_id)
                    counts = accounts.action({"action": "import", "id": target_account_id, "account": raw_obj})
                    with _account_states_lock:
                        st = _account_states.get(target_account_id)
                        if st is not None:
                            st.reload_account()
                    capture_library.update_capture(cid, region=profile["region"], account_id=target_account_id, account_name=profile["name"])
                    msg = f"已将抓包文件「{meta['name']}」导入账号「{profile['name']}」({profile['region']})"
                else:
                    if target_region not in ("CN", "JP"):
                        raise ValueError("请选择国服或日服")
                    dest = state if (target_region == state.region and not getattr(state, "account_id", "")) else region_state(target_region)
                    cand = dest.import_account(raw_obj)
                    counts = {"servants": len(cand.servants), "craft_essences": len(cand.craft_essences), "mystic_codes": len(cand.mystic_codes)}
                    capture_library.update_capture(cid, region=target_region, account_id="", account_name="默认档案")
                    msg = f"已将抓包文件「{meta['name']}」导入 {target_region} 默认档案"
                self._send_json({"success": True, "message": msg, "counts": counts})
            except (ValueError, FileNotFoundError, KeyError) as exc:
                self._send_json({"success": False, "message": str(exc)}, 400)
            return

        if path == "/api/captures/update":
            cid = (body.get("id") or "").strip()
            target_account_id = body.get("account_id")
            target_region = body.get("region")
            account_name = None
            try:
                if target_account_id is not None:
                    target_account_id = target_account_id.strip()
                    if target_account_id:
                        profile = accounts.get_profile(target_account_id)
                        target_region = profile["region"]
                        account_name = profile["name"]
                    else:
                        account_name = "默认档案"
                meta = capture_library.update_capture(
                    cid,
                    name=body.get("name"),
                    region=target_region,
                    account_id=target_account_id,
                    account_name=account_name,
                )
                self._send_json({"success": True, "capture": meta})
            except (ValueError, FileNotFoundError) as exc:
                self._send_json({"success": False, "message": str(exc)}, 400)
            return

        if path == "/api/captures/delete":
            cid = (body.get("id") or "").strip()
            try:
                capture_library.delete_capture(cid)
                self._send_json({"success": True, "id": cid})
            except (ValueError, FileNotFoundError) as exc:
                self._send_json({"success": False, "message": str(exc)}, 404)
            return

        # 0.2 停止抓包监听并还原模拟器直连网络
        if path == "/api/capture/stop":
            res = state.capturer.stop(restore_proxy=True)
            self._send_json(res)
            return

        # 0.3 实机画面一键 OCR 扫描从者与概念礼装入库（无需重新登录抓包，在编队/灵基一览/概念礼装界面直接采集）
        if path == "/api/chaldea/scan_screen":
            try:
                found_names, found_ces = state.scan_screen_servants_and_ces()
                svt_total = len(state.chaldea_parser.servants)
                ce_total = len(state.chaldea_parser.craft_essences)
                combined = found_names + [f"礼装:{c}" for c in found_ces]
                msg = (
                    f"实机画面扫描完成！新识别并同步: {', '.join(combined)} (当前库内共 {svt_total} 骑从者 + {ce_total} 张概念礼装)"
                    if combined else f"当前画面已完成核验 (库内已就绪 {svt_total} 骑从者 + {ce_total} 张概念礼装)；若需扫描更多，请切换到【队伍编成】/【灵基一览】/【概念礼装】界面再点扫描。"
                )
                state.add_log(f"🔍 [实机从者&礼装采集] {msg}", "info")
                self._send_json({
                    "success": True,
                    "found": found_names,
                    "found_ces": found_ces,
                    "total": svt_total,
                    "ce_total": ce_total,
                    "message": msg
                })
            except Exception as e:
                self._send_json({"success": False, "message": f"实机扫描失败: {e}"}, 500)
            return

        # 1. 求解周常
        if path == "/api/solve_weekly":
            auto_scan = body.get("auto_scan", False)
            if auto_scan and state.is_running:
                self._send_json({"success": False, "message": "任务正在执行，不能同时操作实机扫描周常。"}, 400)
                return
            if region == "JP":
                from src.workflows.jp_missions import JapaneseMissions, objective, plan as jp_plan
                from src.workflows.jp_combat import JapaneseCombat
                from src.solver.mission_solver import MissionRequirement
                if auto_scan:
                    try:
                        ctrl = state.controller
                    except (ValueError, RuntimeError) as error:
                        self._send_json({"success": False, "message": str(error)}, 503)
                        return
                    missions = JapaneseMissions(JapaneseCombat(ctrl), None, None)
                    _, _, reqs = missions.missions("weekly")
                    res = jp_plan(reqs)
                else:
                    texts = body.get("texts") or []
                    if not texts:
                        self._send_json({"success": False, "message": "请提供日服周常任务文本或使用实机扫描"}, 400)
                        return
                    try:
                        reqs = []
                        for t in texts:
                            trait, count = objective(t)
                            if trait != "summary" and count > 0:
                                reqs.append(MissionRequirement(trait=trait, count=count, progress_cur=0, progress_total=count, description=t))
                        res = jp_plan(reqs)
                    except (ValueError, TypeError) as exc:
                        state.latest_weekly_solution = None
                        self._send_json({"success": False, "message": str(exc)}, 400)
                        return
            elif auto_scan:
                try:
                    ctrl = state.controller
                except (ValueError, RuntimeError) as error:
                    self._send_json({"success": False, "message": str(error)}, 503)
                    return
                from src.strategy.smart_engine import SmartEngine
                engine = SmartEngine(ctrl, log_callback=lambda msg: state.add_log(msg, "info"))
                res = engine.auto_scan_and_solve_weekly()
            else:
                texts = body.get("texts", [
                    "击败15个具有【地】属性的敌人",
                    "击败8个具有【魔性】特性的敌人",
                    "击败3个【从者】",
                    "击败6个具有【死灵】特性的敌人",
                    "获得15个战利品",
                    "完成任意关卡3次"
                ])
                try:
                    reqs = state.solver.parse_missions(texts)
                except (ValueError, TypeError) as exc:
                    state.latest_weekly_solution = None
                    self._send_json({"success": False, "message": str(exc)}, 400)
                    return
                res = state.solver.solve(reqs)

            if res.success:
                state.latest_weekly_solution = res
                plans_res = [{
                    "quest_id": p.quest_id,
                    "war": p.war,
                    "spot": p.spot,
                    "name": p.name,
                    "ap_per_run": p.ap_per_run,
                    "runs": p.runs,
                    "total_ap": p.total_ap
                } for p in res.plans]
                self._send_json({
                    "success": True,
                    "total_ap": res.total_ap,
                    "total_runs": res.total_runs,
                    "plans": plans_res,
                    "event_missions": getattr(res, "event_missions", []),
                    "completed_missions": getattr(res, "completed_missions", []),
                    "message": getattr(res, "message", "Success")
                })
            else:
                state.latest_weekly_solution = None
                self._send_json({"success": False, "message": res.message}, 400)
            return

        # 1. 停止当前所有自动化运行任务
        if path == "/api/stop":
            state.cancel_event.set()
            state.add_log("=== 用户已下发【终止运行】指令，正在停止所有自动化操作 ===", "warn")
            self._send_json({"success": True, "message": "已成功下发终止指令"})
            return

        # 2. 启动日常全流程 (异步线程)
        if path == "/api/run_daily":
            with state.task_lock:
                from src.strategy.quest_catalog import catalog_sync
                busy = state.is_running or catalog_sync(region).running
                if not busy:
                    state.is_running = True
                    state.cancel_event.clear()
            if busy:
                self._send_json({"success": False, "message": "已有任务正在运行中"}, 409)
                return

            def worker():
                state.add_log("=== 开始执行【一键日常】自动化任务 ===", "info")
                try:
                    if region == "JP":
                        from src.workflows.jp_combat import JapaneseCombat
                        from src.workflows.jp_missions import JapaneseMissions
                        from src.server.account_worker import farm as jp_farm
                        run_dir = state.account_root / "runs" / "latest"
                        run_dir.mkdir(parents=True, exist_ok=True)
                        class _WebCtrl:
                            run = run_dir
                            status = {"cleared": 0}
                            def update(self, **kw):
                                self.status.update(kw)
                                state.add_log("日服日常进度：" + json.dumps(kw, ensure_ascii=False), "info")
                        ctrl_adapter = _WebCtrl()
                        combat = JapaneseCombat(state.controller)
                        JapaneseMissions(combat, ctrl_adapter, lambda c, n: jp_farm(c, n, progress=ctrl_adapter)).run("daily")
                        state.add_log("√ 日服日常任务执行完成！", "success")
                        return
                    # 每次任务启动前动态热重载最新策略模块，无需重启客户端即可 100% 生效最新代码
                    import importlib
                    import src.strategy.anchor_verifier
                    import src.strategy.ordeal_navigation
                    import src.strategy.chapter_navigation
                    import src.strategy.event_navigation
                    import src.strategy.screen_detector
                    import src.strategy.auto_team_builder
                    import src.strategy.servant_picker
                    import src.strategy.auto_party_assembler
                    import src.strategy.craft_essence_picker
                    import src.strategy.team_detector
                    import src.core.controller
                    import src.strategy.quest_navigation
                    import src.strategy.quest_battle
                    import src.strategy.smart_engine
                    import src.workflows.daily_runner
                    for mod in [
                        src.strategy.anchor_verifier,
                        src.strategy.ordeal_navigation,
                        src.strategy.chapter_navigation,
                        src.strategy.event_navigation,
                        src.strategy.screen_detector,
                        src.strategy.auto_team_builder,
                        src.strategy.servant_picker,
                        src.strategy.auto_party_assembler,
                        src.strategy.craft_essence_picker,
                        src.strategy.team_detector,
                        src.core.controller,
                        src.strategy.quest_navigation,
                        src.strategy.quest_battle,
                        src.strategy.smart_engine,
                        src.workflows.daily_runner,
                    ]:
                        try:
                            importlib.reload(mod)
                        except Exception:
                            pass
                    from src.workflows.daily_runner import DailyRunner as HotDailyRunner

                    runner = HotDailyRunner(
                        device_manager=state.device_mgr,
                        chaldea_parser=state.chaldea_parser,
                        dry_run=False
                    )
                    # 重定向日常日志
                    orig_log = runner.log
                    def custom_log(rep, msg):
                        orig_log(rep, msg)
                        state.add_log(msg, "info")
                    runner.log = custom_log

                    quest = body.get("quest", "daily_qp_extreme")
                    runs = int(body.get("runs", 3))
                    options = {
                        "enable_story_summon": body.get("enable_story_summon", True),
                        "enable_fp": body.get("enable_fp", True),
                        "enable_quest": body.get("enable_quest", True),
                        "enable_reward": body.get("enable_reward", True),
                    }
                    report = runner.run(
                        target_quest=quest,
                        repeat_runs=runs,
                        options=options,
                        cancel_event=state.cancel_event
                    )
                    if report.success:
                        state.add_log("√ 一键日常指定任务全部执行完成！", "success")
                    else:
                        state.add_log("× 一键日常已停止或遇到异常", "error")
                except Exception as e:
                    state.add_log(f"执行异常: {str(e)}", "error")
                finally:
                    state.is_running = False

            threading.Thread(target=worker, daemon=True).start()
            self._send_json({"success": True, "message": "已启动日常自动化任务"})
            return

        # 3. 启动周常全流程 (异步线程)
        if path == "/api/run_weekly":
            with state.task_lock:
                from src.strategy.quest_catalog import catalog_sync
                busy = state.is_running or catalog_sync(region).running
                if not busy:
                    state.is_running = True
                    state.cancel_event.clear()
            if busy:
                self._send_json({"success": False, "message": "已有任务正在运行中"}, 409)
                return

            def worker():
                state.add_log("=== 开始执行【智能周常】自动化闭环 ===", "info")
                try:
                    if region == "JP":
                        from src.workflows.jp_combat import JapaneseCombat
                        from src.workflows.jp_missions import JapaneseMissions
                        from src.server.account_worker import farm as jp_farm
                        run_dir = state.account_root / "runs" / "latest"
                        run_dir.mkdir(parents=True, exist_ok=True)
                        class _WebCtrl:
                            run = run_dir
                            status = {"cleared": 0}
                            def update(self, **kw):
                                self.status.update(kw)
                                state.add_log("日服周常进度：" + json.dumps(kw, ensure_ascii=False), "info")
                        ctrl_adapter = _WebCtrl()
                        combat = JapaneseCombat(state.controller)
                        JapaneseMissions(combat, ctrl_adapter, lambda c, n: jp_farm(c, n, progress=ctrl_adapter)).run("weekly")
                        state.add_log("√ 日服周常任务执行完成！", "success")
                        return
                    # 动态热重载最新周常与策略模块
                    import importlib
                    import src.strategy.anchor_verifier
                    import src.strategy.ordeal_navigation
                    import src.strategy.chapter_navigation
                    import src.strategy.event_navigation
                    import src.strategy.screen_detector
                    import src.strategy.auto_team_builder
                    import src.strategy.servant_picker
                    import src.strategy.auto_party_assembler
                    import src.strategy.craft_essence_picker
                    import src.strategy.team_detector
                    import src.core.controller
                    import src.solver.mission_solver
                    import src.strategy.weekly_missions
                    import src.strategy.quest_navigation
                    import src.strategy.quest_battle
                    import src.strategy.smart_engine
                    import src.workflows.weekly_runner
                    for mod in [
                        src.strategy.anchor_verifier,
                        src.strategy.ordeal_navigation,
                        src.strategy.chapter_navigation,
                        src.strategy.event_navigation,
                        src.strategy.screen_detector,
                        src.strategy.auto_team_builder,
                        src.strategy.servant_picker,
                        src.strategy.auto_party_assembler,
                        src.strategy.craft_essence_picker,
                        src.strategy.team_detector,
                        src.core.controller,
                        src.solver.mission_solver,
                        src.strategy.weekly_missions,
                        src.strategy.quest_navigation,
                        src.strategy.quest_battle,
                        src.strategy.smart_engine,
                        src.workflows.weekly_runner,
                    ]:
                        try:
                            importlib.reload(mod)
                        except Exception:
                            pass
                    from src.workflows.weekly_runner import WeeklyRunner as HotWeeklyRunner

                    runner = HotWeeklyRunner(
                        device_manager=state.device_mgr,
                        chaldea_parser=state.chaldea_parser,
                        dry_run=False
                    )
                    orig_log = runner.log
                    def custom_log(rep, msg):
                        orig_log(rep, msg)
                        state.add_log(msg, "info")
                    runner.log = custom_log

                    # 优先采用传入的 plans 或上一步求得的全局最优规划
                    plans = body.get("plans")

                    texts = body.get("texts")
                    report = runner.run(
                        custom_mission_texts=texts,
                        plans=plans,
                        cancel_event=state.cancel_event
                    )
                    if report.success:
                        state.add_log(f"√ 周常任务及领奖已复核！本次确认 {report.total_battles} 场，标称 AP 估算 {report.estimated_ap_spent}（实际消耗未测量）。", "success")
                    else:
                        state.add_log("× 周常执行异常或已被终止", "warn")
                except Exception as e:
                    state.add_log(f"执行异常: {str(e)}", "error")
                finally:
                    state.is_running = False

            threading.Thread(target=worker, daemon=True).start()
            self._send_json({"success": True, "message": "已启动周常自动化任务"})
            return

        self._send_json({"error": "Not Found"}, 404)
