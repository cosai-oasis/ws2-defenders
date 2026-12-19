import http.client
import socket
import ssl
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

import duke_client as duke


class DukeTrustTests(unittest.TestCase):
    def test_traced_mac_probe_uses_native_trust_and_rejects_bad_certificate(self):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        native = Mock(return_value=context)
        metrics = {}
        with patch.object(sys, 'platform', 'darwin'), patch.object(sys, 'frozen', True, create=True), \
             patch.dict(sys.modules, truststore=SimpleNamespace(SSLContext=native)), \
             patch.object(socket, 'create_connection') as connect, \
             patch.object(context, 'wrap_socket', side_effect=ssl.SSLCertVerificationError('private')) as wrap:
            with self.assertRaisesRegex(duke.CheckError, 'certificate could not be verified'):
                duke.probe(metrics=metrics)
        self.assertEqual(metrics, {'phase': 'tls'})
        native.assert_called_once_with(ssl.PROTOCOL_TLS_CLIENT)
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        connect.assert_called_once()
        wrap.assert_called_once_with(connect.return_value, server_hostname='litellm.oit.duke.edu')

    def test_keyless_check_identifies_failed_phase_without_repeating_request(self):
        # Drive the actual urllib handler, with no real DNS, sockets or credentials.
        for phase, error in [('dns', socket.gaierror('private')),
                             ('connect', TimeoutError('private')),
                             ('tls', TimeoutError('private')),
                             ('http', TimeoutError('private'))]:
            with self.subTest(phase=phase):
                data = {}
                with patch.object(socket, 'create_connection') as connect, \
                     patch.object(ssl.SSLContext, 'wrap_socket') as wrap, \
                     patch.object(http.client.HTTPSConnection, 'getresponse', side_effect=error):
                    if phase in ('dns', 'connect'):
                        connect.side_effect = error
                    if phase == 'tls':
                        wrap.side_effect = error
                    with self.assertRaises(duke.CheckError) as refused:
                        duke.probe(metrics=data)
                self.assertEqual(data['phase'], phase)
                self.assertNotIn('private', str(refused.exception) + str(data))
                self.assertNotIn('http_status', data)
                connect.assert_called_once()
                self.assertEqual(connect.call_args.args[0], ('litellm.oit.duke.edu', 443))
                self.assertEqual(connect.call_args.args[1], 30)
                self.assertEqual(wrap.call_count, int(phase in ('tls','http')))

    def test_keyless_diagnostics_accept_only_registered_statuses(self):
        for status in (200, 401, 403, 302, 500):
            data = {}
            with self.subTest(status=status), patch.object(duke, 'opener') as factory:
                call = factory.return_value.open
                if status == 200:
                    call.return_value.__enter__.return_value.status = status
                else:
                    call.side_effect = HTTPError(duke.BASE + '/models', status, 'private', {}, None)
                if status in (200, 401, 403):
                    self.assertIn('HTTP ' + str(status), duke.probe(metrics=data))
                else:
                    with self.assertRaises(duke.CheckError):
                        duke.probe(metrics=data)
                self.assertEqual(data['http_status'], status)
                self.assertEqual(data['phase'], 'http')
                call.assert_called_once()
                req = call.call_args.args[0]
                self.assertEqual(req.full_url, duke.BASE + '/models')
                self.assertEqual(req.get_method(), 'GET')
                self.assertIsNone(req.data)
                self.assertFalse(req.has_header('Authorization'))

    def test_frozen_mac_uses_native_trust_without_global_ssl_mutation(self):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        native = Mock(return_value=context)
        original = ssl.SSLContext
        with patch.object(sys, 'platform', 'darwin'), patch.object(sys, 'frozen', True, create=True), \
             patch.dict(sys.modules, truststore=SimpleNamespace(SSLContext=native)), \
             patch.object(duke.request, 'build_opener') as build:
            duke.opener()
        native.assert_called_once_with(ssl.PROTOCOL_TLS_CLIENT)
        handlers = build.call_args.args
        self.assertTrue(any(isinstance(h, duke.NoRedirect) for h in handlers))
        self.assertTrue(any(isinstance(h, duke.request.ProxyHandler) and not h.proxies for h in handlers))
        handler = next(h for h in handlers if isinstance(h, duke.request.HTTPSHandler))
        self.assertIs(handler._context, context)
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertIs(ssl.SSLContext, original)

    def test_other_runtimes_keep_default_transport(self):
        with patch.object(sys, 'platform', 'win32'), patch.object(duke.request, 'build_opener') as build:
            duke.opener()
        self.assertEqual(len(build.call_args.args), 2)

    def test_probe_401_proves_tls_without_credentials_or_retry(self):
        with patch.object(duke, 'opener') as factory:
            factory.return_value.open.side_effect = HTTPError(duke.BASE + '/models', 401, 'unauthorized', {}, None)
            self.assertIn('HTTP 401', duke.probe())
        req = factory.return_value.open.call_args.args[0]
        self.assertIsNone(req.data)
        self.assertFalse(req.has_header('Authorization'))
        factory.return_value.open.assert_called_once()

    def test_authenticated_call_rejects_tls_failure_without_retry(self):
        with patch.object(duke, 'opener') as factory:
            factory.return_value.open.side_effect = URLError(ssl.SSLCertVerificationError('untrusted'))
            with self.assertRaisesRegex(duke.CheckError, 'TLS certificate could not be verified') as failure:
                duke.api('private-test-key', '/models')
        self.assertNotIn('private-test-key', str(failure.exception))
        factory.return_value.open.assert_called_once()

    def test_experiments_use_same_transport_and_do_not_retry(self):
        from cloud_runs import DukeProvider
        with patch.object(duke, 'opener') as factory:
            factory.return_value.open.side_effect = URLError(ssl.SSLCertVerificationError('untrusted'))
            self.assertEqual(DukeProvider()('private-test-key', {})['status'], 'uncertain')
        factory.return_value.open.assert_called_once()
