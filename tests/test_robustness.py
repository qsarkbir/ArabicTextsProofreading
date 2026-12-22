"""Failures the local version must survive: dropped connections, sleep, locked files, a second start, missing credentials."""
import socket
import sys
import tempfile
import threading
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from proofreader import net, ocr, server, store
from proofreader.presence import Presence


class FakeRemote(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == '/short':  # promises more than it sends
            self.send_response(200)
            self.send_header('Content-Length', '100000')
            self.end_headers()
            self.wfile.write(b'%PDF' + b'x' * 1000)
        elif self.path == '/silent':
            self.server.release.wait(5)
        else:
            body = '\u0646\u0635'.encode('cp1256') if self.path == '/cp1256' else b'<html>'
            self.send_response(200)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)


class NetworkTests(unittest.TestCase):
    def setUp(self):
        self.remote = ThreadingHTTPServer(('127.0.0.1', 0), FakeRemote)
        self.remote.release = threading.Event()
        threading.Thread(target=self.remote.serve_forever, daemon=True).start()
        self.base = f'http://127.0.0.1:{self.remote.server_address[1]}'
        opener = net.urllib.request.build_opener(net.urllib.request.ProxyHandler({}))
        for p in (patch.object(net, 'ALLOWED', ('127.0.0.1',)), patch.object(net, '_opener', opener)):
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        self.remote.release.set()
        self.remote.shutdown()
        self.remote.server_close()

    def test_a_download_cut_short_is_an_error_and_leaves_no_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(net.FetchError, '途中で切れました'):
                net.download(self.base + '/short', Path(tmp) / 'x.pdf', 10 ** 6)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_every_failure_is_a_fetch_error(self):
        for call in (lambda: net.get_bytes(self.base + '/silent', timeout=0.2), lambda: net.get_bytes(self.base + '/short'),
                     lambda: net.get_text(self.base + '/cp1256'), lambda: net.get_json(self.base + '/html')):
            with self.assertRaises(net.FetchError):
                call()


class SleepTests(unittest.TestCase):
    def watch(self, times):
        """Run server.watch over the given clock; True if it shut the server down."""
        class Stop(Exception):
            pass
        p, clock, stopped = Presence(), iter(times), []
        p.beat('tab', 0)

        def monotonic():
            try:
                return next(clock)
            except StopIteration:
                raise Stop
        srv = types.SimpleNamespace(shutdown=lambda: stopped.append(1))
        with patch.object(server, 'time', types.SimpleNamespace(sleep=lambda s: None, monotonic=monotonic)):
            try:
                server.watch(srv, p)
            except Stop:
                pass
        return bool(stopped)

    def test_an_open_tab_survives_the_computer_sleeping(self):
        self.assertFalse(self.watch([0, 5, 3600, 3605, 3700]))

    def test_a_silent_tab_still_ends_the_server(self):
        self.assertTrue(self.watch(range(0, 300, 5)))
        self.assertTrue(self.watch([0, 5, *range(3600, 3900, 5)]))


class StartTests(unittest.TestCase):
    def test_already_running_recognises_only_this_app(self):
        for handler, expected in ((server.Handler, True), (FakeRemote, False)):
            srv = ThreadingHTTPServer(('127.0.0.1', 0), handler)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            try:
                self.assertIs(server.already_running(f'http://127.0.0.1:{srv.server_address[1]}/'), expected)
            finally:
                srv.shutdown()
                srv.server_close()

    def test_second_start_opens_the_running_app_or_explains(self):
        with socket.socket() as taken:
            taken.bind(('127.0.0.1', 0))
            taken.listen()
            port = taken.getsockname()[1]
            with patch.object(sys, 'argv', ['proofreader', '--port', str(port)]), patch.object(server, 'venv_python', return_value=None), \
                    patch.object(server, 'load_env', return_value=[]), patch.object(server.webbrowser, 'open') as opened, patch('builtins.print'):
                with patch.object(server, 'already_running', return_value=True):
                    server.main()
                opened.assert_called_once_with(f'http://127.0.0.1:{port}/')
                with patch.object(server, 'already_running', return_value=False), self.assertRaisesRegex(SystemExit, '--port'):
                    server.main()


class FileAndInputTests(unittest.TestCase):
    def test_write_waits_for_a_file_that_is_briefly_open(self):
        real, calls = store.os.replace, []

        def replace(a, b):
            calls.append(1)
            if len(calls) < 3:
                raise PermissionError('in use')
            real(a, b)
        with tempfile.TemporaryDirectory() as tmp, patch.object(store.time, 'sleep'):
            path = Path(tmp) / 'work.json'
            with patch.object(store.os, 'replace', side_effect=replace):
                store._write_json(path, {'a': 1})
            self.assertEqual(path.read_text(encoding='utf-8'), '{\n "a": 1\n}')
            with patch.object(store.os, 'replace', side_effect=PermissionError('in use')), self.assertRaises(PermissionError):
                store._write_json(path, {'a': 2})
            self.assertEqual(path.read_text(encoding='utf-8'), '{\n "a": 1\n}')

    def test_upload_of_a_non_utf8_file_is_explained(self):
        h = types.SimpleNamespace(headers={}, body=lambda: '\u0646\u0635 PageV01P001'.encode('cp1256'))
        with self.assertRaisesRegex(server.ApiError, 'UTF-8'):
            server.create_from_file(h)

    def test_missing_api_key_is_explained(self):
        def create(**kwargs):
            raise TypeError('"Could not resolve authentication method. Expected one of api_key ..."')
        names = ('AuthenticationError', 'RateLimitError', 'APIStatusError', 'APIConnectionError')
        client = types.SimpleNamespace(beta=types.SimpleNamespace(messages=types.SimpleNamespace(create=create)))
        fake = types.SimpleNamespace(Anthropic=lambda: client, **{n: type(n, (Exception,), {}) for n in names})
        with patch.dict(sys.modules, {'anthropic': fake}), self.assertRaisesRegex(ocr.OCRUnavailable, 'ANTHROPIC_API_KEY'):
            ocr.transcribe(b'x')


if __name__ == '__main__':
    unittest.main()
