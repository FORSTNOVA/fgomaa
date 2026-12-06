"""Exercise the HTTP routes with isolated accounts, loopback HTTP and a synthetic ADB transport."""
import base64
import gzip
import json
import subprocess
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from urllib.parse import quote

from src.server import web_server as web
from src.workflows.account_acquisition import CHALDEA_DEVICE_BACKUPS
from tests.test_chaldea_acquisition import snapshot


class AcquisitionApiTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(web, "get_root_dir", return_value=self.root))
        self.enterContext(patch.object(web.accounts, "devices", Mock(
            adb_path="fixture-adb", selected_serial="fixture-device")))
        self.states = {region: web.GlobalState(region) for region in ("CN", "JP")}
        for state in self.states.values():
            state.device_mgr.select_device.return_value.serial = "fixture-device"
            self.addCleanup(state.acquisition_mgr.stop_watch)
        self.enterContext(patch.object(web, "region_state", side_effect=self.states.__getitem__))
        server = ThreadingHTTPServer(("127.0.0.1", 0), web.MAARequestHandler)
        self.port = server.server_port
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

    def request(self, route, body=None, *, region="CN", status=200):
        connection = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            connection.request("GET" if body is None else "POST", "/api/" + route,
                               body=None if body is None else json.dumps(body),
                               headers={"Cookie": f"fgomaa_region={region}", "Content-Type": "application/json"})
            response = connection.getresponse()
            result = json.loads(response.read())
            self.assertEqual(response.status, status, result)
            self.assertEqual(result["success"], status == 200)
            return result
        finally:
            connection.close()

    def account_file(self, region):
        return self.states[region].account_root / "data/user_account.json"

    def test_status_and_default_directories(self):
        for region in self.states:
            status = self.request("chaldea/acquire/status", region=region)
            directory = self.root / ".app_profile" / "chaldea_inbox" / region.lower()
            self.assertEqual(Path(status["default_watch_dir"]), directory)
            self.assertFalse(status["watching"])
            self.assertFalse(directory.exists())
            body = {"watch_dir": str(directory)} if region == "JP" else {}
            scan = self.request("chaldea/acquire/scan", body, region=region)
            self.assertFalse(scan["imported"])
            self.assertTrue(directory.is_dir())

    def test_preview_and_select_mixed_region_backup(self):
        backup = {"users": [{"name": "国服", "region": "CN"},
                            {"name": "日服", "region": "JP", "mysticCodes": {"20": 7},
                             "servants": {"1": {"cur": {"favorite": True, "lv": 75}}}}]}
        body = {"account_data": backup}
        parser = self.states["JP"].chaldea_parser
        preview = self.request("chaldea/inspect", body)
        self.assertEqual([u["name"] for u in preview["backup_users"]], ["国服", "日服"])
        self.assertEqual(preview["summary"]["master_name"], "国服")
        mismatch = self.request("chaldea/inspect", body, region="JP", status=400)
        self.assertEqual(mismatch["backup_users"], preview["backup_users"])
        body["user_index"] = 1
        selected = self.request("chaldea/inspect", body, region="JP")
        self.assertIs(parser, self.states["JP"].chaldea_parser)
        self.assertFalse(any(self.root.iterdir()))
        result = self.request("chaldea/import", body, region="JP")
        self.assertEqual(result["summary"], selected["summary"])
        self.assertEqual(result["total"], 1)
        self.assertEqual(web.GlobalState("JP").chaldea_parser.mystic_codes, {20: 7})
        self.assertFalse(self.account_file("CN").exists())

    def test_binary_and_cross_region_import(self):
        def body(code):
            data = gzip.compress(json.dumps(snapshot(code)).encode())
            return {"account_data_b64": base64.b64encode(data).decode()}
        result = self.request("chaldea/import", body("123456789012"))
        self.assertEqual(result["summary"]["source_type"], "toplogin")
        saved = self.account_file("CN").read_bytes()
        self.request("chaldea/import", body("001234567"), status=400)
        self.request("chaldea/import", {"account_data_b64": "!!!"}, status=400)
        self.assertEqual(self.account_file("CN").read_bytes(), saved)

    def test_legacy_and_text_encodings(self):
        rows = [{"svtId": 404200, "lv": 70}]
        text = json.dumps(rows)
        for raw in (rows, text, quote(text), base64.b64encode(text.encode()).decode()):
            result = self.request("chaldea/import", {"account_data": raw}, region="JP")
            self.assertEqual(result["total"], 1)
            self.assertIn("recommendation", result)
        data = snapshot("001234567")
        data["response"] = [{"nid": "login", "resCode": "00"}]
        self.request("chaldea/import", {"response_text": json.dumps(data)}, region="JP")
        data["response"][0]["resCode"] = "01"
        self.request("chaldea/import", {"response_text": json.dumps(data)}, region="JP", status=400)

    def test_device_sync_uses_selected_serial_in_both_regions(self):
        for region, code in (("CN", "123456789012"), ("JP", "001234567")):
            state = self.states[region]
            state.device_mgr.select_device.reset_mock()
            commands = []

            def runner(argv, **kwargs):
                self.assertEqual(argv[:3], ["fixture-adb", "-s", "fixture-device"])
                commands.append(argv[3])
                if argv[3:] == ["shell", "echo", "fgomaa"]:
                    return subprocess.CompletedProcess(argv, 0, b"fgomaa", b"")
                self.assertEqual(argv[3:5], ["pull", CHALDEA_DEVICE_BACKUPS[0]])
                Path(argv[5]).write_text(json.dumps(snapshot(code)))
                return subprocess.CompletedProcess(argv, 0, b"", b"")

            manager = state.acquisition_mgr
            with patch.object(manager, "run_device_sync", partial(manager.run_device_sync, runner=runner)):
                result = self.request("chaldea/acquire/device", {}, region=region)
            self.assertEqual(commands, ["shell", "pull"])
            state.device_mgr.select_device.assert_called_once_with()
            self.assertEqual(result["source"], CHALDEA_DEVICE_BACKUPS[0])
            self.assertEqual(result["summary"]["friend_code"], code)
            self.assertIn(704000, web.GlobalState(region).chaldea_parser.servants)

    def test_inflight_sync_blocks_region_change_and_second_sync(self):
        manager = self.states["CN"].acquisition_mgr
        entered, release = threading.Event(), threading.Event()

        def runner(argv, **kwargs):
            if argv[3] == "shell":
                entered.set()
                self.assertTrue(release.wait(5))
                return subprocess.CompletedProcess(argv, 0, b"fgomaa", b"")
            return subprocess.CompletedProcess(argv, 1, b"", b"No such file")

        with patch.object(manager, "run_device_sync", partial(manager.run_device_sync, runner=runner)):
            with ThreadPoolExecutor(max_workers=1) as pool:
                sync = pool.submit(self.request, "chaldea/acquire/device", {}, status=404)
                try:
                    self.assertTrue(entered.wait(5))
                    self.assertTrue(self.request("chaldea/acquire/status")["syncing"])
                    self.request("region", {"region": "JP"}, status=409)
                    self.request("chaldea/acquire/device", {}, status=409)
                finally:
                    release.set()
                sync.result()
        self.assertFalse(self.request("chaldea/acquire/status")["syncing"])

    def test_device_failures(self):
        state = self.states["CN"]
        mgr = state.device_mgr
        mgr.selected_serial = ""
        self.request("chaldea/acquire/device", {}, status=503)
        mgr.select_device.assert_not_called()
        mgr.selected_serial = "fixture-device"
        mgr.adb_path = None
        self.request("chaldea/acquire/device", {}, status=503)
        mgr.adb_path = "fixture-adb"
        mgr.select_device.side_effect = RuntimeError("设备离线")
        self.request("chaldea/acquire/device", {}, status=503)
        mgr.select_device.side_effect = None
        for error, status in ((ValueError("无效路径"), 400), (FileNotFoundError("没有备份"), 404),
                              (RuntimeError("设备同步正在运行"), 409), (RuntimeError("拉取失败"), 500)):
            with patch.object(state.acquisition_mgr, "run_device_sync", side_effect=error):
                self.request("chaldea/acquire/device", {}, status=status)
        self.assertFalse(self.account_file("CN").exists())

    def test_scan_empty_chaldea_backup(self):
        source = self.root / "backup.json"
        source.write_text(json.dumps({"users": [{"region": "JP", "servants": {}, "craftEssences": {}}]}))
        result = self.request("chaldea/acquire/scan", {"watch_dir": str(self.root)}, region="JP")
        self.assertFalse(result["imported"])
        self.assertEqual(result["errors"], [{
            "file": str(source),
            "error": "Chaldea 备份中当前选中的账号没有已持有从者或概念礼装记录（请先在 Chaldea App 中导入数据或标记已持有从者）",
        }])
        self.assertFalse(self.account_file("JP").exists())

    def test_scan(self):
        directory = self.root / "inbox"
        directory.mkdir()
        source = directory / "backup.json"
        source.write_text(json.dumps(snapshot("001234567")))
        result = self.request("chaldea/acquire/scan", {"watch_dir": str(directory)}, region="JP")
        self.assertTrue(result["imported"])
        self.assertEqual(result["file"], str(source))
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["total"], 1)
        self.assertIn(704000, web.GlobalState("JP").chaldea_parser.servants)

    def test_watch_import_and_region_guard(self):
        for region in self.states:
            with self.subTest(region=region):
                start = self.request("chaldea/acquire/watch/start", {"interval_sec": 0.02}, region=region)
                self.assertTrue(start["watching"])
                other = "JP" if region == "CN" else "CN"
                conflict = self.request("region", {"region": other}, region=region, status=409)
                self.assertEqual(conflict["message"], "请在任务、抓包和目录监控结束后切换区服")
                path = Path(start["watch_dir"]) / "new.json"
                path.write_text(json.dumps(snapshot("001234567" if region == "JP" else "123456789012")))
                deadline = time.monotonic() + 4
                while time.monotonic() < deadline:
                    status = self.request("chaldea/acquire/status", region=region)
                    if status["last_import_at"] is not None:
                        break
                    time.sleep(0.02)
                self.assertEqual(status["last_import_file"], str(path), status)
                self.assertIn(704000, web.GlobalState(region).chaldea_parser.servants)
                stopped = self.request("chaldea/acquire/watch/stop", {}, region=region)
                self.assertFalse(stopped["watching"])
                self.request("region", {"region": other}, region=region)
