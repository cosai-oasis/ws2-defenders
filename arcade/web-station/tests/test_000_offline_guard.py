"""Fail closed if this offline suite attempts an external service connection."""
import ipaddress
import socket
import unittest


_connect = socket.socket.connect
_connect_ex = socket.socket.connect_ex


def _allowed(address):
    host, port = address[:2]
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host == 'localhost'
    # Source tests use ephemeral loopback HTTP fixtures, never model services.
    if not loopback or port in (11434, 3001, 8788, 8446):
        raise AssertionError('Offline tests attempted a non-fixture connection')


def _guarded_connect(sock, address):
    _allowed(address)
    return _connect(sock, address)


def _guarded_connect_ex(sock, address):
    _allowed(address)
    return _connect_ex(sock, address)


# unittest discovery loads this module before the imported source tests.
socket.socket.connect = _guarded_connect
socket.socket.connect_ex = _guarded_connect_ex


class OfflineGuardTests(unittest.TestCase):
    def test_external_and_local_model_endpoints_are_denied(self):
        for address in [('192.0.2.1', 443), ('127.0.0.1', 11434), ('localhost', 3001)]:
            with self.subTest(address=address), socket.socket() as sock:
                with self.assertRaisesRegex(AssertionError, 'non-fixture'):
                    sock.connect(address)
