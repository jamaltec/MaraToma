"""Importa o Diário do Serializd para o Maratoma.

O Serializd não exporta os dados. Então: no navegador, abra o seu Diário, salve cada página
com Ctrl+S ("Página da Web, completa") numa pasta e rode este script apontando para ela.

Uso:
  python tools/importar_serializd.py PASTA --mapa data/serializd_mapa.json
      Só monta o plano (não grava nada na sua lista) e salva data/serializd_plano.json.
  python tools/importar_serializd.py PASTA --mapa data/serializd_mapa.json --aplicar
      Grava no servidor. Antes, o servidor faz uma cópia do banco em data/backups.

Opções:
  --servidor URL   endereço do Maratoma (padrão: http://localhost:8765)
  --pausar-apos N  temporada incompleta parada há mais de N dias vai para Pausado (padrão: 60)

O mapa (JSON) diz o que é anime e qual temporada do AniList corresponde a cada temporada do
Serializd, que numera tudo como o TMDB. Exemplo:
  {"anime": {"Naruto": [{"season": 1, "anilist": 20}],
             "Hell's Paradise": [{"season": 1, "to": 13, "anilist": 128893},
                                 {"season": 1, "from": 14, "anilist": 166613, "offset": -13}]},
   "tv": {"Título igual ao do Serializd": 1396}}
Séries fora do mapa são procuradas pelo nome no TMDB (pelo próprio servidor).
Pode rodar de novo quantas vezes quiser: o que já foi importado é pulado.
"""
from __future__ import annotations

import argparse
import html.parser
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = "serializd"

# Ícones das estrelas no HTML do Serializd (fonte Font Awesome).
STAR, HALF_STAR, HEART = "", "", ""


# ---------------------------------------------------------------- leitura das páginas

class DiaryPage(html.parser.HTMLParser):
    """Lê uma página salva do Diário: mês (cabeçalho), dia, série, temporada, episódio e estrelas."""

    FIELDS = {"DiaryLog_day": "day", "DiaryLog_title": "show", "DiaryLog_season": "season_text"}

    def __init__(self):
        super().__init__()
        self.logs = []
        self.month = None
        self.cur = None
        self.field = None
        self.in_month = False
        self.icon = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = a.get("class") or ""
        if tag == "h2" and "DiaryHeader_title" in cls:
            self.in_month, self.month = True, ""
        elif tag == "a" and "DiaryLog_row" in cls:
            self.cur = {"month": self.month, "review": (a.get("href") or "").rstrip("/").rsplit("/", 1)[-1],
                        "icons": "", "day": "", "show": "", "season_text": ""}
        elif self.cur is not None:
            for key, name in self.FIELDS.items():
                if any(c.startswith(key + "__") for c in cls.split()):
                    self.field = name
            if tag == "div" and "FontAwesome" in (a.get("style") or ""):
                self.icon = ""

    def handle_endtag(self, tag):
        if tag == "h2":
            self.in_month = False
        if tag == "div" and self.icon is not None:
            self.cur["icons"] += self.icon
            self.icon = None
        elif tag in ("span", "h3", "div"):
            self.field = None
        if tag == "a" and self.cur is not None:
            self.logs.append(self.cur)
            self.cur = None

    def handle_data(self, data):
        if self.in_month:
            self.month += data
        elif self.icon is not None:
            self.icon += data
        elif self.cur is not None and self.field:
            self.cur[self.field] += data


def read_pages(folder: Path):
    files = sorted(folder.glob("*.html"), key=lambda p: (len(p.name), p.name))
    if not files:
        sys.exit(f"Nenhum .html em {folder}")
    logs, seen = [], set()
    for f in files:
        page = DiaryPage()
        page.feed(f.read_text(encoding="utf-8"))
        for raw in page.logs:
            log = to_log(raw)
            if log and log["extId"] not in seen:  # a mesma página salva duas vezes não duplica
                seen.add(log["extId"])
                logs.append(log)
    return files, logs


def to_log(raw):
    m = re.match(r"S(\d+)\s+E(\d+)(?:\s*·\s*(.*))?$", raw["season_text"].strip())
    if not m or not raw["review"].isdigit():
        return None  # registro de série ou temporada inteira: não é episódio
    day = datetime.strptime(f'{raw["month"].strip()} {raw["day"].strip()}', "%B %Y %d").date()
    stars = raw["icons"].count(STAR) + 0.5 * raw["icons"].count(HALF_STAR)
    return {"extId": raw["review"], "show": raw["show"].strip(), "season": int(m.group(1)),
            "episode": int(m.group(2)), "episodeTitle": (m.group(3) or "").strip(),
            "watchedOn": day.isoformat(), "rating": stars or None, "liked": HEART in raw["icons"]}


# ---------------------------------------------------------------- servidor

class Server:
    def __init__(self, base: str):
        self.base = base.rstrip("/")

    def call(self, method: str, path: str, body=None, timeout=120):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                msg = json.loads(exc.read().decode("utf-8")).get("error")
            except Exception:
                msg = None
            raise RuntimeError(msg or f"erro {exc.code} em {path}") from None
        except urllib.error.URLError as exc:
            raise RuntimeError(f"não consegui falar com {self.base} ({exc.reason})") from None


def norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (text or "").lower().replace("’", "'"))


def anime_rule(rules, season, episode):
    for r in rules:
        if r.get("season", 1) == season and r.get("from", 1) <= episode <= r.get("to", 10 ** 6):
            return r
    return None


def build_plan(server: Server, logs, mapa):
    anime_map = mapa.get("anime", {})
    tv_override = mapa.get("tv", {})
    shows, seasons_cache, info, items, problems = {}, {}, {}, [], []

    def season_info(anime_id):
        if anime_id not in info:
            try:
                a = server.call("GET", f"/api/anime/{anime_id}")["anime"]
                t = a.get("title") or {}
                info[anime_id] = {"title": t.get("english") or t.get("romaji"), "episodes": a.get("episodes"),
                                  "season": a.get("seasonNumber")}
            except RuntimeError as exc:
                info[anime_id] = {"title": None, "episodes": None, "season": None, "error": str(exc)}
        return info[anime_id]

    for log in logs:
        name = log["show"]
        if name in anime_map:
            rule = anime_rule(anime_map[name], log["season"], log["episode"])
            if not rule:
                problems.append({**log, "reason": "anime sem regra no mapa para essa temporada/episódio"})
                continue
            anime_id, episode = int(rule["anilist"]), log["episode"] + int(rule.get("offset", 0))
        else:
            if name not in shows:
                show_id = tv_override.get(name)
                if not show_id:
                    q = urllib.parse.urlencode({"q": name, "type": "tv"})
                    results = server.call("GET", f"/api/search?{q}")["results"]
                    exact = [r for r in results if norm((r.get("title") or {}).get("english")) == norm(name)]
                    pick = (exact or results or [None])[0]
                    show_id = pick and pick["showId"]
                    shows[name] = {"showId": show_id, "found": (pick or {}).get("title", {}).get("english"),
                                   "year": (pick or {}).get("seasonYear"), "exact": bool(exact)}
                else:
                    shows[name] = {"showId": int(show_id), "found": None, "year": None, "exact": True}
                if shows[name]["showId"]:
                    opened = server.call("POST", f'/api/tv/{shows[name]["showId"]}/open', {})
                    seasons_cache[name] = {s["number"]: s["id"] for s in opened["seasons"]}
            anime_id = seasons_cache.get(name, {}).get(log["season"])
            episode = log["episode"]
            if not anime_id:
                problems.append({**log, "reason": "série ou temporada não achada no TMDB"})
                continue
        items.append({"extId": log["extId"], "animeId": anime_id, "episode": episode,
                      "watchedOn": log["watchedOn"], "rating": log["rating"],
                      "_show": name, "_season": log["season"], "_episode": log["episode"]})
    for anime_id in sorted({i["animeId"] for i in items}):
        season_info(anime_id)
    return {"shows": shows, "info": info, "items": items, "problems": problems}


def print_plan(plan, logs):
    print(f"\nRegistros lidos: {len(logs)}  |  prontos: {len(plan['items'])}  |  com problema: {len(plan['problems'])}")
    print("\nSéries encontradas no TMDB:")
    for name, s in sorted(plan["shows"].items()):
        flag = "" if s["exact"] else "   <-- nome diferente, confira"
        print(f"  {name:38} -> {s['found'] or '(mapa)'} ({s['year'] or '?'}) tmdb {s['showId']}{flag}")
    groups = {}
    for it in plan["items"]:
        groups.setdefault(it["animeId"], []).append(it)
    print("\nCartões que vão receber episódios:")
    for anime_id, its in sorted(groups.items(), key=lambda kv: min(i["watchedOn"] for i in kv[1])):
        inf = plan["info"].get(anime_id, {})
        eps = sorted({i["episode"] for i in its})
        src = f'{its[0]["_show"]} T{its[0]["_season"]}'
        total = inf.get("episodes")
        print(f"  {src:42} -> {inf.get('title') or anime_id} | eps {eps[0]}-{eps[-1]} "
              f"({len(eps)} de {total or '?'}) | {min(i['watchedOn'] for i in its)} a {max(i['watchedOn'] for i in its)}")
    for p in plan["problems"]:
        print(f"  PROBLEMA: {p['show']} S{p['season']} E{p['episode']} ({p['watchedOn']}): {p['reason']}")


def main():
    ap = argparse.ArgumentParser(description="Importa o Diário do Serializd (páginas salvas) para o Maratoma.")
    ap.add_argument("pasta", type=Path)
    ap.add_argument("--mapa", type=Path)
    ap.add_argument("--servidor", default="http://localhost:8765")
    ap.add_argument("--pausar-apos", type=int, default=60)
    ap.add_argument("--plano", type=Path, default=ROOT / "data" / "serializd_plano.json")
    ap.add_argument("--aplicar", action="store_true")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    mapa = json.loads(args.mapa.read_text(encoding="utf-8")) if args.mapa else {}
    files, logs = read_pages(args.pasta)
    print(f"{len(files)} páginas, {len(logs)} episódios registrados.")
    server = Server(args.servidor)
    plan = build_plan(server, logs, mapa)
    print_plan(plan, logs)
    args.plano.parent.mkdir(parents=True, exist_ok=True)
    args.plano.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\nPlano salvo em {args.plano}")
    if not args.aplicar:
        print("Nada foi gravado na sua lista. Para gravar, rode de novo com --aplicar.")
        return
    items = [{k: v for k, v in it.items() if not k.startswith("_")} for it in plan["items"]]
    out = server.call("POST", f"/api/import/{SOURCE}", {"items": items, "pauseAfterDays": args.pausar_apos},
                      timeout=600)
    r = out["result"]
    print(f"\nImportado. Episódios: {r['watches']} | reassistidos: {r['rewatches']} | "
          f"repetidos no mesmo dia: {r['repeated']} | já importados antes: {r['alreadyImported']}")
    print(f"Cópia do banco antes de importar: data/backups/{out.get('backup')}")
    for e in r["created"] + r["updated"]:
        print(f"  {e['title']}: {e['status']} ({e['progress']} eps)")
    for p in r["problems"]:
        print(f"  PROBLEMA: {p}")


if __name__ == "__main__":
    main()
