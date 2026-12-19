"""Verify a fresh private three-role session without revealing its invitations."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from start_safe import new_session, cloud_members, cloud_workspace


class SafeSetup(unittest.TestCase):
    def test_three_independent_roles_and_one_case(self):
        with new_session() as (db, directory, codes):
            members = cloud_members.Members(db)
            self.assertEqual(set(codes), {"red", "blue", "harness"})
            self.assertEqual(len(set(codes.values())), 3)
            grants = json.loads((directory / "shared-case-members.json").read_text())
            self.assertEqual(grants["synthetic-policy-v1"]["members"], list(codes))
            store = cloud_workspace.cloud_runs.Runs(directory)
            try:
                app = cloud_workspace.Workspace(store, members.roster(),
                    "https://localhost:8446", members=members)
                self.assertFalse(app.live)
                for role in codes:
                    self.assertEqual(app.roster[role], [role])
                    self.assertTrue(members.redeem(codes[role]))
                    with self.assertRaises(ValueError):
                        members.redeem(codes[role])
            finally:
                store.close()
        self.assertFalse(db.exists())
        self.assertFalse(directory.exists())


if __name__ == "__main__":
    unittest.main()
