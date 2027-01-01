"""SQLite index: schema, text normalisation and search."""
import os
import re
import sqlite3
import unicodedata
from pathlib import Path

DB_PATH = Path(os.environ.get("LOCALAPPDATA", ".")) / "ImageSearch" / "index.db"

# files.state
DONE, PENDING_OCR, FAILED = 0, 1, 2

SCHEMA = """
CREATE TABLE IF NOT EXISTS files(
    id INTEGER PRIMARY KEY,
    path TEXT NOT NULL UNIQUE COLLATE NOCASE,
    kind TEXT NOT NULL,
    mtime INTEGER NOT NULL,
    size INTEGER NOT NULL,
    state INTEGER NOT NULL,
    hash BLOB,
    error TEXT,
    body TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS files_hash ON files(hash) WHERE hash IS NOT NULL;
CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(
    body, tokenize='trigram', content='', contentless_delete=1
);
"""


class _Fold(dict):
    """Maps each character to exactly one, so offsets in folded and original text match."""

    def __missing__(self, code):
        char = chr(code)
        parts = unicodedata.normalize("NFD", char)
        if char in "đĐ":
            out = "d"
        elif all(unicodedata.combining(c) for c in parts[1:]):
            out = parts[0].lower()
        else:
            out = char
        self[code] = out if len(out) == 1 else char
        return self[code]


_FOLD = _Fold()


def fold(text):
    """Lower-case without diacritics: 'Hóa Đơn' -> 'hoa don'."""
    return text.translate(_FOLD)


def clean(text):
    """NFC, single spaces, and only characters SQLite can store."""
    text = text.replace("\0", " ").encode("utf-8", "ignore").decode("utf-8")
    return unicodedata.normalize("NFC", " ".join(text.split()))


def connect(path=DB_PATH):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=30)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.executescript(SCHEMA)
    con.create_function("fold", 1, fold, deterministic=True)
    return con


def save(con, path, kind, mtime, size, text, state=DONE, error=None, digest=None):
    """Insert or replace one file. The file name is searchable together with the content."""
    body = clean(f"{os.path.basename(path)} | {text}")
    row_id = con.execute(
        """INSERT INTO files(path, kind, mtime, size, state, hash, error, body)
           VALUES(?,?,?,?,?,?,?,?)
           ON CONFLICT(path) DO UPDATE SET path=excluded.path, kind=excluded.kind,
             mtime=excluded.mtime, size=excluded.size, state=excluded.state,
             hash=excluded.hash, error=excluded.error, body=excluded.body
           RETURNING id""",
        (path, kind, mtime, size, state, digest, error, body),
    ).fetchone()[0]
    con.execute("DELETE FROM fts WHERE rowid=?", (row_id,))
    con.execute("INSERT INTO fts(rowid, body) VALUES(?,?)", (row_id, fold(body)))


def delete(con, row_id):
    con.execute("DELETE FROM fts WHERE rowid=?", (row_id,))
    con.execute("DELETE FROM files WHERE id=?", (row_id,))


def clear(con):
    con.executescript("DROP TABLE IF EXISTS fts; DROP TABLE IF EXISTS files;" + SCHEMA)
    con.execute("VACUUM")
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")


def search(con, query, kinds, exact=False, limit=1000, names=True, content=True):
    """Return [(path, snippet)], newest file first.

    Default: ignores case and diacritics, matches inside words.
    exact: diacritics must match and the query must stand as whole words.
    names, content: where to look, the file name and/or the text inside the file.
    """
    query = clean(query)
    needle = fold(query)
    if not needle or not kinds:
        return []
    marks = ",".join("?" * len(kinds))
    if len(needle) >= 3:
        sql = f"""SELECT path, body FROM files WHERE kind IN ({marks})
                  AND id IN (SELECT rowid FROM fts WHERE fts MATCH ?) ORDER BY mtime DESC"""
        arg = '"' + needle.replace('"', '""') + '"'
    else:  # the trigram index cannot answer queries shorter than 3 characters
        sql = f"""SELECT path, body FROM files WHERE kind IN ({marks})
                  AND instr(fold(body), ?) > 0 ORDER BY mtime DESC"""
        arg = needle
    pattern = re.compile(rf"(?<!\w){re.escape(query)}(?!\w)", re.IGNORECASE)
    hits = []
    for path, body in con.execute(sql, (*kinds, arg)):
        name_end = len(clean(os.path.basename(path)))  # body is "name | text", see save()
        for text in ([body[name_end + 3:]] if content else []) + ([body[:name_end]] if names else []):
            if exact:
                match = pattern.search(text)
                pos = match.start() if match else -1
            else:
                pos = fold(text).find(needle)
            if pos >= 0:
                break
        else:
            continue
        start, end = max(0, pos - 25), pos + len(query) + 115
        hits.append((path, ("…" if start else "") + text[start:end] + ("…" if end < len(text) else "")))
        if len(hits) >= limit:
            break
    return hits
