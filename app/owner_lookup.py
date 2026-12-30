"""One-time personal ID lookup, issued only from the server. Never grants a role."""

import hashlib
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing
from pathlib import Path

KEY = "owner_id_lookup"


def _digest(code):
    return hashlib.sha256(code.encode("ascii")).hexdigest()


def issue(db):
    code = secrets.token_hex(16)
    db.execute(
        "INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",
        (KEY, f"{int(time.time()) + 300}:{_digest(code)}"),
    )
    return f"/id {code}"


def consume(db, message):
    if message.get("forward_origin") or message.get("via_bot"):
        return False
    match = re.fullmatch(r"/id ([0-9a-f]{32})", (message.get("text") or "").strip())
    if not match:
        return False
    return bool(
        db.execute(
            "DELETE FROM meta WHERE key=? AND value LIKE '%:' || ? AND CAST(value AS INTEGER)>?",
            (KEY, _digest(match[1]), int(time.time())),
        ).rowcount
    )


if __name__ == "__main__":
    # Use the running container's existing volume. Never create a second DB.
    path = Path(os.getenv("DB_PATH", "/app/data/bot.sqlite3")).resolve()
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, isolation_level=None)) as db:
        print(issue(db))
