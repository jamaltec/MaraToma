"""Banco de dados (SQLite) e regras da lista do Maratona.

- anime:    cópia local dos dados do AniList (título, capa, episódios...)
- entries:  a sua lista (status, progresso, nota) — uma linha por anime
- events:   histórico (adicionou, assistiu ep X, deu nota...)
- profiles: já pronta para a versão com várias pessoas
- meta:     controle interno (versão do banco, se os dados iniciais já entraram)
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

import config

SCHEMA_VERSION = 1

STATUSES = ("watching", "planning", "completed", "paused", "dropped")

ANIME_COLUMNS = (
    "id_mal", "title_romaji", "title_english", "title_native", "synonyms",
    "format", "status", "episodes", "duration", "season", "season_year",
    "start_date", "end_date", "genres", "studios", "average_score",
    "description", "cover_url", "cover_color", "banner_url", "site_url",
    "next_airing", "relations",
)
JSON_COLUMNS = {"synonyms", "genres", "studios", "next_airing", "relations"}

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (
  key   TEXT PRIMARY KEY,
  value TEXT
);

CREATE TABLE IF NOT EXISTS profiles (
  id         INTEGER PRIMARY KEY,
  name       TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS anime (
  id                   INTEGER PRIMARY KEY,   -- ID do AniList (negativo = ainda não confirmado)
  id_mal               INTEGER,
  title_romaji         TEXT,
  title_english        TEXT,
  title_native         TEXT,
  synonyms             TEXT NOT NULL DEFAULT '[]',
  format               TEXT,
  status               TEXT,
  episodes             INTEGER,
  duration             INTEGER,
  season               TEXT,
  season_year          INTEGER,
  start_date           TEXT,
  end_date             TEXT,
  genres               TEXT NOT NULL DEFAULT '[]',
  studios              TEXT NOT NULL DEFAULT '[]',
  average_score        INTEGER,
  description          TEXT,
  cover_url            TEXT,
  cover_color          TEXT,
  banner_url           TEXT,
  site_url             TEXT,
  next_airing          TEXT,
  relations            TEXT,
  seed_query           TEXT,
  seed_hints           TEXT,
  fetched_at           TEXT,
  relations_fetched_at TEXT
);

CREATE TABLE IF NOT EXISTS entries (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  profile_id   INTEGER NOT NULL DEFAULT 1 REFERENCES profiles(id),
  anime_id     INTEGER NOT NULL REFERENCES anime(id) ON UPDATE CASCADE,
  status       TEXT NOT NULL,
  progress     INTEGER NOT NULL DEFAULT 0,
  rating       INTEGER,                         -- meias-estrelas: 1 = ½★ ... 10 = 5★
  created_at   TEXT NOT NULL,
  updated_at   TEXT NOT NULL,
  started_at   TEXT,
  completed_at TEXT,
  UNIQUE (profile_id, anime_id),
  CHECK (status IN ('watching','planning','completed','paused','dropped')),
  CHECK (rating IS NULL OR rating BETWEEN 1 AND 10),
  CHECK (progress >= 0)
);

CREATE TABLE IF NOT EXISTS events (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  profile_id INTEGER NOT NULL DEFAULT 1,
  anime_id   INTEGER NOT NULL REFERENCES anime(id) ON UPDATE CASCADE,
  kind       TEXT NOT NULL,                     -- added | status | progress | rating | removed
  data       TEXT,
  created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_entries_status ON entries(profile_id, status);
CREATE INDEX IF NOT EXISTS idx_events_anime ON events(profile_id, anime_id, id);
"""


class StoreError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


# --------------------------------------------------------------------------
# Conexão e criação do banco
# --------------------------------------------------------------------------

def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def iso_ago(**kwargs) -> str:
    return (datetime.now(timezone.utc) - timedelta(**kwargs)).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect() -> sqlite3.Connection:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(config.db_path()), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


@contextmanager
def db():
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(seed: bool = True) -> Dict[str, Any]:
    """Cria/atualiza o banco. Na primeira vez, coloca os dados iniciais."""
    config.covers_dir().mkdir(parents=True, exist_ok=True)
    seeded_now = False
    with db() as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version < 1:
            conn.executescript(SCHEMA_SQL)
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        # (migrações futuras: if version < 2: ...)
        conn.execute(
            "INSERT OR IGNORE INTO profiles (id, name, created_at) VALUES (?, ?, ?)",
            (config.DEFAULT_PROFILE_ID, "Eu", now_iso()),
        )
        already = conn.execute("SELECT value FROM meta WHERE key = 'seeded'").fetchone()
        if seed and not already:
            from seed_data import SEED
            insert_seed(conn, SEED)
            seeded_now = True
        if not already:
            conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('seeded', ?)", (now_iso(),))
    return {"seeded": seeded_now}


def insert_seed(conn: sqlite3.Connection, items: List[Dict[str, Any]]) -> None:
    base = datetime.now(timezone.utc)
    for index, item in enumerate(items):
        anime_id = item.get("anilist_id") or -(index + 1)
        hints = {
            "year": item.get("year"),
            "episodes": item.get("episodes"),
            "format": item.get("format"),
            "idMal": item.get("id_mal"),
        }
        conn.execute(
            """INSERT OR IGNORE INTO anime
               (id, id_mal, title_romaji, title_english, format, episodes, duration,
                season_year, site_url, seed_query, seed_hints)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                anime_id, item.get("id_mal"), item.get("title_romaji"), item.get("title_english"),
                item.get("format"), item.get("episodes"), item.get("duration"), item.get("year"),
                f"https://anilist.co/anime/{anime_id}" if anime_id > 0 else None,
                item["query"], json.dumps(hints),
            ),
        )
        # O primeiro item da lista fica como o "mais recente" de cada aba.
        stamp = (base - timedelta(seconds=index)).strftime("%Y-%m-%dT%H:%M:%SZ")
        status = item["status"]
        episodes = item.get("episodes")
        progress = episodes if (status == "completed" and episodes) else 0
        conn.execute(
            """INSERT OR IGNORE INTO entries
               (profile_id, anime_id, status, progress, rating, created_at, updated_at, started_at, completed_at)
               VALUES (?, ?, ?, ?, NULL, ?, ?, ?, NULL)""",
            (
                config.DEFAULT_PROFILE_ID, anime_id, status, progress, stamp, stamp,
                stamp if status == "watching" else None,
            ),
        )
        log_event(conn, anime_id, "added", {"status": status, "seed": True}, created_at=stamp)


# --------------------------------------------------------------------------
# Anime (dados do AniList)
# --------------------------------------------------------------------------

def get_anime_row(conn: sqlite3.Connection, anime_id: int) -> Optional[sqlite3.Row]:
    return conn.execute("SELECT * FROM anime WHERE id = ?", (int(anime_id),)).fetchone()


def upsert_anime(
    conn: sqlite3.Connection,
    data: Dict[str, Any],
    *,
    mark_fetched: bool = True,
    clear_seed: bool = False,
) -> None:
    """Grava os dados normalizados do AniList. Campos ausentes não apagam os existentes."""
    values: Dict[str, Any] = {}
    for col in ANIME_COLUMNS:
        if col in data:
            val = data[col]
            if col in JSON_COLUMNS:
                val = json.dumps(val, ensure_ascii=False) if val is not None else (
                    "[]" if col in ("synonyms", "genres", "studios") else None
                )
            values[col] = val
    stamp = now_iso()
    if mark_fetched:
        values["fetched_at"] = stamp
    if "relations" in data:
        values["relations_fetched_at"] = stamp
    if clear_seed:
        values["seed_query"] = None
        values["seed_hints"] = None
    cols = ["id"] + list(values.keys())
    placeholders = ", ".join("?" for _ in cols)
    if values:
        updates = ", ".join(f"{c} = excluded.{c}" for c in values.keys())
        sql = f"INSERT INTO anime ({', '.join(cols)}) VALUES ({placeholders}) ON CONFLICT(id) DO UPDATE SET {updates}"
    else:
        sql = f"INSERT OR IGNORE INTO anime ({', '.join(cols)}) VALUES ({placeholders})"
    conn.execute(sql, [int(data["id"])] + list(values.values()))


def repoint_anime(conn: sqlite3.Connection, old_id: int, new_id: int) -> None:
    """Troca o ID provisório de um anime pelo ID real do AniList."""
    if old_id == new_id:
        return
    if not get_anime_row(conn, new_id):
        conn.execute("UPDATE anime SET id = ? WHERE id = ?", (new_id, old_id))  # cascata em entries/events
        return
    # Já existe um anime com esse ID: junta as listas sem duplicar.
    for row in conn.execute("SELECT id, profile_id FROM entries WHERE anime_id = ?", (old_id,)).fetchall():
        dup = conn.execute(
            "SELECT 1 FROM entries WHERE profile_id = ? AND anime_id = ?", (row["profile_id"], new_id)
        ).fetchone()
        if dup:
            conn.execute("DELETE FROM entries WHERE id = ?", (row["id"],))
        else:
            conn.execute("UPDATE entries SET anime_id = ? WHERE id = ?", (new_id, row["id"]))
    conn.execute("UPDATE events SET anime_id = ? WHERE anime_id = ?", (new_id, old_id))
    conn.execute("DELETE FROM anime WHERE id = ?", (old_id,))


def _loads(text: Optional[str], default):
    if not text:
        return default
    try:
        return json.loads(text)
    except ValueError:
        return default


def anime_to_api(row: sqlite3.Row, *, detail: bool = False) -> Dict[str, Any]:
    a = dict(row)
    anime_id = a["id"]
    out = {
        "id": anime_id,
        "idMal": a.get("id_mal"),
        "title": {
            "romaji": a.get("title_romaji"),
            "english": a.get("title_english"),
            "native": a.get("title_native"),
        },
        "synonyms": _loads(a.get("synonyms"), []),
        "format": a.get("format"),
        "status": a.get("status"),
        "episodes": a.get("episodes"),
        "duration": a.get("duration"),
        "season": a.get("season"),
        "seasonYear": a.get("season_year"),
        "startDate": a.get("start_date"),
        "endDate": a.get("end_date"),
        "genres": _loads(a.get("genres"), []),
        "studios": _loads(a.get("studios"), []),
        "averageScore": a.get("average_score"),
        "cover": {
            "url": a.get("cover_url"),
            "color": a.get("cover_color"),
            "local": f"/covers/{anime_id}" if anime_id > 0 and a.get("cover_url") else None,
        },
        "banner": a.get("banner_url"),
        "siteUrl": a.get("site_url") or (f"https://anilist.co/anime/{anime_id}" if anime_id > 0 else None),
        "nextAiring": _loads(a.get("next_airing"), None),
        "fetched": bool(a.get("fetched_at")),
        "pendingSync": bool(a.get("seed_query")),
    }
    if detail:
        out["description"] = a.get("description") or ""
        out["relations"] = _loads(a.get("relations"), None)
    return out


# --------------------------------------------------------------------------
# Lista (entries)
# --------------------------------------------------------------------------

def _rating_to_api(value: Optional[int]) -> Optional[float]:
    return value / 2 if value else None


def entry_to_api(entry: sqlite3.Row, anime: sqlite3.Row) -> Dict[str, Any]:
    e = dict(entry)
    return {
        "id": e["id"],
        "animeId": e["anime_id"],
        "status": e["status"],
        "progress": e["progress"],
        "rating": _rating_to_api(e.get("rating")),
        "createdAt": e["created_at"],
        "updatedAt": e["updated_at"],
        "startedAt": e.get("started_at"),
        "completedAt": e.get("completed_at"),
        "anime": anime_to_api(anime),
    }


def get_entry_row(conn: sqlite3.Connection, entry_id: int, profile_id: int = config.DEFAULT_PROFILE_ID):
    return conn.execute(
        "SELECT * FROM entries WHERE id = ? AND profile_id = ?", (int(entry_id), profile_id)
    ).fetchone()


def get_entry_by_anime(conn: sqlite3.Connection, anime_id: int, profile_id: int = config.DEFAULT_PROFILE_ID):
    return conn.execute(
        "SELECT * FROM entries WHERE anime_id = ? AND profile_id = ?", (int(anime_id), profile_id)
    ).fetchone()


def get_entry_api(conn: sqlite3.Connection, entry_id: int, profile_id: int = config.DEFAULT_PROFILE_ID):
    entry = get_entry_row(conn, entry_id, profile_id)
    if not entry:
        return None
    return entry_to_api(entry, get_anime_row(conn, entry["anime_id"]))


def list_entries(conn: sqlite3.Connection, profile_id: int = config.DEFAULT_PROFILE_ID) -> List[Dict[str, Any]]:
    entries = conn.execute(
        "SELECT * FROM entries WHERE profile_id = ? ORDER BY updated_at DESC, id DESC", (profile_id,)
    ).fetchall()
    if not entries:
        return []
    ids = [e["anime_id"] for e in entries]
    placeholders = ",".join("?" for _ in ids)
    anime = {r["id"]: r for r in conn.execute(f"SELECT * FROM anime WHERE id IN ({placeholders})", ids)}
    return [entry_to_api(e, anime[e["anime_id"]]) for e in entries if e["anime_id"] in anime]


def library_status_map(conn: sqlite3.Connection, anime_ids: Iterable[int],
                       profile_id: int = config.DEFAULT_PROFILE_ID) -> Dict[int, Dict[str, Any]]:
    ids = [int(i) for i in anime_ids]
    if not ids:
        return {}
    placeholders = ",".join("?" for _ in ids)
    rows = conn.execute(
        f"SELECT id, anime_id, status, progress FROM entries WHERE profile_id = ? AND anime_id IN ({placeholders})",
        [profile_id] + ids,
    ).fetchall()
    return {r["anime_id"]: {"id": r["id"], "status": r["status"], "progress": r["progress"]} for r in rows}


def parse_rating(value: Any) -> Optional[int]:
    """Recebe estrelas (0,5 a 5) e devolve meias-estrelas (1 a 10). 0/None = sem nota."""
    if value is None or value == "" or value == 0:
        return None
    try:
        halves = round(float(value) * 2)
    except (TypeError, ValueError):
        raise StoreError("Nota inválida.")
    if not 1 <= halves <= 10:
        raise StoreError("A nota vai de 0,5 a 5 estrelas.")
    return int(halves)


def compute_update(entry: Dict[str, Any], episodes: Optional[int], patch: Dict[str, Any], now: str
                   ) -> Tuple[Dict[str, Any], Dict[str, bool]]:
    """Aplica as regras da lista. Função pura (fácil de testar).

    Regras:
    - +1 episódio num anime da fila  -> vai para Assistindo
    - chegou no último episódio      -> vai para Assistidos
    - marcou como Assistido          -> progresso = total de episódios
    - voltou para a fila             -> progresso zera
    - baixou o progresso de um Assistido -> volta para Assistindo
    """
    status = entry["status"]
    progress = int(entry.get("progress") or 0)
    flags: Dict[str, bool] = {}

    explicit_status = patch.get("status") is not None
    if explicit_status and patch["status"] not in STATUSES:
        raise StoreError("Status inválido.")
    new_status = patch["status"] if explicit_status else status

    explicit_progress = patch.get("progress") is not None or patch.get("progressDelta") is not None
    new_progress = progress
    try:
        if patch.get("progress") is not None:
            new_progress = int(patch["progress"])
        elif patch.get("progressDelta") is not None:
            new_progress = progress + int(patch["progressDelta"])
    except (TypeError, ValueError):
        raise StoreError("Episódio inválido.")
    new_progress = max(0, new_progress)
    if episodes:
        new_progress = min(new_progress, int(episodes))

    if explicit_status:
        if new_status == "completed" and episodes and not explicit_progress:
            new_progress = int(episodes)
        if new_status == "planning" and status != "planning" and not explicit_progress:
            new_progress = 0
    elif explicit_progress:
        if episodes and new_progress >= int(episodes) and status != "completed":
            new_status = "completed"
        elif new_progress > 0 and status == "planning":
            new_status = "watching"
        elif status == "completed" and episodes and new_progress < int(episodes):
            new_status = "watching"

    started_at = entry.get("started_at")
    completed_at = entry.get("completed_at")
    if new_status != status:
        if new_status == "watching" and not started_at:
            started_at = now
            flags["started"] = True
        if new_status == "completed":
            completed_at = now
            flags["completed"] = True
        elif status == "completed":
            completed_at = None

    rating = entry.get("rating")
    if "rating" in patch:
        rating = parse_rating(patch.get("rating"))

    return {
        "status": new_status,
        "progress": new_progress,
        "rating": rating,
        "started_at": started_at,
        "completed_at": completed_at,
    }, flags


def log_event(conn: sqlite3.Connection, anime_id: int, kind: str, data: Optional[Dict[str, Any]] = None,
              *, created_at: Optional[str] = None, profile_id: int = config.DEFAULT_PROFILE_ID) -> None:
    conn.execute(
        "INSERT INTO events (profile_id, anime_id, kind, data, created_at) VALUES (?, ?, ?, ?, ?)",
        (profile_id, int(anime_id), kind, json.dumps(data, ensure_ascii=False) if data else None,
         created_at or now_iso()),
    )


def create_entry(conn: sqlite3.Connection, anime_id: int, status: str, *, progress: Optional[int] = None,
                 rating: Any = None, profile_id: int = config.DEFAULT_PROFILE_ID) -> int:
    if status not in STATUSES:
        raise StoreError("Status inválido.")
    anime = get_anime_row(conn, anime_id)
    if not anime:
        raise StoreError("Anime não encontrado.", 404)
    if get_entry_by_anime(conn, anime_id, profile_id):
        raise StoreError("Esse anime já está na sua lista.", 409)
    episodes = anime["episodes"]
    now = now_iso()
    if progress is None:
        progress = episodes if (status == "completed" and episodes) else 0
    progress = max(0, int(progress))
    if episodes:
        progress = min(progress, episodes)
    cur = conn.execute(
        """INSERT INTO entries (profile_id, anime_id, status, progress, rating, created_at, updated_at,
                                started_at, completed_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            profile_id, int(anime_id), status, progress, parse_rating(rating), now, now,
            now if status == "watching" else None,
            now if status == "completed" else None,
        ),
    )
    log_event(conn, anime_id, "added", {"status": status}, profile_id=profile_id)
    return int(cur.lastrowid)


def update_entry(conn: sqlite3.Connection, entry_id: int, patch: Dict[str, Any],
                 profile_id: int = config.DEFAULT_PROFILE_ID) -> Dict[str, bool]:
    entry = get_entry_row(conn, entry_id, profile_id)
    if not entry:
        raise StoreError("Esse anime não está mais na lista.", 404)
    anime = get_anime_row(conn, entry["anime_id"])
    now = now_iso()
    new, flags = compute_update(dict(entry), anime["episodes"] if anime else None, patch, now)
    changed = any(new[k] != entry[k] for k in new)
    if not changed:
        return flags
    conn.execute(
        """UPDATE entries SET status = ?, progress = ?, rating = ?, started_at = ?, completed_at = ?,
                              updated_at = ?
           WHERE id = ?""",
        (new["status"], new["progress"], new["rating"], new["started_at"], new["completed_at"], now, entry["id"]),
    )
    aid = entry["anime_id"]
    if new["progress"] != entry["progress"]:
        log_event(conn, aid, "progress", {"from": entry["progress"], "to": new["progress"]}, profile_id=profile_id)
    if new["status"] != entry["status"]:
        log_event(conn, aid, "status", {"from": entry["status"], "to": new["status"]}, profile_id=profile_id)
    if new["rating"] != entry["rating"]:
        log_event(conn, aid, "rating", {"from": _rating_to_api(entry["rating"]), "to": _rating_to_api(new["rating"])},
                  profile_id=profile_id)
    return flags


def delete_entry(conn: sqlite3.Connection, entry_id: int, profile_id: int = config.DEFAULT_PROFILE_ID
                 ) -> Dict[str, Any]:
    entry = get_entry_row(conn, entry_id, profile_id)
    if not entry:
        raise StoreError("Esse anime não está mais na lista.", 404)
    snapshot = entry_to_api(entry, get_anime_row(conn, entry["anime_id"]))
    conn.execute("DELETE FROM entries WHERE id = ?", (entry["id"],))
    log_event(conn, entry["anime_id"], "removed", {"status": entry["status"]}, profile_id=profile_id)
    return snapshot


def list_events(conn: sqlite3.Connection, anime_id: int, profile_id: int = config.DEFAULT_PROFILE_ID,
                limit: int = 40) -> List[Dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM events WHERE profile_id = ? AND anime_id = ? ORDER BY id DESC LIMIT ?",
        (profile_id, int(anime_id), int(limit)),
    ).fetchall()
    return [
        {"id": r["id"], "kind": r["kind"], "data": _loads(r["data"], None), "createdAt": r["created_at"]}
        for r in rows
    ]


# --------------------------------------------------------------------------
# Sincronização: o que precisa ser buscado no AniList
# --------------------------------------------------------------------------

def pending_seed_rows(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    rows = conn.execute("SELECT * FROM anime WHERE seed_query IS NOT NULL ORDER BY id").fetchall()
    return [dict(r) for r in rows]


def stale_anime_ids(conn: sqlite3.Connection, force: bool = False) -> List[int]:
    finished_cutoff = iso_ago(days=config.REFRESH_FINISHED_DAYS)
    releasing_cutoff = iso_ago(hours=config.REFRESH_RELEASING_HOURS)
    rows = conn.execute(
        """SELECT a.id, a.status, a.fetched_at FROM anime a
           WHERE a.id > 0 AND a.seed_query IS NULL
             AND a.id IN (SELECT anime_id FROM entries)""",
    ).fetchall()
    ids = []
    for r in rows:
        fetched = r["fetched_at"]
        if force or not fetched:
            ids.append(r["id"])
        elif r["status"] in ("RELEASING", "NOT_YET_RELEASED") and fetched < releasing_cutoff:
            ids.append(r["id"])
        elif fetched < finished_cutoff:
            ids.append(r["id"])
    return ids


def library_cover_targets(conn: sqlite3.Connection) -> List[Tuple[int, str]]:
    rows = conn.execute(
        """SELECT a.id, a.cover_url FROM anime a
           WHERE a.id > 0 AND a.cover_url IS NOT NULL
             AND a.id IN (SELECT anime_id FROM entries)""",
    ).fetchall()
    return [(r["id"], r["cover_url"]) for r in rows]


# --------------------------------------------------------------------------
# Backup: exportar e importar
# --------------------------------------------------------------------------

def export_all(conn: sqlite3.Connection) -> Dict[str, Any]:
    anime_rows = [dict(r) for r in conn.execute("SELECT * FROM anime WHERE id IN (SELECT anime_id FROM entries)")]
    for a in anime_rows:
        for col in JSON_COLUMNS:
            a[col] = _loads(a.get(col), None)
        a.pop("seed_hints", None)
    titles = {a["id"]: a.get("title_romaji") or a.get("title_english") for a in anime_rows}
    entries = []
    for r in conn.execute("SELECT * FROM entries ORDER BY id"):
        e = dict(r)
        entries.append({
            "profile_id": e["profile_id"],
            "anime_id": e["anime_id"],
            "title": titles.get(e["anime_id"]),
            "status": e["status"],
            "progress": e["progress"],
            "rating": _rating_to_api(e["rating"]),
            "created_at": e["created_at"],
            "updated_at": e["updated_at"],
            "started_at": e["started_at"],
            "completed_at": e["completed_at"],
        })
    events = [
        {"profile_id": r["profile_id"], "anime_id": r["anime_id"], "kind": r["kind"],
         "data": _loads(r["data"], None), "created_at": r["created_at"]}
        for r in conn.execute("SELECT * FROM events ORDER BY id")
    ]
    profiles = [dict(r) for r in conn.execute("SELECT * FROM profiles ORDER BY id")]
    return {
        "app": config.APP_NAME,
        "version": config.APP_VERSION,
        "schema": SCHEMA_VERSION,
        "exportedAt": now_iso(),
        "profiles": profiles,
        "entries": entries,
        "events": events,
        "anime": anime_rows,
    }


def import_all(conn: sqlite3.Connection, payload: Dict[str, Any]) -> Dict[str, int]:
    """Junta um backup com a lista atual (não apaga nada).

    Se o mesmo anime existir nos dois, fica a versão alterada mais recentemente.
    """
    if not isinstance(payload, dict) or not isinstance(payload.get("entries"), list):
        raise StoreError("Arquivo de backup inválido.")
    counts = {"added": 0, "updated": 0, "skipped": 0, "anime": 0, "events": 0}

    for p in payload.get("profiles") or []:
        if isinstance(p, dict) and isinstance(p.get("id"), int) and p.get("name"):
            conn.execute("INSERT OR IGNORE INTO profiles (id, name, created_at) VALUES (?, ?, ?)",
                         (p["id"], str(p["name"])[:60], p.get("created_at") or now_iso()))

    for a in payload.get("anime") or []:
        if not isinstance(a, dict) or not isinstance(a.get("id"), int):
            continue
        existing = get_anime_row(conn, a["id"])
        if existing and (existing["fetched_at"] or "") >= (a.get("fetched_at") or ""):
            continue
        data = {k: a.get(k) for k in ANIME_COLUMNS if k in a}
        data["id"] = a["id"]
        upsert_anime(conn, data, mark_fetched=False)
        conn.execute("UPDATE anime SET fetched_at = ?, relations_fetched_at = ?, seed_query = ? WHERE id = ?",
                     (a.get("fetched_at"), a.get("relations_fetched_at"), a.get("seed_query"), a["id"]))
        counts["anime"] += 1

    known_profiles = {r["id"] for r in conn.execute("SELECT id FROM profiles")}
    for e in payload["entries"]:
        try:
            anime_id = int(e["anime_id"])
            status = e["status"]
            profile_id = int(e.get("profile_id") or config.DEFAULT_PROFILE_ID)
        except (KeyError, TypeError, ValueError):
            counts["skipped"] += 1
            continue
        if status not in STATUSES or profile_id not in known_profiles or not get_anime_row(conn, anime_id):
            counts["skipped"] += 1
            continue
        try:
            rating = parse_rating(e.get("rating"))
        except StoreError:
            rating = None
        progress = max(0, int(e.get("progress") or 0))
        updated = e.get("updated_at") or now_iso()
        current = get_entry_by_anime(conn, anime_id, profile_id)
        if current:
            if (current["updated_at"] or "") >= updated:
                counts["skipped"] += 1
                continue
            conn.execute(
                """UPDATE entries SET status = ?, progress = ?, rating = ?, updated_at = ?, started_at = ?,
                                      completed_at = ? WHERE id = ?""",
                (status, progress, rating, updated, e.get("started_at"), e.get("completed_at"), current["id"]),
            )
            counts["updated"] += 1
        else:
            conn.execute(
                """INSERT INTO entries (profile_id, anime_id, status, progress, rating, created_at, updated_at,
                                        started_at, completed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (profile_id, anime_id, status, progress, rating, e.get("created_at") or updated, updated,
                 e.get("started_at"), e.get("completed_at")),
            )
            counts["added"] += 1

    existing_events = {
        (r["profile_id"], r["anime_id"], r["kind"], r["created_at"], r["data"])
        for r in conn.execute("SELECT profile_id, anime_id, kind, created_at, data FROM events")
    }
    for ev in payload.get("events") or []:
        try:
            key_data = json.dumps(ev.get("data"), ensure_ascii=False) if ev.get("data") else None
            key = (int(ev.get("profile_id") or 1), int(ev["anime_id"]), str(ev["kind"]), str(ev["created_at"]),
                   key_data)
        except (KeyError, TypeError, ValueError):
            continue
        if key in existing_events or not get_anime_row(conn, key[1]):
            continue
        conn.execute("INSERT INTO events (profile_id, anime_id, kind, data, created_at) VALUES (?, ?, ?, ?, ?)",
                     (key[0], key[1], key[2], key[4], key[3]))
        existing_events.add(key)
        counts["events"] += 1
    return counts
