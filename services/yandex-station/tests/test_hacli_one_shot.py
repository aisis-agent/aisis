"""Exercise the real local proxy and recovery loop against synthetic HA only.

A fake upstream accepts a service before dropping its reply. Named media launches
must never enter recovery's queue; other service calls retain their contract.
"""
import importlib.util
import json
import os
from pathlib import Path
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
import urllib.error
import urllib.request

import pytest


SCRIPTS = ['living_room_netflix', 'living_room_youtube', 'living_room_fireplace']


class RecoveryDone(Exception):
    pass


@pytest.fixture(scope='module')
def servers(tmp_path_factory):
    class Upstream(BaseHTTPRequestHandler):
        mode = 'ok'
        received = []
        authorizations = []

        def log_message(self, *args):
            pass

        def do_GET(self):
            self.reply(405 if self.path.startswith('/api/services/') else 200, b'[]')

        def reply(self, status, raw):
            self.send_response(status)
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            if self.path == '/api/template':
                self.reply(200, b'areas')
                return
            self.received.append((self.path, body))
            self.authorizations.append(self.headers.get('Authorization'))
            if self.mode == 'lost':
                self.connection.shutdown(socket.SHUT_RDWR)
                self.connection.close()
            elif self.mode == 'partial':
                self.send_response(200)
                self.send_header('Content-Length', '999')
                self.end_headers()
                self.wfile.write(b'[')
                self.wfile.flush()
                self.connection.shutdown(socket.SHUT_RDWR)
                self.connection.close()
            elif self.mode == 'timeout':
                # The body was accepted before the client times out reading a reply.
                threading.Event().wait(0.15)
                self.close_connection = True
            else:
                self.reply(int(self.mode) if self.mode != 'ok' else 200, b'[]')

    upstream = ThreadingHTTPServer(('127.0.0.1', 0), Upstream)
    root = tmp_path_factory.mktemp('synthetic-hacli')
    source = Path(__file__).parents[1] / 'code' / 'hacli.py'
    with patch.dict(os.environ, {
        'AISIS_HACLI_HA_URL': f'http://127.0.0.1:{upstream.server_port}',
        'AISIS_HACLI_CACHE': str(root / 'cache.json'),
        'AISIS_HACLI_OUTAGES': str(root / 'outages.json'),
    }):
        spec = importlib.util.spec_from_file_location('hacli_under_test', source)
        proxy = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(proxy)
    # A synthetic token proves that the proxy still supplies upstream auth.
    proxy.HA_TOKEN = 'synthetic-upstream-token'
    proxy.HA_TIMEOUT_S = 0.05
    server = ThreadingHTTPServer(('127.0.0.1', 0), proxy.Handler)
    threads = [threading.Thread(target=s.serve_forever, daemon=True)
               for s in (upstream, server)]
    for thread in threads:
        thread.start()
    yield proxy, Upstream, upstream, server
    for s in (server, upstream):
        s.shutdown()
        s.server_close()
    for thread in threads:
        thread.join()


@pytest.fixture
def api(servers):
    proxy, upstream, ha_server, server = servers
    upstream.mode = 'ok'
    upstream.received.clear()
    upstream.authorizations.clear()
    proxy._queue.clear()
    proxy._ha_up = True
    proxy._seen_up = True
    proxy._down_since = None
    proxy._wake.clear()
    return servers


def post(api, path, body):
    server = api[3]
    req = urllib.request.Request(
        f'http://127.0.0.1:{server.server_port}' + path,
        data=json.dumps(body).encode(),
        headers={'Content-Type': 'application/json', 'Authorization': 'Bearer local-client'},
    )
    try:
        response = urllib.request.urlopen(req, timeout=2)
    except urllib.error.HTTPError as error:
        response = error
    with response:
        return response.status, response.read(), response.headers


def recover(proxy):
    # Run one genuine refresh/recovery iteration, stopping only its poll wait.
    with patch.object(proxy._wake, 'wait', side_effect=RecoveryDone):
        with pytest.raises(RecoveryDone):
            proxy.refresh_loop()


@pytest.mark.parametrize('script', SCRIPTS)
@pytest.mark.parametrize('mode', ['lost', 'partial', 'timeout'])
def test_accepted_launch_with_lost_reply_is_unknown_and_never_replayed(api, script, mode):
    proxy, upstream, _, _ = api
    upstream.mode = mode
    status, raw, headers = post(api, '/api/services/script/turn_on',
                                {'entity_id': 'script.' + script})
    assert len(upstream.received) == 1
    upstream.mode = 'ok'
    recover(proxy)
    assert len(upstream.received) == 1, 'recovery dispatched the accepted launch twice'
    assert status == 502, (status, raw)
    assert json.loads(raw) == {'delivery': 'unknown', 'queued': False}
    assert headers['X-Aisis-Delivery'] == 'unknown'
    assert not proxy._queue
    assert upstream.authorizations == ['Bearer synthetic-upstream-token']


@pytest.mark.parametrize('target', [
    ['script.living_room_netflix'],
    ['script.unrelated', 'script.living_room_youtube'],
    'script.unrelated, script.living_room_fireplace',
])
def test_target_collections_cannot_put_a_launch_in_recovery(api, target):
    proxy, upstream, _, _ = api
    upstream.mode = 'lost'
    status, raw, _ = post(api, '/api/services/script/turn_on', {'entity_id': target})
    assert status == 502, (status, raw)
    assert not proxy._queue
    upstream.mode = 'ok'
    recover(proxy)
    assert len(upstream.received) == 1


@pytest.mark.parametrize('script', SCRIPTS)
def test_direct_script_service_is_also_non_replayable(api, script):
    proxy, upstream, _, _ = api
    upstream.mode = 'lost'
    status, raw, _ = post(api, '/api/services/script/' + script, {})
    assert status == 502, (status, raw)
    assert not proxy._queue
    upstream.mode = 'ok'
    recover(proxy)
    assert len(upstream.received) == 1


def test_unreachable_launch_is_not_deferred_until_recovery(api):
    proxy, upstream, _, _ = api
    # A bound non-listening socket is a real refused connection, not a device.
    with socket.socket() as refused:
        refused.bind(('127.0.0.1', 0))
        with patch.object(proxy, 'HA_URL', f'http://127.0.0.1:{refused.getsockname()[1]}'):
            status, raw, _ = post(api, '/api/services/script/turn_on',
                                 {'entity_id': 'script.living_room_netflix'})
    assert status == 502, (status, raw)
    assert json.loads(raw)['delivery'] == 'unknown'
    assert not proxy._queue
    recover(proxy)
    assert upstream.received == []


@pytest.mark.parametrize('path,body', [
    ('/api/services/light/turn_on', {'entity_id': 'light.synthetic'}),
    ('/api/services/script/turn_on', {'entity_id': 'script.unrelated'}),
])
def test_replayable_calls_keep_queue_and_recovery_contract(api, path, body):
    proxy, upstream, _, _ = api
    upstream.mode = 'lost'
    status, raw, headers = post(api, path, body)
    assert status == 202
    assert json.loads(raw)['queued'] is True
    assert headers['X-Aisis-Queue'] == '1'
    assert len(proxy._queue) == 1
    upstream.mode = 'ok'
    recover(proxy)
    assert upstream.received == [(path, body), (path, body)]
    assert not proxy._queue
    assert upstream.authorizations == ['Bearer synthetic-upstream-token'] * 2


@pytest.mark.parametrize('status', [200, 202, 400, 401, 403, 500])
def test_real_upstream_status_is_preserved_without_queue(api, status):
    proxy, upstream, _, _ = api
    upstream.mode = str(status)
    actual, raw, headers = post(api, '/api/services/script/turn_on',
                                {'entity_id': 'script.living_room_netflix'})
    assert actual == status
    assert raw == b'[]'
    assert headers.get('X-Aisis-Delivery') is None
    assert not proxy._queue
    assert upstream.authorizations == ['Bearer synthetic-upstream-token']


def test_recovery_keeps_a_replayable_call_but_not_a_launch(api):
    proxy, upstream, _, _ = api
    upstream.mode = 'lost'
    ordinary = ('/api/services/light/turn_on', {'entity_id': 'light.synthetic'})
    launch = ('/api/services/script/turn_on', {'entity_id': 'script.living_room_netflix'})
    post(api, *ordinary)
    post(api, *launch)
    upstream.mode = 'ok'
    recover(proxy)
    assert upstream.received.count(ordinary) == 2
    assert upstream.received.count(launch) == 1
    assert not proxy._queue


def test_failed_probe_preserves_existing_queue_then_recovers(api):
    proxy, upstream, _, _ = api
    upstream.mode = 'lost'
    ordinary = ('/api/services/light/turn_on', {'entity_id': 'light.synthetic'})
    post(api, *ordinary)
    with socket.socket() as refused:
        refused.bind(('127.0.0.1', 0))
        with patch.object(proxy, 'HA_URL', f'http://127.0.0.1:{refused.getsockname()[1]}'):
            recover(proxy)
    assert len(proxy._queue) == 1
    assert len(upstream.received) == 1
    upstream.mode = 'ok'
    recover(proxy)
    assert upstream.received == [ordinary, ordinary]
    assert not proxy._queue


ACTIVATION_PATHS = [
    '/api/services/script/turn_on',
    '/api/services/homeassistant/turn_on',
    '/api/services/script/toggle',
    '/api/services/homeassistant/toggle',
]


def assert_uncertain_without_replay(api, path, body):
    proxy, upstream = api[:2]
    upstream.mode = 'lost'
    status, raw, headers = post(api, path, body)
    queued = len(proxy._queue)
    upstream.mode = 'ok'
    recover(proxy)
    assert upstream.received == [(path, body)], 'accepted request replayed after recovery'
    assert queued == 0
    assert status == 502
    assert json.loads(raw) == {'delivery': 'unknown', 'queued': False}
    assert headers['X-Aisis-Delivery'] == 'unknown'
    assert headers.get('X-Aisis-Queue') is None
    assert not proxy._queue
    assert upstream.authorizations == ['Bearer synthetic-upstream-token']


@pytest.mark.parametrize('path', ACTIVATION_PATHS)
@pytest.mark.parametrize('target', [
    'script.living_room_netflix',
    'SCRIPT.LIVING_ROOM_NETFLIX',
    ['script.unrelated', 'SCRIPT.LIVING_ROOM_YOUTUBE'],
    'media_player.synthetic, SCRIPT.LIVING_ROOM_FIREPLACE',
    ['SCRIPT.LIVING_ROOM_NETFLIX', 'script.living_room_fireplace'],
])
def test_equivalent_explicit_launch_targets_never_replay(api, path, target):
    assert_uncertain_without_replay(api, path, {'entity_id': target})


@pytest.mark.parametrize('path', [
    '/api/services/SCRIPT/LIVING_ROOM_NETFLIX',
    '/api/services/script/LIVING_ROOM_YOUTUBE',
    '/api/services/HOMEASSISTANT/TURN_ON',
    '/api/services/SCRIPT/TOGGLE',
])
def test_ha_service_registry_case_normalization_cannot_bypass_guard(api, path):
    assert_uncertain_without_replay(api, path, {'entity_id': 'SCRIPT.LIVING_ROOM_NETFLIX'})


@pytest.mark.parametrize('path', ACTIVATION_PATHS)
@pytest.mark.parametrize('body', [
    {'entity_id': 'all'},
    {'entity_id': 'ALL'},
    {'area_id': 'synthetic_living_room'},
    {'area_id': ['synthetic_living_room']},
    {'floor_id': 'synthetic_floor'},
    {'device_id': ['synthetic_device']},
    {'label_id': 'synthetic_media'},
    {'label_id': ['synthetic_media']},
    {'entity_id': 'group.synthetic_media'},
    {'entity_id': ['light.synthetic', 'GROUP.SYNTHETIC_MEDIA']},
    {'entity_id': 'light.synthetic', 'area_id': 'synthetic_living_room'},
    {'entity_id': 'none', 'label_id': 'synthetic_media'},
    {'entity_id': [], 'floor_id': 'synthetic_floor'},
])
def test_potential_launch_membership_is_not_replayed_without_safe_resolution(api, path, body):
    assert_uncertain_without_replay(api, path, body)


@pytest.mark.parametrize('path,body', [
    ('/api/services/homeassistant/turn_on', {'entity_id': 'LIGHT.SYNTHETIC'}),
    ('/api/services/homeassistant/turn_on', {'entity_id': 'media_player.synthetic'}),
    ('/api/services/homeassistant/toggle', {'entity_id': ['light.synthetic', 'media_player.synthetic']}),
    ('/api/services/script/turn_on', {'entity_id': 'SCRIPT.UNRELATED'}),
    ('/api/services/script/turn_on', {'entity_id': 'script.unrelated', 'area_id': 'none'}),
    ('/api/services/script/turn_on', {'entity_id': 'script.unrelated', 'area_id': []}),
    ('/api/services/script/toggle', {'entity_id': 'script.unrelated'}),
    ('/api/services/script/turn_off', {'entity_id': 'script.living_room_netflix'}),
    ('/api/services/homeassistant/turn_off', {'entity_id': 'script.living_room_netflix'}),
    ('/api/services/light/turn_on', {'area_id': 'synthetic_living_room'}),
    ('/api/services/media_player/turn_on', {'entity_id': 'all'}),
    ('/api/services/script/unrelated', {}),
])
def test_unrelated_explicit_or_non_launching_calls_keep_recovery(api, path, body):
    test_replayable_calls_keep_queue_and_recovery_contract(api, path, body)


@pytest.mark.parametrize('path', ACTIVATION_PATHS)
@pytest.mark.parametrize('body', [
    {}, [], 'invalid', 7, True,
    {'entity_id': None}, {'entity_id': {'bad': 'shape'}},
    {'entity_id': [None, 17, {'bad': 'shape'}]},
    {'entity_id': 'script.*'}, {'target': {'entity_id': 'script.living_room_netflix'}},
    {'area_id': {'bad': 'shape'}},
])
def test_malformed_or_unsupported_payload_keeps_upstream_rejection(api, path, body):
    proxy, upstream = api[:2]
    upstream.mode = '400'
    status, raw, headers = post(api, path, body)
    assert status == 400
    assert raw == b'[]'
    assert upstream.received == [(path, body)]
    assert not proxy._queue
    assert headers.get('X-Aisis-Delivery') is None


@pytest.mark.parametrize('path', ACTIVATION_PATHS)
@pytest.mark.parametrize('target', [None, {'bad': 'shape'}, [None, 17, {'bad': 'shape'}]])
def test_malformed_explicit_target_does_not_crash_transport_failure_path(api, path, target):
    test_replayable_calls_keep_queue_and_recovery_contract(api, path, {'entity_id': target})


@pytest.mark.parametrize('path', ACTIVATION_PATHS)
def test_json_null_keeps_existing_method_and_known_response(api, path):
    proxy, upstream = api[:2]
    status, raw, headers = post(api, path, None)
    assert status == 405
    assert raw == b'[]'
    assert upstream.received == []
    assert not proxy._queue
    assert headers.get('X-Aisis-Delivery') is None


@pytest.mark.parametrize('path', ACTIVATION_PATHS)
@pytest.mark.parametrize('status', [200, 202, 400, 401, 403, 500])
def test_broad_selector_preserves_real_acknowledgement_or_rejection(api, path, status):
    proxy, upstream = api[:2]
    upstream.mode = str(status)
    actual, raw, headers = post(api, path, {'label_id': 'synthetic_media'})
    assert actual == status
    assert raw == b'[]'
    assert headers.get('X-Aisis-Delivery') is None
    assert not proxy._queue


def test_unknown_acknowledgement_does_not_echo_service_variables(api):
    assert_uncertain_without_replay(api, '/api/services/homeassistant/turn_on', {
        'entity_id': 'SCRIPT.LIVING_ROOM_NETFLIX',
        'variables': {'synthetic_private_argument': 'synthetic-private-value'},
    })
