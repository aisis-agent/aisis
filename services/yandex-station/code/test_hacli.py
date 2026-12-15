"""aisis-ha-cli answers a service call inside the quasar container's 3 s fetch timeout even when Home Assistant hangs, and says
nothing about WHY Home Assistant is silent.

2026-11-15 21:33: HA did not answer, ha-cli waited its 5 s probe timeout before queueing (202), quasar had aborted at 3 s and told the
owner the command failed; ha-cli then replayed it and the command ran. 2026-11-19 21:21: a service call that took longer than ha-cli's
2 s was treated as «Home Assistant is down», queued and announced as a reboot although the light had already gone off. A hung Home
Assistant now gets an honest «no answer» (504) inside the budget, never a queue entry and never a cause (test_hacli_verify.py has the
verification scenarios).
"""
import http.client
import io
import json
import os
import socket
import tempfile
import threading
import time
import unittest
import unittest.mock
import urllib.response
from http.server import ThreadingHTTPServer
from pathlib import Path

_TMP = tempfile.TemporaryDirectory()
os.environ.setdefault("AISIS_HACLI_HA_URL", "http://127.0.0.1:1")
os.environ["AISIS_HACLI_CACHE"] = os.path.join(_TMP.name, "cache.json")
os.environ["AISIS_HACLI_OUTAGES"] = os.path.join(_TMP.name, "outages.json")
os.environ["AISIS_HACLI_JOURNAL"] = os.path.join(_TMP.name, "journal.jsonl")

import hacli  # noqa: E402  (reads its config from the environment at import)

QUASAR_FETCH_TIMEOUT_S = 3.0  # FETCH_TIMEOUT_MS in the quasar container's ha-intents.ts


class HangingHomeAssistant:
    """Accepts connections and never answers: what a wedged or overloaded HA looks like to a client."""

    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.sock.settimeout(0.05)
        self.held = []
        self.stopping = threading.Event()
        self.thread = threading.Thread(target=self._accept)
        self.thread.start()

    def _accept(self):
        while not self.stopping.is_set():
            try:
                self.held.append(self.sock.accept()[0])
            except socket.timeout:
                continue
            except OSError:
                return

    @property
    def url(self):
        return "http://127.0.0.1:%d" % self.sock.getsockname()[1]

    def close(self):
        self.stopping.set()
        self.thread.join()
        self.sock.close()
        for conn in self.held:
            conn.close()


class ServiceCallWhileHaHangs(unittest.TestCase):
    def setUp(self):
        ha = HangingHomeAssistant()
        self.addCleanup(ha.close)
        patch_url = unittest.mock.patch.object(hacli, "HA_URL", ha.url)
        patch_url.start()
        self.addCleanup(patch_url.stop)
        patch_avail = unittest.mock.patch.object(hacli, "_avail", hacli.Availability())
        patch_avail.start()
        self.addCleanup(patch_avail.stop)
        self.addCleanup(hacli._queue.clear)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), hacli.Handler)
        self.server.daemon_threads = True
        thread = threading.Thread(target=self.server.serve_forever)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def post(self, path, body):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=QUASAR_FETCH_TIMEOUT_S)
        started = time.monotonic()
        try:
            conn.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
            response = conn.getresponse()
            return response.status, json.loads(response.read()), {k.lower(): v for k, v in response.getheaders()}, time.monotonic() - started
        finally:
            conn.close()

    def test_hung_home_assistant_is_answered_before_the_callers_timeout_without_a_cause(self):
        call = {"entity_id": "climate.ac", "hvac_mode": "cool"}
        status, answer, headers, elapsed = self.post("/api/services/climate/set_hvac_mode", call)
        self.assertEqual(status, 504)
        self.assertEqual((headers["x-aisis-verify"], headers["x-aisis-verify-reason"]), ("unknown", "ha_no_answer"))
        self.assertLess(elapsed, QUASAR_FETCH_TIMEOUT_S)
        self.assertEqual(answer["error"], "ha_no_answer")
        self.assertNotIn("queued", answer)                         # not queued behind the speaker's back, not announced as a restart
        self.assertNotIn("x-aisis-queue", headers)
        self.assertNotIn("x-aisis-down", headers)
        self.assertEqual(hacli._queue, [])

    def test_client_timeout_stays_below_the_quasar_fetch_timeout(self):
        self.assertLess(hacli.CLIENT_TIMEOUT_S, QUASAR_FETCH_TIMEOUT_S)
        self.assertLess(hacli.CALL_BUDGET_S, QUASAR_FETCH_TIMEOUT_S)


class RefreshCadence(unittest.TestCase):
    def probe_times(self, *, refuses_connections=False, request_during_wait=False):
        class ProbesComplete(Exception):
            pass

        now = 0.0
        attempts = []
        waits = 0
        wake = threading.Event()

        def open_home_assistant(request, *args, **kwargs):
            if request.selector == "/api/states":
                attempts.append(now)
            if refuses_connections:
                raise ConnectionRefusedError
            return urllib.response.addinfourl(io.BytesIO(b"[]"), {}, request.full_url, 200)

        # Advance virtual time only when the real event would block.
        def wait_for_refresh(timeout):
            nonlocal now, waits, refuses_connections
            waits += 1
            if waits == 3:
                raise ProbesComplete
            if waits == 1 and request_during_wait:
                now += 1.0
                timeout -= 1.0
                refuses_connections = True
                self.request_config()
            if wake.is_set():
                return True
            now += timeout
            return False

        with tempfile.TemporaryDirectory() as tmp:
            with (
                unittest.mock.patch.multiple(
                    hacli, HA_URL="http://127.0.0.1:1", HA_TOKEN=None,
                    CACHE_FILE=Path(tmp, "cache.json"),
                    JOURNAL=hacli.ha_action_log.Journal(Path(tmp, "journal.jsonl"), stream=io.StringIO()),
                    _avail=hacli.Availability(), _queue=[], _wake=wake,
                ),
                unittest.mock.patch("urllib.request.urlopen", new=open_home_assistant),
                unittest.mock.patch.object(wake, "wait", new=wait_for_refresh),
                self.assertRaises(ProbesComplete),
            ):
                hacli.refresh_loop()
        return attempts

    def request_config(self):
        client, peer = socket.socketpair()
        with client, peer:
            client.sendall(b"GET /api/config HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n")
            hacli.Handler(peer, ("127.0.0.1", 0), None)
            with http.client.HTTPResponse(client) as response:
                response.begin()
                self.assertEqual(response.status, 503)
                self.assertEqual(json.load(response), {"error": "refused"})

    def test_refused_background_probes_wait_between_attempts(self):
        self.assertEqual(self.probe_times(refuses_connections=True), [0.0, 3.0, 6.0])

    def test_successful_background_probes_use_the_up_interval(self):
        self.assertEqual(self.probe_times(), [0.0, 30.0, 60.0])

    def test_unanswered_inbound_request_interrupts_the_refresh_wait(self):
        self.assertEqual(self.probe_times(request_during_wait=True), [0.0, 1.0, 4.0])


if __name__ == "__main__":
    unittest.main()
