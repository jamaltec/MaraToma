"""Títulos e datas de cada episódio.

O AniList só informa quantos episódios existem. Para o nome de cada um, o Maratoma
pergunta (nesta ordem) a:
  1. Kitsu  (https://kitsu.io)   aceita o ID do AniList direto
  2. Jikan  (https://jikan.moe)  API pública do MyAnimeList, usa o ID do MAL
Os dois são gratuitos e sem cadastro. Só biblioteca padrão.
"""
from __future__ import annotations

import json
import re
import ssl
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import config

KITSU_URL = "https://kitsu.io/api/edge"
JIKAN_URL = "https://api.jikan.moe/v4"

GENERIC_TITLE = re.compile(r"^\s*(episode|episódio|episodio|ep\.?)\s*\d+\s*$", re.IGNORECASE)


class EpisodeSourceError(Exception):
    """kind: "offline" | "rate_limit" | "not_found" | "error" """

    def __init__(self, message: str, kind: str = "error"):
        super().__init__(message)
        self.message = message
        self.kind = kind


def _date_only(value: Any) -> Optional[str]:
    if not value or not isinstance(value, str) or len(value) < 10:
        return None
    return value[:10]


SMALL_WORDS = {"a", "an", "the", "of", "in", "on", "at", "to", "and", "or", "for", "vs", "by", "from", "with", "is"}


def _fix_caps(text: str) -> str:
    """'INSIDE THE GARBAGE BAG' -> 'Inside the Garbage Bag' (só se estiver tudo em maiúsculas)."""
    letters = [c for c in text if c.isalpha()]
    if len(letters) < 4 or not all(c.isupper() for c in letters if c.isascii()):
        return text
    words = text.lower().split(" ")
    out = []
    for i, word in enumerate(words):
        prev = out[-1] if out else ""
        starts = i == 0 or prev.endswith((":", "/", "-", "!", "?", "."))
        if word in SMALL_WORDS and not starts:
            out.append(word)
        else:
            out.append(word[:1].upper() + word[1:])
    return " ".join(out)


def _clean_title(*candidates: Any) -> Optional[str]:
    for value in candidates:
        if isinstance(value, str):
            text = " ".join(value.split())
            if text and not GENERIC_TITLE.match(text):
                return _fix_caps(text)
    return None


class _HttpSource:
    name = "?"
    min_interval = 0.3
    timeout = config.HTTP_TIMEOUT
    accept = "application/json"

    def __init__(self):
        self._lock = threading.Lock()
        self._last = 0.0

    def _get(self, url: str) -> Dict[str, Any]:
        for attempt in range(4):
            with self._lock:
                wait = self._last + self.min_interval - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
                self._last = time.monotonic()
            req = urllib.request.Request(url, headers={"User-Agent": config.USER_AGENT, "Accept": self.accept})
            try:
                with urllib.request.urlopen(req, timeout=self.timeout, context=ssl.create_default_context()) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                if exc.code == 429 and attempt < 3:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                if exc.code >= 500 and attempt < 2:
                    time.sleep(1.0)
                    continue
                if exc.code == 404:
                    raise EpisodeSourceError(f"O {self.name} não tem a lista de episódios desse anime.", "not_found")
                if exc.code == 429:
                    raise EpisodeSourceError(f"O {self.name} pediu uma pausa. Tente de novo em instantes.", "rate_limit")
                raise EpisodeSourceError(f"O {self.name} respondeu com erro {exc.code}.", "error")
            except (urllib.error.URLError, TimeoutError, OSError):
                raise EpisodeSourceError(f"Sem conexão com o {self.name} para buscar os títulos dos episódios.", "offline")
            except ValueError:
                raise EpisodeSourceError(f"O {self.name} mandou uma resposta inválida.", "error")
        raise EpisodeSourceError(f"O {self.name} não respondeu.", "error")


class KitsuClient(_HttpSource):
    name = "Kitsu"
    min_interval = 0.25
    accept = "application/vnd.api+json"
    PAGE = 20
    MAX_PAGES = 80  # até 1600 episódios

    def _kitsu_id(self, anilist_id: Optional[int], mal_id: Optional[int]) -> Optional[str]:
        for site, ext in (("anilist/anime", anilist_id), ("myanimelist/anime", mal_id)):
            if not ext:
                continue
            data = self._get(
                f"{KITSU_URL}/mappings?filter%5BexternalSite%5D={site}&filter%5BexternalId%5D={int(ext)}&include=item"
            )
            for mapping in data.get("data") or []:
                item = ((mapping.get("relationships") or {}).get("item") or {}).get("data") or {}
                if item.get("type") == "anime" and item.get("id"):
                    return str(item["id"])
        return None

    def episodes(self, anilist_id: Optional[int], mal_id: Optional[int], total: Optional[int] = None
                 ) -> List[Dict[str, Any]]:
        kitsu_id = self._kitsu_id(anilist_id, mal_id)
        if not kitsu_id:
            raise EpisodeSourceError("O Kitsu não conhece esse anime.", "not_found")
        raw: List[Dict[str, Any]] = []
        fields = "number,relativeNumber,canonicalTitle,titles,airdate"
        for page in range(self.MAX_PAGES):
            data = self._get(
                f"{KITSU_URL}/anime/{kitsu_id}/episodes?page%5Blimit%5D={self.PAGE}&page%5Boffset%5D={page * self.PAGE}"
                f"&sort=number&fields%5Bepisodes%5D={fields}"
            )
            raw.extend(item.get("attributes") or {} for item in data.get("data") or [])
            if not (data.get("links") or {}).get("next"):
                break
        # Algumas entradas do Kitsu numeram a partir da temporada anterior: usa o número relativo.
        numbers = [a.get("number") for a in raw if isinstance(a.get("number"), int)]
        use_relative = bool(total and numbers and max(numbers) > total
                            and all(isinstance(a.get("relativeNumber"), int) for a in raw))
        out = []
        for a in raw:
            number = a.get("relativeNumber") if use_relative else a.get("number")
            if not isinstance(number, int) or number < 1:
                continue
            titles = a.get("titles") or {}
            out.append({
                "number": number,
                "title": _clean_title(titles.get("en_us"), titles.get("en"), a.get("canonicalTitle"), titles.get("en_jp")),
                "title_japanese": _clean_title(titles.get("ja_jp")),
                "aired": _date_only(a.get("airdate")),
                "filler": False,
                "recap": False,
            })
        return out


class JikanClient(_HttpSource):
    name = "MyAnimeList"
    min_interval = 0.45
    timeout = 8
    MAX_PAGES = 20  # 100 por página

    def episodes(self, anilist_id: Optional[int], mal_id: Optional[int], total: Optional[int] = None
                 ) -> List[Dict[str, Any]]:
        if not mal_id:
            raise EpisodeSourceError("Esse anime não tem ID do MyAnimeList.", "not_found")
        out = []
        for page in range(1, self.MAX_PAGES + 1):
            data = self._get(f"{JIKAN_URL}/anime/{int(mal_id)}/episodes?page={page}")
            for item in data.get("data") or []:
                number = item.get("mal_id")
                if not isinstance(number, int) or number < 1:
                    continue
                out.append({
                    "number": number,
                    "title": _clean_title(item.get("title"), item.get("title_romanji")),
                    "title_japanese": _clean_title(item.get("title_japanese")),
                    "aired": _date_only(item.get("aired")),
                    "filler": bool(item.get("filler")),
                    "recap": bool(item.get("recap")),
                })
            if not (data.get("pagination") or {}).get("has_next_page"):
                break
        return out


class EpisodeTitles:
    """Tenta cada fonte até uma devolver episódios."""

    mode = "online"

    def __init__(self, sources=None):
        self.sources = sources if sources is not None else [KitsuClient(), JikanClient()]

    def episodes(self, anilist_id: Optional[int], mal_id: Optional[int], total: Optional[int] = None
                 ) -> Tuple[List[Dict[str, Any]], Optional[str]]:
        errors: List[EpisodeSourceError] = []
        for source in self.sources:
            try:
                items = source.episodes(anilist_id, mal_id, total)
            except EpisodeSourceError as exc:
                errors.append(exc)
                continue
            if items:
                return items, source.name
        if errors and all(e.kind in ("offline", "rate_limit") for e in errors):
            raise errors[0]
        return [], None


class MockEpisodeTitles:
    """Fonte simulada: {"episodes": {"<id do AniList>": [{number, title, aired}]}, "offline": false}."""

    mode = "mock"

    def __init__(self, fixture_path: Optional[str] = None, offline: bool = False):
        self._data: Dict[str, List[Dict[str, Any]]] = {}
        if fixture_path and Path(fixture_path).exists():
            raw = json.loads(Path(fixture_path).read_text(encoding="utf-8"))
            self._data = raw.get("episodes") or {}
            offline = offline or bool(raw.get("offline"))
        self.offline = offline
        self.calls: List[int] = []

    def episodes(self, anilist_id, mal_id, total=None):
        self.calls.append(int(anilist_id or 0))
        if self.offline:
            raise EpisodeSourceError("Sem conexão para buscar os títulos (modo simulado offline).", "offline")
        items = self._data.get(str(anilist_id))
        if not items:
            return [], None
        out = []
        for item in items:
            if isinstance(item.get("number"), int) and item["number"] >= 1:
                out.append({
                    "number": item["number"],
                    "title": _clean_title(item.get("title")),
                    "title_japanese": None,
                    "aired": _date_only(item.get("aired")),
                    "filler": bool(item.get("filler")),
                    "recap": bool(item.get("recap")),
                })
        return out, "simulado"
