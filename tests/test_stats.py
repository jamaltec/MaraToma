"""Testes das Estatísticas, dos gêneros em português e da cópia diária do banco.

Rodar:  python -m unittest discover -s tests -v
"""
import os
import shutil
import sys
import tempfile
import time
import unittest
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server"))

import config  # noqa: E402
import genres  # noqa: E402
import stats  # noqa: E402
import store  # noqa: E402

TODAY = date(2026, 12, 6)
TV = config.TV_ID_BASE


class GenresTest(unittest.TestCase):
    def test_anilist_and_tmdb_become_the_same_portuguese_names(self):
        self.assertEqual(genres.pt(["Action", "Mystery", "Sci-Fi"]), ["Ação", "Mistério", "Ficção científica"])
        self.assertEqual(genres.pt(["Ação e Aventura", "Mistério", "Adventure"]), ["Ação", "Aventura", "Mistério"])
        self.assertEqual(genres.pt(["Coisa Nova", "", None]), ["Coisa Nova"])


class _Db(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="maratoma-stats-"))
        self._old_dir = config.DATA_DIR
        config.DATA_DIR = self.tmp / "data"
        store.init_db(seed=False)

    def tearDown(self):
        config.DATA_DIR = self._old_dir
        shutil.rmtree(self.tmp, ignore_errors=True)


class StatsTest(_Db):
    def setUp(self):
        super().setUp()
        with store.db() as conn:
            # Anime em duas temporadas ligadas por SEQUEL/PREQUEL.
            store.upsert_anime(conn, {"id": 1, "title_english": "Inferno", "episodes": 13, "duration": 24,
                                      "start_date": "2023-04-01", "genres": ["Action", "Mystery"],
                                      "relations": [{"id": 2, "relation": "SEQUEL"}]})
            store.upsert_anime(conn, {"id": 2, "title_english": "Inferno Season 2", "episodes": 12, "duration": 24,
                                      "start_date": "2026-01-10", "genres": ["Action"],
                                      "relations": [{"id": 1, "relation": "PREQUEL"}]})
            # Série com duas temporadas (mesmo show do TMDB).
            for sid, n in ((TV + 11, 1), (TV + 12, 2)):
                store.upsert_anime(conn, {"id": sid, "title_english": "Casa Assombrada", "episodes": 10,
                                          "duration": 60, "media_type": "tv", "show_id": 900,
                                          "genres": ["Mistério", "Drama"]})
                conn.execute("UPDATE anime SET season_number = ? WHERE id = ?", (n, sid))
            store.mark_episodes(conn, 1, [1, 2, 3], "2026-02-01", rating=4)
            store.mark_episodes(conn, 2, [1], "2026-02-02", rating=5)
            store.mark_episodes(conn, TV + 11, [1, 2], "2026-02-02", rating=3)
            store.mark_episodes(conn, TV + 12, [1], "2025-11-30", rating=5)
            store.mark_episodes(conn, 1, [4], None)  # sem data: não conta nas Estatísticas

    def compute(self, media="all", period="all"):
        with store.db() as conn:
            return stats.compute(conn, media, period, today=TODAY)

    def test_totals_use_only_dated_episodes(self):
        s = self.compute()
        self.assertEqual(s["totals"]["episodes"], 7)
        self.assertEqual(s["totals"]["hours"], round((4 * 24 + 3 * 60) / 60, 1))
        self.assertEqual(s["years"], ["2026", "2025"])

    def test_media_and_period_filters(self):
        self.assertEqual(self.compute("anime")["totals"]["episodes"], 4)
        self.assertEqual(self.compute("tv")["totals"]["episodes"], 3)
        self.assertEqual(self.compute("all", "2025")["totals"]["episodes"], 1)
        self.assertEqual(self.compute("all", "month")["totals"]["episodes"], 0)
        months = self.compute("all", "2026")["months"]
        self.assertEqual(len(months), 12)
        self.assertEqual(months[1]["label"], "fev")
        self.assertGreater(months[1]["hours"], 0)

    def test_franchise_groups_seasons_in_highlights(self):
        top = self.compute()["top"]
        titles = [t["title"] for t in top]
        # As duas temporadas de cada um viram um só item, com o nome da primeira temporada.
        self.assertEqual(sorted(titles), ["Casa Assombrada", "Inferno"])
        inferno = next(t for t in top if t["title"] == "Inferno")
        self.assertEqual((inferno["rated"], inferno["average"]), (4, 4.2))
        self.assertEqual(inferno["animeId"], 2)  # abre a temporada mais recente

    def test_genres_in_portuguese_counted_by_hours(self):
        g = {x["name"]: x["hours"] for x in self.compute()["genres"]}
        self.assertEqual(g["Mistério"], round((3 * 24 + 3 * 60) / 60, 1))  # Mystery (AniList) + Mistério (TMDB)
        self.assertNotIn("Mystery", g)

    def test_retro_only_for_a_year(self):
        self.assertIsNone(self.compute("all", "all")["retro"])
        r = self.compute("all", "2026")["retro"]
        self.assertEqual(r["month"], "fevereiro")
        self.assertEqual(r["mostWatched"]["title"], "Inferno")
        self.assertEqual(r["mostWatched"]["episodes"], 4)

    def test_streaks(self):
        s = self.compute()
        self.assertEqual(s["streak"]["best"], 2)  # 01/02 e 02/02
        self.assertEqual(s["streak"]["current"], 0)


class DailyBackupTest(_Db):
    def test_one_copy_per_day_and_keeps_the_last_ones(self):
        folder = config.DATA_DIR / "backups"
        first = store.daily_backup()
        self.assertIsNotNone(first)
        self.assertIsNone(store.daily_backup())  # menos de um dia depois: não copia de novo
        old = time.time() - 2 * 86400
        os.utime(first, (old, old))
        self.assertIsNotNone(store.daily_backup(datetime.now()))
        for i in range(config.BACKUP_KEEP + 3):
            (folder / f"maratoma-diario-20200101-0000{i:02d}.db").write_bytes(b"x")
        store.daily_backup()
        self.assertEqual(len(list(folder.glob("maratoma-diario-*.db"))), config.BACKUP_KEEP)


if __name__ == "__main__":
    unittest.main()
