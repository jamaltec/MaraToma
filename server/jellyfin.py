"""Integração com o Jellyfin (beta): avaliar assim que termina de assistir.

Fluxo:
  1. O plugin oficial "Webhook" do Jellyfin manda um POST quando um vídeo para
     (evento PlaybackStop) para /api/jellyfin/webhook.
  2. Se o vídeo foi até o fim, o Maratoma acha o anime/série da sua lista e guarda
     uma "avaliação pendente" (tabela jellyfin_pending).
  3. O app (no celular) mostra o pop-up "Acabou no Jellyfin" com a escala de
     comentários (ABSOLUTE CINEMA ... Perdi meu tempo) e a data. Opcional: aviso no Telegram.

Tudo aqui é só biblioteca padrão. Desligado enquanto MARATOMA_JELLYFIN_TOKEN não existir.
"""
from __future__ import annotations

import hmac
import json
import os
import sqlite3
import threading
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

import anilist
import config

TOKEN_ENV = "MARATOMA_JELLYFIN_TOKEN"
TELEGRAM_TOKEN_ENV = "MARATOMA_TELEGRAM_BOT_TOKEN"
TELEGRAM_CHAT_ENV = "MARATOMA_TELEGRAM_CHAT_ID"

# Parou depois de ver pelo menos isto do vídeo = conta como "terminou",
# mesmo que o Jellyfin não mande PlayedToCompletion (ex.: pulou os créditos).
FINISHED_RATIO = 0.85

KINDS = {"Episode": "episode", "Movie": "movie"}


# --------------------------------------------------------------------------
# Token do webhook
# --------------------------------------------------------------------------

def configured_token() -> Optional[str]:
    value = (os.environ.get(TOKEN_ENV) or "").strip()
    return value or None


def token_ok(given: Optional[str]) -> bool:
    expected = configured_token()
    if not expected or not given:
        return False
    return hmac.compare_digest(expected.encode("utf-8"), given.strip().encode("utf-8"))


# --------------------------------------------------------------------------
# Leitura do evento (função pura, fácil de testar)
# --------------------------------------------------------------------------

def _truthy(value: Any) -> bool:
    # O modelo do plugin (Handlebars em C#) escreve booleanos como "True"/"False".
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("true", "1", "yes", "sim")


def _int_or_none(value: Any) -> Optional[int]:
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return n


def parse_event(payload: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], str]:
    """Lê o JSON do webhook. Devolve (evento, motivo). Evento None = ignorar, com o motivo."""
    if not isinstance(payload, dict):
        return None, "corpo inválido"
    ntype = str(payload.get("NotificationType") or payload.get("event") or "")
    if ntype and ntype != "PlaybackStop":
        return None, f"evento {ntype} ignorado"
    kind = KINDS.get(str(payload.get("ItemType") or ""))
    if not kind:
        return None, "só episódios e filmes"
    completed = _truthy(payload.get("PlayedToCompletion"))
    if not completed:
        pos = _int_or_none(payload.get("PlaybackPositionTicks")) or 0
        total = _int_or_none(payload.get("RunTimeTicks")) or 0
        completed = total > 0 and pos / total >= FINISHED_RATIO
    if not completed:
        return None, "parou antes do fim"
    name = str(payload.get("Name") or "").strip()
    series = str(payload.get("SeriesName") or "").strip() if kind == "episode" else ""
    episode = _int_or_none(payload.get("EpisodeNumber")) if kind == "episode" else 1
    if kind == "episode" and (not series or not episode or episode < 1):
        return None, "episódio sem série ou sem número"
    return {
        "kind": kind,
        "item_id": str(payload.get("ItemId") or "").strip() or None,
        "series_name": series or None,
        "item_name": name or None,
        "season": _int_or_none(payload.get("SeasonNumber")) if kind == "episode" else None,
        "episode": episode,
        "year": _int_or_none(payload.get("Year")),
        "user": str(payload.get("NotificationUsername") or "").strip() or None,
    }, "ok"


# --------------------------------------------------------------------------
# Achar o anime/série na sua lista
# --------------------------------------------------------------------------

STATUS_RANK = {"watching": 0, "paused": 1, "planning": 2, "completed": 3, "dropped": 4}


def _media_dict(row: sqlite3.Row) -> Dict[str, Any]:
    try:
        synonyms = json.loads(row["synonyms"] or "[]")
    except ValueError:
        synonyms = []
    return {"title_romaji": row["title_romaji"], "title_english": row["title_english"],
            "title_native": row["title_native"], "synonyms": synonyms}


def _all_rows(conn: sqlite3.Connection, profile_id: int) -> List[sqlite3.Row]:
    """Todos os animes/temporadas conhecidos, com o status na sua lista (NULL = fora da lista).

    Inclui as temporadas que ainda não estão na lista (ex.: T2 de uma série em que você está na T1).
    """
    return conn.execute(
        """SELECT a.*, e.status AS entry_status FROM anime a
           LEFT JOIN entries e ON e.anime_id = a.id AND e.profile_id = ?""",
        (profile_id,),
    ).fetchall()


def _rank(row: sqlite3.Row) -> int:
    return STATUS_RANK.get(row["entry_status"], 9)


def _by_season(rows: List[sqlite3.Row], season: Optional[int], episode: int
               ) -> Optional[Tuple[sqlite3.Row, int]]:
    """Escolhe a temporada certa e o número do episódio nela.

    O Jellyfin (TVDB/TMDB) às vezes junta tudo na temporada 1 (ex.: S01E30), enquanto
    o AniList separa cada temporada. Nesse caso, desconta os episódios das temporadas anteriores.
    """
    # Uma linha por temporada: se duas baterem (ex.: outra franquia com nome parecido), vale a da lista.
    per_season: Dict[int, sqlite3.Row] = {}
    for r in rows:
        n = r["season_number"]
        if n and (n not in per_season or _rank(r) < _rank(per_season[n])):
            per_season[n] = r
    numbered = [per_season[n] for n in sorted(per_season)]
    if season:
        exact = [r for r in numbered if r["season_number"] == season]
        if exact and (not exact[0]["episodes"] or episode <= exact[0]["episodes"]):
            return exact[0], episode
    if numbered and (season in (None, 1)):
        left = episode
        for r in numbered:
            total = r["episodes"]
            if not total or left <= total:
                return r, left
            left -= total
    if len(rows) == 1 and not season:
        return rows[0], episode
    return None


def match(conn: sqlite3.Connection, event: Dict[str, Any], profile_id: int = config.DEFAULT_PROFILE_ID
          ) -> Dict[str, Any]:
    """Devolve {anime_id, episode, sure} (anime_id None = não achou; o app pergunta qual é)."""
    query = event.get("series_name") or event.get("item_name") or ""
    rows = [r for r in _all_rows(conn, profile_id) if anilist.title_matches(_media_dict(r), query)]
    if event["kind"] == "movie":
        movies = [r for r in rows if (r["format"] or "") == "MOVIE"] or rows
        if event.get("year"):
            near = [r for r in movies if r["season_year"] and abs(int(r["season_year"]) - event["year"]) <= 1]
            movies = near or movies
        if movies:
            best = sorted(movies, key=_rank)[0]
            return {"anime_id": best["id"], "episode": 1, "sure": len(movies) == 1 or _rank(best) < 9}
        return {"anime_id": None, "episode": 1, "sure": False}

    # Episódio: as séries do TMDB se agrupam por show_id; os animes, pelas temporadas da lista.
    groups: Dict[Any, List[sqlite3.Row]] = {}
    for r in rows:
        if (r["format"] or "") == "MOVIE":
            continue
        key = ("tv", r["show_id"]) if r["media_type"] == "tv" else ("anime", None)
        groups.setdefault(key, []).append(r)
    found: List[Tuple[sqlite3.Row, int, int]] = []
    for group in groups.values():
        # Só vale um grupo em que pelo menos uma temporada está na sua lista.
        group_rank = min(_rank(r) for r in group)
        if group_rank == 9:
            continue
        hit = _by_season(group, event.get("season"), event["episode"])
        if hit:
            found.append((hit[0], hit[1], group_rank))
    if not found:
        return {"anime_id": None, "episode": event["episode"], "sure": False}
    found.sort(key=lambda h: h[2])
    best, number, _ = found[0]
    return {"anime_id": best["id"], "episode": number, "sure": len(found) == 1}


# --------------------------------------------------------------------------
# Aviso no Telegram (opcional)
# --------------------------------------------------------------------------

def telegram_configured() -> bool:
    return bool(os.environ.get(TELEGRAM_TOKEN_ENV) and os.environ.get(TELEGRAM_CHAT_ENV))


def _app_url() -> Optional[str]:
    urls = [u.strip().rstrip("/") for u in os.environ.get("MARATOMA_PUBLIC_URL", "").split(",") if u.strip()]
    return urls[0] if urls else None


def notify_telegram(text: str) -> None:
    """Manda a mensagem numa thread separada: o webhook responde na hora, mesmo sem internet."""
    if not telegram_configured():
        return
    url = _app_url()
    body = text + (f"\nAvaliar: {url}/#jellyfin" if url else "")

    def send():
        try:
            data = urllib.parse.urlencode({
                "chat_id": os.environ[TELEGRAM_CHAT_ENV], "text": body, "disable_web_page_preview": "true",
            }).encode("utf-8")
            req = urllib.request.Request(
                f"https://api.telegram.org/bot{os.environ[TELEGRAM_TOKEN_ENV]}/sendMessage", data=data,
                headers={"User-Agent": config.USER_AGENT},
            )
            urllib.request.urlopen(req, timeout=config.HTTP_TIMEOUT).close()
        except Exception as exc:  # aviso é extra: nunca derruba nada
            print(f"Jellyfin: não consegui avisar no Telegram ({exc.__class__.__name__}).")

    threading.Thread(target=send, daemon=True).start()
