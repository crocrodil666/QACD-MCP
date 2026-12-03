"""Permanent Discovery Board, skill registry, and durable jobs (SQLite)."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from .config import get_settings
from .ir import canonical_json

_LOCK = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS board (
    card_id     TEXT PRIMARY KEY,
    kind        TEXT NOT NULL,
    title       TEXT NOT NULL,
    body        TEXT NOT NULL,
    run_id      TEXT,
    fixture_id  TEXT,
    digests     TEXT NOT NULL DEFAULT '{}',
    evidence    TEXT NOT NULL DEFAULT '{}',
    sentinel    TEXT NOT NULL DEFAULT 'pending',
    superseded_by TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS skills (
    skill_id    TEXT NOT NULL,
    version     INTEGER NOT NULL,
    title       TEXT NOT NULL,
    body        TEXT NOT NULL,
    test_script TEXT NOT NULL,
    evidence_card TEXT,
    promoted_by TEXT NOT NULL,
    validations INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL,
    PRIMARY KEY (skill_id, version)
);
CREATE TABLE IF NOT EXISTS jobs (
    job_id      TEXT PRIMARY KEY,
    kind        TEXT NOT NULL,
    payload     TEXT NOT NULL,
    state       TEXT NOT NULL,
    checkpoint  TEXT,
    result      TEXT,
    lease_owner TEXT,
    lease_until REAL,
    updated_at  TEXT NOT NULL
);
"""


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def connect() -> sqlite3.Connection:
    p = Path(get_settings().db_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(p), timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    return con


def init_db() -> None:
    with _LOCK, connect() as con:
        con.executescript(SCHEMA)


def post_card(*, kind, title, body, run_id="", fixture_id="",
              digests=None, evidence=None) -> str:
    init_db()
    cid = "card_" + uuid.uuid4().hex[:12]
    with _LOCK, connect() as con:
        con.execute(
            "INSERT INTO board (card_id,kind,title,body,run_id,fixture_id,"
            "digests,evidence,sentinel,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (cid, kind, title, body, run_id, fixture_id,
             canonical_json(digests or {}), canonical_json(evidence or {}),
             "pending", _now(), _now()))
    return cid


def set_sentinel(card_id, verdict, note="") -> None:
    init_db()
    with _LOCK, connect() as con:
        con.execute("UPDATE board SET sentinel=?, updated_at=? WHERE card_id=?",
                    (verdict, _now(), card_id))
        if note:
            row = con.execute("SELECT evidence FROM board WHERE card_id=?",
                              (card_id,)).fetchone()
            ev = json.loads(row["evidence"] or "{}") if row else {}
            ev.setdefault("sentinel_notes", []).append(note)
            con.execute("UPDATE board SET evidence=? WHERE card_id=?",
                        (canonical_json(ev), card_id))


def supersede(card_id, by_card) -> None:
    init_db()
    with _LOCK, connect() as con:
        con.execute("UPDATE board SET superseded_by=?, updated_at=? "
                    "WHERE card_id=?", (by_card, _now(), card_id))


def list_cards(kind=None, limit=200):
    init_db()
    with connect() as con:
        if kind:
            rows = con.execute("SELECT * FROM board WHERE kind=? ORDER BY "
                               "created_at DESC LIMIT ?", (kind, limit)).fetchall()
        else:
            rows = con.execute("SELECT * FROM board ORDER BY created_at DESC "
                               "LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def promulgate_skill(*, name, title, body_md, test_script, evidence_card,
                     promoted_by, validations):
    init_db()
    with _LOCK, connect() as con:
        row = con.execute('SELECT MAX(version) v FROM skills WHERE skill_id=?',
                          (name,)).fetchone()
        version = (row['v'] or 0) + 1
        con.execute(
            'INSERT INTO skills (skill_id,version,title,body,test_script,'
            'evidence_card,promoted_by,validations,created_at) '
            'VALUES (?,?,?,?,?,?,?,?,?)',
            (name, version, title, body_md, test_script, evidence_card,
             promoted_by, validations, _now()))
    return {'skill_id': name, 'version': version}


def list_skills():
    init_db()
    with connect() as con:
        rows = con.execute(
            'SELECT skill_id,MAX(version) version,title,created_at,'
            'validations FROM skills GROUP BY skill_id ORDER BY skill_id'
        ).fetchall()
    return [dict(r) for r in rows]


def get_skill(name, version=None):
    init_db()
    with connect() as con:
        if version is None:
            row = con.execute('SELECT * FROM skills WHERE skill_id=? ORDER BY '
                              'version DESC LIMIT 1', (name,)).fetchone()
        else:
            row = con.execute('SELECT * FROM skills WHERE skill_id=? AND '
                              'version=?', (name, version)).fetchone()
    return dict(row) if row else None


SKILL_MD = ('# Skill: {t}\n\nPromoted {c} | validations {n} | source {card}'
            '\n\n## Procedure\n\n{b}\n\n## Validation\n\n```bash\n{ts}\n```\n')


def render_skill_md(rec):
    return SKILL_MD.format(t=rec['title'], c=rec['created_at'],
                           n=rec['validations'], card=rec['evidence_card'],
                           b=rec['body'], ts=rec['test_script'])


# ---- durable jobs with leases ----------------------------------------------
def job_put(job_id, kind, payload):
    init_db()
    with _LOCK, connect() as con:
        con.execute('INSERT OR IGNORE INTO jobs (job_id,kind,payload,state,'
                    'updated_at) VALUES (?,?,?,?,?)',
                    (job_id, kind, canonical_json(payload), 'queued', _now()))
    return job_id


def job_claim(job_id, owner, ttl_s=600):
    init_db()
    with _LOCK, connect() as con:
        row = con.execute('SELECT state,lease_until FROM jobs WHERE job_id=?',
                          (job_id,)).fetchone()
        if not row or row['state'] == 'done':
            return False
        now = time.time()
        if row['state'] == 'running' and (row['lease_until'] or 0) > now:
            return False
        con.execute("UPDATE jobs SET state='running', lease_owner=?, "
                    'lease_until=?, updated_at=? WHERE job_id=?',
                    (owner, now + ttl_s, _now(), job_id))
    return True


def job_checkpoint(job_id, checkpoint):
    init_db()
    with _LOCK, connect() as con:
        con.execute('UPDATE jobs SET checkpoint=?, updated_at=? WHERE job_id=?',
                    (canonical_json(checkpoint), _now(), job_id))


def job_finish(job_id, result, state='done'):
    init_db()
    with _LOCK, connect() as con:
        con.execute('UPDATE jobs SET state=?, result=?, updated_at=? '
                    'WHERE job_id=?',
                    (state, canonical_json(result), _now(), job_id))


def job_get(job_id):
    init_db()
    with connect() as con:
        row = con.execute('SELECT * FROM jobs WHERE job_id=?',
                          (job_id,)).fetchone()
    if not row:
        return None
    out = dict(row)
    for k in ('payload', 'checkpoint', 'result'):
        try:
            out[k] = json.loads(out[k]) if out[k] else None
        except Exception:
            pass
    return out
