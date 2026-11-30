#!/usr/bin/env python3

import os
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytz

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from auth import project_tokens as pt


def token_rec(sha="a" * 64, user="alice", project="p1", expires="2099-01-01 00:00:00", revoked=None):
    return {"token_sha256": sha, "username": user, "project_id": project, "created_at": "2026-01-01 00:00:00",
            "expires_at": expires, "revoked_at": revoked, "last_used_at": None}


class TokenTest(unittest.TestCase):

    def test_new_token_is_random_and_only_hash_matches(self):
        raw1, sha1 = pt.new_token()
        raw2, _ = pt.new_token()
        self.assertTrue(raw1.startswith("nudge_pt_"))
        self.assertNotEqual(raw1, raw2)
        self.assertEqual(sha1, pt.sha256_hex(raw1))
        self.assertNotIn(raw1, sha1)

    def test_expiry_is_end_of_project_when_sooner(self):
        tz = pytz.timezone("US/Pacific")
        now = datetime(2026, 12, 1, 18, 0, tzinfo=timezone.utc)
        exp = pt.expiry_for(now, date(2026, 12, 3), tz)
        self.assertEqual(exp, tz.localize(datetime(2026, 12, 4)).astimezone(timezone.utc))

    def test_expiry_is_capped_at_14_days(self):
        now = datetime(2026, 12, 1, tzinfo=timezone.utc)
        exp = pt.expiry_for(now, date(2027, 6, 1), pytz.timezone("US/Pacific"))
        self.assertEqual(exp, now + timedelta(days=14))

    def test_expiry_with_fixed_offset_timezone(self):
        now = datetime(2026, 12, 1, tzinfo=timezone.utc)
        exp = pt.expiry_for(now, date(2026, 12, 2), timezone(timedelta(hours=9)))
        self.assertEqual(exp, datetime(2026, 12, 2, 15, 0, tzinfo=timezone.utc))

    def test_usable(self):
        now = datetime(2026, 12, 1, tzinfo=timezone.utc)
        self.assertTrue(pt.is_usable(token_rec(), now))
        self.assertFalse(pt.is_usable(None, now))
        self.assertFalse(pt.is_usable(token_rec(revoked="2026-11-30 00:00:00"), now))
        self.assertFalse(pt.is_usable(token_rec(expires="2026-12-01 00:00:00"), now))


class RateLimiterTest(unittest.TestCase):

    def test_limit_per_key_and_window(self):
        rl = pt.RateLimiter(limit=3, window=60)
        self.assertEqual([rl.allow("a", now=t)[0] for t in (0, 1, 2, 3)], [True, True, True, False])
        self.assertTrue(rl.allow("b", now=3)[0])           # other keys unaffected
        allowed, wait = rl.allow("a", now=10)
        self.assertFalse(allowed)
        self.assertEqual(wait, 51)
        self.assertTrue(rl.allow("a", now=60.5)[0])        # oldest call left the window


class YamlStoreTest(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.store = pt.YamlTokenStore(self.dir.name)

    def tearDown(self):
        self.dir.cleanup()

    def test_tokens(self):
        self.store.add_token(token_rec("a" * 64))
        self.store.add_token(token_rec("b" * 64, project="p2"))
        self.store.add_token(token_rec("c" * 64, user="bob"))
        self.assertEqual(self.store.find_token("b" * 64)["project_id"], "p2")
        self.assertIsNone(self.store.find_token("z" * 64))
        self.store.revoke_project("alice", "p1", "2026-12-01 00:00:00")
        self.assertEqual(self.store.find_token("a" * 64)["revoked_at"], "2026-12-01 00:00:00")
        self.assertIsNone(self.store.find_token("b" * 64)["revoked_at"])
        self.assertIsNone(self.store.find_token("c" * 64)["revoked_at"])
        self.store.touch("b" * 64, "2026-12-02 00:00:00")
        self.assertEqual(self.store.find_token("b" * 64)["last_used_at"], "2026-12-02 00:00:00")
        self.assertEqual(len(self.store.project_tokens("alice", "p1")), 1)

    def test_changes_and_delete_user(self):
        self.store.add_token(token_rec())
        change = {"id": "c1", "username": "alice", "project_id": "p1", "token_sha256": "a" * 64,
                  "event_id": "e1", "action": "add", "summary": "s", "before_json": None,
                  "created_at": "2026-12-01 00:00:00", "undone_at": None}
        self.store.add_change(change)
        self.assertEqual(self.store.find_change("alice", "c1")["event_id"], "e1")
        self.assertIsNone(self.store.find_change("bob", "c1"))
        self.store.mark_undone("c1", "2026-12-02 00:00:00")
        self.assertEqual(self.store.project_changes("alice", "p1")[0]["undone_at"], "2026-12-02 00:00:00")
        self.store.delete_user("alice")
        self.assertIsNone(self.store.find_token("a" * 64))
        self.assertEqual(self.store.project_changes("alice", "p1"), [])


class MySQLStoreTest(unittest.TestCase):

    def setUp(self):
        self.conn = MagicMock()
        self.cur = self.conn.cursor.return_value.__enter__.return_value
        pt.MySQLTokenStore._schema_ready = True
        self.store = pt.MySQLTokenStore(lambda: self.conn)

    def test_scope_column_added_to_old_tables(self):
        pt.MySQLTokenStore._schema_ready = False
        self.cur.fetchone.return_value = {"n": 0}
        self.store.touch("a" * 64, "2026-12-01 00:00:00")
        sqls = [c[0][0] for c in self.cur.execute.call_args_list]
        self.assertTrue(any("ALTER TABLE project_tokens ADD COLUMN scope" in q for q in sqls))

    def test_scope_defaults_to_project(self):
        self.assertEqual(pt.scope_of(token_rec()), "project")
        self.assertEqual(pt.scope_of(dict(token_rec(), scope="upcoming")), "upcoming")

    def test_tables_created_once_on_first_use(self):
        pt.MySQLTokenStore._schema_ready = False
        self.cur.fetchone.return_value = {"n": 1}
        self.store.touch("a" * 64, "2026-12-01 00:00:00")
        self.store.touch("a" * 64, "2026-12-01 00:00:00")
        sqls = [c[0][0] for c in self.cur.execute.call_args_list]
        self.assertEqual(sum("CREATE TABLE IF NOT EXISTS" in q for q in sqls), 2)
        self.assertEqual(sum("UPDATE project_tokens" in q for q in sqls), 2)

    def test_add_token_inserts_hash_not_raw(self):
        self.store.add_token(token_rec())
        sql, args = self.cur.execute.call_args[0]
        self.assertIn("INSERT INTO project_tokens", sql)
        self.assertEqual(args[0], "a" * 64)
        self.conn.commit.assert_called_once()
        self.conn.close.assert_called_once()

    def test_find_token_formats_datetimes(self):
        self.cur.fetchall.return_value = [dict(token_rec(), expires_at=datetime(2026, 12, 3, 8, 0))]
        rec = self.store.find_token("a" * 64)
        self.assertEqual(rec["expires_at"], "2026-12-03 08:00:00")

    def test_find_token_missing(self):
        self.cur.fetchall.return_value = []
        self.assertIsNone(self.store.find_token("z" * 64))
        self.assertEqual(self.store.project_changes("alice", "p1"), [])

    def test_revoke_only_active(self):
        self.store.revoke_project("alice", "p1", "2026-12-01 00:00:00")
        sql, args = self.cur.execute.call_args[0]
        self.assertIn("revoked_at IS NULL", sql)
        self.assertEqual(args, ("2026-12-01 00:00:00", "alice", "p1"))

    def test_rollback_on_error(self):
        self.cur.execute.side_effect = RuntimeError("db down")
        with self.assertRaises(RuntimeError):
            self.store.touch("a" * 64, "2026-12-01 00:00:00")
        self.conn.rollback.assert_called_once()
        self.conn.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
