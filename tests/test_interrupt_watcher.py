import io
import json
import unittest
import urllib.error
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

from scripts import fgomaa_interrupt_watcher as watcher


def snapshot(**changes):
    report = {"run_id": "run-1", "status": "running", "success": False, "error": "",
              "confirmed_clears": 0, "confirmed_phases": 0, "confirmed_quests": 0,
              "artifacts_dir": "", "logs": []}
    report.update(changes)
    return {"success": True, "report": report}


class InterruptWatcherTests(unittest.TestCase):
    def run_watcher(self, snapshots, times, *args, alive=True):
        output = io.StringIO()
        with (patch.object(watcher, "fetch_status", side_effect=snapshots),
              patch.object(watcher, "is_process_alive", return_value=alive),
              patch.object(watcher.time, "monotonic", side_effect=times),
              patch.object(watcher.time, "sleep"), redirect_stdout(output)):
            code = watcher.main(list(args))
        return code, output.getvalue()

    def test_running_laplace_trial_is_silent(self):
        logs = ["[Laplace 未通过] 第 2 回合 NP 不足：88.33%"]
        self.assertEqual(self.run_watcher([snapshot(logs=logs)], [0], "--once"), (0, ""))

    def test_interruption_summary(self):
        folder = "quest-run"
        png = Path(folder) / "stopped.png"
        with patch.object(Path, "is_file", autospec=True, side_effect=lambda path: path == png):
            for change in ({"status": "failed"}, {"error": "device lost"},
                           *({"logs": [marker]} for marker in watcher.STOP_MARKERS)):
                with self.subTest(change=change):
                    report = snapshot(artifacts_dir=folder, **change)
                    logs = report["report"]["logs"]
                    logs[:0] = [str(n) for n in range(30)]
                    code, output = self.run_watcher([report], [0])
                    self.assertEqual(code, 1)
                    self.assertEqual(json.loads(output), {
                        "event": "INTERRUPTED", "run_id": "run-1",
                        "status": report["report"]["status"], "error": report["report"]["error"],
                        "confirmed_clears": 0, "confirmed_phases": 0, "confirmed_quests": 0,
                        "artifacts_dir": folder, "stopped_png": str(png.resolve()),
                        "logs_tail": logs[-25:],
                    })

    def test_completion(self):
        for change in ({"status": "completed"}, {"success": True}):
            with self.subTest(change=change):
                code, output = self.run_watcher([snapshot(**change)], [0])
                self.assertEqual(code, 0)
                self.assertEqual(json.loads(output)["event"], "COMPLETED")

    def test_stall_measured_from_last_progress(self):
        tracker = watcher.Tracker()
        state = snapshot()
        report = state["report"]
        for now, change in enumerate(({}, {"logs": ["wave"]}, {"confirmed_clears": 1},
                                      {"confirmed_phases": 1}, {"confirmed_quests": 1},
                                      {"status": "finishing"})):
            report.update(change)
            self.assertIsNone(watcher.evaluate_snapshot(state, True, tracker, now, 1, 3))
        code, output = self.run_watcher([state] * 3, [0, 359.9, 360])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(output)["event"], "STALLED")

    def test_process_exit(self):
        code, output = self.run_watcher([], [0], alive=False)
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(output)["event"], "PROCESS_OR_API_LOST")

    def test_consecutive_failures_and_cached_diagnostics(self):
        missing = {"report": None}
        for failure, other, event in ((None, missing, "PROCESS_OR_API_LOST"),
                                      (missing, None, "NO_ACTIVE_REPORT")):
            with self.subTest(event=event):
                frames = [snapshot(logs=["last seen"]), failure, failure, other,
                          failure, failure, failure]
                with patch.object(watcher, "evaluate_snapshot",
                                  wraps=watcher.evaluate_snapshot) as evaluate:
                    code, output = self.run_watcher(frames, range(len(frames)))
                self.assertEqual(evaluate.call_count, len(frames))
                self.assertEqual(code, 1)
                summary = json.loads(output)
                self.assertEqual(summary["event"], event)
                self.assertEqual(summary["logs_tail"], ["last seen"])

    def test_fetch_cookie_and_http_failure(self):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b'{"report":null}'
        url = "http://localhost/api/quests/status"
        with patch.object(watcher.urllib.request, "urlopen", return_value=response) as open_url:
            for account, cookie in (("abc", "fgomaa_account=abc"), ("", None)):
                self.assertEqual(watcher.fetch_status(url, account), {"report": None})
                request, = open_url.call_args.args
                self.assertEqual(request.get_header("Cookie"), cookie)
            open_url.side_effect = urllib.error.URLError("connection refused")
            self.assertIsNone(watcher.fetch_status(url, ""))

    def test_process_image_exact_match(self):
        with (patch.object(watcher.subprocess, "CREATE_NO_WINDOW", 0, create=True),
              patch.object(watcher.subprocess, "run") as run):
            run.return_value.stdout = '"fgo-maa.EXE","123","Console"'
            self.assertTrue(watcher.is_process_alive("FGO-MAA.exe"))
            run.return_value.stdout = '"old-FGO-MAA.exe","234","Console"'
            self.assertFalse(watcher.is_process_alive("FGO-MAA.exe"))


if __name__ == "__main__":
    unittest.main()
