"""Números da aba Estatísticas. Tudo vem só dos episódios com data (o que aparece no Diário).

Destaques ("mais assistido", "mais bem avaliados") juntam as temporadas da mesma franquia:
séries pelo show do TMDB, animes pela corrente de continuações do AniList (PREQUEL/SEQUEL).
"""
from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Tuple

import config
import genres

DEFAULT_MINUTES = {"anime": 24, "tv": 45}  # quando a fonte não diz a duração do episódio
MONTHS = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro",
          "outubro", "novembro", "dezembro"]
CALENDAR_DAYS = 371  # 53 semanas: o calendário do ano inteiro no PC; o celular mostra só o fim
TOP_MIN_RATED = 2


def _loads(text: Optional[str], default):
    try:
        return json.loads(text) if text else default
    except (TypeError, ValueError):
        return default


def franchise_keys(conn: sqlite3.Connection) -> Dict[int, Tuple[str, int]]:
    """Para cada temporada no banco: (tipo, id da franquia). O id é o da primeira temporada conhecida."""
    rows = conn.execute(
        "SELECT id, media_type, show_id, relations, start_date, season_year FROM anime").fetchall()
    parent: Dict[int, int] = {}

    def find(x: int) -> int:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for r in rows:
        if (r["media_type"] or "anime") != "anime":
            continue
        find(r["id"])
        for rel in _loads(r["relations"], []) or []:
            if isinstance(rel, dict) and rel.get("relation") in ("PREQUEL", "SEQUEL") and isinstance(rel.get("id"), int):
                union(r["id"], rel["id"])

    # A franquia leva o id da temporada mais antiga que está no banco (é o nome que aparece).
    order = {r["id"]: (r["start_date"] or f'{r["season_year"] or 9999}', r["id"]) for r in rows}
    first: Dict[int, int] = {}
    for r in rows:
        if (r["media_type"] or "anime") != "anime":
            continue
        root = find(r["id"])
        if root not in first or order[r["id"]] < order[first[root]]:
            first[root] = r["id"]
    keys: Dict[int, Tuple[str, int]] = {}
    for r in rows:
        if (r["media_type"] or "anime") == "tv":
            keys[r["id"]] = ("tv", r["show_id"] or r["id"])
        else:
            keys[r["id"]] = ("anime", first[find(r["id"])])
    return keys


def _period_filter(period: str, today: date):
    if period == "month":
        prefix = today.strftime("%Y-%m")
        return lambda d: d.startswith(prefix)
    if len(period) == 4 and period.isdigit():
        return lambda d: d.startswith(period)
    return lambda d: True


def _month_axis(period: str, today: date) -> List[str]:
    if len(period) == 4 and period.isdigit():
        return [f"{period}-{m:02d}" for m in range(1, 13)]
    y, m = today.year, today.month
    out = []
    for _ in range(12):
        out.append(f"{y}-{m:02d}")
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return out[::-1]


def _streaks(days: List[str], today: date) -> Tuple[int, int]:
    """(sequência que chega até hoje ou ontem, maior sequência)."""
    ds = sorted({date.fromisoformat(d) for d in days})
    best = run = 0
    prev = None
    for d in ds:
        run = run + 1 if prev and (d - prev).days == 1 else 1
        best = max(best, run)
        prev = d
    have = set(ds)
    cur = 0
    d = today if today in have else today - timedelta(days=1)
    while d in have:
        cur += 1
        d -= timedelta(days=1)
    return cur, best


def compute(conn: sqlite3.Connection, media: str = "all", period: str = "all", *,
            today: Optional[date] = None, profile_id: int = config.DEFAULT_PROFILE_ID) -> Dict[str, Any]:
    today = today or date.today()
    if media not in ("all", "anime", "tv"):
        media = "all"
    rows = conn.execute(
        """SELECT w.anime_id, w.episode, w.watched_on, w.rating,
                  a.media_type, a.duration, a.genres, a.title_english, a.title_romaji, a.season_number,
                  a.cover_url, a.cover_color
           FROM watches w JOIN anime a ON a.id = w.anime_id
           WHERE w.profile_id = ? AND w.watched_on IS NOT NULL""", (profile_id,)).fetchall()
    kind_of = lambda r: r["media_type"] or "anime"  # noqa: E731
    mine = [r for r in rows if media == "all" or kind_of(r) == media]
    years = sorted({r["watched_on"][:4] for r in rows}, reverse=True)
    in_period = _period_filter(period, today)
    sel = [r for r in mine if in_period(r["watched_on"])]

    def minutes(r) -> int:
        return r["duration"] or DEFAULT_MINUTES.get(kind_of(r), 24)

    hours = lambda m: round(m / 60, 1)  # noqa: E731
    total_min = sum(minutes(r) for r in sel)

    # Temporadas terminadas no período (data de término = último episódio com data).
    done_sql = """SELECT e.completed_at, a.media_type FROM entries e JOIN anime a ON a.id = e.anime_id
                  WHERE e.profile_id = ? AND e.status = 'completed' AND e.completed_at IS NOT NULL"""
    done = 0
    for e in conn.execute(done_sql, (profile_id,)):
        if (media == "all" or (e["media_type"] or "anime") == media) and in_period(e["completed_at"][:10]):
            done += 1

    by_month: Dict[str, int] = defaultdict(int)
    for r in mine:
        by_month[r["watched_on"][:7]] += minutes(r)
    months = [{"key": k, "label": MONTHS[int(k[5:]) - 1][:3], "hours": hours(by_month.get(k, 0))}
              for k in _month_axis(period, today)]
    this_month = today.strftime("%Y-%m")
    prev_d = today.replace(day=1) - timedelta(days=1)
    prev_month = prev_d.strftime("%Y-%m")

    start = today - timedelta(days=CALENDAR_DAYS - 1)
    by_day: Dict[str, int] = defaultdict(int)
    for r in mine:
        if r["watched_on"] >= start.isoformat():
            by_day[r["watched_on"]] += minutes(r)
    cur_streak, _ = _streaks([r["watched_on"] for r in mine], today)
    _, best_streak = _streaks([r["watched_on"] for r in sel], today)

    g_min: Dict[str, int] = defaultdict(int)
    for r in sel:
        for g in genres.pt(_loads(r["genres"], [])):
            if g != "Animação":
                g_min[g] += minutes(r)
    top_genres = [{"name": g, "hours": hours(m)} for g, m in sorted(g_min.items(), key=lambda kv: -kv[1])[:5]]

    keys = franchise_keys(conn)
    names = {r["id"]: (r["title_english"] or r["title_romaji"]) for r in conn.execute(
        "SELECT id, title_english, title_romaji FROM anime")}
    fr: Dict[Tuple[str, int], Dict[str, Any]] = {}
    for r in sel:
        key = keys.get(r["anime_id"], (kind_of(r), r["anime_id"]))
        f = fr.setdefault(key, {"eps": 0, "ratings": [], "last": "", "animeId": r["anime_id"],
                                "cover": None, "color": None})
        f["eps"] += 1
        if r["rating"]:
            f["ratings"].append(r["rating"] / 2)
        if r["watched_on"] >= f["last"]:  # a temporada mais recente abre ao tocar e dá a capa
            f.update(last=r["watched_on"], animeId=r["anime_id"], cover=r["cover_url"], color=r["cover_color"])

    def label(key: Tuple[str, int]) -> str:
        kind, fid = key
        if kind == "tv":
            row = conn.execute("SELECT title_english, title_romaji FROM anime WHERE show_id = ? LIMIT 1",
                               (fid,)).fetchone()
            return (row["title_english"] or row["title_romaji"]) if row else str(fid)
        return names.get(fid) or str(fid)

    def item(key, f) -> Dict[str, Any]:
        aid = f["animeId"]
        return {"title": label(key), "kind": key[0], "animeId": aid, "episodes": f["eps"],
                "cover": {"url": f["cover"], "color": f["color"],
                          "local": f"/covers/{aid}" if aid > 0 and f["cover"] and key[0] == "anime" else None}}

    ranked = [(sum(f["ratings"]) / len(f["ratings"]), len(f["ratings"]), key, f)
              for key, f in fr.items() if len(f["ratings"]) >= TOP_MIN_RATED]
    ranked.sort(key=lambda t: (-t[0], -t[1]))
    top = [{**item(key, f), "average": round(avg, 1), "rated": n} for avg, n, key, f in ranked[:10]]

    out: Dict[str, Any] = {
        "media": media, "period": period, "years": years,
        "totals": {"hours": hours(total_min), "episodes": len(sel), "seasonsFinished": done},
        "months": months,
        "compare": {"thisMonth": hours(by_month.get(this_month, 0)), "lastMonth": hours(by_month.get(prev_month, 0)),
                    "lastMonthName": MONTHS[prev_d.month - 1]},
        "calendar": {"start": start.isoformat(), "end": today.isoformat(),
                     "days": {d: m for d, m in sorted(by_day.items())}},
        "streak": {"current": cur_streak, "best": best_streak},
        "genres": top_genres,
        "top": top,
        "retro": None,
    }
    if len(period) == 4 and period.isdigit() and sel:
        ym: Dict[str, int] = defaultdict(int)
        for r in sel:
            ym[r["watched_on"][5:7]] += minutes(r)
        month, mins = max(ym.items(), key=lambda kv: kv[1])
        most_key, most = max(fr.items(), key=lambda kv: (kv[1]["eps"], kv[1]["last"]))
        out["retro"] = {
            "year": period,
            "month": MONTHS[int(month) - 1], "monthHours": hours(mins),
            "mostWatched": {**item(most_key, most)},
            "bestRated": top[0] if top else None,
        }
    return out
