import gzip
import http.client
import io
import socket
import socketserver
import threading
import unittest
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from src.parser.packet_capturer import FGOPacketCapturer, _connect_with_dns_fallback, _decompress_response_body


class _StubUpstreamHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_GET(self):
        if self.path == "/not-modified":
            self.send_response(304, "Not Modified")
            self.end_headers()
            return
        if self.path == "/partial":
            body = b"chunk"
            self.send_response(206, "Partial Content")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404, "Not Found")
        self.send_header("Content-Length", "0")
        self.end_headers()


class PacketCapturerTests(unittest.TestCase):
    def test_response_body_compression(self):
        body = '{"name": "从者"}'.encode()
        for window_bits in (-15, 15):
            compressor = zlib.compressobj(wbits=window_bits)
            compressed = compressor.compress(body) + compressor.flush()
            for encoding in ("deflate", ""):
                with self.subTest(window_bits=window_bits, encoding=encoding):
                    self.assertEqual(_decompress_response_body(compressed, encoding), body)
        for encoding in ("gzip", ""):
            self.assertEqual(_decompress_response_body(gzip.compress(body), encoding), body)
        for plain in (body, b"YWJjZA==", b"\x00\xff"):
            self.assertEqual(_decompress_response_body(plain), plain)
        with self.assertRaises(zlib.error):
            _decompress_response_body(b"broken", "deflate")

    def test_su_fallback_injects_ca_when_adb_root_fails(self):
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append((cmd, kwargs.get("input")))
            class R:
                returncode = 0
                stdout = ""
                stderr = ""
            r = R()
            if cmd[3:] == ["root"]:
                r.stdout = "adbd cannot run as root in production builds"
            elif cmd[3:] == ["shell", "id"]:
                r.stdout = "uid=2000(shell) gid=2000(shell)"
            elif cmd[3:] == ["shell", "su", "-c", "id"]:
                r.stdout = "uid=0(root) gid=0(root) context=u:r:magisk:s0"
            elif cmd[3:] == ["shell", "su"] and kwargs.get("input"):
                r.stdout = "INJECT_OK"
            return r

        capturer = FGOPacketCapturer(port=0)
        with patch("src.parser.packet_capturer.subprocess.run", side_effect=fake_run):
            target = capturer._inject_emulator_ca_and_proxy("adb", "ca168055")
        self.assertTrue(capturer.ca_injected)
        self.assertTrue(capturer.proxy_auto_set)
        self.assertEqual(target, "127.0.0.1:0")
        self.assertTrue(any(c[3:] == ["shell", "su"] and inp and "INJECT_OK" in inp for c, inp in calls))

    def test_non_rooted_device_does_not_mount_broken_proxy(self):
        logs = []

        def fake_run(cmd, **kwargs):
            class R:
                returncode = 0
                stdout = ""
                stderr = ""
            r = R()
            if cmd[3:] == ["root"]:
                r.stdout = "adbd cannot run as root in production builds"
            elif cmd[3:] == ["shell", "id"]:
                r.stdout = "uid=2000(shell)"
            return r

        capturer = FGOPacketCapturer(port=0, log_callback=logs.append)
        with patch("src.parser.packet_capturer.subprocess.run", side_effect=fake_run):
            capturer._inject_emulator_ca_and_proxy("adb", "plain_phone")
        self.assertFalse(capturer.ca_injected)
        self.assertFalse(capturer.proxy_auto_set)
        self.assertTrue(any("未获取 Root 权限" in m for m in logs))

    def test_http_forwarding_preserves_304_206_404(self):
        upstream = ThreadingHTTPServer(("127.0.0.1", 0), _StubUpstreamHandler)
        up_port = upstream.server_address[1]
        threading.Thread(target=upstream.serve_forever, daemon=True).start()

        capturer = FGOPacketCapturer(port=0)
        res = capturer.start(auto_set_proxy=False, local_only=True)
        proxy_port = capturer.server.server_address[1]
        try:
            self.assertTrue(res["success"])
            conn = http.client.HTTPConnection("127.0.0.1", proxy_port, timeout=5)
            for path, expected_status, expected_body in [
                (f"http://127.0.0.1:{up_port}/not-modified", 304, b""),
                (f"http://127.0.0.1:{up_port}/partial", 206, b"chunk"),
                (f"http://127.0.0.1:{up_port}/missing", 404, b""),
            ]:
                conn.request("GET", path, headers={"Host": f"127.0.0.1:{up_port}"})
                resp = conn.getresponse()
                body = resp.read()
                self.assertEqual(resp.status, expected_status)
                self.assertEqual(body, expected_body)
            conn.close()
        finally:
            capturer.stop(restore_proxy=False)
            upstream.shutdown()
            upstream.server_close()

    def test_dns_fallback_uses_doh_on_gaierror(self):
        calls = []

        def fake_create(addr, timeout=20.0):
            calls.append(addr)
            if addr[0] == "broken.bilibiligame.net":
                raise socket.gaierror(11001, "getaddrinfo failed")
            return "MOCK_SOCK"

        with patch("src.parser.packet_capturer.socket.create_connection", side_effect=fake_create), \
             patch("src.parser.packet_capturer._doh_resolve_ipv4", return_value="112.48.121.58"):
            sock = _connect_with_dns_fallback("broken.bilibiligame.net", 443)
        self.assertEqual(sock, "MOCK_SOCK")
        self.assertEqual(calls, [("broken.bilibiligame.net", 443), ("112.48.121.58", 443)])
