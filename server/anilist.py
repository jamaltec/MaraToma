"""Cliente do AniList (https://anilist.co), usando a API GraphQL pública.

Não precisa de chave nem de bibliotecas externas: só a biblioteca padrão do Python.
Também traz um cliente simulado (MockAniListClient) para testes sem internet.
"""
from __future__ import annotations

import html
import json
import re
import ssl
import unicodedata
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

import config


class AniListError(Exception):
    """Erro ao falar com o AniList.

    kind: "offline" | "rate_limit" | "not_found" | "ssl" | "error"
    """

    def __init__(self, message: str, kind: str = "error", retry_after: Optional[int] = None):
        super().__init__(message)
        self.message = message
        self.kind = kind
        self.retry_after = retry_after


# --------------------------------------------------------------------------
# Consultas GraphQL
# --------------------------------------------------------------------------

_MEDIA_CORE = """
  id
  idMal
  title { romaji english native }
  synonyms
  coverImage { extraLarge large color }
  bannerImage
  format
  status
  episodes
  duration
  season
  seasonYear
  startDate { year month day }
  endDate { year month day }
  genres
  averageScore
  siteUrl
  isAdult
  studios(isMain: true) { nodes { name } }
  nextAiringEpisode { episode airingAt }
  description(asHtml: false)
"""

_RELATIONS = """
  relations {
    edges {
      relationType
      node {
        id
        type
        format
        status
        episodes
        season
        seasonYear
        startDate { year month day }
        title { romaji english native }
        coverImage { large color }
      }
    }
  }
"""

_SEARCH_FIELDS = """
  id
  idMal
  title { romaji english native }
  synonyms
  coverImage { extraLarge large color }
  format
  status
  episodes
  duration
  season
  seasonYear
  startDate { year month day }
  averageScore
  isAdult
"""

Q_BY_IDS = """
query ($ids: [Int], $perPage: Int) {
  Page(page: 1, perPage: $perPage) {
    media(id_in: $ids, type: ANIME) { %s }
  }
}
""" % _MEDIA_CORE

Q_BY_MAL_IDS = """
query ($ids: [Int], $perPage: Int) {
  Page(page: 1, perPage: $perPage) {
    media(idMal_in: $ids, type: ANIME) { %s }
  }
}
""" % _MEDIA_CORE

Q_DETAIL = """
query ($id: Int) {
  Media(id: $id, type: ANIME) { %s %s }
}
""" % (_MEDIA_CORE, _RELATIONS)

Q_DETAIL_MANY = """
query ($ids: [Int], $perPage: Int) {
  Page(page: 1, perPage: $perPage) {
    media(id_in: $ids, type: ANIME) { %s %s }
  }
}
""" % (_MEDIA_CORE, _RELATIONS)

Q_SEARCH = """
query ($search: String, $perPage: Int) {
  Page(page: 1, perPage: $perPage) {
    media(search: $search, type: ANIME, sort: SEARCH_MATCH, isAdult: false) { %s }
  }
}
""" % _SEARCH_FIELDS

BATCH_SIZE = 25

# Tipos de relação que valem a pena mostrar (o resto é mangá, personagem etc.).
RELATION_ORDER = {
    "PREQUEL": 0,
    "SEQUEL": 1,
    "PARENT": 2,
    "SIDE_STORY": 3,
    "SPIN_OFF": 4,
    "ALTERNATIVE": 5,
    "SUMMARY": 6,
}


# --------------------------------------------------------------------------
# Normalização: transforma a resposta do AniList no formato do Maratona
# --------------------------------------------------------------------------

def clean_description(text: Optional[str]) -> str:
    if not text:
        return ""
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    text = text.replace("\r\n", "\n")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _fmt_date(d: Optional[Dict[str, Any]]) -> Optional[str]:
    if not d or not d.get("year"):
        return None
    y, m, day = d.get("year"), d.get("month"), d.get("day")
    if m and day:
        return f"{y:04d}-{m:02d}-{day:02d}"
    if m:
        return f"{y:04d}-{m:02d}"
    return f"{y:04d}"


def normalize_media(m: Dict[str, Any]) -> Dict[str, Any]:
    """Converte um objeto Media do AniList num dicionário plano e previsível."""
    title = m.get("title") or {}
    cover = m.get("coverImage") or {}
    start = m.get("startDate") or {}
    studios = [
        n.get("name")
        for n in ((m.get("studios") or {}).get("nodes") or [])
        if n and n.get("name")
    ]
    out: Dict[str, Any] = {
        "id": int(m["id"]),
        "id_mal": m.get("idMal"),
        "title_romaji": title.get("romaji"),
        "title_english": title.get("english"),
        "title_native": title.get("native"),
        "synonyms": [s for s in (m.get("synonyms") or []) if s][:15],
        "format": m.get("format"),
        "status": m.get("status"),
        "episodes": m.get("episodes"),
        "duration": m.get("duration"),
        "season": m.get("season"),
        "season_year": m.get("seasonYear") or start.get("year"),
        "start_date": _fmt_date(m.get("startDate")),
        "end_date": _fmt_date(m.get("endDate")),
        "genres": [g for g in (m.get("genres") or []) if g],
        "studios": studios,
        "average_score": m.get("averageScore"),
        "cover_url": cover.get("extraLarge") or cover.get("large"),
        "cover_color": cover.get("color"),
        "banner_url": m.get("bannerImage"),
        "site_url": m.get("siteUrl") or f"https://anilist.co/anime/{m['id']}",
        "next_airing": m.get("nextAiringEpisode"),
        "is_adult": bool(m.get("isAdult")),
    }
    if "description" in m:
        out["description"] = clean_description(m.get("description"))
    if "relations" in m:
        rels = []
        for edge in ((m.get("relations") or {}).get("edges") or []):
            if not edge:
                continue
            node = edge.get("node") or {}
            rtype = edge.get("relationType")
            if node.get("type") != "ANIME" or rtype not in RELATION_ORDER or not node.get("id"):
                continue
            ntitle = node.get("title") or {}
            ncover = node.get("coverImage") or {}
            rels.append({
                "id": int(node["id"]),
                "relation": rtype,
                "format": node.get("format"),
                "status": node.get("status"),
                "episodes": node.get("episodes"),
                "season": node.get("season"),
                "season_year": node.get("seasonYear"),
                "start_date": _fmt_date(node.get("startDate")),
                "title_romaji": ntitle.get("romaji"),
                "title_english": ntitle.get("english"),
                "title_native": ntitle.get("native"),
                "cover_url": ncover.get("large"),
                "cover_color": ncover.get("color"),
            })
        rels.sort(key=lambda r: (RELATION_ORDER.get(r["relation"], 9), r.get("season_year") or 9999))
        out["relations"] = rels
    return out


# --------------------------------------------------------------------------
# Comparação de títulos (usada para confirmar os dados iniciais)
# --------------------------------------------------------------------------

def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c))
    return text.lower()


def _compact(text: str) -> str:
    return re.sub(r"[^0-9a-z]+", "", _fold(text))


def _tokens(text: str) -> set:
    return {t for t in re.split(r"[^0-9a-z]+", _fold(text)) if t}


def title_matches(media: Dict[str, Any], query: str) -> bool:
    """True se o texto buscado bate com algum título/sinônimo do anime."""
    q = _compact(query)
    if not q:
        return False
    names = [
        media.get("title_romaji"), media.get("title_english"), media.get("title_native"),
        *(media.get("synonyms") or []),
    ]
    q_tokens = _tokens(query)
    for name in names:
        if not name:
            continue
        n = _compact(name)
        if not n:
            continue
        if n == q or (len(q) >= 4 and q in n) or (len(n) >= 4 and n in q):
            return True
        n_tokens = _tokens(name)
        if q_tokens and n_tokens:
            inter = len(q_tokens & n_tokens)
            union = len(q_tokens | n_tokens)
            if union and inter / union >= 0.6:
                return True
    return False


def hints_score(media: Dict[str, Any], hints: Dict[str, Any]) -> int:
    """Pontua o quanto um resultado combina com o ano/episódios/formato esperados."""
    score = 0
    year, eps, fmt = hints.get("year"), hints.get("episodes"), hints.get("format")
    m_year = media.get("season_year")
    if year and m_year:
        if abs(int(year) - int(m_year)) <= 1:
            score += 2
        else:
            score -= 3
    if eps and media.get("episodes"):
        score += 1 if int(eps) == int(media["episodes"]) else -1
    if fmt and media.get("format"):
        score += 1 if fmt == media["format"] else 0
    return score


def is_good_match(media: Dict[str, Any], query: str, hints: Dict[str, Any]) -> bool:
    return title_matches(media, query) and hints_score(media, hints) >= 0


def pick_best(results: Iterable[Dict[str, Any]], query: str, hints: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    best, best_score = None, None
    for rank, media in enumerate(results):
        if not title_matches(media, query):
            continue
        score = hints_score(media, hints) * 10 - rank  # empate: vale a ordem do AniList
        if hints_score(media, hints) < 0:
            continue
        if best_score is None or score > best_score:
            best, best_score = media, score
    return best


# --------------------------------------------------------------------------
# Clientes
# --------------------------------------------------------------------------

def _ssl_context() -> ssl.SSLContext:
    return ssl.create_default_context()


def _graphql_error_message(payload: Any) -> Optional[str]:
    try:
        if isinstance(payload, str):
            payload = json.loads(payload)
        errors = payload.get("errors") or []
        if errors:
            return str(errors[0].get("message") or "")
    except Exception:
        return None
    return None


def _chunks(items: List[int], size: int):
    for i in range(0, len(items), size):
        yield items[i:i + size]


class AniListClient:
    """Fala com a API real do AniList."""

    mode = "online"

    def _post(self, query: str, variables: Dict[str, Any]) -> Dict[str, Any]:
        body = json.dumps({"query": query, "variables": variables}).encode("utf-8")
        req = urllib.request.Request(
            config.ANILIST_URL,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": config.USER_AGENT,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=config.HTTP_TIMEOUT, context=_ssl_context()) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            text = ""
            try:
                text = exc.read().decode("utf-8", "replace")
            except Exception:
                pass
            if exc.code == 429:
                retry = exc.headers.get("Retry-After") if exc.headers else None
                seconds = int(retry) if retry and str(retry).isdigit() else 60
                raise AniListError(
                    f"O AniList pediu uma pausa (muitas buscas seguidas). Tente de novo em {seconds} s.",
                    "rate_limit", seconds,
                )
            if exc.code == 404:
                raise AniListError("Não encontrei esse anime no AniList.", "not_found")
            message = _graphql_error_message(text) or f"O AniList respondeu com erro {exc.code}."
            raise AniListError(message, "error")
        except urllib.error.URLError as exc:
            if isinstance(getattr(exc, "reason", None), ssl.SSLCertVerificationError):
                raise AniListError(
                    "Falha no certificado de segurança ao acessar o AniList. "
                    "No Mac, rode o 'Install Certificates.command' que vem com o Python.",
                    "ssl",
                )
            raise AniListError("Sem conexão com o AniList. Confira a internet do PC.", "offline")
        except (TimeoutError, OSError):
            raise AniListError("Sem conexão com o AniList (tempo esgotado). Confira a internet do PC.", "offline")
        except ValueError:
            raise AniListError("O AniList mandou uma resposta inválida. Tente de novo.", "error")

        if payload.get("errors") and not payload.get("data"):
            message = _graphql_error_message(payload) or "Erro desconhecido do AniList."
            raise AniListError(message, "error")
        return payload.get("data") or {}

    # ---- operações ----

    def fetch_many(self, ids: Iterable[int]) -> Dict[int, Dict[str, Any]]:
        unique = [i for i in dict.fromkeys(int(x) for x in ids) if i > 0]
        found: Dict[int, Dict[str, Any]] = {}
        for chunk in _chunks(unique, BATCH_SIZE):
            data = self._post(Q_BY_IDS, {"ids": chunk, "perPage": len(chunk)})
            for media in ((data.get("Page") or {}).get("media") or []):
                if media and media.get("id"):
                    found[int(media["id"])] = normalize_media(media)
        return found

    def fetch_many_by_mal(self, mal_ids: Iterable[int]) -> Dict[int, Dict[str, Any]]:
        unique = [i for i in dict.fromkeys(int(x) for x in mal_ids) if i > 0]
        found: Dict[int, Dict[str, Any]] = {}
        for chunk in _chunks(unique, BATCH_SIZE):
            data = self._post(Q_BY_MAL_IDS, {"ids": chunk, "perPage": len(chunk)})
            for media in ((data.get("Page") or {}).get("media") or []):
                if media and media.get("idMal"):
                    found[int(media["idMal"])] = normalize_media(media)
        return found

    def fetch_detail(self, anime_id: int) -> Dict[str, Any]:
        data = self._post(Q_DETAIL, {"id": int(anime_id)})
        media = data.get("Media")
        if not media:
            raise AniListError("Não encontrei esse anime no AniList.", "not_found")
        return normalize_media(media)

    def fetch_many_detail(self, ids: Iterable[int]) -> Dict[int, Dict[str, Any]]:
        """Como fetch_many, mas com as relações (temporadas, filmes...). Usado para montar a franquia."""
        unique = [i for i in dict.fromkeys(int(x) for x in ids) if i > 0]
        found: Dict[int, Dict[str, Any]] = {}
        for chunk in _chunks(unique, 10):
            data = self._post(Q_DETAIL_MANY, {"ids": chunk, "perPage": len(chunk)})
            for media in ((data.get("Page") or {}).get("media") or []):
                if media and media.get("id"):
                    media.setdefault("relations", {"edges": []})
                    found[int(media["id"])] = normalize_media(media)
        return found

    def search(self, query: str, limit: int = 20) -> List[Dict[str, Any]]:
        data = self._post(Q_SEARCH, {"search": query, "perPage": max(1, min(int(limit), 50))})
        results = []
        for media in ((data.get("Page") or {}).get("media") or []):
            if media and media.get("id") and not media.get("isAdult"):
                results.append(normalize_media(media))
        return results


class MockAniListClient:
    """Cliente simulado: lê um arquivo JSON com objetos no formato do AniList.

    Serve para testar e para desenvolver sem internet:
        python server/app.py --mock tests/fixtures/anilist_mock.json
    """

    mode = "mock"

    def __init__(self, fixture_path: str):
        raw = json.loads(Path(fixture_path).read_text(encoding="utf-8"))
        self._media = {int(m["id"]): m for m in raw.get("media", [])}
        self.offline = bool(raw.get("offline"))
        self.calls: List[str] = []

    def _check(self, op: str):
        self.calls.append(op)
        if self.offline:
            raise AniListError("Sem conexão com o AniList (modo simulado offline).", "offline")

    @staticmethod
    def _strip_relations(media: Dict[str, Any]) -> Dict[str, Any]:
        copy = dict(media)
        copy.pop("relations", None)
        return copy

    def fetch_many(self, ids):
        self._check("fetch_many")
        out = {}
        for i in ids:
            m = self._media.get(int(i))
            if m:
                out[int(i)] = normalize_media(self._strip_relations(m))
        return out

    def fetch_many_by_mal(self, mal_ids):
        self._check("fetch_many_by_mal")
        wanted = {int(x) for x in mal_ids}
        out = {}
        for m in self._media.values():
            if m.get("idMal") and int(m["idMal"]) in wanted:
                out[int(m["idMal"])] = normalize_media(self._strip_relations(m))
        return out

    def fetch_detail(self, anime_id):
        self._check("fetch_detail")
        m = self._media.get(int(anime_id))
        if not m:
            raise AniListError("Não encontrei esse anime no AniList.", "not_found")
        m = dict(m)
        m.setdefault("relations", {"edges": []})
        return normalize_media(m)

    def fetch_many_detail(self, ids):
        self._check("fetch_many_detail")
        out = {}
        for i in ids:
            m = self._media.get(int(i))
            if m:
                m = dict(m)
                m.setdefault("relations", {"edges": []})
                out[int(i)] = normalize_media(m)
        return out

    def search(self, query, limit=20):
        self._check("search")
        q = _compact(query)
        hits = []
        for m in self._media.values():
            if m.get("isAdult"):
                continue
            t = m.get("title") or {}
            names = [t.get("romaji"), t.get("english"), t.get("native"), *(m.get("synonyms") or [])]
            if any(q and q in _compact(n or "") for n in names):
                media = dict(m)
                media.pop("relations", None)
                media.pop("description", None)
                hits.append(normalize_media(media))
        return hits[: int(limit)]
