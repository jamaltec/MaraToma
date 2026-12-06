"""Ponte entre o banco local e o AniList.

- Sincronização em segundo plano (confirma os dados iniciais, atualiza episódios)
- Cache das capas na pasta data/covers (funciona mesmo sem internet depois)
- Busca no AniList com memória curta dos resultados
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import traceback
import urllib.request
import uuid
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import anilist
import config
import store
import tmdb
from anilist import AniListError
from episode_titles import EpisodeSourceError

# Formatos que contam como temporada (T1, T2...). O resto vai para "Extras".
SEASON_FORMATS = {"TV", "TV_SHORT", "ONA"}
CHAIN_RELATIONS = {"PREQUEL", "SEQUEL"}
EXTRA_RELATIONS = {"SIDE_STORY", "SUMMARY"}

IMAGE_TYPES = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif"}
MAX_COVER_BYTES = 8 * 1024 * 1024


# --------------------------------------------------------------------------
# Capas
# --------------------------------------------------------------------------

def _url_key(url: str) -> str:
    return hashlib.sha1(url.encode("utf-8")).hexdigest()[:10]


def cached_cover(anime_id: int, url: str) -> Optional[Path]:
    key = _url_key(url)
    folder = config.covers_dir()
    for ext in IMAGE_TYPES.values():
        path = folder / f"{anime_id}-{key}{ext}"
        if path.exists():
            return path
    return None


def download_cover(anime_id: int, url: Optional[str], timeout: int = 10) -> Optional[Path]:
    """Baixa a capa uma vez e guarda em data/covers. Devolve None se não der."""
    if not url or not url.startswith(("https://", "http://")):
        return None
    existing = cached_cover(anime_id, url)
    if existing:
        return existing
    req = urllib.request.Request(url, headers={"User-Agent": config.USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=anilist._ssl_context()) as resp:
            ext = IMAGE_TYPES.get(resp.headers.get_content_type())
            if not ext:
                return None
            data = resp.read(MAX_COVER_BYTES + 1)
    except Exception:
        return None
    if not data or len(data) > MAX_COVER_BYTES:
        return None
    folder = config.covers_dir()
    folder.mkdir(parents=True, exist_ok=True)
    final = folder / f"{anime_id}-{_url_key(url)}{ext}"
    tmp = folder / f".{anime_id}-{uuid.uuid4().hex}.tmp"
    try:
        tmp.write_bytes(data)
        os.replace(tmp, final)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        return final if final.exists() else None
    for old in folder.glob(f"{anime_id}-*"):
        if old != final and old.suffix in IMAGE_TYPES.values():
            try:
                old.unlink()
            except OSError:
                pass
    return final


# --------------------------------------------------------------------------
# Sincronização em segundo plano
# --------------------------------------------------------------------------

class SyncManager:
    def __init__(self, client, tv=None):
        self.client = client
        self.tv = tv
        self.on_done: Optional[Callable[[], None]] = None
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._again = False
        self._state: Dict[str, Any] = {
            "running": False,
            "lastRun": None,
            "lastError": None,
            "notFound": [],
        }

    def status(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def trigger(self, force: bool = False) -> bool:
        """Começa uma sincronização. Se já houver uma rodando, agenda mais uma rodada."""
        with self._lock:
            if self._state["running"]:
                self._again = True
                return False
            self._state["running"] = True
        thread = threading.Thread(target=self._run, args=(force,), name="maratoma-sync", daemon=True)
        self._thread = thread
        thread.start()
        return True

    def wait(self, timeout: Optional[float] = None) -> None:
        """Espera a sincronização atual terminar (usado nos testes)."""
        while True:
            thread = self._thread
            if thread is None:
                return
            thread.join(timeout)
            with self._lock:
                if not self._state["running"]:
                    return

    def _run(self, force: bool) -> None:
        while True:
            error = None
            try:
                self.resolve_seeds()
                self.refresh_library(force=force)
                self.refresh_tv(force=force)
                self.prefetch_covers()
            except AniListError as exc:
                error = exc.message
            except Exception as exc:  # nunca derrubar o servidor por causa da sincronização
                traceback.print_exc()
                error = f"Erro inesperado na sincronização: {exc}"
            with self._lock:
                self._state["lastRun"] = store.now_iso()
                self._state["lastError"] = error
                if self._again and error is None:
                    self._again = False
                    force = False
                    continue
                self._again = False
                if error is None and self.on_done:
                    try:
                        self.on_done()  # só agenda outra thread; não bloqueia
                    except Exception:
                        traceback.print_exc()
                self._state["running"] = False
            if error:
                print(f"  [AniList] {error}")
            return

    # ---- etapas ----

    def _save_resolved(self, old_id: int, media: Dict[str, Any]) -> None:
        with store.db() as conn:
            store.repoint_anime(conn, old_id, media["id"])
            store.upsert_anime(conn, media, mark_fetched=True, clear_seed=True)

    def resolve_seeds(self) -> None:
        """Confirma no AniList os animes dos dados iniciais (ID certo, capa, sinopse)."""
        with store.db() as conn:
            pending = store.pending_seed_rows(conn)
        if not pending:
            return

        def hints_of(row):
            try:
                return json.loads(row.get("seed_hints") or "{}")
            except ValueError:
                return {}

        # 1) Pelo ID do AniList (uma consulta só para todos)
        ids = [row["id"] for row in pending if row["id"] > 0]
        by_id = self.client.fetch_many(ids) if ids else {}
        unresolved: List[Tuple[Dict[str, Any], str, Dict[str, Any]]] = []
        for row in pending:
            query, hints = row["seed_query"], hints_of(row)
            media = by_id.get(row["id"])
            if media and anilist.is_good_match(media, query, hints):
                self._save_resolved(row["id"], media)
            else:
                unresolved.append((row, query, hints))
        if not unresolved:
            return

        # 2) Pelo ID do MyAnimeList
        mal_ids = [h["idMal"] for (_, _, h) in unresolved if h.get("idMal")]
        by_mal = self.client.fetch_many_by_mal(mal_ids) if mal_ids else {}
        remaining = []
        for row, query, hints in unresolved:
            media = by_mal.get(int(hints["idMal"])) if hints.get("idMal") else None
            if media and anilist.is_good_match(media, query, hints):
                self._save_resolved(row["id"], media)
            else:
                remaining.append((row, query, hints))

        # 3) Pela busca por nome (escolhe o resultado que bate com ano/episódios)
        not_found = []
        for row, query, hints in remaining:
            try:
                results = self.client.search(query, limit=10)
            except AniListError as exc:
                if exc.kind in ("offline", "rate_limit", "ssl"):
                    raise
                results = []
            best = anilist.pick_best(results, query, hints)
            if not best:
                not_found.append(query)
                continue
            full = self.client.fetch_many([best["id"]]).get(best["id"]) or best
            self._save_resolved(row["id"], full)
        with self._lock:
            self._state["notFound"] = not_found
        if not_found:
            print("  [AniList] Não encontrei: " + ", ".join(not_found))

    def refresh_library(self, force: bool = False) -> None:
        """Atualiza dados antigos (ex.: episódios novos de um anime em lançamento)."""
        with store.db() as conn:
            ids = store.stale_anime_ids(conn, force=force)
        if not ids:
            return
        found = self.client.fetch_many(ids)
        with store.db() as conn:
            for media in found.values():
                store.upsert_anime(conn, media, mark_fetched=True)

    def refresh_tv(self, force: bool = False) -> None:
        """Séries da lista: episódios novos, capas e sinopses (sem chave do TMDB, pula)."""
        if self.tv is None or not self.tv.configured():
            return
        with store.db() as conn:
            show_ids = store.stale_tv_show_ids(conn, force=force)
        for show_id in show_ids:
            try:
                bundle = self.tv.fetch_show(show_id)
            except tmdb.TMDBError as exc:
                if exc.kind == "not_found":
                    continue
                raise
            with store.db() as conn:
                store.save_tv_show(conn, bundle)

    def prefetch_covers(self) -> None:
        with store.db() as conn:
            targets = store.library_cover_targets(conn)
        for anime_id, url in targets:
            if not cached_cover(anime_id, url):
                download_cover(anime_id, url)


# --------------------------------------------------------------------------
# Serviço usado pela API
# --------------------------------------------------------------------------

class Library:
    SEARCH_CACHE_SIZE = 400

    EPISODES_REFRESH_DAYS = 30      # títulos de animes finalizados
    EPISODES_REFRESH_HOURS = 12     # animes em lançamento
    FRANCHISE_MAX_NODES = 30

    def __init__(self, client, titles=None, tv=None):
        self.client = client
        self.titles = titles
        self.tv = tv
        self.sync = SyncManager(client, tv)
        self.sync.on_done = self.resolve_franchises_background
        self._search_cache: "OrderedDict[int, Dict[str, Any]]" = OrderedDict()
        self._cache_lock = threading.Lock()
        self._franchise_thread: Optional[threading.Thread] = None
        self._franchise_lock = threading.Lock()

    # ---- séries (TMDB) ----

    def _tv_client(self):
        if self.tv is None:
            raise tmdb.TMDBError(tmdb.NO_KEY_MESSAGE, "no_key")
        return self.tv

    def refresh_show(self, show_id: int) -> List[int]:
        """Busca a série no TMDB e grava todas as temporadas. Devolve os IDs das temporadas."""
        bundle = self._tv_client().fetch_show(int(show_id))
        with store.db() as conn:
            return store.save_tv_show(conn, bundle)

    @staticmethod
    def _tv_stale(row) -> bool:
        fetched = row["fetched_at"] or ""
        if not fetched:
            return True
        if row["status"] in ("RELEASING", "NOT_YET_RELEASED"):
            return fetched < store.iso_ago(hours=config.REFRESH_RELEASING_HOURS)
        return fetched < store.iso_ago(days=config.REFRESH_FINISHED_DAYS)

    def _refresh_tv_row(self, row):
        """Atualiza a série de uma temporada se os dados estiverem velhos. Devolve (linha, erro)."""
        if row is None or not row["show_id"] or not self._tv_stale(row):
            return row, None
        try:
            self.refresh_show(row["show_id"])
        except tmdb.TMDBError as exc:
            return row, exc
        with store.db() as conn:
            return store.get_anime_row(conn, row["id"]), None

    def resolve_show(self, show_id: int) -> Dict[str, Any]:
        """Abre uma série da busca: garante as temporadas no banco e diz qual abrir."""
        with store.db() as conn:
            rows = store.tv_season_rows(conn, show_id)
        warning = None
        if not rows or any(self._tv_stale(r) for r in rows):
            try:
                self.refresh_show(show_id)
            except tmdb.TMDBError as exc:
                if not rows:
                    raise
                warning = exc.message
            with store.db() as conn:
                rows = store.tv_season_rows(conn, show_id)
        with store.db() as conn:
            status = store.library_status_map(conn, [r["id"] for r in rows])
        seasons = [r for r in rows if r["season_number"]]
        # Abre a temporada em que você está; se não tiver nenhuma na lista, a T1.
        rank = {"watching": 0, "paused": 1, "planning": 2, "completed": 3, "dropped": 4}
        mine = sorted((r for r in seasons if r["id"] in status),
                      key=lambda r: (rank.get(status[r["id"]]["status"], 9), -(r["season_number"] or 0)))
        target = mine[0] if mine else (seasons[0] if seasons else (rows[0] if rows else None))
        if target is None:
            raise tmdb.TMDBError("O TMDB ainda não tem temporadas dessa série.", "not_found")
        return {
            "showId": int(show_id),
            "openId": target["id"],
            "anime": store.anime_to_api(target),
            "seasons": [{"id": r["id"], "number": r["season_number"]} for r in seasons],
            "warning": warning,
        }

    def _tv_franchise(self, anime_id: int, row) -> Dict[str, Any]:
        """Abas T1, T2... de uma série (e os especiais em Extras), igual aos animes."""
        row, error = self._refresh_tv_row(row)
        with store.db() as conn:
            rows = store.tv_season_rows(conn, row["show_id"]) if row["show_id"] else [row]
            status_map = store.library_status_map(conn, [r["id"] for r in rows])

        def summary(r) -> Dict[str, Any]:
            a = store.anime_to_api(r)
            out = {k: a[k] for k in ("id", "mediaType", "title", "format", "episodes", "seasonYear", "status",
                                     "cover", "startDate")}
            out["entry"] = status_map.get(r["id"])
            return out

        seasons, extras = [], []
        for r in rows:
            m = summary(r)
            if r["season_number"]:
                m["number"] = r["season_number"]
                seasons.append(m)
            else:
                m["relation"] = "SPECIALS"
                extras.append(m)
        return {"animeId": anime_id, "seasons": seasons, "extras": extras,
                "warning": error.message if error else None}

    # ---- busca ----

    def search(self, text: str, media: str = "anime") -> List[Dict[str, Any]]:
        if media == "tv":
            return self._tv_client().search(text, limit=20)
        results = self.client.search(text, limit=20)
        with self._cache_lock:
            for media in results:
                self._search_cache[media["id"]] = media
                self._search_cache.move_to_end(media["id"])
            while len(self._search_cache) > self.SEARCH_CACHE_SIZE:
                self._search_cache.popitem(last=False)
        return results

    def _cached_search_result(self, anime_id: int) -> Optional[Dict[str, Any]]:
        with self._cache_lock:
            return self._search_cache.get(anime_id)

    def ensure_anime(self, anime_id: int) -> None:
        """Garante que o anime existe no banco local antes de entrar na lista."""
        with store.db() as conn:
            if store.get_anime_row(conn, anime_id):
                return
        if tmdb.is_tv_id(anime_id):
            # Temporadas de série entram no banco quando a série é aberta (resolve_show).
            raise store.StoreError("Temporada não encontrada. Abra a série pela busca de novo.", 404)
        media = self._cached_search_result(anime_id)
        if media:
            with store.db() as conn:
                # Dados da busca são parciais: fetched_at fica vazio e a sincronização completa depois.
                store.upsert_anime(conn, media, mark_fetched=False)
            return
        media = self.client.fetch_detail(anime_id)
        with store.db() as conn:
            store.upsert_anime(conn, media, mark_fetched=True)

    def ensure_detail(self, anime_id: int):
        """Devolve (linha do banco, erro). Busca sinopse/temporadas se faltar ou estiver velho."""
        with store.db() as conn:
            row = store.get_anime_row(conn, anime_id)
        if row is not None and row["media_type"] == "tv":
            return self._refresh_tv_row(row)
        if row is None and tmdb.is_tv_id(anime_id):
            return None, None
        if anime_id <= 0 or (row is not None and row["seed_query"]):
            # Ainda não confirmado no AniList: a sincronização cuida disso.
            return row, None
        stale_before = store.iso_ago(days=config.REFRESH_RELATIONS_DAYS)
        needs = (
            row is None
            or not row["relations_fetched_at"]
            or row["relations_fetched_at"] < stale_before
        )
        if not needs:
            return row, None
        try:
            media = self.client.fetch_detail(anime_id)
        except AniListError as exc:
            if row is None:
                cached = self._cached_search_result(anime_id)
                if cached:
                    with store.db() as conn:
                        store.upsert_anime(conn, cached, mark_fetched=False)
                        row = store.get_anime_row(conn, anime_id)
            return row, exc
        with store.db() as conn:
            store.upsert_anime(conn, media, mark_fetched=True)
            row = store.get_anime_row(conn, anime_id)
        return row, None

    # ---- episódios ----

    def _episodes_stale(self, row) -> bool:
        fetched = row["episodes_fetched_at"]
        if not fetched:
            return True
        if row["status"] in ("RELEASING", "NOT_YET_RELEASED"):
            return fetched < store.iso_ago(hours=self.EPISODES_REFRESH_HOURS)
        return fetched < store.iso_ago(days=self.EPISODES_REFRESH_DAYS)

    def episodes(self, anime_id: int) -> Optional[Dict[str, Any]]:
        """Lista de episódios (número, título, data) com o que você já viu."""
        with store.db() as conn:
            row = store.get_anime_row(conn, anime_id)
        if row is None:
            return None
        warning = None
        confirmed = anime_id > 0 and not row["seed_query"]
        if row["media_type"] == "tv":
            # Séries: os episódios vêm junto com a série (TMDB), nada de Kitsu.
            row, error = self._refresh_tv_row(row)
            warning = error.message if error else None
        elif confirmed and self.titles is not None and self._episodes_stale(row):
            try:
                items, source = self.titles.episodes(anime_id, row["id_mal"], row["episodes"])
            except EpisodeSourceError as exc:
                warning = exc.message
            else:
                with store.db() as conn:
                    store.replace_episodes(conn, anime_id, items, source)
        with store.db() as conn:
            row = store.get_anime_row(conn, anime_id)
            ep_rows = store.get_episode_rows(conn, anime_id)
            watches = store.watches_for_anime(conn, anime_id)
            entry = store.get_entry_api_by_anime(conn, anime_id)

        total = row["episodes"]
        airing = store._loads(row["next_airing"], None)
        next_ep = airing.get("episode") if isinstance(airing, dict) else None
        by_number = {r["number"]: r for r in ep_rows}
        watch_by = {w["episode"]: w for w in watches}
        if total:
            last = total
        else:
            last = max((next_ep - 1) if next_ep else 0, max(by_number, default=0), max(watch_by, default=0))
            if next_ep and next_ep > last:
                last = next_ep  # mostra o próximo, ainda sem data de estreia passada
        items = []
        for n in range(1, min(last, 3000) + 1):
            ep = by_number.get(n)
            items.append({
                "number": n,
                "title": ep["title"] if ep else None,
                "titleJapanese": ep["title_japanese"] if ep else None,
                "aired": ep["aired"] if ep else None,
                "filler": bool(ep["filler"]) if ep else False,
                "recap": bool(ep["recap"]) if ep else False,
                "notAired": bool(next_ep and n >= next_ep),
                "airingAt": airing.get("airingAt") if (next_ep and n == next_ep) else None,
                "watch": watch_by.get(n),
            })
        return {
            "animeId": anime_id,
            "total": total,
            "items": items,
            "source": row["episodes_source"],
            "warning": warning,
            "entry": entry,
        }

    # ---- temporadas (franquia) ----

    def franchise(self, anime_id: int, throttle: float = 0.0) -> Dict[str, Any]:
        """Monta T1, T2... e Extras seguindo as relações "anterior/continuação" do AniList."""
        with store.db() as conn:
            first = store.get_anime_row(conn, anime_id)
        if first is not None and first["media_type"] == "tv":
            return self._tv_franchise(anime_id, first)
        stale_before = store.iso_ago(days=config.REFRESH_RELATIONS_DAYS)
        rows: Dict[int, Any] = {}
        edges: Dict[int, Dict[str, Any]] = {}
        seen = {anime_id}
        frontier = [anime_id]
        warning = None
        while frontier:
            with store.db() as conn:
                for i in frontier:
                    rows[i] = store.get_anime_row(conn, i)
            need = [
                i for i in frontier
                if i > 0
                and not (rows[i] is not None and rows[i]["seed_query"])
                and (rows[i] is None or not rows[i]["relations_fetched_at"] or rows[i]["relations_fetched_at"] < stale_before)
            ]
            if need and warning is None:
                found = None
                try:
                    found = self.client.fetch_many_detail(need)
                except AniListError as exc:
                    warning = exc.message
                if found is not None:
                    with store.db() as conn:
                        for media in found.values():
                            store.upsert_anime(conn, media, mark_fetched=True)
                        for i in need:
                            if i not in found and rows.get(i) is not None:
                                conn.execute(
                                    "UPDATE anime SET relations = COALESCE(relations, '[]'), relations_fetched_at = ? "
                                    "WHERE id = ?", (store.now_iso(), i))
                        for i in need:
                            rows[i] = store.get_anime_row(conn, i)
                    if throttle:
                        time.sleep(throttle)
            nxt = []
            for i in frontier:
                row = rows.get(i)
                for rel in (store._loads(row["relations"], []) if row is not None else []) or []:
                    rid = rel.get("id") if isinstance(rel, dict) else None
                    if not isinstance(rid, int):
                        continue
                    edges.setdefault(rid, rel)
                    if (rel.get("relation") in CHAIN_RELATIONS and rid not in seen
                            and len(seen) < self.FRANCHISE_MAX_NODES):
                        seen.add(rid)
                        nxt.append(rid)
            frontier = nxt

        def summary(aid: int) -> Dict[str, Any]:
            row = rows.get(aid)
            if row is not None and (row["title_romaji"] or row["title_english"]):
                a = store.anime_to_api(row)
                return {k: a[k] for k in ("id", "title", "format", "episodes", "seasonYear", "status", "cover",
                                          "startDate")}
            rel = edges.get(aid) or {}
            return {
                "id": aid,
                "title": {"romaji": rel.get("title_romaji"), "english": rel.get("title_english"),
                          "native": rel.get("title_native")},
                "format": rel.get("format"),
                "episodes": rel.get("episodes"),
                "seasonYear": rel.get("season_year"),
                "status": rel.get("status"),
                "cover": {"url": rel.get("cover_url"), "color": rel.get("cover_color"), "local": None},
                "startDate": rel.get("start_date"),
            }

        def order(m: Dict[str, Any]):
            start = m.get("startDate") or (str(m["seasonYear"]) if m.get("seasonYear") else "9999")
            return (start, m["id"])

        members = sorted((summary(i) for i in seen), key=order)
        # Continuação anunciada ainda sem formato definido conta como próxima temporada.
        is_season = lambda m: m.get("format") in SEASON_FORMATS or not m.get("format")  # noqa: E731
        seasons = [m for m in members if is_season(m)]
        extras = [m for m in members if not is_season(m)]
        known = {m["id"] for m in members}
        for s in seasons:
            row = rows.get(s["id"])
            for rel in (store._loads(row["relations"], []) if row is not None else []) or []:
                rid = rel.get("id") if isinstance(rel, dict) else None
                if isinstance(rid, int) and rel.get("relation") in EXTRA_RELATIONS and rid not in known:
                    known.add(rid)
                    extras.append(summary(rid))
        extras.sort(key=order)
        for index, s in enumerate(seasons):
            s["number"] = index + 1
        for e in extras:
            e["relation"] = (edges.get(e["id"]) or {}).get("relation")
        with store.db() as conn:
            if warning is None:
                store.save_franchise(conn, [s["id"] for s in seasons], [m["id"] for m in members])
            status_map = store.library_status_map(conn, [m["id"] for m in seasons + extras])
        for m in seasons + extras:
            m["entry"] = status_map.get(m["id"])
        return {"animeId": anime_id, "seasons": seasons, "extras": extras, "warning": warning}

    def resolve_franchises_background(self) -> None:
        """Calcula T1/T2... dos animes da lista aos poucos (sem estourar o limite do AniList)."""
        with self._franchise_lock:
            if self._franchise_thread and self._franchise_thread.is_alive():
                return
            thread = threading.Thread(target=self._resolve_franchises, name="maratoma-temporadas", daemon=True)
            self._franchise_thread = thread
            thread.start()

    def _resolve_franchises(self) -> None:
        throttle = 0.0 if getattr(self.client, "mode", "") == "mock" else 2.5
        try:
            with store.db() as conn:
                ids = store.franchise_pending_ids(conn)
            for aid in ids:
                with store.db() as conn:
                    row = store.get_anime_row(conn, aid)
                if row is None or row["franchise_checked_at"]:
                    continue  # já calculado junto com outra temporada
                result = self.franchise(aid, throttle=throttle)
                if result.get("warning"):
                    break  # sem internet ou limite do AniList: tenta de novo na próxima vez
        except Exception:
            traceback.print_exc()

    def wait_franchises(self, timeout: Optional[float] = None) -> None:
        thread = self._franchise_thread
        if thread is not None:
            thread.join(timeout)
