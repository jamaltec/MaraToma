"""Banco de dados (SQLite) e regras da lista do Maratoma.

- anime:    cópia local dos dados do AniList (título, capa, episódios, temporada...)
            e também das temporadas de SÉRIES (TMDB): media_type = 'tv', uma linha por temporada
- entries:  a sua lista (status, progresso, nota), uma linha por anime
- watches:  cada episódio que você marcou como visto (é o Diário quando tem data)
- episodes: títulos e datas de cada episódio (cache do Kitsu/MyAnimeList)
- events:   histórico (adicionou, assistiu ep X, deu nota...)
- profiles: já pronta para a versão com várias pessoas
- meta:     controle interno (se os dados iniciais já entraram)

Progresso = quantidade de episódios marcados (watches ativos).
"""
from __future__ import annotations

import json
import re
import shutil
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

import config
import genres

SCHEMA_VERSION = 5

STATUSES = ("watching", "planning", "completed", "paused", "dropped")

ANIME_COLUMNS = (
    "id_mal", "title_romaji", "title_english", "title_native", "synonyms",
    "format", "status", "episodes", "duration", "season", "season_year",
    "start_date", "end_date", "genres", "studios", "average_score",
    "description", "cover_url", "cover_color", "banner_url", "site_url",
    "next_airing", "relations", "media_type", "show_id", "imdb_id",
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

# Versão 2: episódios, Diário e temporadas.
SCHEMA_V2_SQL = """
ALTER TABLE anime ADD COLUMN season_number INTEGER;          -- T1, T2... (NULL = extra ou ainda não calculado)
ALTER TABLE anime ADD COLUMN franchise_checked_at TEXT;
ALTER TABLE anime ADD COLUMN episodes_fetched_at TEXT;
ALTER TABLE anime ADD COLUMN episodes_source TEXT;

CREATE TABLE IF NOT EXISTS episodes (
  anime_id       INTEGER NOT NULL REFERENCES anime(id) ON UPDATE CASCADE ON DELETE CASCADE,
  number         INTEGER NOT NULL,
  title          TEXT,
  title_japanese TEXT,
  aired          TEXT,
  filler         INTEGER NOT NULL DEFAULT 0,
  recap          INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (anime_id, number)
);

CREATE TABLE IF NOT EXISTS watches (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  profile_id INTEGER NOT NULL DEFAULT 1,
  anime_id   INTEGER NOT NULL REFERENCES anime(id) ON UPDATE CASCADE,
  episode    INTEGER NOT NULL CHECK (episode >= 1),
  watched_on TEXT,                               -- AAAA-MM-DD; NULL = visto sem data (fora do Diário)
  rating     INTEGER CHECK (rating IS NULL OR rating BETWEEN 1 AND 10),
  active     INTEGER NOT NULL DEFAULT 1,         -- 0 = só histórico (ex.: voltou para a fila)
  created_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_watches_active ON watches(profile_id, anime_id, episode) WHERE active = 1;
CREATE INDEX IF NOT EXISTS idx_watches_anime ON watches(profile_id, anime_id);
CREATE INDEX IF NOT EXISTS idx_watches_diary ON watches(profile_id, watched_on);
"""

# Versão 3: séries (TMDB). Cada temporada é uma linha de "anime" com media_type = 'tv'.
SCHEMA_V3_SQL = """
ALTER TABLE anime ADD COLUMN media_type TEXT NOT NULL DEFAULT 'anime';  -- 'anime' | 'tv'
ALTER TABLE anime ADD COLUMN show_id INTEGER;                         -- série no TMDB
ALTER TABLE anime ADD COLUMN imdb_id TEXT;                            -- para a nota do IMDb (futuro)

CREATE INDEX IF NOT EXISTS idx_anime_show ON anime(show_id);

-- O que já veio de outro app (ex.: Serializd), para importar de novo sem duplicar.
CREATE TABLE IF NOT EXISTS imports (
  source     TEXT NOT NULL,
  ext_id     TEXT NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY (source, ext_id)
);
"""

# Versão 4: comentário rápido do episódio (de "ABSOLUTE CINEMA" a "Perdi meu tempo").
SCHEMA_V4_SQL = """
ALTER TABLE watches ADD COLUMN reaction TEXT;  -- uma das chaves de REACTIONS; NULL = sem comentário
"""

# Versão 5: avaliações pendentes que chegam do Jellyfin (ver server/jellyfin.py).
SCHEMA_V5_SQL = """
CREATE TABLE IF NOT EXISTS jellyfin_pending (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  profile_id    INTEGER NOT NULL DEFAULT 1,
  item_id       TEXT,                    -- ID do item no Jellyfin (evita duplicar)
  kind          TEXT NOT NULL,           -- 'episode' | 'movie'
  series_name   TEXT,
  item_name     TEXT,
  season        INTEGER,                 -- como o Jellyfin numera
  episode       INTEGER,
  anime_id      INTEGER,                 -- palpite do Maratoma (NULL = não achou na lista)
  anime_episode INTEGER,                 -- número do episódio nessa temporada do Maratoma
  sure          INTEGER NOT NULL DEFAULT 0,
  watched_on    TEXT NOT NULL,           -- dia em que terminou (AAAA-MM-DD)
  status        TEXT NOT NULL DEFAULT 'pending',  -- pending | done | dismissed
  watch_id      INTEGER,
  created_at    TEXT NOT NULL,
  resolved_at   TEXT,
  CHECK (status IN ('pending','done','dismissed'))
);
CREATE INDEX IF NOT EXISTS idx_jellyfin_pending ON jellyfin_pending(profile_id, status, id);
"""

# Comentários rápidos, do melhor para o pior. Os rótulos ficam no front (web/js/util.js).
REACTIONS = ("cinema", "valeu", "cumpriu", "desejar", "perdi")

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_UNSET = object()


class StoreError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


# --------------------------------------------------------------------------
# Datas
# --------------------------------------------------------------------------

def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def iso_ago(**kwargs) -> str:
    return (datetime.now(timezone.utc) - timedelta(**kwargs)).strftime("%Y-%m-%dT%H:%M:%SZ")


def today_local() -> str:
    return date.today().isoformat()


def parse_watched_on(value: Any) -> Optional[str]:
    """Data em que assistiu: 'AAAA-MM-DD' ou None (sem data)."""
    if value is None or value == "":
        return None
    if not isinstance(value, str) or not _DATE_RE.match(value):
        raise StoreError("Data inválida.")
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise StoreError("Data inválida.")
    if parsed > date.today() + timedelta(days=1):
        raise StoreError("A data não pode ser no futuro.")
    if parsed.year < 1950:
        raise StoreError("Data inválida.")
    return value


# --------------------------------------------------------------------------
# Conexão, criação e migração do banco
# --------------------------------------------------------------------------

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


def _adopt_legacy_db() -> bool:
    """O app se chamava Maratona: se só existe o maratona.db, ele passa a ser o maratoma.db."""
    new = config.db_path()
    old = config.DATA_DIR / config.LEGACY_DB_NAME
    if new.exists() or not old.exists():
        return False
    # Arquivos auxiliares do SQLite (diário de transação) vão junto, se existirem.
    for suffix in ("-journal", "-wal", "-shm"):
        side = old.with_name(old.name + suffix)
        if side.exists():
            side.replace(new.with_name(new.name + suffix))
    old.replace(new)
    return True


def _backup_before_migration() -> Optional[str]:
    """Antes de atualizar um banco antigo, guarda uma cópia em data/backups."""
    path = config.db_path()
    if not path.exists():
        return None
    try:
        conn = sqlite3.connect(str(path))
        try:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    if version == 0 or version >= SCHEMA_VERSION:
        return None
    folder = config.DATA_DIR / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"maratoma-v{version}-{datetime.now().strftime('%Y%m%d-%H%M%S')}.db"
    shutil.copy2(str(path), str(target))
    return str(target)


def backup_now(label: str) -> Optional[str]:
    """Cópia do banco em data/backups antes de uma mudança grande (ex.: importar o Diário)."""
    path = config.db_path()
    if not path.exists():
        return None
    folder = config.DATA_DIR / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    base = f"maratoma-{label}-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    target = folder / f"{base}.db"
    n = 2
    while target.exists():  # duas cópias no mesmo segundo: nunca sobrescreve a primeira
        target = folder / f"{base}-{n}.db"
        n += 1
    src = sqlite3.connect(str(path))
    dst = sqlite3.connect(str(target))
    try:
        src.backup(dst)  # seguro mesmo com o app usando o banco
    finally:
        dst.close()
        src.close()
    return str(target)


def daily_backup(now: Optional[datetime] = None) -> Optional[str]:
    """Uma cópia por dia em data/backups (maratoma-diario-*.db), guardando as últimas BACKUP_KEEP.

    Chamada de hora em hora pelo servidor; só copia se a última cópia diária tem mais de um dia.
    """
    folder = config.DATA_DIR / "backups"
    if not config.db_path().exists():
        return None
    now = now or datetime.now()
    copies = sorted(folder.glob("maratoma-diario-*.db")) if folder.exists() else []
    made = None
    if not copies or now.timestamp() - copies[-1].stat().st_mtime >= config.BACKUP_EVERY_HOURS * 3600:
        made = backup_now("diario")
        copies = sorted(folder.glob("maratoma-diario-*.db"))
    for old in copies[: max(0, len(copies) - config.BACKUP_KEEP)]:
        try:
            old.unlink()
        except OSError:
            pass
    return made


def init_db(seed: bool = True) -> Dict[str, Any]:
    """Cria/atualiza o banco. Na primeira vez, coloca os dados iniciais."""
    config.covers_dir().mkdir(parents=True, exist_ok=True)
    _adopt_legacy_db()
    backup = _backup_before_migration()
    seeded_now = False
    with db() as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version < 1:
            conn.executescript(SCHEMA_SQL)
            conn.execute("PRAGMA user_version = 1")
        if version < 2:
            conn.executescript(SCHEMA_V2_SQL)
            backfill_watches(conn)
            conn.execute("PRAGMA user_version = 2")
        if version < 3:
            conn.executescript(SCHEMA_V3_SQL)
            conn.execute("PRAGMA user_version = 3")
        if version < 4:
            conn.executescript(SCHEMA_V4_SQL)
            conn.execute("PRAGMA user_version = 4")
        if version < 5:
            conn.executescript(SCHEMA_V5_SQL)
            conn.execute("PRAGMA user_version = 5")
        conn.execute(
            "INSERT OR IGNORE INTO profiles (id, name, created_at) VALUES (?, ?, ?)",
            (config.DEFAULT_PROFILE_ID, "Eu", now_iso()),
        )
        already = conn.execute("SELECT value FROM meta WHERE key = 'seeded'").fetchone()
        if seed and not already:
            from seed_data import SEED
            insert_seed(conn, SEED)
            backfill_watches(conn)
            seeded_now = True
        if not already:
            conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('seeded', ?)", (now_iso(),))
    return {"seeded": seeded_now, "backup": backup}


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


def backfill_watches(conn: sqlite3.Connection) -> int:
    """Garante que cada entrada tenha episódios marcados (sem data) até o progresso dela.

    Usado na migração da versão 1 (que só guardava o número) e ao importar backups antigos.
    """
    added = 0
    rows = conn.execute("SELECT profile_id, anime_id, progress, updated_at FROM entries WHERE progress > 0").fetchall()
    for e in rows:
        active = {r[0] for r in conn.execute(
            "SELECT episode FROM watches WHERE profile_id = ? AND anime_id = ? AND active = 1",
            (e["profile_id"], e["anime_id"]),
        )}
        missing = e["progress"] - len(active)
        if missing <= 0:
            continue
        for n in _next_unwatched(active, None, missing):
            conn.execute(
                "INSERT INTO watches (profile_id, anime_id, episode, watched_on, rating, active, created_at) "
                "VALUES (?, ?, ?, NULL, NULL, 1, ?)",
                (e["profile_id"], e["anime_id"], n, e["updated_at"] or now_iso()),
            )
            added += 1
    return added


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
        conn.execute("UPDATE anime SET id = ? WHERE id = ?", (new_id, old_id))  # cascata nas outras tabelas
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
    for w in conn.execute("SELECT * FROM watches WHERE anime_id = ?", (old_id,)).fetchall():
        clash = w["active"] and conn.execute(
            "SELECT 1 FROM watches WHERE profile_id = ? AND anime_id = ? AND episode = ? AND active = 1",
            (w["profile_id"], new_id, w["episode"]),
        ).fetchone()
        if clash:
            conn.execute("UPDATE watches SET anime_id = ?, active = 0 WHERE id = ?", (new_id, w["id"]))
        else:
            conn.execute("UPDATE watches SET anime_id = ? WHERE id = ?", (new_id, w["id"]))
    conn.execute("UPDATE events SET anime_id = ? WHERE anime_id = ?", (new_id, old_id))
    conn.execute("DELETE FROM episodes WHERE anime_id = ?", (old_id,))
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
    media_type = a.get("media_type") or "anime"
    out = {
        "id": anime_id,
        "mediaType": media_type,
        "showId": a.get("show_id"),
        "imdbId": a.get("imdb_id"),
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
        "seasonNumber": a.get("season_number"),
        "startDate": a.get("start_date"),
        "endDate": a.get("end_date"),
        "genres": genres.pt(_loads(a.get("genres"), [])),
        "studios": _loads(a.get("studios"), []),
        "averageScore": a.get("average_score"),
        "cover": {
            "url": a.get("cover_url"),
            "color": a.get("cover_color"),
            "local": f"/covers/{anime_id}" if anime_id > 0 and a.get("cover_url") else None,
        },
        "banner": a.get("banner_url"),
        "siteUrl": a.get("site_url") or (
            f"https://anilist.co/anime/{anime_id}" if anime_id > 0 and media_type == "anime" else None),
        "nextAiring": _loads(a.get("next_airing"), None),
        "fetched": bool(a.get("fetched_at")),
        "pendingSync": bool(a.get("seed_query")),
    }
    if detail:
        out["description"] = a.get("description") or ""
        out["relations"] = _loads(a.get("relations"), None)
    return out


def save_franchise(conn: sqlite3.Connection, season_ids: List[int], member_ids: Iterable[int]) -> None:
    """Grava o número da temporada (T1, T2...) de cada anime da franquia."""
    stamp = now_iso()
    numbers = {aid: i + 1 for i, aid in enumerate(season_ids)}
    for aid in set(member_ids) | set(season_ids):
        conn.execute(
            "UPDATE anime SET season_number = ?, franchise_checked_at = ? WHERE id = ?",
            (numbers.get(aid), stamp, int(aid)),
        )


# --------------------------------------------------------------------------
# Séries (TMDB): uma linha de "anime" por temporada
# --------------------------------------------------------------------------

def save_tv_show(conn: sqlite3.Connection, bundle: Dict[str, Any]) -> List[int]:
    """Grava todas as temporadas de uma série (dados de tmdb.normalize_show) e os episódios."""
    stamp = now_iso()
    ids = []
    for season in bundle.get("seasons") or []:
        data = {k: v for k, v in season.items() if k in ANIME_COLUMNS or k == "id"}
        upsert_anime(conn, data, mark_fetched=True)
        conn.execute(
            "UPDATE anime SET season_number = ?, franchise_checked_at = ? WHERE id = ?",
            (season.get("season_number"), stamp, int(season["id"])),
        )
        replace_episodes(conn, season["id"], season.get("episodes_list") or [], "TMDB")
        ids.append(int(season["id"]))
    return ids


def tv_season_rows(conn: sqlite3.Connection, show_id: int) -> List[sqlite3.Row]:
    """Temporadas de uma série: T1, T2... e por último os especiais (season_number NULL)."""
    return conn.execute(
        """SELECT * FROM anime WHERE media_type = 'tv' AND show_id = ?
           ORDER BY season_number IS NULL, season_number, id""",
        (int(show_id),),
    ).fetchall()


def show_status_map(conn: sqlite3.Connection, show_ids: Iterable[int],
                    profile_id: int = config.DEFAULT_PROFILE_ID) -> Dict[int, Dict[str, Any]]:
    """Para a busca de séries: em que pé você está em cada série (a temporada mais 'viva')."""
    ids = [int(i) for i in show_ids if i is not None]
    if not ids:
        return {}
    placeholders = ",".join("?" for _ in ids)
    rows = conn.execute(
        f"""SELECT a.show_id, a.season_number, e.id, e.anime_id, e.status, e.progress
            FROM entries e JOIN anime a ON a.id = e.anime_id
            WHERE e.profile_id = ? AND a.media_type = 'tv' AND a.show_id IN ({placeholders})""",
        [profile_id] + ids,
    ).fetchall()
    rank = {"watching": 0, "paused": 1, "planning": 2, "completed": 3, "dropped": 4}
    best: Dict[int, Any] = {}
    for r in rows:
        key = (rank.get(r["status"], 9), -(r["season_number"] or 0))
        if r["show_id"] not in best or key < best[r["show_id"]][0]:
            best[r["show_id"]] = (key, r)
    return {
        sid: {"id": r["id"], "animeId": r["anime_id"], "status": r["status"], "progress": r["progress"],
              "seasonNumber": r["season_number"]}
        for sid, (_, r) in best.items()
    }


def get_meta(conn: sqlite3.Connection, key: str) -> Optional[str]:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def set_meta(conn: sqlite3.Connection, key: str, value: Optional[str]) -> None:
    if value is None:
        conn.execute("DELETE FROM meta WHERE key = ?", (key,))
    else:
        conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, value))


# --------------------------------------------------------------------------
# Episódios (títulos e datas, cache)
# --------------------------------------------------------------------------

def replace_episodes(conn: sqlite3.Connection, anime_id: int, items: List[Dict[str, Any]],
                     source: Optional[str]) -> None:
    conn.execute("DELETE FROM episodes WHERE anime_id = ?", (int(anime_id),))
    seen = set()
    for ep in items:
        n = ep.get("number")
        if not isinstance(n, int) or n < 1 or n in seen:
            continue
        seen.add(n)
        conn.execute(
            "INSERT INTO episodes (anime_id, number, title, title_japanese, aired, filler, recap) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (int(anime_id), n, ep.get("title"), ep.get("title_japanese"), ep.get("aired"),
             1 if ep.get("filler") else 0, 1 if ep.get("recap") else 0),
        )
    conn.execute("UPDATE anime SET episodes_fetched_at = ?, episodes_source = ? WHERE id = ?",
                 (now_iso(), source, int(anime_id)))


def get_episode_rows(conn: sqlite3.Connection, anime_id: int) -> List[sqlite3.Row]:
    return conn.execute("SELECT * FROM episodes WHERE anime_id = ? ORDER BY number", (int(anime_id),)).fetchall()


# --------------------------------------------------------------------------
# Registro de mudanças (para o "Desfazer")
# --------------------------------------------------------------------------

class Change:
    """Anota tudo o que uma ação mudou, para poder desfazer com precisão."""

    def __init__(self, anime_id: int, entry_before: Optional[sqlite3.Row],
                 profile_id: int = config.DEFAULT_PROFILE_ID):
        self.anime_id = int(anime_id)
        self.profile_id = profile_id
        self.entry_before = dict(entry_before) if entry_before else None
        self.added: List[int] = []
        self.removed: List[Dict[str, Any]] = []
        self.archived: List[int] = []
        self.events: List[int] = []

    def token(self) -> Dict[str, Any]:
        return {
            "v": 1,
            "animeId": self.anime_id,
            "profileId": self.profile_id,
            "entryBefore": self.entry_before,
            "added": self.added,
            "removed": self.removed,
            "archived": self.archived,
            "events": self.events,
        }


def log_event(conn: sqlite3.Connection, anime_id: int, kind: str, data: Optional[Dict[str, Any]] = None,
              *, created_at: Optional[str] = None, profile_id: int = config.DEFAULT_PROFILE_ID,
              change: Optional[Change] = None) -> int:
    cur = conn.execute(
        "INSERT INTO events (profile_id, anime_id, kind, data, created_at) VALUES (?, ?, ?, ?, ?)",
        (profile_id, int(anime_id), kind, json.dumps(data, ensure_ascii=False) if data else None,
         created_at or now_iso()),
    )
    if change is not None:
        change.events.append(int(cur.lastrowid))
    return int(cur.lastrowid)


# --------------------------------------------------------------------------
# Episódios vistos (watches)
# --------------------------------------------------------------------------

def _active_watches(conn: sqlite3.Connection, anime_id: int, profile_id: int) -> List[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM watches WHERE profile_id = ? AND anime_id = ? AND active = 1 ORDER BY episode",
        (profile_id, int(anime_id)),
    ).fetchall()


def _count_active(conn: sqlite3.Connection, anime_id: int, profile_id: int) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM watches WHERE profile_id = ? AND anime_id = ? AND active = 1",
        (profile_id, int(anime_id)),
    ).fetchone()[0]


def _finished_stamp(conn: sqlite3.Connection, anime_id: int, profile_id: int) -> Optional[str]:
    """Quando terminou: a data do último episódio com data. Tudo sem data = None (vai para o fim de Assistidos)."""
    day = conn.execute(
        "SELECT MAX(watched_on) FROM watches WHERE profile_id = ? AND anime_id = ? AND active = 1",
        (profile_id, int(anime_id)),
    ).fetchone()[0]
    if not day:
        return None
    return now_iso() if day >= today_local() else _import_stamp(day)


def _next_unwatched(active: Iterable[int], total: Optional[int], count: int) -> List[int]:
    """Os `count` menores episódios ainda não vistos."""
    taken = set(active)
    out: List[int] = []
    n = 1
    while len(out) < count:
        if total and n > total:
            break
        if n not in taken:
            out.append(n)
        n += 1
    return out


def _insert_watches(conn: sqlite3.Connection, anime_id: int, numbers: Iterable[int], watched_on: Optional[str],
                    change: Change, profile_id: int, rating: Optional[int] = None,
                    reaction: Optional[str] = None) -> None:
    stamp = now_iso()
    for n in numbers:
        cur = conn.execute(
            "INSERT INTO watches (profile_id, anime_id, episode, watched_on, rating, reaction, active, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 1, ?)",
            (profile_id, int(anime_id), int(n), watched_on, rating, reaction, stamp),
        )
        change.added.append(int(cur.lastrowid))


def _delete_watches(conn: sqlite3.Connection, rows: Iterable[sqlite3.Row], change: Change) -> None:
    for r in rows:
        change.removed.append(dict(r))
        conn.execute("DELETE FROM watches WHERE id = ?", (r["id"],))


def _archive_watches(conn: sqlite3.Connection, rows: Iterable[sqlite3.Row], change: Change) -> None:
    """Tira os episódios da contagem. Os que têm data continuam no Diário; os sem data somem."""
    for r in rows:
        if r["watched_on"]:
            conn.execute("UPDATE watches SET active = 0 WHERE id = ?", (r["id"],))
            change.archived.append(int(r["id"]))
        else:
            change.removed.append(dict(r))
            conn.execute("DELETE FROM watches WHERE id = ?", (r["id"],))


def watch_to_api(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "animeId": row["anime_id"],
        "episode": row["episode"],
        "watchedOn": row["watched_on"],
        "rating": _rating_to_api(row["rating"]),
        "reaction": row["reaction"],
        "active": bool(row["active"]),
        "createdAt": row["created_at"],
    }


def watches_for_anime(conn: sqlite3.Connection, anime_id: int,
                      profile_id: int = config.DEFAULT_PROFILE_ID) -> List[Dict[str, Any]]:
    return [watch_to_api(r) for r in _active_watches(conn, anime_id, profile_id)]


def get_watch_row(conn: sqlite3.Connection, watch_id: int, profile_id: int = config.DEFAULT_PROFILE_ID):
    return conn.execute("SELECT * FROM watches WHERE id = ? AND profile_id = ?", (int(watch_id), profile_id)).fetchone()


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


def get_entry_api_by_anime(conn: sqlite3.Connection, anime_id: int, profile_id: int = config.DEFAULT_PROFILE_ID):
    entry = get_entry_by_anime(conn, anime_id, profile_id)
    return entry_to_api(entry, get_anime_row(conn, anime_id)) if entry else None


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


def parse_reaction(value: Any) -> Optional[str]:
    """Comentário rápido do episódio: uma das chaves de REACTIONS, ou vazio/None para tirar."""
    if value is None or value == "":
        return None
    if value not in REACTIONS:
        raise StoreError("Comentário inválido.")
    return str(value)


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


def _int(value: Any, message: str = "Episódio inválido.") -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        raise StoreError(message)


def create_entry(conn: sqlite3.Connection, anime_id: int, status: str, *, progress: Optional[int] = None,
                 rating: Any = None, profile_id: int = config.DEFAULT_PROFILE_ID,
                 change: Optional[Change] = None, watched_on: Optional[str] = None) -> int:
    """Põe um anime na lista. "Já assisti" marca todos os episódios sem data (fora do Diário)."""
    if status not in STATUSES:
        raise StoreError("Status inválido.")
    anime = get_anime_row(conn, anime_id)
    if not anime:
        raise StoreError("Anime não encontrado.", 404)
    if get_entry_by_anime(conn, anime_id, profile_id):
        raise StoreError("Esse anime já está na sua lista.", 409)
    change = change or Change(anime_id, None, profile_id)
    episodes = anime["episodes"]
    rows = _active_watches(conn, anime_id, profile_id)
    active = {r["episode"] for r in rows}
    if status == "planning":
        _archive_watches(conn, rows, change)
    elif status == "completed" and episodes:
        _insert_watches(conn, anime_id, _next_unwatched(active, episodes, episodes - len(active)),
                        watched_on, change, profile_id)
    elif progress is not None:
        target = max(0, _int(progress))
        if episodes:
            target = min(target, episodes)
        if target > len(rows):
            _insert_watches(conn, anime_id, _next_unwatched(active, episodes, target - len(rows)),
                            watched_on, change, profile_id)
    count = _count_active(conn, anime_id, profile_id)
    now = now_iso()
    cur = conn.execute(
        """INSERT INTO entries (profile_id, anime_id, status, progress, rating, created_at, updated_at,
                                started_at, completed_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            profile_id, int(anime_id), status, count, parse_rating(rating), now, now,
            now if status == "watching" else None,
            _finished_stamp(conn, anime_id, profile_id) if status == "completed" else None,
        ),
    )
    log_event(conn, anime_id, "added", {"status": status}, profile_id=profile_id, change=change)
    return int(cur.lastrowid)


def update_entry(conn: sqlite3.Connection, entry_id: int, patch: Dict[str, Any],
                 profile_id: int = config.DEFAULT_PROFILE_ID, *, change: Optional[Change] = None,
                 sync_only: bool = False) -> Dict[str, bool]:
    """Muda status/progresso/nota e ajusta os episódios marcados.

    - progressDelta > 0: marca os próximos episódios não vistos (com a data de hoje ou watchedOn)
    - progressDelta < 0: desmarca os últimos que você marcou
    - progress = N:      deixa N episódios marcados (os mais baixos)
    - status Assistido:  marca os que faltam;  status Na fila: tira todos da contagem
    - sync_only:         só recalcula o progresso a partir dos episódios marcados
    """
    entry = get_entry_row(conn, entry_id, profile_id)
    if not entry:
        raise StoreError("Esse anime não está mais na lista.", 404)
    aid = entry["anime_id"]
    anime = get_anime_row(conn, aid)
    total = anime["episodes"] if anime else None
    if change is None:
        change = Change(aid, entry, profile_id)
    watched_on = parse_watched_on(patch["watchedOn"]) if "watchedOn" in patch else today_local()
    explicit_status = patch.get("status") is not None
    if explicit_status and patch["status"] not in STATUSES:
        raise StoreError("Status inválido.")

    rows = _active_watches(conn, aid, profile_id)
    active = {r["episode"] for r in rows}
    touched = sync_only
    if not sync_only:
        if patch.get("progressDelta") is not None:
            d = _int(patch["progressDelta"])
            if d > 0:
                _insert_watches(conn, aid, _next_unwatched(active, total, d), watched_on, change, profile_id)
            elif d < 0:
                latest = sorted(rows, key=lambda r: r["id"], reverse=True)[: -d]
                _delete_watches(conn, latest, change)
            touched = True
        elif patch.get("progress") is not None:
            target = max(0, _int(patch["progress"]))
            if total:
                target = min(target, total)
            if target > len(rows):
                _insert_watches(conn, aid, _next_unwatched(active, total, target - len(rows)),
                                watched_on, change, profile_id)
            elif target < len(rows):
                highest = sorted(rows, key=lambda r: r["episode"], reverse=True)[: len(rows) - target]
                _delete_watches(conn, highest, change)
            touched = True
        elif explicit_status and patch["status"] != entry["status"]:
            if patch["status"] == "completed" and total:
                _insert_watches(conn, aid, _next_unwatched(active, total, total - len(rows)),
                                watched_on, change, profile_id)
                touched = True
            elif patch["status"] == "planning":
                _archive_watches(conn, rows, change)
                touched = True

    cpatch: Dict[str, Any] = {}
    if touched or explicit_status:
        cpatch["progress"] = _count_active(conn, aid, profile_id)
    if explicit_status:
        cpatch["status"] = patch["status"]
    if "rating" in patch:
        cpatch["rating"] = patch["rating"]
    now = now_iso()
    new, flags = compute_update(dict(entry), total, cpatch, now)
    if flags.get("completed"):
        new["completed_at"] = _finished_stamp(conn, aid, profile_id)
    if not any(new[k] != entry[k] for k in new):
        return flags
    conn.execute(
        """UPDATE entries SET status = ?, progress = ?, rating = ?, started_at = ?, completed_at = ?,
                              updated_at = ?
           WHERE id = ?""",
        (new["status"], new["progress"], new["rating"], new["started_at"], new["completed_at"], now, entry["id"]),
    )
    if new["progress"] != entry["progress"]:
        log_event(conn, aid, "progress", {"from": entry["progress"], "to": new["progress"]},
                  profile_id=profile_id, change=change)
    if new["status"] != entry["status"]:
        log_event(conn, aid, "status", {"from": entry["status"], "to": new["status"]},
                  profile_id=profile_id, change=change)
    if new["rating"] != entry["rating"]:
        log_event(conn, aid, "rating", {"from": _rating_to_api(entry["rating"]), "to": _rating_to_api(new["rating"])},
                  profile_id=profile_id, change=change)
    return flags


def delete_entry(conn: sqlite3.Connection, entry_id: int, profile_id: int = config.DEFAULT_PROFILE_ID,
                 *, change: Optional[Change] = None) -> Dict[str, Any]:
    """Tira da lista. Episódios com data continuam no Diário; os sem data são apagados."""
    entry = get_entry_row(conn, entry_id, profile_id)
    if not entry:
        raise StoreError("Esse anime não está mais na lista.", 404)
    change = change or Change(entry["anime_id"], entry, profile_id)
    snapshot = entry_to_api(entry, get_anime_row(conn, entry["anime_id"]))
    _archive_watches(conn, _active_watches(conn, entry["anime_id"], profile_id), change)
    conn.execute("DELETE FROM entries WHERE id = ?", (entry["id"],))
    log_event(conn, entry["anime_id"], "removed", {"status": entry["status"]}, profile_id=profile_id, change=change)
    return snapshot


def mark_episodes(conn: sqlite3.Connection, anime_id: int, numbers: Iterable[Any], watched_on: Optional[str],
                  *, rating: Any = None, reaction: Any = None, profile_id: int = config.DEFAULT_PROFILE_ID
                  ) -> Tuple[int, Dict[str, bool], Change]:
    """Marca episódios como vistos. Se o anime não estiver na lista, entra em Assistindo."""
    anime = get_anime_row(conn, anime_id)
    if not anime:
        raise StoreError("Anime não encontrado.", 404)
    total = anime["episodes"]
    try:
        nums = sorted({int(n) for n in numbers})
    except (TypeError, ValueError):
        raise StoreError("Episódio inválido.")
    if not nums or nums[0] < 1:
        raise StoreError("Episódio inválido.")
    if total and nums[-1] > total:
        raise StoreError(f"Esse anime tem {total} episódios.")
    watched_on = parse_watched_on(watched_on)
    rating_halves = parse_rating(rating)
    reaction = parse_reaction(reaction)
    entry = get_entry_by_anime(conn, anime_id, profile_id)
    change = Change(anime_id, entry, profile_id)
    flags: Dict[str, bool] = {}
    if not entry:
        entry_id = create_entry(conn, anime_id, "watching", profile_id=profile_id, change=change)
        flags["added"] = True
    else:
        entry_id = entry["id"]
    active = {r["episode"] for r in _active_watches(conn, anime_id, profile_id)}
    _insert_watches(conn, anime_id, [n for n in nums if n not in active], watched_on, change, profile_id,
                    rating_halves, reaction)
    flags.update(update_entry(conn, entry_id, {}, profile_id, change=change, sync_only=True))
    return entry_id, flags, change


def delete_watch(conn: sqlite3.Connection, watch_id: int, profile_id: int = config.DEFAULT_PROFILE_ID
                 ) -> Tuple[int, Dict[str, bool], Change]:
    """Desmarca um episódio (ou apaga um registro antigo do Diário)."""
    row = get_watch_row(conn, watch_id, profile_id)
    if not row:
        raise StoreError("Esse registro não existe mais.", 404)
    entry = get_entry_by_anime(conn, row["anime_id"], profile_id)
    change = Change(row["anime_id"], entry, profile_id)
    _delete_watches(conn, [row], change)
    flags: Dict[str, bool] = {}
    if entry and row["active"]:
        flags = update_entry(conn, entry["id"], {}, profile_id, change=change, sync_only=True)
    return row["anime_id"], flags, change


def edit_watch(conn: sqlite3.Connection, watch_id: int, patch: Dict[str, Any],
               profile_id: int = config.DEFAULT_PROFILE_ID) -> Dict[str, Any]:
    """Troca a data, a nota ou o comentário de um episódio visto."""
    row = get_watch_row(conn, watch_id, profile_id)
    if not row:
        raise StoreError("Esse registro não existe mais.", 404)
    watched_on = parse_watched_on(patch["watchedOn"]) if "watchedOn" in patch else row["watched_on"]
    rating = parse_rating(patch.get("rating")) if "rating" in patch else row["rating"]
    reaction = parse_reaction(patch.get("reaction")) if "reaction" in patch else row["reaction"]
    conn.execute("UPDATE watches SET watched_on = ?, rating = ?, reaction = ? WHERE id = ?",
                 (watched_on, rating, reaction, row["id"]))
    return watch_to_api(get_watch_row(conn, watch_id, profile_id))


def apply_undo(conn: sqlite3.Connection, token: Any) -> int:
    """Desfaz uma ação usando o registro devolvido por ela. Devolve o ID do anime."""
    if not isinstance(token, dict) or token.get("v") != 1:
        raise StoreError("Não deu para desfazer.")
    try:
        aid = int(token["animeId"])
        pid = int(token.get("profileId") or config.DEFAULT_PROFILE_ID)
        added = [int(x) for x in token.get("added") or []]
        archived = [int(x) for x in token.get("archived") or []]
        events = [int(x) for x in token.get("events") or []]
        removed = list(token.get("removed") or [])
    except (KeyError, TypeError, ValueError):
        raise StoreError("Não deu para desfazer.")
    try:
        for wid in added:
            conn.execute("DELETE FROM watches WHERE id = ? AND anime_id = ? AND profile_id = ?", (wid, aid, pid))
        for r in removed:
            if not isinstance(r, dict) or int(r.get("anime_id", -1)) != aid:
                continue
            conn.execute(
                "INSERT OR IGNORE INTO watches (id, profile_id, anime_id, episode, watched_on, rating, reaction, "
                "active, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (int(r["id"]), pid, aid, int(r["episode"]), r.get("watched_on"), r.get("rating"), r.get("reaction"),
                 1 if r.get("active") else 0, r.get("created_at") or now_iso()),
            )
        for wid in archived:
            conn.execute("UPDATE OR IGNORE watches SET active = 1 WHERE id = ? AND anime_id = ? AND profile_id = ?",
                         (wid, aid, pid))
        for eid in events:
            conn.execute("DELETE FROM events WHERE id = ? AND anime_id = ?", (eid, aid))
        before = token.get("entryBefore")
        if before is None:
            conn.execute("DELETE FROM entries WHERE profile_id = ? AND anime_id = ?", (pid, aid))
        else:
            if not isinstance(before, dict) or int(before.get("anime_id", -1)) != aid:
                raise StoreError("Não deu para desfazer.")
            conn.execute("DELETE FROM entries WHERE profile_id = ? AND anime_id = ? AND id != ?",
                         (pid, aid, int(before["id"])))
            conn.execute(
                """INSERT OR REPLACE INTO entries (id, profile_id, anime_id, status, progress, rating, created_at,
                                                   updated_at, started_at, completed_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (int(before["id"]), pid, aid, before["status"], int(before.get("progress") or 0),
                 before.get("rating"), before["created_at"], before["updated_at"],
                 before.get("started_at"), before.get("completed_at")),
            )
    except (sqlite3.IntegrityError, KeyError, TypeError, ValueError):
        raise StoreError("Não deu para desfazer.")
    return aid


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
# Diário
# --------------------------------------------------------------------------

def list_diary(conn: sqlite3.Connection, profile_id: int = config.DEFAULT_PROFILE_ID, *,
               limit: int = 500, offset: int = 0) -> Tuple[List[Dict[str, Any]], bool]:
    rows = conn.execute(
        """SELECT w.*, a.title_romaji, a.title_english, a.title_native, a.cover_url, a.cover_color,
                  a.format, a.episodes AS total_episodes, a.duration, a.season_number, a.media_type, a.show_id,
                  ep.title AS episode_title
           FROM watches w
           JOIN anime a ON a.id = w.anime_id
           LEFT JOIN episodes ep ON ep.anime_id = w.anime_id AND ep.number = w.episode
           WHERE w.profile_id = ? AND w.watched_on IS NOT NULL
           ORDER BY w.watched_on DESC, w.id DESC
           LIMIT ? OFFSET ?""",
        (profile_id, int(limit) + 1, int(offset)),
    ).fetchall()
    items = []
    for r in rows[:limit]:
        aid = r["anime_id"]
        items.append({
            **watch_to_api(r),
            "episodeTitle": r["episode_title"],
            "anime": {
                "id": aid,
                "mediaType": r["media_type"] or "anime",
                "showId": r["show_id"],
                "title": {"romaji": r["title_romaji"], "english": r["title_english"], "native": r["title_native"]},
                "cover": {
                    "url": r["cover_url"],
                    "color": r["cover_color"],
                    "local": f"/covers/{aid}" if aid > 0 and r["cover_url"] else None,
                },
                "format": r["format"],
                "episodes": r["total_episodes"],
                "duration": r["duration"],
                "seasonNumber": r["season_number"],
            },
        })
    return items, len(rows) > limit


# --------------------------------------------------------------------------
# Jellyfin (beta): avaliações pendentes de quando você termina de assistir
# --------------------------------------------------------------------------

# Parar e dar play de novo nos créditos manda o mesmo item duas vezes: ignora dentro desta janela.
JELLYFIN_REPEAT_HOURS = 12
JELLYFIN_PENDING_LIMIT = 20


def add_jellyfin_pending(conn: sqlite3.Connection, event: Dict[str, Any], guess: Dict[str, Any],
                         profile_id: int = config.DEFAULT_PROFILE_ID) -> Tuple[Optional[int], bool]:
    """Guarda (ou reaproveita) uma avaliação pendente. Devolve (id, nova?). id None = repetido, ignorado."""
    if event.get("item_id"):
        row = conn.execute(
            """SELECT id, status FROM jellyfin_pending
               WHERE profile_id = ? AND item_id = ? AND (status = 'pending' OR created_at >= ?)
               ORDER BY id DESC LIMIT 1""",
            (profile_id, event["item_id"], iso_ago(hours=JELLYFIN_REPEAT_HOURS)),
        ).fetchone()
        if row:
            return (row["id"], False) if row["status"] == "pending" else (None, False)
    cur = conn.execute(
        """INSERT INTO jellyfin_pending (profile_id, item_id, kind, series_name, item_name, season, episode,
                                         anime_id, anime_episode, sure, watched_on, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (profile_id, event.get("item_id"), event["kind"], event.get("series_name"), event.get("item_name"),
         event.get("season"), event.get("episode"), guess.get("anime_id"), guess.get("episode"),
         1 if guess.get("sure") else 0, today_local(), now_iso()),
    )
    return int(cur.lastrowid), True


def jellyfin_pending_to_api(conn: sqlite3.Connection, row: sqlite3.Row) -> Dict[str, Any]:
    anime = get_anime_row(conn, row["anime_id"]) if row["anime_id"] else None
    watch = None
    if anime:
        w = conn.execute(
            "SELECT * FROM watches WHERE profile_id = ? AND anime_id = ? AND episode = ? AND active = 1",
            (row["profile_id"], row["anime_id"], row["anime_episode"]),
        ).fetchone()
        watch = watch_to_api(w) if w else None
    ep_title = None
    if anime and row["anime_episode"]:
        ep = conn.execute("SELECT title FROM episodes WHERE anime_id = ? AND number = ?",
                          (row["anime_id"], row["anime_episode"])).fetchone()
        ep_title = ep["title"] if ep else None
    return {
        "id": row["id"],
        "kind": row["kind"],
        "jellyfin": {"seriesName": row["series_name"], "name": row["item_name"],
                     "season": row["season"], "episode": row["episode"]},
        "animeId": row["anime_id"],
        "episode": row["anime_episode"],
        "episodeTitle": ep_title,
        "sure": bool(row["sure"]),
        "anime": anime_to_api(anime) if anime else None,
        "watch": watch,
        "watchedOn": row["watched_on"],
        "createdAt": row["created_at"],
    }


def list_jellyfin_pending(conn: sqlite3.Connection, profile_id: int = config.DEFAULT_PROFILE_ID
                          ) -> List[Dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM jellyfin_pending WHERE profile_id = ? AND status = 'pending' ORDER BY id LIMIT ?",
        (profile_id, JELLYFIN_PENDING_LIMIT),
    ).fetchall()
    return [jellyfin_pending_to_api(conn, r) for r in rows]


def _get_pending_row(conn: sqlite3.Connection, pending_id: int, profile_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM jellyfin_pending WHERE id = ? AND profile_id = ?",
                       (int(pending_id), profile_id)).fetchone()
    if not row:
        raise StoreError("Essa avaliação não existe mais.", 404)
    if row["status"] != "pending":
        raise StoreError("Essa avaliação já foi feita.", 409)
    return row


def dismiss_jellyfin_pending(conn: sqlite3.Connection, pending_id: int,
                             profile_id: int = config.DEFAULT_PROFILE_ID) -> None:
    _get_pending_row(conn, pending_id, profile_id)
    conn.execute("UPDATE jellyfin_pending SET status = 'dismissed', resolved_at = ? WHERE id = ?",
                 (now_iso(), int(pending_id)))


def rate_jellyfin_pending(conn: sqlite3.Connection, pending_id: int, body: Dict[str, Any],
                          profile_id: int = config.DEFAULT_PROFILE_ID) -> Dict[str, Any]:
    """Salva a avaliação: marca o episódio (se ainda não estava) com a data e o comentário.

    body: animeId e episode (opcionais; trocam o palpite), watchedOn, reaction, rating.
    """
    row = _get_pending_row(conn, pending_id, profile_id)
    anime_id = body.get("animeId", row["anime_id"])
    episode = body.get("episode", row["anime_episode"])
    if not anime_id or not episode:
        raise StoreError("Escolha qual anime ou série foi.")
    anime_id, episode = _int(anime_id, "Anime inválido."), _int(episode)
    watched_on = body.get("watchedOn", row["watched_on"])
    active = conn.execute(
        "SELECT * FROM watches WHERE profile_id = ? AND anime_id = ? AND episode = ? AND active = 1",
        (profile_id, anime_id, episode),
    ).fetchone()
    undo = None
    if active:
        patch = {"reaction": body.get("reaction")}
        if "rating" in body:
            patch["rating"] = body.get("rating")
        if not active["watched_on"] and watched_on:
            patch["watchedOn"] = watched_on
        watch = edit_watch(conn, active["id"], patch, profile_id)
        entry_id = get_entry_by_anime(conn, anime_id, profile_id)["id"]
        flags: Dict[str, bool] = {}
    else:
        entry_id, flags, change = mark_episodes(conn, anime_id, [episode], watched_on,
                                                rating=body.get("rating"), reaction=body.get("reaction"),
                                                profile_id=profile_id)
        undo = change
        w = conn.execute(
            "SELECT * FROM watches WHERE profile_id = ? AND anime_id = ? AND episode = ? AND active = 1",
            (profile_id, anime_id, episode),
        ).fetchone()
        watch = watch_to_api(w)
    conn.execute(
        """UPDATE jellyfin_pending SET status = 'done', resolved_at = ?, anime_id = ?, anime_episode = ?,
           watch_id = ? WHERE id = ?""",
        (now_iso(), anime_id, episode, watch["id"], int(pending_id)),
    )
    return {"entryId": entry_id, "flags": flags, "watch": watch, "change": undo}


# --------------------------------------------------------------------------
# Importar registros de outro app (ex.: Diário do Serializd)
# --------------------------------------------------------------------------

def _import_stamp(day: str) -> str:
    """Data de um registro antigo no formato das datas do banco (meio-dia em Brasília)."""
    return f"{day}T15:00:00Z"


def import_watches(conn: sqlite3.Connection, source: str, items: List[Dict[str, Any]], *,
                   pause_after_days: int = 60, today: Optional[str] = None,
                   profile_id: int = config.DEFAULT_PROFILE_ID) -> Dict[str, Any]:
    """Grava episódios vistos vindos de outro app, com a data e a nota de cada um.

    Cada item: {"extId", "animeId", "episode", "watchedOn" (AAAA-MM-DD), "rating" (estrelas ou None)}.
    - Um registro já importado (mesmo source + extId) é pulado: dá para importar de novo sem duplicar.
    - Episódio já marcado: se a data for outra, entra só no Diário (reassistido); se for a mesma, é repetido.
    - Temporada com todos os episódios vistos vai para Assistidos, com a data do último episódio.
    - Incompleta: Assistindo, ou Pausado se o último episódio foi há mais de `pause_after_days` dias.
    - Anime que já estava na sua lista: o status só muda se ele estava na fila (ou completou agora).
    """
    if not source or not isinstance(items, list):
        raise StoreError("Importação inválida.")
    today_d = date.fromisoformat(today or today_local())
    result: Dict[str, Any] = {"watches": 0, "rewatches": 0, "repeated": 0, "alreadyImported": 0,
                              "created": [], "updated": [], "problems": []}
    parsed = []
    for raw in items:
        try:
            ext_id = str(raw["extId"]).strip()
            anime_id = int(raw["animeId"])
            episode = int(raw["episode"])
            day = parse_watched_on(raw.get("watchedOn"))
            rating = parse_rating(raw.get("rating"))
        except (KeyError, TypeError, ValueError, StoreError) as exc:
            result["problems"].append({"item": raw, "reason": getattr(exc, "message", None) or "item inválido"})
            continue
        if not ext_id or not day or episode < 1:
            result["problems"].append({"item": raw, "reason": "faltam dados (id, data ou episódio)"})
            continue
        parsed.append((day, ext_id, anime_id, episode, rating))

    def order(p):
        return (p[0], int(p[1]) if p[1].isdigit() else 0, p[1])

    by_anime: Dict[int, List[Tuple]] = {}
    for p in sorted(parsed, key=order):
        by_anime.setdefault(p[2], []).append(p)

    stamp = now_iso()
    for anime_id, rows in by_anime.items():
        anime = get_anime_row(conn, anime_id)
        if not anime:
            for p in rows:
                result["problems"].append({"item": {"extId": p[1], "animeId": anime_id, "episode": p[3]},
                                           "reason": "temporada não encontrada no banco"})
            continue
        total = anime["episodes"]
        active = {r["episode"]: r["watched_on"] for r in _active_watches(conn, anime_id, profile_id)}
        seen_history = {(r["episode"], r["watched_on"]) for r in conn.execute(
            "SELECT episode, watched_on FROM watches WHERE profile_id = ? AND anime_id = ? AND active = 0",
            (profile_id, anime_id))}
        new_days: List[str] = []
        for day, ext_id, _, episode, rating in rows:
            done = conn.execute("SELECT 1 FROM imports WHERE source = ? AND ext_id = ?", (source, ext_id)).fetchone()
            if done:
                result["alreadyImported"] += 1
                continue
            if total and episode > total:
                result["problems"].append({"item": {"extId": ext_id, "animeId": anime_id, "episode": episode},
                                           "reason": f"essa temporada tem só {total} episódios"})
                continue
            if episode not in active:
                conn.execute(
                    "INSERT INTO watches (profile_id, anime_id, episode, watched_on, rating, active, created_at) "
                    "VALUES (?, ?, ?, ?, ?, 1, ?)", (profile_id, anime_id, episode, day, rating, stamp))
                active[episode] = day
                result["watches"] += 1
                new_days.append(day)
            elif active[episode] == day or (episode, day) in seen_history:
                result["repeated"] += 1  # o mesmo episódio registrado duas vezes no mesmo dia
            else:
                conn.execute(
                    "INSERT INTO watches (profile_id, anime_id, episode, watched_on, rating, active, created_at) "
                    "VALUES (?, ?, ?, ?, ?, 0, ?)", (profile_id, anime_id, episode, day, rating, stamp))
                seen_history.add((episode, day))
                result["rewatches"] += 1
                new_days.append(day)
            conn.execute("INSERT INTO imports (source, ext_id, created_at) VALUES (?, ?, ?)", (source, ext_id, stamp))
        if not new_days:
            continue

        count = _count_active(conn, anime_id, profile_id)
        days = [d for d in active.values() if d]
        first, last = (min(days), max(days)) if days else (None, None)
        complete = bool(total) and count >= total
        if complete:
            status = "completed"
        elif last and (today_d - date.fromisoformat(last)).days > pause_after_days:
            status = "paused"
        else:
            status = "watching"
        label = anime["title_english"] or anime["title_romaji"]
        entry = get_entry_by_anime(conn, anime_id, profile_id)
        if entry is None:
            conn.execute(
                """INSERT INTO entries (profile_id, anime_id, status, progress, rating, created_at, updated_at,
                                        started_at, completed_at)
                   VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?)""",
                (profile_id, anime_id, status, count, stamp, stamp,
                 _import_stamp(first) if first else None,
                 _import_stamp(last) if complete and last else None))
            log_event(conn, anime_id, "added", {"status": status, "source": source}, profile_id=profile_id)
            result["created"].append({"animeId": anime_id, "title": label, "status": status, "progress": count})
        else:
            new_status = entry["status"]
            if complete and new_status != "completed":
                new_status = "completed"
            elif not complete and new_status == "planning":
                new_status = status
            completed_at = entry["completed_at"]
            if new_status == "completed" and not completed_at:
                completed_at = _import_stamp(last)
            started_at = entry["started_at"] or (_import_stamp(first) if first else None)
            conn.execute(
                "UPDATE entries SET status = ?, progress = ?, started_at = ?, completed_at = ?, updated_at = ? "
                "WHERE id = ?", (new_status, count, started_at, completed_at, stamp, entry["id"]))
            if new_status != entry["status"]:
                log_event(conn, anime_id, "status", {"from": entry["status"], "to": new_status, "source": source},
                          profile_id=profile_id)
            result["updated"].append({"animeId": anime_id, "title": label, "status": new_status, "progress": count})
    return result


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
           WHERE a.id > 0 AND a.seed_query IS NULL AND a.media_type = 'anime'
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


def stale_tv_show_ids(conn: sqlite3.Connection, force: bool = False) -> List[int]:
    """Séries da sua lista com dados velhos (em lançamento: 12 h; o resto: 14 dias)."""
    finished_cutoff = iso_ago(days=config.REFRESH_FINISHED_DAYS)
    releasing_cutoff = iso_ago(hours=config.REFRESH_RELEASING_HOURS)
    rows = conn.execute(
        """SELECT a.show_id, a.status, a.fetched_at FROM anime a
           WHERE a.media_type = 'tv' AND a.show_id IS NOT NULL
             AND a.show_id IN (SELECT a2.show_id FROM anime a2 JOIN entries e ON e.anime_id = a2.id
                               WHERE a2.media_type = 'tv')""",
    ).fetchall()
    out: List[int] = []
    for r in rows:
        fetched = r["fetched_at"] or ""
        stale = (force or not fetched
                 or (r["status"] in ("RELEASING", "NOT_YET_RELEASED") and fetched < releasing_cutoff)
                 or fetched < finished_cutoff)
        if stale and r["show_id"] not in out:
            out.append(r["show_id"])
    return out


def library_cover_targets(conn: sqlite3.Connection) -> List[Tuple[int, str]]:
    rows = conn.execute(
        """SELECT a.id, a.cover_url FROM anime a
           WHERE a.id > 0 AND a.cover_url IS NOT NULL
             AND a.id IN (SELECT anime_id FROM entries)""",
    ).fetchall()
    return [(r["id"], r["cover_url"]) for r in rows]


def franchise_pending_ids(conn: sqlite3.Connection, profile_id: int = config.DEFAULT_PROFILE_ID) -> List[int]:
    """Animes da lista que ainda não têm o número da temporada calculado."""
    rows = conn.execute(
        """SELECT a.id FROM anime a JOIN entries e ON e.anime_id = a.id
           WHERE e.profile_id = ? AND a.id > 0 AND a.seed_query IS NULL AND a.franchise_checked_at IS NULL
             AND a.media_type = 'anime'
           ORDER BY CASE e.status WHEN 'watching' THEN 0 WHEN 'completed' THEN 1 ELSE 2 END, e.updated_at DESC""",
        (profile_id,),
    ).fetchall()
    return [r["id"] for r in rows]


# --------------------------------------------------------------------------
# Backup: exportar e importar
# --------------------------------------------------------------------------

def export_all(conn: sqlite3.Connection) -> Dict[str, Any]:
    anime_rows = [dict(r) for r in conn.execute(
        "SELECT * FROM anime WHERE id IN (SELECT anime_id FROM entries UNION SELECT anime_id FROM watches)"
    )]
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
    watches = [
        {"profile_id": r["profile_id"], "anime_id": r["anime_id"], "episode": r["episode"],
         "watched_on": r["watched_on"], "rating": _rating_to_api(r["rating"]), "reaction": r["reaction"],
         "active": bool(r["active"]),
         "created_at": r["created_at"]}
        for r in conn.execute("SELECT * FROM watches ORDER BY id")
    ]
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
        "watches": watches,
        "events": events,
        "anime": anime_rows,
    }


def import_all(conn: sqlite3.Connection, payload: Dict[str, Any]) -> Dict[str, int]:
    """Junta um backup com a lista atual (não apaga nada).

    Se o mesmo anime existir nos dois, fica a versão alterada mais recentemente.
    """
    if not isinstance(payload, dict) or not isinstance(payload.get("entries"), list):
        raise StoreError("Arquivo de backup inválido.")
    counts = {"added": 0, "updated": 0, "skipped": 0, "anime": 0, "events": 0, "watches": 0}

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
        conn.execute("UPDATE anime SET fetched_at = ?, relations_fetched_at = ?, seed_query = ?, "
                     "season_number = COALESCE(?, season_number) WHERE id = ?",
                     (a.get("fetched_at"), a.get("relations_fetched_at"), a.get("seed_query"),
                      a.get("season_number") if isinstance(a.get("season_number"), int) else None, a["id"]))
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

    existing_watches = {
        (r["profile_id"], r["anime_id"], r["episode"], r["watched_on"], r["created_at"])
        for r in conn.execute("SELECT profile_id, anime_id, episode, watched_on, created_at FROM watches")
    }
    for w in payload.get("watches") or []:
        try:
            key = (int(w.get("profile_id") or 1), int(w["anime_id"]), int(w["episode"]),
                   w.get("watched_on") or None, str(w["created_at"]))
            rating = parse_rating(w.get("rating"))
            reaction = w.get("reaction") if w.get("reaction") in REACTIONS else None
            if key[3] is not None:
                parse_watched_on(key[3])
        except (KeyError, TypeError, ValueError, StoreError):
            continue
        if key in existing_watches or key[2] < 1 or not get_anime_row(conn, key[1]):
            continue
        active = 1 if w.get("active", True) else 0
        if active and conn.execute(
            "SELECT 1 FROM watches WHERE profile_id = ? AND anime_id = ? AND episode = ? AND active = 1",
            key[:3],
        ).fetchone():
            active = 0
        conn.execute(
            "INSERT INTO watches (profile_id, anime_id, episode, watched_on, rating, reaction, active, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (key[0], key[1], key[2], key[3], rating, reaction, active, key[4]),
        )
        existing_watches.add(key)
        counts["watches"] += 1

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

    # Progresso e episódios marcados precisam bater (backups antigos não têm episódios).
    backfill_watches(conn)
    conn.execute(
        """UPDATE entries SET progress = (
               SELECT COUNT(*) FROM watches w
               WHERE w.profile_id = entries.profile_id AND w.anime_id = entries.anime_id AND w.active = 1)
           WHERE progress < (
               SELECT COUNT(*) FROM watches w
               WHERE w.profile_id = entries.profile_id AND w.anime_id = entries.anime_id AND w.active = 1)"""
    )
    return counts
