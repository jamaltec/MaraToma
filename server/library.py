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
import traceback
import urllib.request
import uuid
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import anilist
import config
import store
from anilist import AniListError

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
    def __init__(self, client):
        self.client = client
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
        thread = threading.Thread(target=self._run, args=(force,), name="maratona-sync", daemon=True)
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

    def __init__(self, client):
        self.client = client
        self.sync = SyncManager(client)
        self._search_cache: "OrderedDict[int, Dict[str, Any]]" = OrderedDict()
        self._cache_lock = threading.Lock()

    def search(self, text: str) -> List[Dict[str, Any]]:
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
