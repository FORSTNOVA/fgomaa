import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.parser.capture_library import CaptureLibrary
from src.server.accounts import Accounts
from src.server import web_server as web


def _sample_toplogin_cn(svt_id=704000):
    return {
        "cache": {
            "replaced": {
                "globalUser": [{"userId": 10001}],
                "userSvt": [{"svtId": svt_id, "lv": 90}],
                "userEquip": [{"equipId": 20, "lv": 10}],
            }
        },
        "response": [{"nid": "toplogin", "resCode": "00"}],
    }


def _sample_toplogin_jp(svt_id=404200):
    return {
        "cache": {
            "replaced": {
                "userSvt": [{"svtId": svt_id, "lv": 80}],
                "userEquip": [{"equipId": 20, "lv": 5}],
            }
        },
        "response": [{"nid": "toplogin", "resCode": "00"}],
    }


class CaptureLibraryTests(unittest.TestCase):
    def test_save_list_filter_update_delete(self):
        with tempfile.TemporaryDirectory() as tmp:
            lib = CaptureLibrary(Path(tmp) / "captures")
            cn_meta = lib.save_capture(
                _sample_toplogin_cn(704000),
                region="CN",
                account_id="acc1",
                account_name="国服主力",
                source_url="https://le1-ios-fate.bilibiligame.net/ac.php?_key=toplogin",
            )
            jp_meta = lib.save_capture(
                _sample_toplogin_jp(404200),
                region="JP",
                account_id="acc2",
                account_name="日服小号",
                source_url="https://game.fate-go.jp/ac.php",
            )
            self.assertEqual(cn_meta["region"], "CN")
            self.assertEqual(cn_meta["servants"], 1)
            self.assertEqual(jp_meta["region"], "JP")
            self.assertEqual(len(lib.list_captures()), 2)
            self.assertEqual([c["id"] for c in lib.list_captures(region="JP")], [jp_meta["id"]])
            self.assertEqual([c["id"] for c in lib.list_captures(account_id="acc1")], [cn_meta["id"]])

            updated = lib.update_capture(cn_meta["id"], name="国服大号备份")
            self.assertEqual(updated["name"], "国服大号备份")
            meta, raw = lib.get_capture(cn_meta["id"])
            self.assertEqual(meta["name"], "国服大号备份")
            self.assertIn("704000", raw.decode("utf-8"))

            lib.delete_capture(cn_meta["id"])
            self.assertEqual([c["id"] for c in lib.list_captures()], [jp_meta["id"]])

    def test_capture_target_and_apply_routes(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            mgr = Accounts(tmp_path / "accounts")
            cn_acc = mgr.create("国服一号", "CN", "")
            jp_acc = mgr.create("日服一号", "JP", "")
            lib = CaptureLibrary(tmp_path / "captures")
            state = web.GlobalState("CN", account_root=tmp_path / "default_cn")

            def call(method, path, body=None):
                raw = json.dumps(body).encode("utf-8") if body is not None else b""
                headers = {
                    "Host": "127.0.0.1:18888",
                    "Origin": "http://127.0.0.1:18888",
                    "Content-Type": "application/json",
                    "Content-Length": str(len(raw)),
                }
                handler = web.MAARequestHandler.__new__(web.MAARequestHandler)
                handler.path = path
                handler.headers = headers
                handler.rfile = io.BytesIO(raw)
                handler.wfile = io.BytesIO()
                handler.request_version = "HTTP/1.1"
                handler._headers_buffer = []
                handler.send_response = lambda code, msg=None: setattr(handler, "status_code", code)
                handler.send_header = lambda k, v: None
                handler.end_headers = lambda: web.MAARequestHandler.end_headers(handler)
                if method == "GET":
                    handler.do_GET()
                else:
                    handler.do_POST()
                return handler.status_code, handler.wfile.getvalue()

            with patch.object(web, "accounts", mgr), \
                 patch.object(web, "capture_library", lib), \
                 patch.object(web, "region_state", return_value=state), \
                 patch.dict(web._account_states, {}, clear=True), \
                 patch.object(state.capturer, "start", return_value={"success": True, "listening": True}):
                code, raw = call("POST", "/api/capture/start", {
                    "auto_proxy": False,
                    "target_region": "CN",
                    "target_account_id": cn_acc,
                })
                self.assertEqual(code, 200)
                resp = json.loads(raw)
                self.assertEqual(resp["target"]["account_id"], cn_acc)
                self.assertEqual(resp["target"]["region"], "CN")

                state.capturer.last_capture_url = "https://le1-ios-fate.bilibiligame.net/ac.php?_key=toplogin"
                svt_cnt, _ = state.handle_captured_account(_sample_toplogin_cn(704000))
                self.assertEqual(svt_cnt, 1)
                self.assertTrue((mgr.folder(cn_acc) / "data/user_account.json").is_file())

                code, raw = call("GET", f"/api/captures?region=CN&account_id={cn_acc}")
                self.assertEqual(code, 200)
                listed = json.loads(raw)["captures"]
                self.assertEqual(len(listed), 1)
                cid = listed[0]["id"]

                # Download raw captured JSON
                code, dl_raw = call("GET", f"/api/captures/download?id={cid}")
                self.assertEqual(code, 200)
                self.assertIn("704000", dl_raw.decode("utf-8"))

                # Save a JP capture and apply it to jp_acc
                jp_meta = lib.save_capture(_sample_toplogin_jp(404200), region="JP")
                code, raw = call("POST", "/api/captures/apply", {
                    "id": jp_meta["id"],
                    "region": "JP",
                    "account_id": jp_acc,
                })
                self.assertEqual(code, 200)
                self.assertTrue(json.loads(raw)["success"])
                self.assertTrue((mgr.folder(jp_acc) / "data/user_account.json").is_file())

                # Update metadata & delete
                code, raw = call("POST", "/api/captures/update", {"id": cid, "name": "重命名抓包"})
                self.assertEqual(code, 200)
                self.assertEqual(json.loads(raw)["capture"]["name"], "重命名抓包")

                code, raw = call("POST", "/api/captures/delete", {"id": cid})
                self.assertEqual(code, 200)
                self.assertEqual(len(lib.list_captures(region="CN")), 0)
