"""The urllib wrapper: which failures it retries, how long it waits, and what it never logs."""

import logging
import socket
import threading
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from garmin_export import http

TOKEN = "secret-garmin-jwt"


class Scripted(BaseHTTPRequestHandler):
    """Answers each request with the next (status, headers, body) of server.script."""

    log_message = lambda *a: None  # noqa: E731

    def do_GET(self):
        self.server.seen.append((self.path, dict(self.headers)))
        status, headers, body = self.server.script.pop(0)
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class RequestTest(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Scripted)
        self.server.script, self.server.seen = [], []
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/wellness?date=2026-12-10"
        sleep = mock.patch("time.sleep")
        self.sleep = sleep.start()
        self.addCleanup(sleep.stop)

    def get(self, *script, **kwargs):
        self.server.script = list(script)
        return http.request("GET", self.url, **kwargs)

    def test_retries_server_errors_with_exponential_backoff(self):
        response = self.get((503, {}, b""), (502, {}, b""), (200, {}, b'{"ok": true}'))
        self.assertEqual({"ok": True}, response.json())
        self.assertEqual([mock.call(1), mock.call(2)], self.sleep.call_args_list)

    def test_honours_retry_after_within_a_cap(self):
        self.get((429, {"Retry-After": "7"}, b""), (429, {"Retry-After": "99999"}, b""), (200, {}, b""))
        self.assertEqual([mock.call(7), mock.call(http.MAX_RETRY_AFTER_SECONDS)], self.sleep.call_args_list)

    def test_empty_body_is_none(self):
        self.assertIsNone(self.get((200, {}, b"  \n")).json())

    def test_client_errors_are_not_retried_and_hide_the_token(self):
        with self.assertRaises(http.HttpError) as ctx:
            self.get((400, {}, b"bad request"), auth=f"Bearer {TOKEN}")
        self.assertEqual(400, ctx.exception.status)
        self.assertNotIn(TOKEN, str(ctx.exception))
        self.sleep.assert_not_called()

    def test_gives_up_after_the_last_retry(self):
        with self.assertRaises(http.HttpError) as ctx:
            self.get(*[(500, {}, b"down")] * 3, retries=2)
        self.assertEqual(500, ctx.exception.status)
        self.assertEqual(2, self.sleep.call_count)

    def test_network_errors_are_retried_then_raised(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            closed = f"http://127.0.0.1:{s.getsockname()[1]}/wellness"
        with self.assertRaises(urllib.error.URLError):
            http.request("GET", closed, retries=1, timeout=2)
        self.assertEqual(1, self.sleep.call_count)

    def test_debug_log_and_warnings_never_contain_the_token(self):
        with self.assertLogs("garmin_export.http", logging.DEBUG) as logs:
            self.get((503, {}, b""), (200, {}, b"x" * 2048), auth=f"Bearer {TOKEN}")
        self.assertTrue(any("2.0 KiB" in line for line in logs.output), logs.output)
        self.assertFalse(any(TOKEN in line for line in logs.output), logs.output)

    def test_credentials_go_in_an_unredirected_header(self):
        self.get((200, {}, b""), auth="Bearer abc")
        self.assertEqual("Bearer abc", self.server.seen[0][1]["Authorization"])
        self.assertTrue(self.server.seen[0][1]["User-Agent"].startswith("garmin-export/"))
        with self.assertRaises(AssertionError):
            http.request("GET", self.url, headers={"Authorization": "x"})
        with self.assertRaises(AssertionError):
            http.request("GET", "/relative")


if __name__ == "__main__":
    unittest.main()
