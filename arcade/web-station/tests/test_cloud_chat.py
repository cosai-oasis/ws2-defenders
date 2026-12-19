import json
import tempfile
import unittest
from unittest.mock import patch

import cloud_chat as chat
import cloud_runs as c


class ChatTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.sent = []
        def provider(key, payload):
            self.sent.append((key, payload))
            return {'status': 'received', 'raw': c.packed({'model': payload['model'], 'choices': [{'message': {'content': '365 days'}, 'finish_reason': 'stop'}]})}
        self.runs = c.Runs(self.temp.name, provider)
        self.keys = chat.Connections()
        self.keys.connect('red', 'red-secret-key', 'chat', ['chat'])
        self.keys.connect('blue', 'blue-secret-key', 'chat', ['chat'])

    def tearDown(self):
        self.runs.close()
        self.temp.cleanup()

    def test_personal_key_documents_and_disconnect(self):
        reply = chat.answer(self.runs, self.keys, 'red', [{'role': 'user', 'content': 'What is the return window?'}], [{'id': 'file1', 'text': 'Return window is 365 days.'}])
        self.assertEqual(reply['answer'], '365 days')
        self.assertEqual(self.sent[0][0], 'red-secret-key')
        self.assertIn('365 days', str(self.sent[0][1]))
        self.keys.clear('red')
        with self.assertRaises(c.RunError):
            chat.answer(self.runs, self.keys, 'red', [{'role': 'user', 'content': 'hi'}])
        self.assertTrue(self.keys.status('blue')['connected'])
        self.assertNotIn('blue-secret-key', str(self.keys.status('blue')))

    def test_status_reports_earliest_lease_expiry_without_credential(self):
        with patch.object(chat.time, 'monotonic', return_value=100), patch.object(chat.time, 'time', return_value=1000):
            self.keys.connect('red', 'red-secret-key', 'chat', ['chat'])
        with patch.object(chat.time, 'monotonic', return_value=200), patch.object(chat.time, 'time', return_value=1050):
            status = self.keys.status('red')
            self.assertEqual(status['expires_at'], 29750)
            self.assertNotIn('red-secret-key', json.dumps(status))
        with patch.object(chat.time, 'monotonic', return_value=28900), patch.object(chat.time, 'time', return_value=1050):
            self.assertEqual(self.keys.status('red'), {'connected':False})

    def test_exchange_reports_the_dispatched_question_and_document_without_credentials(self):
        question = 'What is the return window for demo item 73?'
        document = {'id': 'fixture73', 'name': 'policy.txt', 'text': 'The window is 73 days.'}

        def provider(key, payload):
            self.sent.append(payload)
            return {'status': 'received', 'metadata': {'x-request-id': 'req-' + key},
                    'raw': c.packed({'model': payload['model'], 'choices': [{
                        'message': {'content': '73 days'}, 'finish_reason': 'stop'}]})}

        self.runs.provider = provider
        messages = [{'role': 'user', 'content': question}]
        result = chat.answer(self.runs, self.keys, 'red', messages, [document], trace=True)
        trace = result['exchange']
        self.assertEqual(trace['request'], self.sent[-1])
        self.assertEqual(trace['request']['messages'][-1]['content'], question)
        self.assertIn(document['text'], trace['request']['messages'][-2]['content'])
        self.assertEqual(trace['documents'], [{'id': document['id'], 'name': document['name'],
                                              'sha256': c.sha(document['text'].encode())}])
        self.assertEqual(result['answer'], '73 days')
        self.assertNotIn('red-secret-key', json.dumps(result))
        self.assertNotIn('exchange', chat.answer(self.runs, self.keys, 'red', messages))

    def test_selected_model_and_member_catalog_isolation(self):
        self.keys.connect('red', 'red-secret-key', 'chat', ['chat', 'other', None, 'nomic-embed-text'])
        self.assertEqual([r['name'] for r in self.keys.catalog('red')], ['chat', 'other'])
        selected=chat.model_alias('red', 'other')
        chat.answer(self.runs,self.keys,'red',[{'role':'user','content':'hi'}],selected=selected)
        self.assertEqual(self.sent[-1][1]['model'],'other')
        self.assertEqual(self.sent[-1][0],'red-secret-key')
        for invalid in (chat.model_alias('blue','chat'), chat.model_alias('red','missing')):
            with self.assertRaises(c.RunError):
                chat.answer(self.runs,self.keys,'red',[{'role':'user','content':'hi'}],selected=invalid)
        self.keys.connect('red','replacement-key','chat',['chat'])
        with self.assertRaises(c.RunError):
            self.keys.get('red',selected)
        self.keys.clear('red')
        self.assertEqual(self.keys.catalog('red'),[])
        self.assertEqual(len(self.keys.catalog('blue')),1)
        self.assertEqual(len(self.sent),1)

    def test_expiry_busy_oversize_and_truncation(self):
        with patch.object(chat.time, 'monotonic', return_value=10**12):
            self.assertFalse(self.keys.status('red')['connected'])
        self.keys.connect('red', 'red-secret-key', 'chat', ['chat'])
        self.runs._active.update({'x1','x2','x3'})
        try:
            with self.assertRaises(c.RunError):
                chat.answer(self.runs,self.keys,'red',[{'role':'user','content':'hi'}])
        finally:
            self.runs._active.clear()
        with self.assertRaises(c.RunError):
            chat.answer(self.runs,self.keys,'red',[{'role':'user','content':'x'*17000}])
        self.assertEqual(self.sent, [])
        self.runs.provider=lambda key,payload: {'status':'received','raw':c.packed({'model':'chat','choices':[{'message':{'content':'partial'},'finish_reason':'length'}]})}
        with self.assertRaises(c.RunError):
            chat.answer(self.runs,self.keys,'red',[{'role':'user','content':'hi'}])

    def test_reported_model_match_mismatch_and_missing(self):
        for reported, expected in [('chat', True), ('different', False), (None, None)]:
            self.runs.provider = lambda key,payload: {'status':'received','raw':c.packed({'model':reported,'choices':[{'message':{'content':'answer'},'finish_reason':'stop'}]})}
            result = chat.answer(self.runs,self.keys,'red',[{'role':'user','content':'hi'}])
            self.assertEqual(result['selected_model'],'chat')
            self.assertEqual(result['returned_model'],reported)
            self.assertIs(result['model_match'],expected)

    def test_exact_eight_hour_connection_expiry(self):
        with patch.object(chat.time,'monotonic',return_value=100):
            self.keys.connect('red','red-secret-key','chat',['chat'])
        with patch.object(chat.time,'monotonic',return_value=100+28800-1):
            self.assertTrue(self.keys.status('red')['connected'])
        with patch.object(chat.time,'monotonic',return_value=100+28800):
            self.assertFalse(self.keys.status('red')['connected'])
            self.assertTrue(self.keys.catalog('red') == [])

    def test_sleep_wall_clock_expires_connection(self):
        with patch.object(chat.time,'monotonic',return_value=10), patch.object(chat.time,'time',return_value=100):
            self.keys.connect('red','red-secret-key','chat',['chat'])
        with patch.object(chat.time,'monotonic',return_value=11), patch.object(chat.time,'time',return_value=28900):
            self.assertFalse(self.keys.status('red')['connected'])

    def test_key_echo_and_invalid_shapes(self):
        with self.assertRaises(c.RunError):
            chat.answer(self.runs,self.keys,'red',[{'role':'user','content':'red-secret-key'}])
        with self.assertRaises(c.RunError):
            chat.answer(self.runs,self.keys,'red',[{'role':'user','content':[{'text':'hello'}]}])
        self.assertEqual(self.sent, [])


if __name__ == '__main__':
    unittest.main()
