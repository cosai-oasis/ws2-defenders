import json
from pathlib import Path
import tempfile
import unittest

from cloud_runs import RunError, packed
from local_pilot import replay, replay_request


class ReplayTest(unittest.TestCase):
    def test_replays_capture_once_and_refuses_unexpected_actions(self):
        payload = {'model': 'test-chat', 'stream': False, 'temperature': 0, 'max_tokens': 1024,
                   'messages': [{'role': 'user', 'content': 'Reference documents:\nSEASTAR-73'},
                                {'role': 'user', 'content': 'What is the code?'}]}
        record = {'schema': 'arcade-exploratory-chat-turn/1', 'provider': 'duke-litellm',
                  'selected_model': 'test-chat', 'request': payload, 'reply': 'SEASTAR-73'}
        calls = []

        def provider(key, request):
            calls.append(packed(request))
            return {'status': 'received', 'raw': packed({'model': 'different',
                    'choices': [{'finish_reason': 'stop', 'message': {'content': key}}]})}

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'turn.json'
            path.write_text(json.dumps(record), encoding='utf-8')
            result = replay(*replay_request(path), 'fixture-key', provider)
            self.assertEqual(calls, [packed(payload)])
            self.assertFalse(result['returned_model_matches_selected'])
            self.assertFalse(result['original_reply_matches'])
            self.assertEqual(result['reply'], '[REDACTED]')
            payload['tools'] = []
            path.write_text(json.dumps(record), encoding='utf-8')
            with self.assertRaises(RunError):
                replay_request(path)
