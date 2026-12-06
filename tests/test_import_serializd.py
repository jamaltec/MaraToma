"""Testes da importação do Diário do Serializd (páginas salvas -> episódios com data e nota).

Rodar:  python -m unittest discover -s tests -v
"""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / "tools"))

import config  # noqa: E402
import store  # noqa: E402
import importar_serializd as imp  # noqa: E402


def _row(review, day, weekday, show, season_text, stars, half=False, liked=False):
    icon = '<span><div style="color: rgb(0, 169, 158); font-family: FontAwesome6_Pro_Solid;">{}</div></span>'
    icons = icon.format(imp.STAR) * stars + (icon.format(imp.HALF_STAR) if half else "")
    if liked:
        icons += icon.format(imp.HEART)
    return f"""
<a class="DiaryLog_row__ZkjPY" href="https://www.serializd.com/review/{review}">
 <div class="DiaryLog_date__4mqOa"><span class="DiaryLog_day__2AeWr">{day}</span>
 <span class="DiaryLog_weekday__aDWm3">{weekday}</span></div>
 <div class="DiaryLog_posterLink__XI4QY"><img alt="Poster for {show}" class="DiaryLog_poster__EVdJd"></div>
 <div class="DiaryLog_main__xEeoS"><h3 class="DiaryLog_title__A8kVI">{show}</h3>
 <div class="DiaryLog_season__zx4Wn">{season_text}</div></div>
 <div class="DiaryLog_icons__FflYk"><span class="DiaryLog_mobileDate__Jffwf">x</span><span>{icons}</span></div>
</a>"""


PAGE = f"""<html><body>
<section><div class="DiaryHeader_header__0gUIz"><h2 class="DiaryHeader_title__fh0Wc">August 2026</h2></div>
{_row(300, 3, "Mon", "Fábrica de Sonhos", "S01 E02 · The Second Shift", 3, half=True)}
{_row(299, 2, "Sun", "Fábrica de Sonhos", "S01 E01 · Piloto", 5, liked=True)}
</section>
<section><div class="DiaryHeader_header__0gUIz"><h2 class="DiaryHeader_title__fh0Wc">July 2026</h2></div>
{_row(200, 30, "Thu", "Fábrica de Sonhos", "S02", 4)}
</section></body></html>"""


class UserAgentTest(unittest.TestCase):
    def test_user_agent_is_ascii(self):
        # Com acento, o AniList responde 403 a todas as consultas (bug da v0.3.0).
        self.assertTrue(config.USER_AGENT.isascii(), config.USER_AGENT)


class ParseTest(unittest.TestCase):
    def test_reads_month_day_episode_and_half_stars(self):
        tmp = Path(tempfile.mkdtemp(prefix="maratoma-sz-"))
        try:
            (tmp / "pagina.html").write_text(PAGE, encoding="utf-8")
            (tmp / "pagina2.html").write_text(PAGE, encoding="utf-8")  # mesma página salva duas vezes
            files, logs = imp.read_pages(tmp)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertEqual(len(files), 2)
        # O registro da temporada inteira ("S02") não é episódio e fica de fora; repetidos não duplicam.
        self.assertEqual([lg["extId"] for lg in logs], ["300", "299"])
        first = logs[0]
        self.assertEqual((first["show"], first["season"], first["episode"]), ("Fábrica de Sonhos", 1, 2))
        self.assertEqual(first["watchedOn"], "2026-08-03")
        self.assertEqual(first["rating"], 3.5)
        self.assertEqual(first["episodeTitle"], "The Second Shift")
        self.assertTrue(logs[1]["liked"])
        self.assertEqual(logs[1]["rating"], 5)

    def test_anime_rule_with_offset(self):
        rules = [{"season": 1, "to": 13, "anilist": 1}, {"season": 1, "from": 14, "anilist": 2, "offset": -13}]
        self.assertEqual(imp.anime_rule(rules, 1, 13)["anilist"], 1)
        self.assertEqual(imp.anime_rule(rules, 1, 14)["anilist"], 2)
        self.assertIsNone(imp.anime_rule(rules, 2, 1))


class ImportWatchesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="maratoma-imp-"))
        self._old_dir = config.DATA_DIR
        config.DATA_DIR = self.tmp / "data"
        store.init_db(seed=False)
        with store.db() as conn:
            store.upsert_anime(conn, {"id": 10, "title_romaji": "Curta", "episodes": 3})
            store.upsert_anime(conn, {"id": 20, "title_romaji": "Longa", "episodes": 12})
            store.upsert_anime(conn, {"id": 30, "title_romaji": "Na fila", "episodes": 5})

    def tearDown(self):
        config.DATA_DIR = self._old_dir
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_import(self, items, **kw):
        with store.db() as conn:
            return store.import_watches(conn, "serializd", items, today="2026-12-06", **kw)

    def item(self, ext, anime, ep, day, rating=4):
        return {"extId": str(ext), "animeId": anime, "episode": ep, "watchedOn": day, "rating": rating}

    def test_complete_season_goes_to_completed_with_last_date(self):
        r = self.run_import([self.item(1, 10, 1, "2026-02-01"), self.item(2, 10, 2, "2026-02-02", 3.5),
                             self.item(3, 10, 3, "2026-02-03")])
        self.assertEqual(r["watches"], 3)
        with store.db() as conn:
            e = store.get_entry_by_anime(conn, 10)
            diary, _ = store.list_diary(conn)
        self.assertEqual((e["status"], e["progress"]), ("completed", 3))
        self.assertEqual(e["completed_at"], "2026-02-03T15:00:00Z")
        self.assertEqual(e["started_at"], "2026-02-01T15:00:00Z")
        self.assertEqual([(d["episode"], d["watchedOn"], d["rating"]) for d in diary],
                         [(3, "2026-02-03", 4), (2, "2026-02-02", 3.5), (1, "2026-02-01", 4)])

    def test_incomplete_old_goes_to_paused_recent_to_watching(self):
        self.run_import([self.item(1, 20, 1, "2026-08-01")])
        self.run_import([self.item(2, 10, 1, "2026-11-30")])
        with store.db() as conn:
            self.assertEqual(store.get_entry_by_anime(conn, 20)["status"], "paused")
            self.assertEqual(store.get_entry_by_anime(conn, 10)["status"], "watching")

    def test_running_twice_does_not_duplicate(self):
        items = [self.item(1, 20, 1, "2026-11-01"), self.item(2, 20, 2, "2026-11-02")]
        self.run_import(items)
        r = self.run_import(items)
        self.assertEqual((r["watches"], r["alreadyImported"]), (0, 2))
        with store.db() as conn:
            self.assertEqual(store.get_entry_by_anime(conn, 20)["progress"], 2)
            self.assertEqual(len(store.list_diary(conn)[0]), 2)

    def test_same_episode_same_day_is_repeated_other_day_is_rewatch(self):
        r = self.run_import([self.item(1, 20, 5, "2026-11-01"), self.item(2, 20, 5, "2026-11-01"),
                             self.item(3, 20, 5, "2026-11-20")])
        self.assertEqual((r["watches"], r["repeated"], r["rewatches"]), (1, 1, 1))
        with store.db() as conn:
            self.assertEqual(store.get_entry_by_anime(conn, 20)["progress"], 1)
            self.assertEqual([d["watchedOn"] for d in store.list_diary(conn)[0]], ["2026-11-20", "2026-11-01"])

    def test_existing_planning_entry_moves_and_watching_keeps_status(self):
        with store.db() as conn:
            store.create_entry(conn, 30, "planning")
            store.create_entry(conn, 20, "watching")
        r = self.run_import([self.item(1, 30, 1, "2026-12-01"), self.item(2, 20, 1, "2026-01-01")])
        with store.db() as conn:
            self.assertEqual(store.get_entry_by_anime(conn, 30)["status"], "watching")
            # Já estava em Assistindo: a importação não manda para Pausado por conta própria.
            self.assertEqual(store.get_entry_by_anime(conn, 20)["status"], "watching")
        self.assertEqual(len(r["updated"]), 2)

    def test_problems_are_reported_not_fatal(self):
        r = self.run_import([self.item(1, 10, 9, "2026-11-01"), self.item(2, 999, 1, "2026-11-01"),
                             {"extId": "3", "animeId": 10, "episode": 1, "watchedOn": "ontem"},
                             self.item(4, 10, 1, "2026-11-02")])
        self.assertEqual(r["watches"], 1)
        self.assertEqual(len(r["problems"]), 3)

    def test_backup_now_copies_db(self):
        path = store.backup_now("teste")
        self.assertTrue(Path(path).exists())
        self.assertIn("maratoma-teste-", Path(path).name)
        second = store.backup_now("teste")  # no mesmo segundo: não pode sobrescrever a primeira
        self.assertNotEqual(path, second)
        self.assertTrue(Path(path).exists() and Path(second).exists())


if __name__ == "__main__":
    unittest.main()
