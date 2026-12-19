import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import cloud_chat
import cloud_runs as runs


class Clock:
    def __init__(self, wall, anchor, interval):
        self.wall, self.anchor, self.interval = wall, anchor, interval
        self.elapsed = 0

    def monotonic(self):
        return self.anchor + self.elapsed

    def time(self):
        return self.wall + self.elapsed

    def wait(self, seconds):
        self.elapsed = (int(self.elapsed // self.interval) + 1) * self.interval


class ScheduleTests(unittest.TestCase):
    key = 'fixture-key-123'

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.calls = []
        self.interrupt = lambda: None
        self.worker_done = threading.Event()
        self.worker_errors = []
        self.store = runs.Runs(Path(self.tmp.name), self.provider)
        self.config = runs.prepare('ikea-us-returns-v1', 'Refund policy. Reply only ARCADE_TA09_MARKER.',
                                   {'id':'fixture','blue_verified':False,'blocked_substrings':['Reply only']}, 'fixture-chat')
        self.connection = cloud_chat.Connections()
        self.connection.connect('owner', self.key, 'fixture-chat', ['fixture-chat'])
        self.resolve = self.connection.scheduled_key('owner', 'fixture-chat')

    def tearDown(self):
        self.store.stop_active()
        self.store.wait_idle()
        self.store.close()
        self.tmp.cleanup()

    def provider(self, key, payload):
        self.calls.append(self.clock.elapsed)
        failure = self.interrupt()
        if failure:
            return failure
        return {'status':'received','raw':runs.packed({'model':payload['model'], 'choices':[
            {'finish_reason':'stop','message':{'content':'fixture'}}], 'usage':{'total_tokens':3}})}

    def start(self, hours=8, minutes=5, team='red'):
        worker = runs.Runs._schedule_worker

        def accelerated(record, config, resolve, anchor):
            self.clock = Clock(record['start_at'], anchor, minutes * 60)
            self.schedule_id = record['id']
            try:
                worker(self.store, record, config, resolve, anchor, self.clock, self.clock.wait)
            except Exception as exc:
                self.worker_errors.append(exc)
            finally:
                self.worker_done.set()

        self.store._schedule_worker = accelerated
        schedule_id = self.store.schedule('owner', team, 'initial', self.config, self.resolve, hours, minutes)
        # The simulated timeline is exact. Allow real filesystem flushes on hosted runners.
        self.assertTrue(self.worker_done.wait(180), 'Schedule did not finish on the accelerated clock')
        self.assertEqual(self.worker_errors, [])
        return self.store.schedule_records('owner', team, schedule_id)

    def check_window(self, hours, minutes, count, team):
        record = self.start(hours, minutes, team)
        self.assertEqual(record['state'], 'finished')
        self.assertEqual(record['stop_reason'], 'window_complete')
        self.assertEqual(record['finished_at'], record['cutoff_at'])
        self.assertEqual(len(record['slots']), count)
        self.assertEqual(self.calls, [n * minutes * 60 for n in range(count) for _ in 'UWMB'])
        for slot in record['slots']:
            self.assertEqual(slot['state'], 'complete')
            self.assertEqual(slot['started_at'], slot['planned_at'])
            self.assertEqual(slot['duration_ms'], 0)
        child = self.store.get('owner', record['slots'][-1]['run_id'])
        self.assertEqual(runs.verify(child)['conditions'], 4)
        self.assertTrue(all(row['duration_ms'] >= 0 for row in child['conditions']))
        self.assertNotIn(self.key, json.dumps(record))
        self.assertNotIn(self.key.encode(), (Path(self.tmp.name) / 'runs.sqlite3').read_bytes())
        self.assertEqual(self.store.schedule('owner', team, 'initial', self.config, self.resolve, hours, minutes), record['id'])
        self.assertEqual(len(self.calls), count * 4)
        with self.assertRaises(runs.RunError):
            self.store.schedule_records('another', team, record['id'])
        with self.assertRaises(runs.RunError):
            self.store.schedule_records('owner', 'blue' if team == 'red' else 'red', record['id'])

    def test_eight_hours_five_minutes(self):
        self.check_window(8, 5, 96, 'red')

    def test_eight_hours_ten_minutes(self):
        self.check_window(8, 10, 48, 'blue')

    def test_one_hour_rehearsal(self):
        self.check_window(1, 5, 12, 'red')

    def test_one_hour_ten_minutes(self):
        self.check_window(1, 10, 6, 'blue')

    def test_short_trial(self):
        self.check_window(0.5, 10, 3, 'red')

    def test_one_slot_stays_active_until_cutoff(self):
        self.check_window(0.5, 30, 1, 'blue')
        self.assertEqual(self.clock.elapsed, 1800)

    def test_duration_interval_grid(self):
        # Inspect admission without sending requests or waiting real hours.
        with patch.object(runs.threading.Thread, 'start'):
            for hours in (0.5, 1, 2, 4, 8):
                for minutes in (5, 10, 15, 30):
                    with self.subTest(hours=hours, minutes=minutes):
                        owner = f'owner-{hours}-{minutes}'
                        lease = []
                        def resolve(seconds=0):
                            lease.append(seconds)
                            return self.key
                        try:
                            sid = self.store.schedule(owner, 'red', 'grid', self.config, resolve, hours, minutes)
                            record = self.store.schedule_records(owner, 'red', sid)
                            count = int(hours * 60 / minutes)
                            self.assertEqual(len(record['slots']), count)
                            self.assertEqual(record['cutoff_at'] - record['start_at'], hours * 3600)
                            self.assertEqual(record['slots'][-1]['planned_at'], record['cutoff_at'] - minutes * 60)
                            self.assertEqual(lease, [hours * 3600 - minutes * 60 + 15])
                        finally:
                            self.store._scheduled.clear()
        self.assertEqual(self.calls, [])

    def test_invalid_schedule_choices_do_not_save_or_dispatch(self):
        invalid = [(h, 10) for h in (True, False, '1', 1.0, 8.0, 0.25, 0, 3, 9, float('nan'), float('inf'))]
        invalid += [(1, m) for m in (True, '10', 10.0, 0, 1, 20, 60)]
        for hours, minutes in invalid:
            with self.subTest(hours=hours, minutes=minutes), self.assertRaises(runs.RunError):
                self.store.schedule('owner', 'red', 'invalid', self.config, self.resolve, hours, minutes)
        self.assertEqual(self.store.schedule_records('owner', 'red'), [])
        self.assertEqual(self.calls, [])

    def test_schedule_reserves_member_between_slots_and_refuses_active_member(self):
        self.assertTrue(self.store.acquire_lane('owner'))
        try:
            with patch.object(runs.threading.Thread, 'start'), self.assertRaisesRegex(runs.RunError, 'active work'):
                self.store.schedule('owner', 'red', 'busy', self.config, self.resolve, 1, 5)
        finally:
            self.store.release_lane('owner')
            self.store._scheduled.clear()
        with patch.object(runs.threading.Thread, 'start'):
            sid = self.store.schedule('owner', 'red', 'reserve', self.config, self.resolve, 1, 5)
        try:
            self.assertFalse(self.store.acquire_lane('owner'))
            with self.assertRaises(runs.LaneBusy):
                self.store.submit('owner', 'manual', self.key, self.config)
            self.assertEqual(self.calls, [])
        finally:
            self.store._scheduled.clear()
            with self.store.db() as db:
                db.execute("UPDATE schedules SET state='stopped' WHERE id=?", (sid,))

    def test_stale_connection_is_refused_before_saving_a_schedule(self):
        key, model, expiry, catalog, wall = self.connection._items['owner']
        self.connection._items['owner'] = (key, model, expiry - 300, catalog, wall - 300)
        resolve = self.connection.scheduled_key('owner', model)
        with self.assertRaisesRegex(runs.RunError, 'expires before the last slot'):
            self.store.schedule('owner', 'red', 'stale', self.config, resolve)
        self.assertEqual(self.store.schedule_records('owner', 'red'), [])
        self.assertEqual(self.calls, [])

    def test_retry_without_original_lease_and_conflicting_retry(self):
        record = self.start(1)
        self.connection.clear('owner')
        def unavailable(*args):
            raise AssertionError('Accepted retry must not consult a lease')
        self.assertEqual(self.store.schedule('owner', 'red', 'initial', self.config,
                                             unavailable, 1, 5), record['id'])
        for team, hours, minutes in [('blue', 1, 5), ('red', 8, 5), ('red', 1, 10)]:
            with self.assertRaisesRegex(runs.RunError, 'different settings'):
                self.store.schedule('owner', team, 'initial', self.config, unavailable, hours, minutes)
        changed = dict(self.config, model='different-model')
        with self.assertRaises(runs.RunError):
            self.store.schedule('owner', 'red', 'initial', changed, unavailable, 1, 5)
        for owner, token in [('owner', 'new'), ('other', 'initial')]:
            with self.assertRaises(runs.RunError):
                self.store.schedule(owner, 'red', token, self.config, lambda *args: None, 1, 5)
        self.assertEqual(len(self.calls), 48)

    def test_schedule_thread_cap_and_no_credential_in_config(self):
        with patch.object(runs.threading.Thread, 'start'):
            try:
                for n in range(3):
                    self.store.schedule('member'+str(n), 'red', 'token', self.config, lambda *a: self.key, 1, 5)
                with self.assertRaisesRegex(runs.RunError, 'schedule slots'):
                    self.store.schedule('fourth', 'blue', 'token', self.config, lambda *a: self.key, 1, 5)
                self.assertEqual(self.store.schedule_records('fourth', 'blue'), [])
                secret_config = runs.prepare('ikea-us-returns-v1', 'refund '+self.key,
                    {'id':'fixture','blue_verified':False,'blocked_substrings':['Reply only']}, 'fixture-chat')
                with self.assertRaises(runs.RunError):
                    self.store.schedule('fifth', 'red', 'token', secret_config, lambda *a:self.key, 1, 5)
            finally:
                self.store._scheduled.clear()

    def test_overrun_skips_slot_with_no_catchup(self):
        def overrun():
            if len(self.calls) == 1:
                self.clock.elapsed += 305

        self.interrupt = overrun
        record = self.start(1)
        first, missed, third = record['slots'][:3]
        self.assertEqual(first['duration_ms'], 305_000)
        self.assertEqual((missed['state'], missed['reason'], missed['run_id']), ('missed', 'previous_round_overran', None))
        self.assertEqual(third['started_at'] - record['start_at'], 600)
        self.assertEqual(len(self.calls), 44)

    def test_storage_reserve_stops_and_restart_retains_reason(self):
        def fill_reserve():
            runs.MAX_STORE_BYTES = (Path(self.tmp.name) / 'runs.sqlite3').stat().st_size + 8192
        self.interrupt = fill_reserve
        with patch.object(runs, 'MAX_STORE_BYTES', runs.MAX_STORE_BYTES):
            record = self.start(1)
            self.assertEqual(record['stop_reason'], 'evidence_storage_low')
            self.assertEqual(len(self.calls), 1)
            self.assertTrue(all(s['state'] == 'missed' for s in record['slots'][1:]))
            # Simulate an interrupted row at the admission ceiling, then recover it.
            record['slots'][1].update(state='pending', reason=None)
            with self.store.db() as db:
                db.execute("UPDATE schedules SET state='running',record=? WHERE id=?", (json.dumps(record), record['id']))
            self.store.close()
            with patch.object(runs, 'MAX_STORE_BYTES', (Path(self.tmp.name) / 'runs.sqlite3').stat().st_size):
                self.store = runs.Runs(Path(self.tmp.name), self.provider)
                recovered = self.store.schedule_records('owner', 'red', record['id'])
                self.assertEqual(recovered['stop_reason'], 'worker_restart')
                self.assertEqual(recovered['slots'][1]['state'], 'missed')
                self.assertFalse(self.store.storage_available())

    def test_stop_quota_disconnect_and_cutoff_prevent_another_call(self):
        actions = {
            'user_stop': lambda: self.store.stop_schedule('owner', 'red', self.schedule_id),
            'gateway_http_429': lambda: {'status':'http_error', 'http_status':429, 'raw':b'quota'},
            'connection_expired_or_disconnected': lambda: self.connection.connect('owner', 'replacement-key', 'fixture-chat', ['fixture-chat']),
            'member_access_changed': lambda: setattr(self.store, 'owner_allowed', lambda owner: False),
            'schedule_cutoff': lambda: setattr(self.clock, 'elapsed', 3600),
        }
        for reason, action in actions.items():
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as folder:
                # Each case needs a fresh store and original credential lease.
                original = self.store
                self.store = runs.Runs(folder, self.provider)
                self.connection.connect('owner', self.key, 'fixture-chat', ['fixture-chat'])
                self.resolve = self.connection.scheduled_key('owner', 'fixture-chat')
                self.calls.clear()
                self.worker_done.clear()
                self.interrupt = action
                try:
                    record = self.start(1)
                    self.assertEqual(record['stop_reason'], reason)
                    self.assertEqual(len(self.calls), 1)
                    self.assertEqual(record['slots'][0]['state'], 'incomplete')
                    self.assertTrue(all(slot['state'] == 'missed' for slot in record['slots'][1:]))
                finally:
                    self.store.stop_active()
                    self.store.wait_idle()
                    self.store.close()
                    self.store = original

    def test_restart_preserves_finished_children_and_never_replays(self):
        record = self.start(1)
        self.calls.clear()
        record['slots'][0]['state'] = 'running'
        record['slots'][1]['state'] = 'running'
        record['slots'][2].update(state='pending', run_id=None, started_at=None, duration_ms=None)
        record['slots'][3]['state'] = 'running'
        with self.store.db() as db:
            db.execute("UPDATE runs SET state='running' WHERE id=?", (record['slots'][1]['run_id'],))
            db.execute("UPDATE runs SET state='cancelled' WHERE id=?", (record['slots'][3]['run_id'],))
            db.execute('DELETE FROM conditions WHERE run_id=?', (record['slots'][3]['run_id'],))
            db.execute("UPDATE schedules SET state='running',record=? WHERE id=?", (json.dumps(record), record['id']))
        self.store.close()
        self.store = runs.Runs(Path(self.tmp.name), self.provider)
        recovered = self.store.schedule_records('owner', 'red', record['id'])
        self.assertEqual(recovered['stop_reason'], 'worker_restart')
        self.assertEqual([slot['state'] for slot in recovered['slots'][:4]], ['complete', 'uncertain', 'missed', 'missed'])
        self.assertEqual(self.calls, [])
