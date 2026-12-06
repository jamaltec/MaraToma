"""Séries: cliente do TMDB (https://www.themoviedb.org).

Segue o mesmo padrão dos animes: cada TEMPORADA vira uma linha na tabela "anime"
(um card por temporada, abas T1, T2..., episódio por episódio). O ID da linha é
config.TV_ID_BASE + ID da temporada no TMDB, para nunca bater com um ID do AniList.

Precisa de uma chave grátis do TMDB (uso pessoal). Só biblioteca padrão.
Também traz um cliente simulado (MockTMDBClient) para testes sem internet.
"""
from __future__ import annotations

import json
import re
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional

import config
from anilist import AniListError
from episode_titles import _clean_title

SITE_URL = "https://www.themoviedb.org"
APPEND_MAX = 20  # o TMDB aceita até 20 itens em append_to_response


class TMDBError(AniListError):
    """Erro ao falar com o TMDB.

    kind: "no_key" | "auth" | "offline" | "rate_limit" | "not_found" | "ssl" | "error"
    (Herda de AniListError para o servidor tratar os dois do mesmo jeito.)
    """


NO_KEY_MESSAGE = "Para buscar séries, cole a sua chave do TMDB no menu ⋯ > Séries (TMDB)."


# --------------------------------------------------------------------------
# IDs
# --------------------------------------------------------------------------

def tv_id(tmdb_season_id: int) -> int:
    return config.TV_ID_BASE + int(tmdb_season_id)


def is_tv_id(anime_id: Any) -> bool:
    try:
        return int(anime_id) >= config.TV_ID_BASE
    except (TypeError, ValueError):
        return False


def image(path: Optional[str], size: str) -> Optional[str]:
    if not path or not isinstance(path, str):
        return None
    return f"{config.TMDB_IMAGE_URL}/{size}{path}"


def _year(value: Any) -> Optional[int]:
    if isinstance(value, str) and re.match(r"^\d{4}", value):
        return int(value[:4])
    return None


def _date(value: Any) -> Optional[str]:
    if isinstance(value, str) and re.match(r"^\d{4}-\d{2}-\d{2}", value):
        return value[:10]
    return None


def _score(vote_average: Any, vote_count: Any = 1) -> Optional[int]:
    """0 a 10 do TMDB -> 0 a 100, igual ao averageScore do AniList."""
    try:
        v = float(vote_average or 0)
        n = int(vote_count if vote_count is not None else 1)
    except (TypeError, ValueError):
        return None
    return int(round(v * 10)) if v > 0 and n > 0 else None


def _clean_text(text: Any) -> str:
    if not isinstance(text, str):
        return ""
    return re.sub(r"\n{3,}", "\n\n", text.replace("\r\n", "\n")).strip()


# --------------------------------------------------------------------------
# Normalização: resposta do TMDB -> formato do Maratoma
# --------------------------------------------------------------------------

def _english(details: Dict[str, Any]) -> Dict[str, str]:
    """Nome e sinopse em inglês, tirados das traduções que vêm junto com a série."""
    found = {}
    for t in ((details.get("translations") or {}).get("translations") or []):
        if t.get("iso_639_1") != "en":
            continue
        data = t.get("data") or {}
        if t.get("iso_3166_1") == "US" or not found:
            found = {"name": (data.get("name") or "").strip(), "overview": _clean_text(data.get("overview"))}
    if not found.get("name") and details.get("original_language") == "en":
        found["name"] = details.get("original_name") or ""
    return found


def normalize_search_item(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Resultado de busca: é a SÉRIE (as temporadas são buscadas quando você abre)."""
    name = raw.get("name") or raw.get("original_name") or ""
    original = raw.get("original_name") or ""
    return {
        "id": None,
        "showId": raw.get("id"),
        "mediaType": "tv",
        "title": {"english": name, "romaji": None, "native": original if original != name else None},
        "format": "TV",
        "status": None,
        "episodes": None,
        "duration": None,
        "season": None,
        "seasonYear": _year(raw.get("first_air_date")),
        "averageScore": _score(raw.get("vote_average"), raw.get("vote_count")),
        "cover": {"url": image(raw.get("poster_path"), "w342"), "color": None, "local": None},
        "siteUrl": f"{SITE_URL}/tv/{raw.get('id')}",
    }


def _season_status(number: int, episodes: List[Dict[str, Any]], details: Dict[str, Any], today: str,
                   air_date: Optional[str]) -> str:
    aired = [e for e in episodes if _date(e.get("air_date")) and _date(e.get("air_date")) <= today]
    if not episodes:
        return "FINISHED" if air_date and air_date <= today and details.get("status") in ("Ended", "Canceled") \
            else "NOT_YET_RELEASED"
    if not aired:
        return "NOT_YET_RELEASED"
    if len(aired) < len(episodes):
        return "RELEASING"
    nxt = details.get("next_episode_to_air") or {}
    if nxt.get("season_number") == number:
        return "RELEASING"
    return "FINISHED"


def normalize_show(details: Dict[str, Any], seasons_pt: Dict[int, Dict[str, Any]],
                   seasons_en: Optional[Dict[int, Dict[str, Any]]] = None,
                   today: Optional[str] = None) -> Dict[str, Any]:
    """Uma série com todas as temporadas, prontas para gravar (store.save_tv_show)."""
    today = today or date.today().isoformat()
    seasons_en = seasons_en or {}
    show_id = int(details["id"])
    en = _english(details)
    name_pt = (details.get("name") or "").strip() or en.get("name") or details.get("original_name") or ""
    name_en = en.get("name") or name_pt
    original = details.get("original_name") or ""
    show_overview = _clean_text(details.get("overview")) or en.get("overview", "")
    genres = [g.get("name") for g in details.get("genres") or [] if g.get("name")]
    networks = [n.get("name") for n in details.get("networks") or [] if n.get("name")][:3]
    runtimes = [r for r in details.get("episode_run_time") or [] if isinstance(r, int) and r > 0]
    imdb = ((details.get("external_ids") or {}).get("imdb_id")) or None

    seasons = []
    for s in details.get("seasons") or []:
        number = s.get("season_number")
        if not isinstance(number, int) or not s.get("id"):
            continue
        raw = seasons_pt.get(number) or {}
        raw_en = seasons_en.get(number) or {}
        en_by_num = {e.get("episode_number"): e for e in raw_en.get("episodes") or []}
        eps_raw = [e for e in raw.get("episodes") or [] if isinstance(e.get("episode_number"), int)
                   and e["episode_number"] >= 1]
        eps_raw.sort(key=lambda e: e["episode_number"])
        episodes = []
        for e in eps_raw:
            n = e["episode_number"]
            other = en_by_num.get(n) or {}
            episodes.append({
                "number": n,
                "title": _clean_title(e.get("name"), other.get("name")),
                "title_japanese": None,
                "aired": _date(e.get("air_date")),
                "filler": False,
                "recap": False,
                "runtime": e.get("runtime") if isinstance(e.get("runtime"), int) else None,
            })
        air_date = _date(raw.get("air_date") or s.get("air_date"))
        status = _season_status(number, eps_raw, details, today, air_date)
        upcoming = next((e for e in episodes if not e["aired"] or e["aired"] > today), None)
        next_airing = None
        if upcoming:
            next_airing = {"episode": upcoming["number"], "airingAt": None, "airingDate": upcoming["aired"]}
        ep_runtimes = sorted(e["runtime"] for e in episodes if e.get("runtime"))
        duration = runtimes[0] if runtimes else (ep_runtimes[len(ep_runtimes) // 2] if ep_runtimes else None)
        last_aired = max((e["aired"] for e in episodes if e["aired"] and e["aired"] <= today), default=None)
        count = len(episodes) or (s.get("episode_count") if isinstance(s.get("episode_count"), int) else None)
        seasons.append({
            "id": tv_id(s["id"]),
            "tmdb_season_id": int(s["id"]),
            "season_number": number if number >= 1 else None,
            "tmdb_season_number": number,
            "media_type": "tv",
            "show_id": show_id,
            "imdb_id": imdb,
            # Séries: title_english = nome em português (o que aparece), title_romaji = inglês,
            # title_native = nome original. O front não usa a opção Inglês/Romaji nas séries.
            "title_romaji": name_en,
            "title_english": name_pt,
            "title_native": original if original not in (name_pt, name_en) else None,
            "synonyms": [],
            "format": "TV",
            "status": status,
            "episodes": count or None,
            "duration": duration,
            "season": None,
            "season_year": _year(air_date),
            "start_date": air_date,
            "end_date": last_aired if status == "FINISHED" else None,
            "genres": genres,
            "studios": networks,
            "average_score": _score(raw.get("vote_average")) or _score(details.get("vote_average"),
                                                                      details.get("vote_count")),
            "description": _clean_text(raw.get("overview")) or show_overview,
            "cover_url": image(raw.get("poster_path") or s.get("poster_path") or details.get("poster_path"), "w500"),
            "cover_color": None,
            "banner_url": image(details.get("backdrop_path"), "w1280"),
            "site_url": f"{SITE_URL}/tv/{show_id}/season/{number}",
            "next_airing": next_airing,
            "relations": [],
            "episodes_list": episodes,
        })
    seasons.sort(key=lambda r: r["tmdb_season_number"])
    return {
        "show": {"id": show_id, "name": name_pt, "nameEnglish": name_en, "imdbId": imdb,
                 "status": details.get("status")},
        "seasons": seasons,
    }


# --------------------------------------------------------------------------
# Cliente de verdade
# --------------------------------------------------------------------------

class TMDBClient:
    mode = "online"
    min_interval = 0.06  # o TMDB aguenta ~40 por segundo; ficamos bem abaixo

    def __init__(self, key_getter: Callable[[], Optional[str]]):
        self.key_getter = key_getter
        self._lock = threading.Lock()
        self._last = 0.0

    def configured(self) -> bool:
        return bool(self.key_getter())

    def _request(self, path: str, params: Dict[str, Any], key: Optional[str]) -> Dict[str, Any]:
        if not key:
            raise TMDBError(NO_KEY_MESSAGE, "no_key")
        params = dict(params)
        headers = {"Accept": "application/json", "User-Agent": config.USER_AGENT}
        if key.startswith("eyJ"):  # "Token de leitura" (v4), mais comprido
            headers["Authorization"] = f"Bearer {key}"
        else:                       # "Chave da API" (v3), 32 letras e números
            params["api_key"] = key
        url = f"{config.TMDB_URL}{path}?{urllib.parse.urlencode(params)}"
        for attempt in range(4):
            with self._lock:
                wait = self._last + self.min_interval - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
                self._last = time.monotonic()
            req = urllib.request.Request(url, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=config.HTTP_TIMEOUT,
                                            context=ssl.create_default_context()) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                if exc.code == 429 and attempt < 3:
                    retry = exc.headers.get("Retry-After") if exc.headers else None
                    time.sleep(min(10.0, float(retry)) if retry and str(retry).isdigit() else 1.5 * (attempt + 1))
                    continue
                if exc.code >= 500 and attempt < 2:
                    time.sleep(1.0)
                    continue
                if exc.code == 401:
                    raise TMDBError("O TMDB recusou a chave. Confira se copiou a chave inteira.", "auth")
                if exc.code == 404:
                    raise TMDBError("Não encontrei essa série no TMDB.", "not_found")
                if exc.code == 429:
                    raise TMDBError("O TMDB pediu uma pausa. Tente de novo em instantes.", "rate_limit", 10)
                raise TMDBError(f"O TMDB respondeu com erro {exc.code}.", "error")
            except urllib.error.URLError as exc:
                if isinstance(getattr(exc, "reason", None), ssl.SSLCertVerificationError):
                    raise TMDBError("Falha no certificado de segurança ao acessar o TMDB.", "ssl")
                raise TMDBError("Sem conexão com o TMDB. Confira a internet do servidor.", "offline")
            except (TimeoutError, OSError):
                raise TMDBError("Sem conexão com o TMDB (tempo esgotado).", "offline")
            except ValueError:
                raise TMDBError("O TMDB mandou uma resposta inválida. Tente de novo.", "error")
        raise TMDBError("O TMDB não respondeu.", "error")

    def _get(self, path: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return self._request(path, params or {}, self.key_getter())

    def check_key(self, key: str) -> None:
        """Testa uma chave antes de salvar (levanta TMDBError se não servir)."""
        self._request("/configuration", {}, key)

    def search(self, query: str, limit: int = 20) -> List[Dict[str, Any]]:
        data = self._get("/search/tv", {"query": query, "language": config.TMDB_LANGUAGE,
                                        "include_adult": "false", "page": 1})
        return [normalize_search_item(r) for r in (data.get("results") or [])[:limit] if r.get("id")]

    def _seasons(self, show_id: int, numbers: List[int], language: str) -> Dict[int, Dict[str, Any]]:
        out: Dict[int, Dict[str, Any]] = {}
        for i in range(0, len(numbers), APPEND_MAX):
            chunk = numbers[i:i + APPEND_MAX]
            data = self._get(f"/tv/{show_id}", {
                "language": language,
                "append_to_response": ",".join(f"season/{n}" for n in chunk),
            })
            for n in chunk:
                if isinstance(data.get(f"season/{n}"), dict):
                    out[n] = data[f"season/{n}"]
        return out

    def fetch_show(self, show_id: int) -> Dict[str, Any]:
        """Série + temporadas + episódios (títulos em português; inglês quando falta tradução)."""
        details = self._get(f"/tv/{int(show_id)}", {"language": config.TMDB_LANGUAGE,
                                                    "append_to_response": "external_ids,translations"})
        numbers = sorted({s["season_number"] for s in details.get("seasons") or []
                          if isinstance(s.get("season_number"), int)})
        seasons_pt = self._seasons(int(show_id), numbers, config.TMDB_LANGUAGE)
        missing = [n for n, raw in seasons_pt.items()
                   if any(not _clean_title(e.get("name")) for e in raw.get("episodes") or [])]
        seasons_en = self._seasons(int(show_id), missing, "en-US") if missing else {}
        return normalize_show(details, seasons_pt, seasons_en)


# --------------------------------------------------------------------------
# Cliente simulado (testes e --mock)
# --------------------------------------------------------------------------

class MockTMDBClient(TMDBClient):
    """Responde com um arquivo JSON no formato do TMDB (ver tests/fixtures/tmdb_mock.json)."""

    mode = "mock"
    min_interval = 0.0

    def __init__(self, fixture_path: str, key: Optional[str] = "mock-key"):
        super().__init__(lambda: self.key)
        self.key = key
        self.data = json.loads(Path(fixture_path).read_text(encoding="utf-8"))
        self.calls: List[str] = []
        self.fail_with: Optional[TMDBError] = None

    def _request(self, path: str, params: Dict[str, Any], key: Optional[str]) -> Dict[str, Any]:
        if not key:
            raise TMDBError(NO_KEY_MESSAGE, "no_key")
        if key == "chave-errada":
            raise TMDBError("O TMDB recusou a chave. Confira se copiou a chave inteira.", "auth")
        if self.fail_with:
            raise self.fail_with
        self.calls.append(path)
        if path == "/configuration":
            return {"images": {}}
        if path == "/search/tv":
            q = str(params.get("query", "")).lower()
            results = [r for r in self.data.get("search", []) if q in (r.get("name") or "").lower()
                       or q in (r.get("original_name") or "").lower()]
            return {"results": results}
        m = re.fullmatch(r"/tv/(\d+)", path)
        if not m or m.group(1) not in self.data.get("tv", {}):
            raise TMDBError("Não encontrei essa série no TMDB.", "not_found")
        show = dict(self.data["tv"][m.group(1)])
        lang_key = "seasons_en" if params.get("language") == "en-US" else "seasons"
        appended = [a for a in str(params.get("append_to_response", "")).split(",") if a]
        for a in appended:
            if a.startswith("season/"):
                raw = self.data.get(lang_key, {}).get(m.group(1), {}).get(a.split("/", 1)[1])
                if raw is not None:
                    show[a] = raw
        return show
