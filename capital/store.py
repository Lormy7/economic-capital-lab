"""One SQLite file, local ownership, immutable run records and append-only application audit."""

from __future__ import annotations
import hashlib
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = Path(os.environ.get("EC_DATABASE", ROOT / "data" / "capital.sqlite3"))


def now():
    return datetime.now(timezone.utc).isoformat()


def dump(v):
    return json.dumps(v, ensure_ascii=False, sort_keys=True, allow_nan=False)


def key(v):
    return hashlib.sha256(dump(v).encode()).hexdigest()


@contextmanager
def connection():
    DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def init():
    with connection() as c:
        c.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS snapshots(id TEXT PRIMARY KEY,date TEXT NOT NULL,name TEXT NOT NULL,source TEXT NOT NULL,data TEXT NOT NULL,created TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS curves(id TEXT PRIMARY KEY,date TEXT NOT NULL,source TEXT NOT NULL,data TEXT NOT NULL,created TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS fixings(date TEXT PRIMARY KEY,rate REAL NOT NULL,source TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY,created TEXT NOT NULL,data TEXT NOT NULL,request TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY AUTOINCREMENT,created TEXT NOT NULL,actor TEXT NOT NULL,action TEXT NOT NULL,detail TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        CREATE VIEW IF NOT EXISTS portfolio AS SELECT s.id AS snapshot_id,s.date,json_extract(t.value,'$.deal_id') AS deal_id,
          json_extract(t.value,'$.discriminator') AS payment_type,json_extract(t.value,'$.current_principal_amt') AS principal,
          json_extract(t.value,'$.interest_rate') AS interest_rate,json_extract(t.value,'$.maturity_dttm') AS maturity,
          json_extract(t.value,'$.day_convention_cd') AS day_count,s.source
          FROM snapshots s,json_each(s.data,'$.trades') t;
        CREATE VIEW IF NOT EXISTS curve_nodes AS SELECT c.date,c.source,json_extract(n.value,'$.tenor') AS tenor,
          json_extract(n.value,'$.rate') AS rate FROM curves c,json_each(c.data,'$.nodes') n;
        """)


def audit(action, detail, actor="local-owner", con=None):
    if con is not None:
        con.execute(
            "INSERT INTO audit(created,actor,action,detail)VALUES(?,?,?,?)",
            (now(), actor, action, dump(detail)),
        )
    else:
        with connection() as c:
            audit(action, detail, actor, c)


def save_snapshots(snapshots, actor="local-owner"):
    with connection() as c:
        for s in snapshots:
            s = dict(s)
            s.setdefault(
                "id",
                key({"date": s["date"], "trades": s["trades"], "source": s["source"]})[
                    :20
                ],
            )
            c.execute(
                "INSERT OR REPLACE INTO snapshots VALUES(?,?,?,?,?,?)",
                (
                    s["id"],
                    s["date"],
                    s.get("name", "Портфель"),
                    s["source"],
                    dump(s),
                    now(),
                ),
            )
        audit(
            "save_snapshots",
            {
                "dates": [s["date"] for s in snapshots],
                "counts": [len(s["trades"]) for s in snapshots],
            },
            actor,
            c,
        )


def snapshots():
    with connection() as c:
        return [
            {
                "id": r["id"],
                "date": r["date"],
                "name": r["name"],
                "source": r["source"],
                "created": r["created"],
                "lineage": json.loads(r["data"]).get("lineage", "imported-portfolio"),
                "count": len(json.loads(r["data"])["trades"]),
            }
            for r in c.execute("SELECT * FROM snapshots ORDER BY date,created")
        ]


def snapshot(ident):
    with connection() as c:
        r = c.execute("SELECT data FROM snapshots WHERE id=?", (ident,)).fetchone()
    if not r:
        raise ValueError("Срез не найден")
    out = json.loads(r["data"])
    out["id"] = ident
    return out


def save_curve(curve):
    ident = key(curve)[:20]
    with connection() as c:
        c.execute(
            "INSERT OR REPLACE INTO curves VALUES(?,?,?,?,?)",
            (ident, curve["date"], curve["source"], dump(curve), now()),
        )
        audit(
            "save_curve",
            {"date": curve["date"], "source": curve["source"], "id": ident},
            con=c,
        )
    return ident


def curves():
    with connection() as c:
        return [
            dict(r)
            for r in c.execute(
                "SELECT id,date,source,created FROM curves ORDER BY date,created"
            )
        ]


def curve(ident):
    with connection() as c:
        r = c.execute("SELECT data FROM curves WHERE id=?", (ident,)).fetchone()
    if not r:
        raise ValueError("Кривая не найдена")
    return json.loads(r["data"])


def latest_curve(dt, source=None):
    with connection() as c:
        r = c.execute(
            "SELECT id FROM curves WHERE date=? "
            + ("AND source=? " if source else "")
            + "ORDER BY created DESC LIMIT 1",
            ([dt, source] if source else [dt]),
        ).fetchone()
    if not r:
        raise ValueError(
            f"Нет кривой за {dt}. Загрузите данные или выберите демонстрационную кривую явно."
        )
    return r["id"]


def save_fixings(rows, source):
    with connection() as c:
        c.executemany(
            "INSERT OR REPLACE INTO fixings VALUES(?,?,?)",
            [(r["date"], r["rate"], source) for r in rows],
        )
        audit("save_fixings", {"rows": len(rows), "source": source}, con=c)


def fixings():
    with connection() as c:
        return [
            dict(r)
            for r in c.execute("SELECT date,rate,source FROM fixings ORDER BY date")
        ]


def setting(name, default=None):
    with connection() as c:
        r = c.execute("SELECT value FROM settings WHERE key=?", (name,)).fetchone()
    return json.loads(r["value"]) if r else default


def set_setting(name, value):
    with connection() as c:
        c.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (name, dump(value)))
        audit("setting", {"key": name}, con=c)


def save_run(ident, result, request):
    with connection() as c:
        c.execute(
            "INSERT OR REPLACE INTO runs VALUES(?,?,?,?)",
            (ident, now(), dump(result), dump(request)),
        )
        audit(
            "calculation",
            {
                "run": ident,
                "metric": request.get("target"),
                "previous": request.get("previous"),
                "current": request.get("current"),
            },
            con=c,
        )


def run(ident):
    with connection() as c:
        r = c.execute("SELECT data FROM runs WHERE id=?", (ident,)).fetchone()
    return json.loads(r["data"]) if r else None


def run_input(ident):
    with connection() as c:
        r = c.execute("SELECT request FROM runs WHERE id=?", (ident,)).fetchone()
    if not r:
        raise ValueError("Расчёт не найден")
    return json.loads(r["request"])


def history():
    with connection() as c:
        rows = c.execute(
            "SELECT id,created,data,request FROM runs ORDER BY created DESC LIMIT 50"
        ).fetchall()
    out = []
    for r in rows:
        result = json.loads(r["data"])
        req = json.loads(r["request"])
        out.append(
            {
                "id": r["id"],
                "created": r["created"],
                "target": req.get("target"),
                "previous_date": result.get("previous_date"),
                "current_date": result.get("current_date"),
                "delta": result.get("delta"),
                "method": result.get("method"),
            }
        )
    return out


def audit_rows():
    with connection() as c:
        return [
            dict(r) for r in c.execute("SELECT * FROM audit ORDER BY id DESC LIMIT 100")
        ]


def query(sql):
    if len(sql) > 4000:
        raise ValueError("Слишком длинный запрос")
    if not sql.lstrip().lower().startswith("select"):
        raise ValueError("Доступны только SELECT к portfolio и curve_nodes")
    with connection() as c:
        c.execute("PRAGMA query_only=ON")
        allowed = {"portfolio", "curve_nodes", "snapshots", "curves", "json_each"}

        def authorize(action, arg1, arg2, dbname, source):
            if action == sqlite3.SQLITE_READ:
                return sqlite3.SQLITE_OK if arg1 in allowed else sqlite3.SQLITE_DENY
            if action == sqlite3.SQLITE_FUNCTION and str(arg2).lower() in [
                "load_extension",
                "readfile",
                "writefile",
                "randomblob",
                "zeroblob",
            ]:
                return sqlite3.SQLITE_DENY
            if action in [
                sqlite3.SQLITE_SELECT,
                sqlite3.SQLITE_FUNCTION,
                sqlite3.SQLITE_RECURSIVE,
            ]:
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY

        c.set_authorizer(authorize)
        limit = [0]

        def progress():
            limit[0] += 1
            return int(limit[0] > 3000)

        c.set_progress_handler(progress, 1000)
        result = c.execute(sql)
        columns = [x[0] for x in result.description or []]
        rows = [list(r) for r in result.fetchmany(1001)]
    return {"columns": columns, "rows": rows[:1000], "truncated": len(rows) > 1000}
