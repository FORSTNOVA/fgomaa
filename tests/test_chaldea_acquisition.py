"""Stage-one acquisition tests use only synthetic exports and an injected ADB runner."""
import base64
import codecs
import gzip
import hashlib
import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
import zlib
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import quote

from src.parser.chaldea_acquisition import (
    decode_chaldea_source, detect_payload_region, list_chaldea_backup_users,
    prepare_import_payload, select_chaldea_backup_user,
)
from src.workflows.account_acquisition import (
    CHALDEA_DEVICE_BACKUPS, AccountAcquisitionManager, scan_import_directory, sync_from_device_chaldea,
)


def snapshot(code, stamp=10):
    tables = {"userGame": [{"name": "合成账号", "friendCode": code}],
              "userSvt": [{"id": 1, "svtId": 704000}], "userQuest": []}
    return {"cache": {"serverTime": stamp, "replaced": tables}}


class OfflineTests(unittest.TestCase):
    def test_encodings(self):
        data = {"name": "合成", "items": [1]}
        raw = json.dumps(data, ensure_ascii=False).encode()
        compressor = zlib.compressobj(wbits=-15)
        streams = [raw, gzip.compress(raw), zlib.compress(raw), compressor.compress(raw) + compressor.flush()]
        for stream in streams:
            encoded = base64.b64encode(stream).decode()
            wrapped = quote(" \n".join((encoded[:4], encoded[4:].rstrip("="))), safe="")
            for source in (stream, wrapped, wrapped.encode()):
                with self.subTest(source=source):
                    self.assertEqual(decode_chaldea_source(source), data)
        self.assertEqual(decode_chaldea_source(codecs.BOM_UTF8 + raw), data)
        self.assertEqual(decode_chaldea_source(" [1] "), [1])
        for obj in (data, []):
            self.assertIs(decode_chaldea_source(obj), obj)

    def test_corrupt(self):
        for bad in (b"\xff\xfe", "!!!!", "{oops}", gzip.compress(b"bad"), "MQ==", b""):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                decode_chaldea_source(bad)

    def test_backup_selection(self):
        backup = {"users": [{"name": "A", "region": "cn", "servants": {"1": {}}},
                            {"name": "B", "servants": []}], "curUserKey": 1}
        self.assertEqual(list_chaldea_backup_users(backup), [
            dict(index=0, name="A", region="CN", servant_count=1, is_current=False),
            dict(index=1, name="B", region="JP", servant_count=0, is_current=True)])
        data, summary = prepare_import_payload(backup, user_index=0)
        self.assertEqual(data["curUserKey"], 0)
        self.assertEqual(backup["curUserKey"], 1)
        self.assertTrue(summary["backup_users"][0]["is_current"])
        self.assertEqual(summary["master_name"], "A")
        with self.assertRaisesRegex(ValueError, "JP.*CN"):
            prepare_import_payload(backup)
        for bad in (-1, 2, True, "0"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                select_chaldea_backup_user(backup, bad)
        single = {"servants": {}}
        self.assertIs(select_chaldea_backup_user(single, 9), single)
        self.assertEqual(list_chaldea_backup_users(single), [])

    def test_regions_and_metadata(self):
        for game, marker, expected in [({}, {}, None), ({}, {"globalUser": []}, "CN"),
                                       ({"rkchannel": "1000"}, {}, "CN"),
                                       ({"friendCode": 123456789012}, {}, "CN"),
                                       ({"friendCode": "001234567"}, {}, "JP_OR_NA")]:
            tables = {"userGame": [game], **marker}
            self.assertEqual(detect_payload_region({"cache": {"replaced": tables}}), expected)
        cn, jp = snapshot("123456789012"), snapshot("001234567")
        for data, target in ((cn, "JP"), (jp, "CN")):
            with self.assertRaisesRegex(ValueError, "区服"):
                prepare_import_payload(data, target_region=target)
        _, summary = prepare_import_payload(jp, target_region="jp", require_full_roster=True)
        self.assertEqual(summary, dict(source_type="toplogin", detected_region="JP_OR_NA",
                                       master_name="合成账号", friend_code="001234567", server_time=10,
                                       quest_records_complete=True, has_full_roster=True))

    def test_har_uses_region_of_selected_snapshot_and_rejects_delta(self):
        cn, jp = snapshot("123456789012", 11), snapshot("001234567", 12)
        delta = {"cache": {"updated": cn["cache"]["replaced"], "serverTime": 13}}

        def har(*docs):
            return {"log": {"entries": [{"response": {"content": {"text": json.dumps(doc)}}} for doc in docs]}}

        archive = har(jp, cn, delta)
        with self.assertRaisesRegex(ValueError, "区服"):
            prepare_import_payload(archive)
        _, summary = prepare_import_payload(archive, target_region="JP", require_full_roster=True)
        self.assertEqual((summary["source_type"], summary["server_time"]), ("har", 12))
        for doc in (delta, har(delta)):
            with self.assertRaises(ValueError):
                prepare_import_payload(doc, require_full_roster=True)


class DeviceTests(unittest.TestCase):
    def test_success(self):
        data = snapshot("001234567")
        callback = Mock(return_value="stored")

        def run(cmd, *, capture_output, timeout):
            self.assertEqual(cmd[:3], ["adb", "-s", "selected"])
            if cmd[3:] == ["shell", "echo", "fgomaa"]:
                return subprocess.CompletedProcess(cmd, 0, b"fgomaa\n", b"")
            self.assertEqual(cmd[3], "pull")
            if cmd[4] == CHALDEA_DEVICE_BACKUPS[0]:
                return subprocess.CompletedProcess(cmd, 1, b"", b"does not exist")
            self.assertEqual(cmd[4], CHALDEA_DEVICE_BACKUPS[1])
            Path(cmd[5]).write_text(json.dumps(data))
            return subprocess.CompletedProcess(cmd, 0, b"", b"")

        manager = AccountAcquisitionManager()
        runner = Mock(side_effect=run)
        result = manager.run_device_sync("adb", "selected", callback, region="JP", runner=runner)
        callback.assert_called_once_with(data)
        self.assertEqual(runner.call_count, 3)
        self.assertEqual(result["source"], CHALDEA_DEVICE_BACKUPS[1])
        self.assertTrue(result["success"])
        self.assertEqual(result["profile"], "stored")
        self.assertEqual(manager.status()["last_summary"], result["summary"])
        self.assertFalse(manager.status()["syncing"])

    def test_path_and_serial(self):
        runner = Mock()
        for serial, path in [(" ", None), ("a", "/sdcard/Download/../private/export"),
                             ("a", "/sdcard/Downloads/x"), ("a", "")]:
            with self.assertRaises(ValueError):
                sync_from_device_chaldea("adb", serial, Mock(), remote_file=path, runner=runner)
        runner.assert_not_called()

    def test_shell_missing_and_permission_errors(self):
        ok = subprocess.CompletedProcess([], 0, b"fgomaa", b"")
        manager = AccountAcquisitionManager()
        for responses, error in [([subprocess.CompletedProcess([], 0, b"", b"offline")], RuntimeError),
                                 ([ok, subprocess.CompletedProcess([], 1, b"", b"No such file")], FileNotFoundError),
                                 ([ok, subprocess.CompletedProcess([], 1, b"", b"Permission denied")], RuntimeError)]:
            callback = Mock()
            with self.assertRaises(error):
                manager.run_device_sync("adb", "a", callback, remote_file="/sdcard/Documents/backup.dat",
                                        runner=Mock(side_effect=responses))
            callback.assert_not_called()
            self.assertTrue(manager.status()["last_error"])
            self.assertFalse(manager.status()["syncing"])


class DirectoryTests(unittest.TestCase):
    def test_watch_recovers_when_incomplete_file_is_replaced(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "export.json")
            path.write_bytes(b"{")
            imported = threading.Event()
            def save(data):
                imported.set()
                return data

            callback = Mock(side_effect=save)
            manager = AccountAcquisitionManager()
            manager.start_watch(path.parent, callback, interval_sec=0.01)
            try:
                deadline = time.monotonic() + 3
                while not manager.status()["last_error"] and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertEqual(manager.status()["last_error"][0]["file"], str(path))
                self.assertEqual(manager.status()["processed_count"], 0)
                path.write_bytes(b"[1]")
                self.assertTrue(imported.wait(3))
            finally:
                manager.stop_watch()
            callback.assert_called_once_with([1])
            self.assertEqual(manager.status()["processed_count"], 1)
            self.assertIsNone(manager.status()["last_error"])

    def test_order_errors_and_deduplication(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            files = [("old.json", b"[1]"), ("copy.txt", b"[2]"), ("new.DAT", b"[2]"),
                     ("broken.har", b"!!!"), ("excluded.exe", b"[4]")]
            for stamp, (name, content) in enumerate(files, 1):
                path = directory / name
                path.write_bytes(content)
                os.utime(path, (stamp, stamp))
            callback = Mock(return_value="stored")
            seen = set()

            def scan():
                return scan_import_directory(directory, callback, processed_hashes=seen)

            result = scan()
            self.assertEqual(result["file"], str(directory / "new.DAT"))
            self.assertEqual(result["sha256"], hashlib.sha256(b"[2]").hexdigest())
            self.assertEqual(result["errors"][0]["file"], str(directory / "broken.har"))
            self.assertEqual(scan()["file"], str(directory / "old.json"))
            self.assertEqual(scan(), dict(imported=False, errors=result["errors"]))
            (directory / "broken.har").unlink()
            self.assertEqual(scan(), dict(imported=False, errors=[]))
            self.assertEqual(len(seen), 2)
            self.assertEqual(callback.call_count, 2)

    def test_failed_import_is_retryable(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "backup.json").write_bytes(b"{}")
            seen = set()
            result = scan_import_directory(Path(tmp), Mock(return_value=None), processed_hashes=seen)
            self.assertTrue(result["errors"])
            self.assertFalse(seen)
            self.assertTrue(scan_import_directory(Path(tmp), Mock(return_value=1), processed_hashes=seen)["imported"])

    def test_watch_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            file = directory / "inbox.json"
            file.write_bytes(b"[]")
            entered = threading.Event()
            manager = AccountAcquisitionManager()

            def save(data):
                entered.set()
                return data

            manager.start_watch(directory, save, "CN", interval_sec=60)
            try:
                self.assertTrue(entered.wait(3))
                self.assertTrue(manager.status()["watching"])
                with self.assertRaises(RuntimeError):
                    manager.start_watch(directory, save)
            finally:
                manager.stop_watch()
            status = manager.status()
            self.assertFalse(status["watching"])
            self.assertEqual(status["processed_count"], 1)
            self.assertEqual(status["last_import_file"], str(file))
            self.assertGreaterEqual(status["last_import_at"], status["last_scan_at"])
            self.assertIsNone(status["last_error"])
