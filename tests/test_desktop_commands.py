import json
import sys
from threading import Event, Lock
from types import SimpleNamespace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from src.core.interlude_pause import request_file, request_pause
from src.server import web_server as backend
from src.server.desktop_commands import DesktopInterlude, DesktopSession


class DesktopSessionTests(TestCase):
    def setUp(self):
        self.folder = self.enterContext(TemporaryDirectory())
        self.path = Path(self.folder) / "selection.json"
        self.session = DesktopSession(self.path)

    def test_account_and_region_survive_reopening(self):
        with patch("src.server.web_server.accounts.get_profile", return_value={"name": "test", "region": "JP"}):
            status, _, _ = self.session.request("POST", "/api/accounts/select", b'{"id":"selected"}')
        self.assertEqual(status, 200)
        self.assertEqual(DesktopSession(self.path).selection, {"region": "JP", "account": "selected"})

    def test_preview_bytes(self):
        from PIL import Image
        state = Mock()
        state.capture_preview.return_value = Image.new("RGB", (16, 9))
        with patch("src.server.web_server.region_state", return_value=state):
            status, headers, data = self.session.request("GET", "/api/screen?t=1", b"")
        self.assertEqual(status, 200)
        self.assertIn(("Content-Type", "image/jpeg"), headers)
        self.assertTrue(data.startswith(b"\xff\xd8"))

    def test_exit_preserves_running_task(self):
        with patch("src.server.desktop_commands.desktop_busy", return_value=True):
            status, _, data = self.session.request("GET", "/api/exit", b"")
        self.assertEqual(status, 409)
        self.assertFalse(json.loads(data)["success"])

    def test_only_commands_reach_the_bridge(self):
        with self.assertRaises(ValueError):
            self.session.request("GET", "/index.html", b"")


class DesktopInterludeTests(TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.session = DesktopSession(self.folder / "selection.json")
        self.account = "a" * 32
        self.run_id = "b" * 32
        (self.folder / "quest_runs" / self.run_id).mkdir(parents=True)
        self.serial = "127.0.0.1:16416"
        self.session.selection = {"region": "CN", "account": self.account}
        self.startup = DesktopInterlude(self.account, "空", self.serial, True)
        self.session.interlude = self.startup
        self.state = object.__new__(backend.GlobalState)
        self.state.region = "CN"
        self.state.account_id = self.account
        self.state.is_running = False
        self.state.task_lock = Lock()
        self.state.cancel_event = Event()
        self.state.logs = []
        self.state.log_cursor = 0
        self.state.log_lock = Lock()
        self.state.chaldea_parser = SimpleNamespace(servants={503800: SimpleNamespace(lv=1)})
        self.state.device_mgr = SimpleNamespace(selected_serial=self.serial)
        self.profile = {"id": self.account, "name": "空", "region": "CN", "serial": "previous"}
        self.enterContext(patch.object(backend.accounts, "get_profile", return_value=self.profile))
        self.enterContext(patch.object(backend, "account_state", return_value=self.state))
        self.sync = SimpleNamespace(running=False)
        self.enterContext(patch("src.strategy.quest_catalog.catalog_sync", return_value=self.sync))
        self.worker = self.enterContext(patch("src.workflows.first_clear_runner.FirstClearRunner"))
        self.launch = self.enterContext(patch.object(backend.threading, "Thread"))

    def request(self, method, path):
        status, _, response = self.session.request(method, path, b"")
        self.assertEqual(status, 200)
        return json.loads(response)

    def test_one_launch_after_catalog_and_webview_acknowledgement(self):
        self.sync.running = True
        with self.assertLogs(level="INFO") as diagnostics:
            self.request("GET", "/api/logs?since=0&view=page1")
            self.request("GET", "/api/logs?since=0&view=page1")
        self.assertEqual(len(diagnostics.records), 1)
        self.launch.assert_not_called()
        self.sync.running = False
        self.assertTrue(self.request("GET", "/api/logs?since=0&view=page1")["is_running"])
        self.request("GET", "/api/logs?since=0&view=page1")
        self.launch.assert_called_once()
        report = {"status": "simulating", "run_id": self.run_id}
        def run(options, *, device_serial, cancel_event, on_progress):
            self.assertEqual(options.war_ids, [1003])
            self.assertIsNone(options.ap_budget)
            self.assertIsNone(options.max_quests)
            self.assertEqual((options.max_apples, options.refill_apple), (0, "none"))
            self.assertEqual(device_serial, self.serial)
            self.assertIs(cancel_event, self.state.cancel_event)
            on_progress(report)
            return SimpleNamespace(success=True)
        self.worker.return_value.run.side_effect = run
        self.launch.call_args.kwargs["target"]()
        self.assertNotIn(503800, self.worker.call_args.args[0].servants)
        self.assertIn(503800, self.state.chaldea_parser.servants)
        self.assertEqual(self.request("GET", "/api/quests/status")["report"], report)
        with self.assertLogs(level="INFO") as diagnostics:
            batch = self.request("GET", "/api/logs?since=0&view=page1")
            cursor = batch["next_cursor"]
            self.assertTrue(any(self.run_id in row["text"] for row in batch["logs"]))
            self.request("GET", f"/api/logs?since={cursor}&view=page2")
            self.assertFalse(self.startup.confirmed)
            self.request("GET", "/api/logs?since=0&view=page1")
            self.assertFalse(self.startup.confirmed)
            self.request("GET", f"/api/logs?since={cursor}&view=page1")
            self.request("GET", f"/api/logs?since={cursor}&view=page1")
        self.assertTrue(self.startup.confirmed)
        self.assertEqual(len(diagnostics.records), 2)
        self.assertIn(f"next_cursor={cursor}", diagnostics.output[0])
        self.assertIn(f"since={cursor}", diagnostics.output[1])
        self.request("POST", "/api/stop")
        self.assertTrue(self.state.cancel_event.is_set())

    def test_wrong_target_and_busy_state_fail_once(self):
        for obj, field, bad in [(self.session.selection, "region", "JP"),
                                (self.session.selection, "account", "other"),
                                (self.profile, "name", "other"),
                                (vars(self.state.device_mgr), "selected_serial", "previous"),
                                (vars(self.state), "is_running", True)]:
            with self.subTest(field=field), patch.dict(obj, {field: bad}):
                self.startup.pending = True
                with self.assertLogs(level="ERROR"):
                    self.request("GET", "/api/logs?since=0&view=page1")
                self.assertFalse(self.startup.pending)
                self.launch.assert_not_called()

    def test_only_selected_packaged_gui_accepts_flag(self):
        exe = self.folder / "FGO-MAA.exe"
        path = self.folder / ".app_profile/desktop_selection.json"
        argv = [str(exe), "--start-cn-interlude", self.account, "空", self.serial, "--exclude-lv1-sieg"]
        with patch.object(sys, "argv", argv), patch.object(sys, "executable", str(exe)):
            with self.assertRaises(ValueError):
                DesktopInterlude.from_process(path)
            with patch.object(sys, "frozen", True, create=True):
                self.assertTrue(DesktopInterlude.from_process(path).exclude_sieg)
                with self.assertRaises(ValueError):
                    DesktopInterlude.from_process(self.session.path)
                with patch.object(sys, "argv", [*argv, "invalid"]), self.assertRaises(ValueError):
                    DesktopInterlude.from_process(path)

    def start_fake_run(self):
        self.request("GET", "/api/logs?since=0&view=page1")
        _, self.publish = self.startup.active_command._quest_run_inputs(self.state)
        self.publish({"run_id": self.run_id, "status": "navigating"})

    def test_manual_log_appends_complete_utf8_lines_once_after_automatic_stop(self):
        self.start_fake_run()
        report = {"run_id": self.run_id, "status": "failed", "error": "自动战斗停止"}
        self.publish(report)
        self.state.is_running = False
        path = self.folder / "quest_runs" / self.run_id / "manual.log"
        cursor = self.request("GET", "/api/logs?since=0")["next_cursor"]
        second = "05:32:00 点击「决定」<b>原文</b>".encode("utf-8")
        path.write_bytes("05:31:04 进入编队\r\n".encode("utf-8-sig") + second[:-9])
        first = self.request("GET", f"/api/logs?since={cursor}")
        self.assertEqual(first["logs"], [dict(time="05:31:04", level="info", text="[人工接管] 进入编队")])
        self.assertFalse(first["is_running"])
        self.assertEqual(self.request("GET", f"/api/logs?since={first['next_cursor']}")["logs"], [])
        with path.open("ab") as file:
            file.write(second[-9:] + b"\n")
        batch = self.request("GET", f"/api/logs?since={first['next_cursor']}")
        self.assertEqual(batch["logs"], [dict(time="05:32:00", level="info", text="[人工接管] 点击「决定」<b>原文</b>")])
        self.assertEqual(self.request("GET", f"/api/logs?since={batch['next_cursor']}")["logs"], [])
        self.assertEqual(self.request("GET", "/api/quests/status")["report"], report)

    def test_manual_log_stays_bound_to_gui_account_and_exact_current_run(self):
        self.start_fake_run()
        root = self.folder / "quest_runs"
        other = "c" * 32
        (root / other).mkdir()
        (root / other / "manual.log").write_text("05:20:00 其他任务\n", encoding="utf-8")
        (root / self.run_id / "manual.log").write_text("05:32:00 当前任务\n", encoding="utf-8")
        cursor = self.state.log_cursor
        for scope, change in [(self.session.selection, {"account": other}), (self.state.quest_report, {"run_id": other})]:
            with patch.dict(scope, change):
                self.assertEqual(self.request("GET", f"/api/logs?since={cursor}")["logs"], [])
        self.assertEqual([row["text"] for row in self.request("GET", f"/api/logs?since={cursor}")["logs"]],
                         ["[人工接管] 当前任务"])

    def test_manual_receipt_needs_the_first_real_row_and_the_offered_views_next_poll(self):
        self.start_fake_run()
        auto = self.request("GET", "/api/logs?since=0&view=main")["next_cursor"]
        self.request("GET", f"/api/logs?since={auto}&view=main")
        self.assertTrue(self.startup.confirmed)
        self.publish({"run_id": self.run_id, "status": "failed"})
        path = self.folder / "quest_runs" / self.run_id / "manual.log"
        path.write_text("05:31:04 实机接管\n05:31:04 实机接管\n", encoding="utf-8")
        with self.assertNoLogs(level="INFO"):
            unbound = self.request("GET", f"/api/logs?since={auto}")
            end = unbound["next_cursor"]
            later = self.request("GET", f"/api/logs?since={end-1}&view=main")
            self.assertEqual(len(later["logs"]), 1)  # Same text as the actual first row.
        with self.assertLogs(level="INFO") as diagnostics:
            offered = self.request("GET", f"/api/logs?since={auto}&view=main")
            self.assertEqual(len(offered["logs"]), 2)
            self.request("GET", f"/api/logs?since={end}&view=other")
            self.request("GET", f"/api/logs?since={auto}&view=main")
            with patch.dict(self.state.quest_report, run_id="c"*32):
                self.request("GET", f"/api/logs?since={end}&view=main")
            self.assertFalse(self.startup.manual_consumed)
            self.state.add_log("自动日志仍可推进游标")
            self.request("GET", f"/api/logs?since={end}&view=main")
            self.request("GET", f"/api/logs?since={end}&view=main")
            self.assertTrue(self.startup.manual_consumed)
        self.assertEqual(len(diagnostics.records), 2)
        self.assertIn(f"run={self.run_id} view='main' next_cursor={end}", diagnostics.output[0])
        self.assertIn("manual offered", diagnostics.output[0])
        self.assertIn(f"run={self.run_id} view='main' since={end}", diagnostics.output[1])
        self.assertIn("manual consumed", diagnostics.output[1])

    def test_bad_manual_log_line_reports_once_without_changing_task_status(self):
        self.start_fake_run()
        self.publish({"run_id": self.run_id, "status": "cancelled"})
        path = self.folder / "quest_runs" / self.run_id / "manual.log"
        path.write_bytes(b"06:00:00 \xff\n")
        batch = self.request("GET", f"/api/logs?since={self.state.log_cursor}")
        self.assertEqual([row["level"] for row in batch["logs"]], ["error"])
        self.assertIn("字节 0", batch["logs"][0]["text"])
        self.assertEqual(self.request("GET", f"/api/logs?since={batch['next_cursor']}")["logs"], [])
        self.assertEqual(self.state.quest_report["status"], "cancelled")

    def test_pause_queued_in_combat_is_accepted_only_at_next_simulation(self):
        self.start_fake_run()
        marker = request_pause(self.folder, self.run_id)
        for status in ("assembling", "fighting", "settling", "verifying_progress", "navigating"):
            self.publish({"run_id": self.run_id, "status": status})
            self.request("GET", "/api/logs?since=0&view=page1")
            self.assertFalse(self.state.cancel_event.is_set())
            self.assertTrue(marker.is_file())
        with self.assertLogs(level="INFO"), self.assertRaisesRegex(RuntimeError, "出击前"):
            self.publish({"run_id": self.run_id, "status": "simulating"})
        self.assertTrue(self.state.cancel_event.is_set())
        self.assertFalse(marker.exists())
        self.assertEqual(marker.with_suffix(".received").read_text(), self.run_id)
        self.assertEqual(sum("终止运行" in row["text"] for row in self.state.logs), 1)
        self.publish({"run_id": self.run_id, "status": "cancelled"})
        self.request("GET", "/api/logs?since=0&view=page1")
        self.assertEqual(sum("终止运行" in row["text"] for row in self.state.logs), 1)

    def test_pause_arriving_during_simulation_prevents_navigation(self):
        self.start_fake_run()
        self.publish({"run_id": self.run_id, "status": "simulating"})
        request_pause(self.folder, self.run_id)
        self.request("GET", "/api/logs?since=0&view=page1")
        self.assertTrue(self.state.cancel_event.is_set())
        with self.assertRaisesRegex(RuntimeError, "出击前"):
            self.publish({"run_id": self.run_id, "status": "navigating"})

    def test_wrong_run_selection_or_request_cannot_stop(self):
        self.start_fake_run()
        old_id = "c" * 32
        (self.folder / "quest_runs" / old_id).mkdir()
        stale = request_pause(self.folder, old_id)
        self.publish({"run_id": self.run_id, "status": "simulating"})
        self.assertTrue(stale.exists())
        self.assertFalse(self.state.cancel_event.is_set())
        with patch.dict(self.state.quest_report, run_id=old_id):
            marker = request_pause(self.folder, self.run_id)
            self.request("GET", "/api/logs?since=0&view=page1")
            self.assertTrue(marker.exists())
            self.assertFalse(self.state.cancel_event.is_set())
        for binding, changes in [(self.session.selection, {"account": old_id}),
                                 (vars(self.state.device_mgr), {"selected_serial": "other"})]:
            request_pause(self.folder, self.run_id)
            with patch.dict(binding, changes), self.assertLogs(level="WARNING"):
                self.request("GET", "/api/logs?since=0&view=page1")
            self.assertFalse(self.state.cancel_event.is_set())
        marker.write_bytes(old_id.encode())
        with self.assertLogs(level="WARNING"):
            self.request("GET", "/api/logs?since=0&view=page1")
        self.assertFalse(self.state.cancel_event.is_set())

    def test_pause_writer_is_atomic_and_accepts_only_run_ids(self):
        with self.assertRaises(ValueError):
            request_pause(self.folder, "../other")
        marker = request_file(self.folder, self.run_id)
        def verify_before_rename(temporary, target):
            self.assertFalse(target.exists())
            self.assertEqual(temporary.parent, target.parent)
            self.assertEqual(temporary.read_text(), self.run_id)
            temporary.replace(target)
        with patch("src.core.interlude_pause.replace_file", side_effect=verify_before_rename):
            self.assertEqual(request_pause(self.folder, self.run_id), marker)
        self.assertEqual(list(marker.parent.iterdir()), [marker])

    def test_normal_session_ignores_pause_marker(self):
        self.session.interlude = None
        marker = request_pause(self.folder, self.run_id)
        self.state.quest_report = {"status": "simulating", "run_id": self.run_id}
        self.state.is_running = True
        self.request("GET", "/api/logs?since=0&view=page1")
        self.assertTrue(marker.exists())
        self.assertFalse(self.state.cancel_event.is_set())
