"""Database: an old database (schema 1) gets the new columns."""

import asyncio
import sqlite3
import tempfile
import unittest
from pathlib import Path

from bot.db import Database


class MigrationTest(unittest.TestCase):
    def test_waitlist_columns_added(self):
        path = Path(tempfile.mkdtemp()) / "old.db"
        conn = sqlite3.connect(path)
        conn.executescript("""
            CREATE TABLE recruit_tickets (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'open', guild_role INTEGER, thread_id INTEGER, message_id INTEGER,
                answers TEXT NOT NULL, handled_by INTEGER, created_at TEXT NOT NULL DEFAULT (datetime('now')),
                closed_at TEXT);
            INSERT INTO recruit_tickets (user_id, answers) VALUES (1, '{}');
            PRAGMA user_version = 1;
        """)
        conn.close()

        async def run():
            db = Database(path)
            await db.connect()
            row = await db.fetchone("SELECT * FROM recruit_tickets")
            version = await db.fetchval("PRAGMA user_version")
            await db.close()
            return row, version

        row, version = asyncio.run(run())
        self.assertEqual((row["user_id"], row["waiting_since"], row["reminded_at"]), (1, None, None))
        self.assertEqual(version, 4)
        self.assertEqual((row["kind"], row["from_role"]), ("join", None))  # old tickets are recruitments

    def test_guild_channel_column_added(self):
        path = Path(tempfile.mkdtemp()) / "v2.db"
        conn = sqlite3.connect(path)
        conn.executescript("""
            CREATE TABLE guild_posts (post_id INTEGER PRIMARY KEY, role_id INTEGER NOT NULL, name TEXT NOT NULL,
                capacity INTEGER NOT NULL DEFAULT 30);
            INSERT INTO guild_posts VALUES (1, 100, 'Kanterbury', 30);
            PRAGMA user_version = 2;
        """)
        conn.close()

        async def run():
            db = Database(path)
            await db.connect()
            row = await db.fetchone("SELECT * FROM guild_posts")
            await db.close()
            return row

        row = asyncio.run(run())
        self.assertEqual((row["name"], row["channel_id"]), ("Kanterbury", None))

    def test_new_database(self):
        async def run():
            db = Database(Path(tempfile.mkdtemp()) / "new.db")
            await db.connect()
            columns = [r[1] for r in await db.fetchall("PRAGMA table_info(recruit_tickets)")]
            await db.close()
            return columns

        columns = asyncio.run(run())
        for column in ("waiting_since", "reminded_at", "kind", "from_role", "from_ok_by", "to_ok_by"):
            self.assertIn(column, columns)


if __name__ == "__main__":
    unittest.main()
