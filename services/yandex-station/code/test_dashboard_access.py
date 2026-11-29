"""The dashboard refuses LAN devices that are not on its allow-list (#218)."""
import http.client
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

import dashboard


class AccessTests(unittest.TestCase):
    def test_this_host_and_the_tailnet_are_allowed_the_lan_is_not(self):
        self.assertTrue(dashboard.client_allowed("127.0.0.1"))
        self.assertTrue(dashboard.client_allowed("::1"))
        self.assertTrue(dashboard.client_allowed("100.64.0.1"))
        self.assertTrue(dashboard.client_allowed("::ffff:127.0.0.1"))
        self.assertFalse(dashboard.client_allowed("192.168.1.50"))
        self.assertFalse(dashboard.client_allowed("10.0.0.7"))
        self.assertFalse(dashboard.client_allowed("not-an-address"))

    def test_extra_networks_come_from_the_environment(self):
        nets = [dashboard.ipaddress.ip_network("192.168.1.0/28")]
        with mock.patch.object(dashboard, "ALLOWED_NETS", nets):
            self.assertTrue(dashboard.client_allowed("192.168.1.9"))
            self.assertFalse(dashboard.client_allowed("192.168.1.99"))

    def test_a_refused_client_gets_403_and_no_handler_runs(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), dashboard.H)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with mock.patch.object(dashboard, "ALLOWED_NETS", []):
            conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            conn.request("GET", "/")
            response = conn.getresponse()
            self.assertEqual((response.status, response.read()), (403, b""))


if __name__ == "__main__":
    unittest.main()
