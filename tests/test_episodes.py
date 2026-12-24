"""Testes dos episódios, do Diário, do "Desfazer" e das temporadas (T1, T2...).

Rodar:  python -m unittest discover -s tests -v
"""
import shutil
import sqlite3
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server"))

import config  # noqa: E402
import library  # noqa: E402
import store  # noqa: E402
from anilist import MockAniListClient  # noqa: E402
from episode_titles import EpisodeTitles, EpisodeSourceError, MockEpisodeTitles  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "anilist_mock.json"
EPISODES = ROOT / "tests" / "fixtures" / "episodes_mock.json"


class _TempDb(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="maratoma-ep-"))
        self._old_dir = config.DATA_DIR
        config.DATA_DIR = self.tmp / "data"
        store.init_db(seed=False)

    def tearDown(self):
        config.DATA_DIR = self._old_dir
        shutil.rmtree(self.tmp, ignore_errors=True)


class WatchesTest(_TempDb):
    def setUp(self):
        super().setUp()
        with store.db() as conn:
            store.upsert_anime(conn, {"id": 105636, "title_romaji": "Dorohedoro", "episodes": 12, "duration": 24})
            store.upsert_anime(conn, {"id": 173172, "title_romaji": "Dorohedoro S2", "episodes": 11, "duration": 24})

    def active(self, conn, anime_id=105636):
        return sorted(w["episode"] for w in store.watches_for_anime(conn, anime_id))

    def test_mark_creates_entry_and_diary(self):
        with store.db() as conn:
            entry_id, flags, _ = store.mark_episodes(conn, 105636, [1, 2, 3], "2026-11-30", rating=4)
            self.assertTrue(flags.get("added"))
            e = store.get_entry_api(conn, entry_id)
            self.assertEqual((e["status"], e["progress"]), ("watching", 3))
            items, more = store.list_diary(conn)
        self.assertFalse(more)
        self.assertEqual([i["episode"] for i in items], [3, 2, 1])
        self.assertEqual(items[0]["watchedOn"], "2026-11-30")
        self.assertEqual(items[0]["rating"], 4)
        self.assertEqual(items[0]["anime"]["title"]["romaji"], "Dorohedoro")

    def test_mark_all_completes(self):
        with store.db() as conn:
            entry_id, flags, _ = store.mark_episodes(conn, 105636, range(1, 13), "2026-12-01")
            self.assertTrue(flags.get("completed"))
            self.assertEqual(store.get_entry_api(conn, entry_id)["status"], "completed")
            # Marcar de novo o que já foi visto não duplica.
            store.mark_episodes(conn, 105636, [1, 2], "2026-12-02")
            self.assertEqual(len(store.list_diary(conn)[0]), 12)

    def test_gap_then_plus_one_fills_lowest(self):
        with store.db() as conn:
            entry_id, _, _ = store.mark_episodes(conn, 105636, [7], None)
            self.assertEqual(store.get_entry_api(conn, entry_id)["progress"], 1)
            store.update_entry(conn, entry_id, {"progressDelta": 1})
            self.assertEqual(self.active(conn), [1, 7])
            # O +1 entra no Diário com a data de hoje; o marcado sem data, não.
            items, _ = store.list_diary(conn)
        self.assertEqual([(i["episode"], i["watchedOn"]) for i in items], [(1, store.today_local())])

    def test_minus_one_removes_latest_marked(self):
        with store.db() as conn:
            entry_id, _, _ = store.mark_episodes(conn, 105636, [1, 2], "2026-11-01")
            store.mark_episodes(conn, 105636, [5], "2026-11-02")
            store.update_entry(conn, entry_id, {"progressDelta": -1})
            self.assertEqual(self.active(conn), [1, 2])
            self.assertEqual(store.get_entry_api(conn, entry_id)["progress"], 2)

    def test_complete_then_back_to_queue(self):
        with store.db() as conn:
            entry_id, _, _ = store.mark_episodes(conn, 105636, [1, 2], "2026-11-01")
            store.update_entry(conn, entry_id, {"status": "completed", "watchedOn": "2026-11-05"})
            e = store.get_entry_api(conn, entry_id)
            self.assertEqual((e["status"], e["progress"]), ("completed", 12))
            store.update_entry(conn, entry_id, {"status": "planning"})
            e = store.get_entry_api(conn, entry_id)
            self.assertEqual((e["status"], e["progress"]), ("planning", 0))
            self.assertEqual(self.active(conn), [])
            # O que tinha data continua no Diário.
            self.assertEqual(len(store.list_diary(conn)[0]), 12)

    def test_completed_without_date_stays_out_of_diary(self):
        with store.db() as conn:
            entry_id = store.create_entry(conn, 173172, "completed")
            self.assertEqual(store.get_entry_api(conn, entry_id)["progress"], 11)
            self.assertEqual(len(self.active(conn, 173172)), 11)
            self.assertEqual(store.list_diary(conn)[0], [])
            store.update_entry(conn, entry_id, {"status": "planning"})
            left = conn.execute("SELECT COUNT(*) FROM watches WHERE anime_id = 173172").fetchone()[0]
        self.assertEqual(left, 0)

    def test_undo_mark_that_added_to_list(self):
        with store.db() as conn:
            _, _, change = store.mark_episodes(conn, 105636, [1, 2, 3], "2026-11-30")
            store.apply_undo(conn, change.token())
            self.assertIsNone(store.get_entry_by_anime(conn, 105636))
            self.assertEqual(self.active(conn), [])
            self.assertEqual(store.list_events(conn, 105636), [])

    def test_undo_minus_one_restores_same_episode(self):
        with store.db() as conn:
            entry_id, _, _ = store.mark_episodes(conn, 105636, [1, 2, 3], "2026-11-30")
            before = store.get_entry_row(conn, entry_id)
            change = store.Change(105636, before)
            store.update_entry(conn, entry_id, {"progressDelta": -1}, change=change)
            self.assertEqual(self.active(conn), [1, 2])
            store.apply_undo(conn, change.token())
            self.assertEqual(self.active(conn), [1, 2, 3])
            self.assertEqual(store.get_entry_api(conn, entry_id)["progress"], 3)
            self.assertEqual(store.list_diary(conn)[0][0]["watchedOn"], "2026-11-30")

    def test_delete_entry_keeps_diary_and_undo(self):
        with store.db() as conn:
            entry_id, _, _ = store.mark_episodes(conn, 105636, [1, 2], "2026-11-30")
            change = store.Change(105636, store.get_entry_row(conn, entry_id))
            store.delete_entry(conn, entry_id, change=change)
            self.assertIsNone(store.get_entry_by_anime(conn, 105636))
            self.assertEqual(len(store.list_diary(conn)[0]), 2)
            store.apply_undo(conn, change.token())
            e = store.get_entry_api(conn, entry_id)
            self.assertEqual((e["status"], e["progress"]), ("watching", 2))
            self.assertEqual(self.active(conn), [1, 2])

    def test_reaction_mark_edit_undo(self):
        with store.db() as conn:
            _, _, change = store.mark_episodes(conn, 105636, [1], "2026-12-24", reaction="cinema")
            watch = store.watches_for_anime(conn, 105636)[0]
            self.assertEqual(watch["reaction"], "cinema")
            items, _ = store.list_diary(conn)
            self.assertEqual(items[0]["reaction"], "cinema")
            with self.assertRaises(store.StoreError):
                store.mark_episodes(conn, 105636, [2], "2026-12-24", reaction="nota 10")
            self.assertEqual(store.edit_watch(conn, watch["id"], {"reaction": "cumpriu"})["reaction"], "cumpriu")
            self.assertIsNone(store.edit_watch(conn, watch["id"], {"reaction": None})["reaction"])
            store.edit_watch(conn, watch["id"], {"reaction": "perdi"})
            _, _, change = store.delete_watch(conn, watch["id"])
            store.apply_undo(conn, change.token())
            self.assertEqual(store.watches_for_anime(conn, 105636)[0]["reaction"], "perdi")
            exported = store.export_all(conn)
        self.assertEqual(exported["watches"][0]["reaction"], "perdi")

    def test_edit_and_delete_watch(self):
        with store.db() as conn:
            entry_id, _, _ = store.mark_episodes(conn, 105636, [1, 2], "2026-11-30")
            watch = store.watches_for_anime(conn, 105636)[1]
            edited = store.edit_watch(conn, watch["id"], {"watchedOn": "2026-01-01", "rating": 4.5})
            self.assertEqual((edited["watchedOn"], edited["rating"]), ("2026-01-01", 4.5))
            future = (date.today() + timedelta(days=5)).isoformat()
            with self.assertRaises(store.StoreError):
                store.edit_watch(conn, watch["id"], {"watchedOn": future})
            with self.assertRaises(store.StoreError):
                store.edit_watch(conn, watch["id"], {"watchedOn": "31/12/2026"})
            _, _, change = store.delete_watch(conn, watch["id"])
            self.assertEqual(store.get_entry_api(conn, entry_id)["progress"], 1)
            store.apply_undo(conn, change.token())
            self.assertEqual(store.get_entry_api(conn, entry_id)["progress"], 2)
            restored = store.get_watch_row(conn, watch["id"])
            self.assertEqual((restored["watched_on"], restored["rating"]), ("2026-01-01", 9))

    def test_mark_validation(self):
        with store.db() as conn:
            for bad in ([13], [0], ["x"], []):
                with self.assertRaises(store.StoreError, msg=bad):
                    store.mark_episodes(conn, 105636, bad, None)
            with self.assertRaises(store.StoreError):
                store.mark_episodes(conn, 999999, [1], None)
            with self.assertRaises(store.StoreError):
                store.apply_undo(conn, {"v": 99})

    def test_export_import_keeps_watches(self):
        with store.db() as conn:
            store.mark_episodes(conn, 105636, [1, 2, 3], "2026-11-30", rating=3.5)
            data = store.export_all(conn)
        self.assertEqual(len(data["watches"]), 3)
        config.DATA_DIR = self.tmp / "data2"
        store.init_db(seed=False)
        with store.db() as conn:
            store.import_all(conn, data)
            store.import_all(conn, data)  # de novo: não duplica
            items, _ = store.list_diary(conn)
            self.assertEqual([i["episode"] for i in items], [3, 2, 1])
            self.assertEqual(items[0]["rating"], 3.5)
            self.assertEqual(store.get_entry_by_anime(conn, 105636)["progress"], 3)


class MigrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="maratoma-mig-"))
        self._old_dir = config.DATA_DIR
        config.DATA_DIR = self.tmp / "data"

    def tearDown(self):
        config.DATA_DIR = self._old_dir
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_v1_database_is_upgraded_with_backup(self):
        config.DATA_DIR.mkdir(parents=True)
        conn = sqlite3.connect(str(config.db_path()))
        conn.executescript(store.SCHEMA_SQL)
        conn.execute("PRAGMA user_version = 1")
        conn.execute("INSERT INTO profiles (id, name, created_at) VALUES (1, 'Eu', '2026-01-01T00:00:00Z')")
        conn.execute("INSERT INTO anime (id, title_romaji, episodes) VALUES (790, 'Ergo Proxy', 23)")
        conn.execute("INSERT INTO entries (profile_id, anime_id, status, progress, created_at, updated_at) "
                     "VALUES (1, 790, 'watching', 5, '2026-01-01T00:00:00Z', '2026-01-02T00:00:00Z')")
        conn.execute("INSERT INTO meta (key, value) VALUES ('seeded', 'x')")
        conn.commit()
        conn.close()

        info = store.init_db(seed=True)
        self.assertIsNotNone(info["backup"])
        self.assertTrue(Path(info["backup"]).exists())
        self.assertFalse(info["seeded"])
        with store.db() as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], store.SCHEMA_VERSION)
            watches = store.watches_for_anime(conn, 790)
            self.assertEqual([w["episode"] for w in watches], [1, 2, 3, 4, 5])
            self.assertTrue(all(w["watchedOn"] is None for w in watches))
            self.assertEqual(store.list_diary(conn)[0], [])
            entry = store.get_entry_by_anime(conn, 790)
            store.update_entry(conn, entry["id"], {"progressDelta": 1})
            self.assertEqual(store.get_entry_by_anime(conn, 790)["progress"], 6)
        # Rodar de novo não faz outra cópia.
        self.assertIsNone(store.init_db(seed=True)["backup"])

    def test_old_maratona_db_is_adopted(self):
        # Antes de virar Maratoma, o banco se chamava maratona.db.
        config.DATA_DIR.mkdir(parents=True)
        store.init_db(seed=False)
        with store.db() as conn:
            conn.execute("INSERT INTO anime (id, title_romaji, episodes) VALUES (790, 'Ergo Proxy', 23)")
            store.create_entry(conn, 790, "watching", progress=2)
        config.db_path().replace(config.DATA_DIR / config.LEGACY_DB_NAME)
        self.assertFalse(config.db_path().exists())

        store.init_db(seed=True)
        self.assertTrue(config.db_path().exists())
        self.assertFalse((config.DATA_DIR / config.LEGACY_DB_NAME).exists())
        with store.db() as conn:
            self.assertEqual(store.get_entry_by_anime(conn, 790)["progress"], 2)
            # Não recebe os dados iniciais por cima da lista antiga.
            self.assertEqual(len(store.list_entries(conn)), 1)


class LibraryTest(_TempDb):
    def setUp(self):
        super().setUp()
        self.client = MockAniListClient(str(FIXTURE))
        self.titles = MockEpisodeTitles(str(EPISODES))
        self.lib = library.Library(self.client, self.titles)
        with store.db() as conn:
            for media in self.client.fetch_many([105636, 97986]).values():
                store.upsert_anime(conn, media)

    def test_episode_list_with_titles(self):
        data = self.lib.episodes(105636)
        self.assertEqual(data["total"], 12)
        self.assertEqual(len(data["items"]), 12)
        self.assertEqual(data["source"], "simulado")
        self.assertEqual(data["items"][0]["title"], "Cabeça de Lagarto")
        self.assertEqual(data["items"][0]["aired"], "2020-01-12")
        self.assertIsNone(data["items"][6]["title"])  # "Episode 7" é genérico: não mostra
        self.assertIsNone(data["items"][0]["watch"])
        with store.db() as conn:
            store.mark_episodes(conn, 105636, [1], "2026-12-01")
        data = self.lib.episodes(105636)
        self.assertEqual(data["items"][0]["watch"]["watchedOn"], "2026-12-01")
        self.assertEqual(data["entry"]["progress"], 1)
        self.assertEqual(self.titles.calls, [105636])  # segunda vez veio do cache

    def test_diary_shows_episode_title(self):
        self.lib.episodes(105636)
        with store.db() as conn:
            store.mark_episodes(conn, 105636, [2], "2026-12-01")
            items, _ = store.list_diary(conn)
        self.assertEqual(items[0]["episodeTitle"], "Cogumelos em Dia de Festa")

    def test_titles_offline_still_lists_episodes(self):
        self.titles.offline = True
        data = self.lib.episodes(105636)
        self.assertTrue(data["warning"])
        self.assertEqual(len(data["items"]), 12)
        self.assertIsNone(data["items"][0]["title"])
        self.titles.offline = False
        self.assertEqual(self.lib.episodes(105636)["items"][0]["title"], "Cabeça de Lagarto")

    def test_releasing_without_total_uses_next_airing(self):
        with store.db() as conn:
            store.upsert_anime(conn, {"id": 5000, "title_romaji": "Em lançamento", "episodes": None,
                                      "status": "RELEASING", "next_airing": {"episode": 5, "airingAt": 1900000000}})
        data = self.lib.episodes(5000)
        self.assertIsNone(data["total"])
        self.assertEqual([i["number"] for i in data["items"]], [1, 2, 3, 4, 5])
        self.assertTrue(data["items"][4]["notAired"])
        self.assertEqual(data["items"][4]["airingAt"], 1900000000)
        self.assertFalse(data["items"][3]["notAired"])

    def test_franchise_seasons_and_extras(self):
        res = self.lib.franchise(105636)
        self.assertIsNone(res["warning"])
        self.assertEqual([s["id"] for s in res["seasons"]], [105636, 173172, 999002])
        self.assertEqual([s["number"] for s in res["seasons"]], [1, 2, 3])
        self.assertIn(110229, [e["id"] for e in res["extras"]])
        with store.db() as conn:
            self.assertEqual(store.get_anime_row(conn, 173172)["season_number"], 2)
            self.assertIsNotNone(store.get_anime_row(conn, 105636)["franchise_checked_at"])
        # Abrindo pela T2 dá o mesmo resultado.
        again = self.lib.franchise(173172)
        self.assertEqual([s["id"] for s in again["seasons"]], [105636, 173172, 999002])

    def test_franchise_movies_go_to_extras(self):
        res = self.lib.franchise(97986)
        self.assertEqual([s["id"] for s in res["seasons"]], [97986])
        self.assertEqual({e["id"] for e in res["extras"]}, {100643, 100642})
        with store.db() as conn:
            store.create_entry(conn, 97986, "planning")
        res = self.lib.franchise(97986)
        self.assertEqual(res["seasons"][0]["entry"]["status"], "planning")

    def test_announced_sequel_without_format_is_next_season(self):
        with store.db() as conn:
            store.upsert_anime(conn, {"id": 7000, "title_romaji": "Série", "format": "TV", "episodes": 12,
                                      "start_date": "2020-01-01",
                                      "relations": [{"id": 7001, "relation": "SEQUEL", "format": None,
                                                     "title_romaji": "Série 2", "status": "NOT_YET_RELEASED"}]})
        res = self.lib.franchise(7000)
        self.assertEqual([(s["id"], s["number"]) for s in res["seasons"]], [(7000, 1), (7001, 2)])
        self.assertEqual(res["extras"], [])

    def test_franchise_offline_does_not_save(self):
        self.client.offline = True
        res = self.lib.franchise(105636)
        self.assertTrue(res["warning"])
        self.assertEqual([s["id"] for s in res["seasons"]], [105636])
        with store.db() as conn:
            self.assertIsNone(store.get_anime_row(conn, 105636)["franchise_checked_at"])

    def test_background_resolution(self):
        with store.db() as conn:
            store.create_entry(conn, 105636, "planning")
            store.create_entry(conn, 97986, "planning")
        self.lib.resolve_franchises_background()
        self.lib.wait_franchises(10)
        with store.db() as conn:
            self.assertEqual(store.franchise_pending_ids(conn), [])
            self.assertEqual(store.get_anime_row(conn, 105636)["season_number"], 1)


class EpisodeSourcesTest(unittest.TestCase):
    """Ordem das fontes de títulos (sem internet: fontes falsas)."""

    class Fake:
        def __init__(self, name, result=None, error=None):
            self.name, self.result, self.error = name, result, error

        def episodes(self, *args):
            if self.error:
                raise self.error
            return self.result

    def test_falls_back_to_second_source(self):
        first = self.Fake("A", error=EpisodeSourceError("x", "not_found"))
        second = self.Fake("B", result=[{"number": 1, "title": "Oi"}])
        items, source = EpisodeTitles([first, second]).episodes(1, 2, 12)
        self.assertEqual((source, len(items)), ("B", 1))

    def test_all_offline_raises(self):
        sources = [self.Fake("A", error=EpisodeSourceError("off", "offline")),
                   self.Fake("B", error=EpisodeSourceError("off", "offline"))]
        with self.assertRaises(EpisodeSourceError):
            EpisodeTitles(sources).episodes(1, 2, 12)

    def test_all_caps_titles_are_fixed(self):
        from episode_titles import _clean_title
        self.assertEqual(_clean_title("INSIDE THE GARBAGE BAG / A QUIET DINNER"),
                         "Inside the Garbage Bag / A Quiet Dinner")
        self.assertEqual(_clean_title("CAIMAN"), "Caiman")
        self.assertEqual(_clean_title("The Day of the Dog"), "The Day of the Dog")  # já estava certo
        self.assertEqual(_clean_title("  Dois   espaços "), "Dois espaços")
        self.assertIsNone(_clean_title("EPISODE 7"))

    def test_nobody_knows_returns_empty(self):
        sources = [self.Fake("A", error=EpisodeSourceError("x", "not_found")), self.Fake("B", result=[])]
        self.assertEqual(EpisodeTitles(sources).episodes(1, 2, 12), ([], None))


if __name__ == "__main__":
    unittest.main()
