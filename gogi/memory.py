import sqlite3
import time
from pathlib import Path

MAX_TURNS = 12
MAX_AGE_SECONDS = 7 * 24 * 60 * 60


class Memory:
    def __init__(self, path: Path):
        self.db = sqlite3.connect(path)
        with self.db:
            self.db.execute("""
                CREATE TABLE IF NOT EXISTS turns (
                    id INTEGER PRIMARY KEY,
                    scope TEXT NOT NULL,
                    created_at INTEGER NOT NULL,
                    request TEXT NOT NULL,
                    answer TEXT NOT NULL
                )
            """)
            self.db.execute("CREATE INDEX IF NOT EXISTS turns_scope ON turns(scope, id)")
            self.db.execute("CREATE INDEX IF NOT EXISTS turns_date ON turns(created_at)")
        self.prune()

    def prune(self):
        with self.db:
            self.db.execute(
                "DELETE FROM turns WHERE created_at < ?", (int(time.time()) - MAX_AGE_SECONDS,)
            )

    def history(self, scope: str) -> list[dict[str, str]]:
        rows = self.db.execute(
            """SELECT request, answer FROM turns
               WHERE scope = ? AND created_at >= ?
               ORDER BY id DESC LIMIT ?""",
            (scope, int(time.time()) - MAX_AGE_SECONDS, MAX_TURNS),
        ).fetchall()
        messages = []
        for request, answer in reversed(rows):
            messages.extend((
                {"role": "user", "content": request},
                {"role": "assistant", "content": answer},
            ))
        return messages

    def remember(self, scope: str, request: str, answer: str):
        with self.db:
            self.db.execute(
                "INSERT INTO turns(scope, created_at, request, answer) VALUES (?, ?, ?, ?)",
                (scope, int(time.time()), request, answer),
            )
            self.db.execute(
                """DELETE FROM turns WHERE scope = ? AND id IN (
                       SELECT id FROM turns WHERE scope = ?
                       ORDER BY id DESC LIMIT -1 OFFSET ?
                   )""",
                (scope, scope, MAX_TURNS),
            )

    def forget(self, scope: str):
        with self.db:
            self.db.execute("DELETE FROM turns WHERE scope = ?", (scope,))

    def close(self):
        self.db.close()
