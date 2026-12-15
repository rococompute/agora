"""Exercise durable database and ACL behavior with actual Solo5 executions."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/threads"))
import databases


class DatabaseTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.market = self.root / "runtime/team/capabilities.json"
        self.market.parent.mkdir(parents=True)
        self.market.write_text("[]")
        thread = self.root / "runtime/one/thread.json"
        thread.parent.mkdir()
        thread.write_text(json.dumps({"id": "one", "createdAt": 1}))
        self.admin("create")
        self.admin("grant", "--thread", "one", "--access", "read-write")
        self.admin("grant", "--market", "team", "--access", "read-only")

    def admin(self, verb, *args):
        return databases.command(self.root, [verb, "notes", *args], admin=True)

    def query(self, sql, kind="thread", run="one"):
        principal = databases.identity(self.root, kind, run)
        return databases.command(self.root, ["query", "notes", sql], principal)["rows"]

    def test_storage(self):
        self.query("create table samples(n integer unique)")
        with ThreadPoolExecutor(3) as pool:
            list(
                pool.map(
                    lambda n: self.query(f"insert into samples values({n})"), range(6)
                )
            )
        with self.assertRaises(ValueError):
            self.query("delete from samples; select 1")
        with self.assertRaises(ValueError):
            self.query("insert into samples values (99), (1)")
        with patch.object(
            databases.engine().os,
            "replace",
            side_effect=OSError("interrupted publication"),
        ):
            with self.assertRaises(OSError):
                self.query("delete from samples")
        self.assertEqual(
            self.query("select n from samples order by n"), [[n] for n in range(6)]
        )

    def test_operator_schema(self):
        self.query("create table events(id integer primary key autoincrement)")
        self.query("create table requests(body text)")
        self.query("create view recent as select * from events")
        root = self.root.resolve()
        db_id = str(root / "databases/notes")
        self.assertEqual(databases.database_metadata(root, ["list"]), [{"name": "notes", "id": db_id}])
        self.assertEqual(databases.database_metadata(root, ["schema", "notes"]),
                         {"id": db_id, "tables": ["events", "requests"]})
        with self.assertRaises(ValueError):
            databases.database_metadata(root, ["schema", "../notes"])
        with self.assertRaises(ValueError):
            databases.command(root, ["schema", "notes"])
        with patch.object(databases.os, "getuid", return_value=-1):
            for args in (["list"], ["schema", "notes"]):
                with self.assertRaisesRegex(ValueError, "access denied"):
                    databases.database_metadata(root, args)

    def test_grants(self):
        self.assertEqual(self.query("select 1", "market", "team"), [[1]])
        with self.assertRaises(ValueError):
            databases.command(
                self.root,
                ["grant", "notes", "--thread", "one", "--access", "read-write"],
            )
        self.market.write_text('[{"new-generation": true}]')
        with self.assertRaisesRegex(ValueError, "access denied"):
            self.query("select 1", "market", "team")
        self.admin("revoke", "--thread", "one")
        with self.assertRaisesRegex(ValueError, "access denied"):
            self.query("select 1")


if __name__ == "__main__":
    unittest.main()
