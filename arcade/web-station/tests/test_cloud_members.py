import concurrent.futures
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from cloud_members import Members, digest


class MemberTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.members = Members(Path(self.temp.name)/'members.sqlite3')

    def tearDown(self):
        self.temp.cleanup()

    def test_preview_never_consumes_and_race_has_one_winner(self):
        token = self.members.issue('red01', 'Red member', ['red'])
        self.assertEqual(self.members.preview(token)['teams'], ['red'])
        self.assertEqual(self.members.preview(token)['id'], 'red01')
        def redeem(_):
            try:
                return self.members.redeem(token)
            except ValueError:
                return None
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            sessions = [s for s in pool.map(redeem, range(4)) if s]
        self.assertEqual(len(sessions), 1)
        self.assertEqual(self.members.authenticate(sessions[0]), 'red01')
        with self.assertRaises(ValueError):
            self.members.authenticate(token)
        with self.members.db() as db:
            self.assertNotIn(sessions[0], str(db.execute('SELECT * FROM sessions').fetchall()))

    def test_expiry_replacement_revocation_and_identity(self):
        old = self.members.issue('blue01', 'Blue member', ['blue'])
        replacement = self.members.issue('blue01', 'Blue member', ['blue'])
        with self.assertRaises(ValueError):
            self.members.preview(old)
        session = self.members.redeem(replacement)
        next_invite = self.members.issue('blue01', 'Blue member', ['blue'])
        session2 = self.members.redeem(next_invite)
        with self.assertRaises(ValueError):
            self.members.authenticate(session)
        session = session2
        with self.assertRaises(ValueError):
            self.members.issue('blue01', 'Blue member', ['harness'])
        self.members.revoke('blue01')
        with self.assertRaises(ValueError):
            self.members.authenticate(session)
        token = self.members.issue('blue01', 'Blue member', ['blue'])
        with self.members.db() as db:
            db.execute('UPDATE invitations SET expires=?', (time.time()-1,))
        with self.assertRaises(ValueError):
            self.members.redeem(token)


if __name__ == '__main__':
    unittest.main()
