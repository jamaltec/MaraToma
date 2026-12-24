#!/usr/bin/env python3
"""Maratoma — servidor local do seu diário de animes.

Como rodar:
    Windows:  dois cliques em "Iniciar Maratoma.bat"
    Terminal: python server/app.py            (opções: --help)

Só usa a biblioteca padrão do Python 3.8+ (nada para instalar).
"""
from __future__ import annotations

import sys

if sys.version_info < (3, 8):
    print("O Maratoma precisa do Python 3.8 ou mais novo. Instale em https://www.python.org/downloads/")
    sys.exit(1)

import argparse
import json
import os
import re
import socket
import threading
import traceback
import urllib.request
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))

import config  # noqa: E402
import jellyfin  # noqa: E402
import library  # noqa: E402
import stats  # noqa: E402
import store  # noqa: E402
import tmdb  # noqa: E402
from anilist import AniListClient, AniListError, MockAniListClient  # noqa: E402
from episode_titles import EpisodeTitles, MockEpisodeTitles  # noqa: E402

MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".webmanifest": "application/manifest+json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".ico": "image/x-icon",
    ".txt": "text/plain; charset=utf-8",
}

CSP = (
    "default-src 'self'; "
    "img-src 'self' https: data: blob:; "
    "style-src 'self' 'unsafe-inline'; "
    "script-src 'self'; "
    "connect-src 'self'; "
    "base-uri 'none'; "
    "form-action 'none'; "
    "frame-ancestors 'none'"
)

LIB: Optional[library.Library] = None
STATE: Dict[str, Any] = {"port": config.DEFAULT_PORT}


# --------------------------------------------------------------------------
# Rotas da API
# --------------------------------------------------------------------------

class ApiError(Exception):
    def __init__(self, message: str, status: int = 400, extra: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.extra = extra or {}


class RawResponse:
    def __init__(self, body: bytes, content_type: str, headers: Optional[Dict[str, str]] = None, status: int = 200):
        self.body = body
        self.content_type = content_type
        self.headers = headers or {}
        self.status = status


Route = Tuple[str, "re.Pattern[str]", Callable[..., Any]]
ROUTES: List[Route] = []


def route(method: str, pattern: str):
    regex = re.compile(pattern)

    def decorator(fn):
        ROUTES.append((method, regex, fn))
        return fn

    return decorator


def _require_int(value: Any, field: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ApiError(f"Campo '{field}' inválido.")


def media_to_api(media: Dict[str, Any]) -> Dict[str, Any]:
    """Formato da API para um resultado de busca (dados ainda não salvos no banco)."""
    return {
        "id": media["id"],
        "idMal": media.get("id_mal"),
        "title": {
            "romaji": media.get("title_romaji"),
            "english": media.get("title_english"),
            "native": media.get("title_native"),
        },
        "synonyms": media.get("synonyms") or [],
        "format": media.get("format"),
        "status": media.get("status"),
        "episodes": media.get("episodes"),
        "duration": media.get("duration"),
        "season": media.get("season"),
        "seasonYear": media.get("season_year"),
        "averageScore": media.get("average_score"),
        "cover": {"url": media.get("cover_url"), "color": media.get("cover_color"), "local": None},
        "siteUrl": media.get("site_url"),
    }


def backup_loop() -> None:
    """Cópia diária do banco (ver store.daily_backup). Confere de hora em hora."""
    import time
    while True:
        try:
            made = store.daily_backup()
            if made:
                print(f"Cópia diária do banco: {os.path.basename(made)}")
        except Exception as exc:  # um erro aqui nunca derruba o servidor
            print(f"Não consegui fazer a cópia diária do banco: {exc}")
        time.sleep(3600)


def lan_addresses() -> List[str]:
    """IPs deste PC na rede local (para abrir no celular)."""
    ips: List[str] = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("10.255.255.255", 1))  # não envia nada; só descobre a placa de rede principal
            ips.append(s.getsockname()[0])
        finally:
            s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in ips:
                ips.append(ip)
    except OSError:
        pass

    def private_rank(ip: str) -> int:
        if ip.startswith("192.168."):
            return 0
        if ip.startswith("10."):
            return 1
        parts = ip.split(".")
        if len(parts) == 4 and parts[0] == "172" and parts[1].isdigit() and 16 <= int(parts[1]) <= 31:
            return 2
        return 3

    primary = ips[:1]
    others = sorted((ip for ip in ips[1:]), key=private_rank)
    result = []
    for ip in primary + others:
        if ip.startswith("127.") or ip.startswith("169.254.") or ip == "0.0.0.0" or ip in result:
            continue
        result.append(ip)
    return result


@route("GET", r"/api/health")
def api_health(handler, match, query, body):
    return {"ok": True, "app": config.APP_NAME, "version": config.APP_VERSION, "anilist": LIB.client.mode,
            "tmdb": bool(LIB.tv and LIB.tv.configured())}


@route("GET", r"/api/library")
def api_library(handler, match, query, body):
    with store.db() as conn:
        entries = store.list_entries(conn)
    return {"entries": entries, "sync": LIB.sync.status()}


@route("POST", r"/api/entries")
def api_create_entry(handler, match, query, body):
    anime_id = _require_int(body.get("animeId"), "animeId")
    status = body.get("status") or "planning"
    if status not in store.STATUSES:
        raise ApiError("Status inválido.")
    LIB.ensure_anime(anime_id)
    with store.db() as conn:
        change = store.Change(anime_id, None)
        entry_id = store.create_entry(
            conn, anime_id, status, progress=body.get("progress"), rating=body.get("rating"), change=change
        )
        entry = store.get_entry_api(conn, entry_id)
    LIB.sync.trigger()
    return 201, {"entry": entry, "undo": change.token()}


@route("PATCH", r"/api/entries/(\d+)")
def api_update_entry(handler, match, query, body):
    entry_id = int(match.group(1))
    patch = {k: body[k] for k in ("status", "progress", "progressDelta", "rating", "watchedOn") if k in body}
    if not patch or set(patch) == {"watchedOn"}:
        raise ApiError("Nada para atualizar.")
    with store.db() as conn:
        before = store.get_entry_row(conn, entry_id)
        if before is None:
            raise ApiError("Esse anime não está mais na lista.", 404)
        change = store.Change(before["anime_id"], before)
        flags = store.update_entry(conn, entry_id, patch, change=change)
        entry = store.get_entry_api(conn, entry_id)
    return {"entry": entry, "flags": flags, "undo": change.token()}


@route("DELETE", r"/api/entries/(\d+)")
def api_delete_entry(handler, match, query, body):
    with store.db() as conn:
        before = store.get_entry_row(conn, int(match.group(1)))
        if before is None:
            raise ApiError("Esse anime não está mais na lista.", 404)
        change = store.Change(before["anime_id"], before)
        removed = store.delete_entry(conn, before["id"], change=change)
    return {"removed": removed, "undo": change.token()}


def _ensure_known(anime_id: int) -> None:
    """Anime aberto pela busca ainda pode não estar no banco."""
    if anime_id > 0:
        LIB.ensure_anime(anime_id)


@route("GET", r"/api/anime/(-?\d+)/episodes")
def api_anime_episodes(handler, match, query, body):
    anime_id = int(match.group(1))
    _ensure_known(anime_id)
    data = LIB.episodes(anime_id)
    if data is None:
        raise ApiError("Anime não encontrado.", 404)
    return data


@route("GET", r"/api/anime/(-?\d+)/franchise")
def api_anime_franchise(handler, match, query, body):
    anime_id = int(match.group(1))
    _ensure_known(anime_id)
    with store.db() as conn:
        if store.get_anime_row(conn, anime_id) is None:
            raise ApiError("Anime não encontrado.", 404)
    return LIB.franchise(anime_id)


@route("POST", r"/api/anime/(-?\d+)/watches")
def api_mark_watches(handler, match, query, body):
    anime_id = int(match.group(1))
    numbers = body.get("episodes")
    if not isinstance(numbers, list) or not numbers:
        raise ApiError("Diga quais episódios você viu.")
    if len(numbers) > 3000:
        raise ApiError("Episódios demais de uma vez.")
    _ensure_known(anime_id)
    watched_on = body.get("watchedOn", store.today_local())
    with store.db() as conn:
        entry_id, flags, change = store.mark_episodes(
            conn, anime_id, numbers, watched_on, rating=body.get("rating"),
            reaction=body.get("reaction"),
        )
        entry = store.get_entry_api(conn, entry_id)
        watches = store.watches_for_anime(conn, anime_id)
    if flags.get("added"):
        LIB.sync.trigger()
    return {"entry": entry, "flags": flags, "watches": watches, "undo": change.token()}


@route("PATCH", r"/api/watches/(\d+)")
def api_edit_watch(handler, match, query, body):
    patch = {k: body[k] for k in ("watchedOn", "rating", "reaction") if k in body}
    if not patch:
        raise ApiError("Nada para atualizar.")
    with store.db() as conn:
        watch = store.edit_watch(conn, int(match.group(1)), patch)
    return {"watch": watch}


@route("DELETE", r"/api/watches/(\d+)")
def api_delete_watch(handler, match, query, body):
    with store.db() as conn:
        anime_id, flags, change = store.delete_watch(conn, int(match.group(1)))
        entry = store.get_entry_api_by_anime(conn, anime_id)
    return {"animeId": anime_id, "entry": entry, "flags": flags, "undo": change.token()}


@route("GET", r"/api/diary")
def api_diary(handler, match, query, body):
    try:
        offset = max(0, int((query.get("offset") or ["0"])[0]))
        limit = max(1, min(int((query.get("limit") or ["300"])[0]), 1000))
    except ValueError:
        raise ApiError("Parâmetros inválidos.")
    with store.db() as conn:
        items, has_more = store.list_diary(conn, limit=limit, offset=offset)
    return {"items": items, "hasMore": has_more, "nextOffset": offset + len(items)}


@route("POST", r"/api/undo")
def api_undo(handler, match, query, body):
    with store.db() as conn:
        anime_id = store.apply_undo(conn, body.get("token"))
        entry = store.get_entry_api_by_anime(conn, anime_id)
    return {"animeId": anime_id, "entry": entry}


@route("GET", r"/api/anime/(-?\d+)")
def api_anime_detail(handler, match, query, body):
    anime_id = int(match.group(1))
    row, error = LIB.ensure_detail(anime_id)
    if row is None:
        if error:
            raise error
        raise ApiError("Anime não encontrado.", 404)
    with store.db() as conn:
        anime = store.anime_to_api(row, detail=True)
        entry_row = store.get_entry_by_anime(conn, anime_id)
        entry = store.entry_to_api(entry_row, row) if entry_row else None
        events = store.list_events(conn, anime_id)
        relations = anime.get("relations") or []
        status_map = store.library_status_map(conn, [r["id"] for r in relations])
    for rel in relations:
        rel["entry"] = status_map.get(rel["id"])
    return {
        "anime": anime,
        "entry": entry,
        "events": events,
        "warning": error.message if error else None,
    }


@route("GET", r"/api/search")
def api_search(handler, match, query, body):
    text = (query.get("q") or [""])[0].strip()[:100]
    kind = "tv" if (query.get("type") or [""])[0] == "tv" else "anime"
    if len(text) < 2:
        return {"query": text, "type": kind, "results": []}
    if kind == "tv":
        results = LIB.search(text, "tv")
        with store.db() as conn:
            status_map = store.show_status_map(conn, [r["showId"] for r in results])
        for item in results:
            item["entry"] = status_map.get(item["showId"])
        return {"query": text, "type": kind, "results": results}
    results = LIB.search(text)
    with store.db() as conn:
        status_map = store.library_status_map(conn, [m["id"] for m in results])
    items = []
    for media in results:
        item = media_to_api(media)
        item["entry"] = status_map.get(media["id"])
        items.append(item)
    return {"query": text, "type": kind, "results": items}


# ---- séries ----

@route("POST", r"/api/tv/(\d+)/open")
def api_tv_open(handler, match, query, body):
    """Série escolhida na busca: grava as temporadas e diz qual abrir (a sua, ou a T1)."""
    return LIB.resolve_show(int(match.group(1)))


def tmdb_key() -> Optional[str]:
    """Chave do TMDB: variável de ambiente (servidor) ou a colada no menu do app."""
    for name in config.TMDB_KEY_ENV:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    try:
        with store.db() as conn:
            return store.get_meta(conn, "tmdb_key") or None
    except Exception:
        return None


def _tmdb_status() -> Dict[str, Any]:
    from_env = any(os.environ.get(n, "").strip() for n in config.TMDB_KEY_ENV)
    key = tmdb_key()
    configured = bool(LIB is not None and LIB.tv is not None and LIB.tv.configured())
    return {
        "configured": configured,
        "source": "env" if from_env else ("app" if key else ("mock" if configured else None)),
        "hint": f"…{key[-4:]}" if key and len(key) > 8 else None,  # nunca devolve a chave inteira
    }


@route("GET", r"/api/settings/tmdb")
def api_tmdb_status(handler, match, query, body):
    return _tmdb_status()


@route("POST", r"/api/settings/tmdb")
def api_tmdb_save(handler, match, query, body):
    key = str(body.get("key") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9._\-]{20,600}", key):
        raise ApiError("Essa chave não parece do TMDB. Copie a 'Chave da API' ou o 'Token de leitura'.")
    if LIB.tv is None:
        raise ApiError("Séries não estão disponíveis neste servidor.", 503)
    LIB.tv.check_key(key)
    with store.db() as conn:
        store.set_meta(conn, "tmdb_key", key)
    LIB.sync.trigger()
    return _tmdb_status()


@route("DELETE", r"/api/settings/tmdb")
def api_tmdb_delete(handler, match, query, body):
    with store.db() as conn:
        store.set_meta(conn, "tmdb_key", None)
    return _tmdb_status()


@route("POST", r"/api/sync")
def api_sync(handler, match, query, body):
    started = LIB.sync.trigger(force=bool(body.get("force", True)))
    return {"started": started, "sync": LIB.sync.status()}


@route("GET", r"/api/export")
def api_export(handler, match, query, body):
    with store.db() as conn:
        data = store.export_all(conn)
    stamp = datetime.now().strftime("%Y-%m-%d")
    payload = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
    return RawResponse(
        payload,
        "application/json; charset=utf-8",
        {"Content-Disposition": f'attachment; filename="maratoma-backup-{stamp}.json"'},
    )


@route("POST", r"/api/import")
def api_import(handler, match, query, body):
    with store.db() as conn:
        counts = store.import_all(conn, body)
    LIB.sync.trigger()
    return {"imported": counts}


@route("GET", r"/api/stats")
def api_stats(handler, match, query, body):
    media = (query.get("media") or ["all"])[0]
    period = (query.get("period") or ["all"])[0]
    if not (period in ("all", "month") or re.fullmatch(r"(19|20)\d\d", period)):
        raise ApiError("Período inválido.")
    with store.db() as conn:
        return stats.compute(conn, media, period)


@route("POST", r"/api/import/(serializd)")
def api_import_watches(handler, match, query, body):
    """Registros de outro app (lista já resolvida pelo tools/importar_serializd.py)."""
    source = match.group(1)
    items = body.get("items")
    if not isinstance(items, list) or not items:
        raise ApiError("Nada para importar.")
    if len(items) > 20000:
        raise ApiError("Registros demais de uma vez.")
    pause_days = body.get("pauseAfterDays", 60)
    if not isinstance(pause_days, int) or not 0 <= pause_days <= 3650:
        raise ApiError("pauseAfterDays inválido.")
    ids = set()
    for item in items:
        if isinstance(item, dict):
            try:
                ids.add(int(item.get("animeId")))
            except (TypeError, ValueError):
                pass
    for anime_id in sorted(ids):
        # Animes do AniList entram no banco aqui. Temporada de série já vem gravada (o script abre a
        # série antes); se faltar, o item volta como problema em vez de travar a importação toda.
        if not tmdb.is_tv_id(anime_id):
            _ensure_known(anime_id)
    backup = store.backup_now(f"antes-{source}")
    with store.db() as conn:
        result = store.import_watches(conn, source, items, pause_after_days=pause_days)
    LIB.sync.trigger()
    return {"result": result, "backup": os.path.basename(backup) if backup else None}


# ---- Jellyfin (beta): avaliar ao terminar de assistir ----

@route("POST", r"/api/jellyfin/webhook")
def api_jellyfin_webhook(handler, match, query, body):
    """Recebe o evento PlaybackStop do plugin Webhook do Jellyfin (ver docs no docker-infra)."""
    if not jellyfin.configured_token():
        raise ApiError("Integração com o Jellyfin desligada (falta MARATOMA_JELLYFIN_TOKEN).", 503)
    given = handler.headers.get("X-Maratoma-Token") or (query.get("token") or [None])[0]
    if not jellyfin.token_ok(given):
        raise ApiError("Token inválido.", 401)
    event, reason = jellyfin.parse_event(body)
    if not event:
        return {"ok": True, "ignored": reason}
    with store.db() as conn:
        guess = jellyfin.match(conn, event)
        pending_id, created = store.add_jellyfin_pending(conn, event, guess)
    if pending_id is None:
        return {"ok": True, "ignored": "repetido"}
    if created:
        what = event.get("series_name") or event.get("item_name") or "algo"
        if event["kind"] == "episode":
            what += f" T{event['season'] or 1} E{event['episode']}"
        print(f"Jellyfin: terminou {what}; avaliação pendente #{pending_id}.")
        jellyfin.notify_telegram(f"🍿 Acabou: {what}. Como foi?")
    return {"ok": True, "pendingId": pending_id, "matched": guess.get("anime_id") is not None}


@route("GET", r"/api/jellyfin/pending")
def api_jellyfin_pending(handler, match, query, body):
    with store.db() as conn:
        items = store.list_jellyfin_pending(conn)
    return {"enabled": bool(jellyfin.configured_token()), "items": items}


@route("POST", r"/api/jellyfin/pending/(\d+)")
def api_jellyfin_resolve(handler, match, query, body):
    pending_id = int(match.group(1))
    action = body.get("action")
    if action == "dismiss":
        with store.db() as conn:
            store.dismiss_jellyfin_pending(conn, pending_id)
        return {"ok": True}
    if action != "rate":
        raise ApiError("Ação inválida (use 'rate' ou 'dismiss').")
    if body.get("animeId"):
        _ensure_known(_require_int(body["animeId"], "animeId"))
    with store.db() as conn:
        result = store.rate_jellyfin_pending(conn, pending_id, body)
        entry = store.get_entry_api(conn, result["entryId"])
    if result["flags"].get("added"):
        LIB.sync.trigger()
    change = result["change"]
    return {"entry": entry, "flags": result["flags"], "watch": result["watch"],
            "undo": change.token() if change else None}


@route("GET", r"/api/server-info")
def api_server_info(handler, match, query, body):
    port = STATE["port"]
    # Em container (Docker), o IP visto aqui dentro é interno; o endereço certo vem do compose.
    public = [u.strip().rstrip("/") for u in os.environ.get("MARATOMA_PUBLIC_URL", "").split(",") if u.strip()]
    return {
        "app": config.APP_NAME,
        "version": config.APP_VERSION,
        "port": port,
        "localUrl": public[0] if public else f"http://localhost:{port}",
        "lanUrls": public or [f"http://{ip}:{port}" for ip in lan_addresses()],
    }


# --------------------------------------------------------------------------
# Servidor HTTP
# --------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    server_version = f"{config.APP_NAME}/{config.APP_VERSION}"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = 60

    # Silencia o log padrão (uma linha por requisição). Erros aparecem no console.
    def log_message(self, format, *args):  # noqa: A002
        pass

    def handle(self):
        try:
            super().handle()
        except (ConnectionError, socket.timeout):
            pass

    # ---- métodos HTTP ----

    def do_GET(self):
        self._dispatch("GET")

    def do_HEAD(self):
        self._dispatch("HEAD")

    def do_POST(self):
        self._dispatch("POST")

    def do_PATCH(self):
        self._dispatch("PATCH")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def do_PUT(self):
        self._send_json({"error": "Método não suportado."}, 405)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Allow", "GET, HEAD, POST, PATCH, DELETE")
        self.send_header("Content-Length", "0")
        self.end_headers()

    # ---- roteamento ----

    def _dispatch(self, method: str) -> None:
        parts = urlsplit(self.path)
        path = parts.path
        self._raw_body = b""
        try:
            if method in ("POST", "PATCH", "DELETE"):
                # Lê o corpo sempre (mesmo se a rota não existir) para não bagunçar a conexão.
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    length = -1
                if length < 0 or length > config.MAX_REQUEST_BYTES:
                    self.close_connection = True
                    self._send_json({"error": "Requisição inválida ou grande demais."}, 413)
                    return
                self._raw_body = self.rfile.read(length) if length else b""
            if path.startswith("/api/"):
                self._dispatch_api(method if method != "HEAD" else "GET", path, parse_qs(parts.query))
            elif path.startswith("/covers/"):
                self._serve_cover(path, head=(method == "HEAD"))
            elif method in ("GET", "HEAD"):
                self._serve_static(path, head=(method == "HEAD"))
            else:
                self._send_json({"error": "Método não suportado."}, 405)
        except ConnectionError:
            pass
        except Exception:
            traceback.print_exc()
            try:
                self._send_json({"error": "Erro interno do servidor."}, 500)
            except Exception:
                pass

    def _dispatch_api(self, method: str, path: str, query: Dict[str, List[str]]) -> None:
        allowed = False
        for route_method, regex, fn in ROUTES:
            match = regex.fullmatch(path)
            if not match:
                continue
            allowed = True
            if route_method != method:
                continue
            try:
                body = self._read_json() if method in ("POST", "PATCH", "PUT") else {}
                result = fn(self, match, query, body)
            except ApiError as exc:
                self._send_json({"error": exc.message, **exc.extra}, exc.status)
                return
            except store.StoreError as exc:
                self._send_json({"error": exc.message}, exc.status)
                return
            except AniListError as exc:
                status = {"offline": 503, "rate_limit": 429, "not_found": 404, "ssl": 502,
                          "no_key": 409, "auth": 400}.get(exc.kind, 502)
                extra = {"kind": exc.kind}
                if exc.retry_after:
                    extra["retryAfter"] = exc.retry_after
                self._send_json({"error": exc.message, **extra}, status)
                return
            if isinstance(result, RawResponse):
                self._send_bytes(result.body, result.content_type, result.status, result.headers)
            elif isinstance(result, tuple):
                self._send_json(result[1], result[0])
            else:
                self._send_json(result, 200)
            return
        if allowed:
            self._send_json({"error": "Método não suportado."}, 405)
        else:
            self._send_json({"error": "Rota não encontrada."}, 404)

    def _read_json(self) -> Dict[str, Any]:
        raw = getattr(self, "_raw_body", b"")
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise ApiError("JSON inválido.")
        if not isinstance(data, dict):
            raise ApiError("O corpo da requisição deve ser um objeto JSON.")
        return data

    # ---- respostas ----

    def _send_bytes(self, body: bytes, content_type: str, status: int = 200,
                    headers: Optional[Dict[str, str]] = None, head: bool = False) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if not head and self.command != "HEAD":
            self.wfile.write(body)

    def _send_json(self, obj: Any, status: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send_bytes(body, "application/json; charset=utf-8", status, {"Cache-Control": "no-store"})

    def _serve_cover(self, path: str, head: bool = False) -> None:
        match = re.fullmatch(r"/covers/(\d+)", path)
        if not match:
            self._send_bytes(b"", "text/plain; charset=utf-8", 404, head=head)
            return
        anime_id = int(match.group(1))
        with store.db() as conn:
            row = store.get_anime_row(conn, anime_id)
        url = row["cover_url"] if row else None
        file_path = None
        if url:
            file_path = library.cached_cover(anime_id, url) or library.download_cover(anime_id, url, timeout=8)
        if not file_path:
            self._send_bytes(b"", "text/plain; charset=utf-8", 404, {"Cache-Control": "no-store"}, head=head)
            return
        ctype = MIME_TYPES.get(file_path.suffix.lower(), "application/octet-stream")
        self._send_bytes(file_path.read_bytes(), ctype, 200, {"Cache-Control": "public, max-age=604800"}, head=head)

    def _serve_static(self, raw_path: str, head: bool = False) -> None:
        rel = unquote(raw_path).lstrip("/")
        if rel == "":
            rel = "index.html"
        web_root = config.WEB_DIR.resolve()
        try:
            target = (web_root / rel).resolve()
        except (OSError, ValueError):
            target = None
        if target is None or (target != web_root and web_root not in target.parents):
            self._send_bytes("Não encontrado.".encode("utf-8"), "text/plain; charset=utf-8", 404, head=head)
            return
        if target.is_dir():
            target = target / "index.html"
        if not target.is_file():
            self._send_bytes("Não encontrado.".encode("utf-8"), "text/plain; charset=utf-8", 404, head=head)
            return
        suffix = target.suffix.lower()
        ctype = MIME_TYPES.get(suffix, "application/octet-stream")
        headers = {"Cache-Control": "no-cache" if suffix in (".html", ".js", ".css", ".webmanifest") else "public, max-age=86400"}
        if suffix == ".html":
            headers["Content-Security-Policy"] = CSP
            headers["Referrer-Policy"] = "no-referrer"
        self._send_bytes(target.read_bytes(), ctype, 200, headers, head=head)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # No Windows, reaproveitar a porta permitiria dois servidores na mesma porta.
    allow_reuse_address = os.name != "nt"


# --------------------------------------------------------------------------
# Inicialização
# --------------------------------------------------------------------------

def is_maratoma_running(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1.5) as resp:
            return json.loads(resp.read().decode("utf-8")).get("app") == config.APP_NAME
    except Exception:
        return False


def configure_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Maratoma — servidor local do seu diário de animes.")
    parser.add_argument("--port", type=int, default=config.DEFAULT_PORT, help="porta (padrão: 8765)")
    parser.add_argument("--host", default=config.DEFAULT_HOST,
                        help="endereço (padrão: 0.0.0.0 = rede local; use 127.0.0.1 para só este PC)")
    parser.add_argument("--data-dir", help="pasta dos dados (padrão: ./data)")
    parser.add_argument("--no-browser", action="store_true", help="não abrir o navegador ao ligar")
    parser.add_argument("--no-seed", action="store_true", help="começar com a lista vazia")
    parser.add_argument("--mock", metavar="ARQUIVO", help="usar um AniList simulado (arquivo JSON), sem internet")
    return parser.parse_args(argv)


def build_server(args: argparse.Namespace) -> Tuple[Optional[Server], int, bool]:
    """Devolve (servidor, porta, já_estava_rodando)."""
    for port in range(args.port, args.port + 10):
        try:
            return Server((args.host, port), Handler), port, False
        except OSError:
            if port == args.port and is_maratoma_running(port):
                return None, port, True
    return None, args.port, False


def print_banner(port: int, host: str) -> None:
    line = "=" * 58
    print(line)
    print(f"  {config.APP_NAME} v{config.APP_VERSION} - seu diário de animes")
    print(line)
    print(f"  No PC:       http://localhost:{port}")
    if host in ("0.0.0.0", ""):
        ips = lan_addresses()
        if ips:
            print(f"  No celular:  http://{ips[0]}:{port}   (mesmo Wi-Fi)")
            for ip in ips[1:3]:
                print(f"               http://{ip}:{port}")
        else:
            print("  No celular:  (não achei o IP da rede; confira se o PC está no Wi-Fi/cabo)")
    print(f"  Dados:       {config.DATA_DIR}")
    print(line)
    print("  Deixe esta janela aberta enquanto usa.")
    print("  Para desligar: feche a janela ou aperte Ctrl+C.")
    print()


def main(argv: Optional[List[str]] = None) -> int:
    global LIB
    configure_console()
    args = parse_args(argv)
    if args.data_dir:
        config.DATA_DIR = Path(args.data_dir).expanduser().resolve()
    if "onedrive" in str(config.DATA_DIR).lower():
        print("  Aviso: a pasta de dados está dentro do OneDrive. Se der erro de 'banco travado',")
        print("  mova a pasta do Maratoma para fora do OneDrive (ex.: C:\\Maratoma).")

    info = store.init_db(seed=not args.no_seed)
    if info.get("backup"):
        print(f"  Banco atualizado. Cópia de segurança em: {info['backup']}")
    if args.mock:
        client = MockAniListClient(args.mock)
        titles = MockEpisodeTitles(str(Path(args.mock).with_name("episodes_mock.json")))
        tv_fixture = Path(args.mock).with_name("tmdb_mock.json")
        tv = tmdb.MockTMDBClient(str(tv_fixture)) if tv_fixture.exists() else None
    else:
        client = AniListClient()
        titles = EpisodeTitles()
        tv = tmdb.TMDBClient(tmdb_key)
    LIB = library.Library(client, titles, tv)

    httpd, port, already = build_server(args)
    local_url = f"http://localhost:{port}"
    if already:
        print(f"O {config.APP_NAME} já está ligado em {local_url}. Abrindo o navegador...")
        if not args.no_browser:
            webbrowser.open(local_url)
        return 0
    if httpd is None:
        print(f"Não consegui usar as portas {args.port} a {args.port + 9}. Feche outros programas ou use --port.")
        return 1

    STATE["port"] = port
    print_banner(port, args.host)
    LIB.sync.trigger()
    threading.Thread(target=backup_loop, name="maratoma-backup", daemon=True).start()
    if not args.no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(local_url)).start()
    try:
        httpd.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("\nDesligando o Maratoma. Até a próxima maratona!")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
