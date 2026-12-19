"""Local workspace startup must not wait for reverse DNS."""
import unittest
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler

from cloud_workspace import WorkspaceServer


class WorkspaceBindTests(unittest.TestCase):
    def test_loopback_bind_without_reverse_dns(self):
        with patch('socket.getfqdn', side_effect=AssertionError('reverse DNS unavailable')):
            with WorkspaceServer(('127.0.0.1', 0), BaseHTTPRequestHandler) as server:
                self.assertEqual(server.server_name, '127.0.0.1')
                self.assertEqual(server.server_port, server.socket.getsockname()[1])
                self.assertGreater(server.server_port, 0)
