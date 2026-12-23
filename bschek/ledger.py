"""Crash-safe journal. No credentials, config links or authorization headers."""

import json
import sqlite3
import time
import uuid
from contextlib import contextmanager

from .profiles import STATE, directory
from .transport import Problem

TTL = 900
REPLAY = 23 * 3600
LEASE = 120


class Ledger:
    def __init__(self, path=STATE):
        self.db = directory(path) / "checks.sqlite3"
        with self.tx() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS checks (
             id TEXT PRIMARY KEY, digest TEXT NOT NULL, kind TEXT NOT NULL,
             created INTEGER NOT NULL, spec TEXT NOT NULL, pairs INTEGER, reserve INTEGER,
             state TEXT, started INTEGER, updated INTEGER, cost INTEGER, result TEXT)""")
            c.execute("CREATE INDEX IF NOT EXISTS recent ON checks(digest,created)")

    @contextmanager
    def tx(self):
        c = sqlite3.connect(self.db, timeout=6)
        c.row_factory = sqlite3.Row
        try:
            c.execute("BEGIN IMMEDIATE")
            yield c
            c.commit()
        finally:
            c.close()

    @staticmethod
    def load(c, pid):
        row = c.execute("SELECT * FROM checks WHERE id=?", (pid,)).fetchone()
        if not row:
            raise Problem("Unknown plan ID.")
        return dict(row)

    def get(self, pid):
        with self.tx() as c:
            return self.load(c, pid)

    def plan(self, kind, digest, spec, pairs, reserve):
        now = int(time.time())
        with self.tx() as c:
            existing = c.execute(
                """SELECT id FROM checks WHERE digest=? AND
             ((state='planned' AND created>? AND reserve=?) OR state IN ('uncertain','sending')
              OR (state='submitted' AND started>?)) ORDER BY created DESC LIMIT 1""",
                (digest, now - TTL, reserve, now - 300),
            ).fetchone()
            if existing:
                return self.load(c, existing[0])
            pid = str(uuid.uuid4())
            c.execute(
                """INSERT INTO checks(id,digest,kind,created,spec,pairs,reserve,state,updated)
                         VALUES(?,?,?,?,?,?,?,'planned',?)""",
                (pid, digest, kind, now, json.dumps(spec), pairs, reserve, now),
            )
            return self.load(c, pid)

    @staticmethod
    def totals(c, now):
        r = c.execute(
            """SELECT COALESCE(SUM(pairs),0),COALESCE(SUM(COALESCE(cost,reserve)),0),
          COALESCE(SUM(state IN ('sending','uncertain')),0)
          FROM checks WHERE state IN ('sending','uncertain')
          OR (state IN ('submitted','cancelled') AND started>?)""",
            (now - 86400,),
        ).fetchone()
        return {"pairs": r[0], "committed_credits": r[1], "outstanding": r[2]}

    def usage(self):
        with self.tx() as c:
            return self.totals(c, int(time.time()))

    def claim(self, pid, limits, confirm_pairs, confirm_credits):
        now = int(time.time())
        with self.tx() as c:
            r = self.load(c, pid)
            if r["state"] in ("submitted", "cancelled"):
                return False
            if (r["pairs"], r["reserve"]) != (confirm_pairs, confirm_credits):
                raise Problem("Confirmation must match pairs and reserved credits from this plan.")
            if r["state"] == "planned":
                if now - r["created"] >= TTL:
                    raise Problem("Plan expired. Prepare a new one.")
                usage = self.totals(c, now)
                if (
                    r["pairs"] > limits["max_pairs"]
                    or r["reserve"] > limits["max_order_credits"]
                    or usage["pairs"] + r["pairs"] > limits["daily_pairs"]
                    or usage["committed_credits"] + r["reserve"] > limits["daily_credits"]
                ):
                    raise Problem("This order exceeds a local limit. See budget.")
            elif r["state"] in ("sending", "uncertain"):
                if r["state"] == "sending" and now - r["updated"] < LEASE:
                    raise Problem("Submission in progress. Inspect history.")
                if not 0 <= now - r["started"] < REPLAY:
                    raise Problem("Outside safe replay window. Reconcile this operation manually.")
            else:
                raise Problem("Plan closed. Review its state in history.")
            c.execute(
                "UPDATE checks SET state='sending',started=COALESCE(started,?),updated=? WHERE id=?",
                (now, now, pid),
            )
            return True

    def finish(self, pid, state, result=None, cost=None):
        with self.tx() as c:
            c.execute(
                """UPDATE checks SET state=?,updated=?,result=?,cost=?
                WHERE id=? AND state='sending'""",
                (
                    state,
                    int(time.time()),
                    json.dumps(result) if result is not None else None,
                    cost,
                    pid,
                ),
            )

    def stop(self, pid, expected):
        with self.tx() as c:
            count = c.execute(
                "UPDATE checks SET state='cancelled', updated=? WHERE id=? AND state=?",
                (int(time.time()), pid, expected),
            ).rowcount
            if not count:
                raise Problem("State changed during cancellation. Inspect history.")

    def history(self, limit):
        with self.tx() as c:
            return [
                dict(row)
                for row in c.execute(
                    "SELECT * FROM checks ORDER BY created DESC,rowid DESC LIMIT ?", (limit,)
                )
            ]
