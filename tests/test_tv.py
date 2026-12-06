"""Séries (TMDB): normalização, banco, biblioteca e API, com o TMDB simulado.

Rodar:  python -m unittest discover -s tests -v
"""
import json
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server"))

import app  # noqa: E402
import config  # noqa: E402
import library  # noqa: E402
import store  # noqa: E402
import tmdb  # noqa: E402
from anilist import MockAniListClient  # noqa: E402
from episode_titles import MockEpisodeTitles  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"
TV_FIXTURE = FIXTURES / "tmdb_mock.json"
T1, T2, SPECIALS = tmdb.tv_id(50011), tmdb.tv_id(50012), tmdb.tv_id(50010)
SUNKEN_T1 = tmdb.tv_id(60021)


def _raw():
    return json.loads(TV_FIXTURE.read_text(encoding="utf-8"))


class NormalizeTest(unittest.TestCase):
    def setUp(self):
        raw = _raw()
        seasons = {int(k): v for k, v in raw["seasons"]["9001"].items()}
        seasons_en = {int(k): v for k, v in raw["seasons_en"]["9001"].items()}
        self.bundle = tmdb.normalize_show(raw["tv"]["9001"], seasons, seasons_en, today="2026-12-06")
        self.by_number = {s["tmdb_season_number"]: s for s in self.bundle["seasons"]}

    def test_one_row_per_season_with_tv_ids(self):
        self.assertEqual([s["id"] for s in self.bundle["seasons"]], [SPECIALS, T1, T2])
        self.assertTrue(all(tmdb.is_tv_id(s["id"]) for s in self.bundle["seasons"]))
        self.assertFalse(tmdb.is_tv_id(21))  # ID do AniList
        self.assertEqual(self.by_number[1]["season_number"], 1)
        self.assertIsNone(self.by_number[0]["season_number"])  # especiais vão para Extras

    def test_titles_portuguese_first_then_english(self):
        t1 = self.by_number[1]
        self.assertEqual(t1["title_english"], "Fábrica de Sonhos")  # o que aparece
        self.assertEqual(t1["title_romaji"], "Dream Factory")       # inglês, como segundo título
        self.assertEqual(t1["media_type"], "tv")
        self.assertEqual(t1["show_id"], 9001)
        self.assertEqual(t1["imdb_id"], "tt9000001")

    def test_generic_episode_title_falls_back_to_english(self):
        titles = [e["title"] for e in self.by_number[1]["episodes_list"]]
        self.assertEqual(titles, ["Piloto", "The Second Shift", "A Linha de Montagem"])

    def test_season_fields(self):
        t1, t2 = self.by_number[1], self.by_number[2]
        self.assertEqual((t1["episodes"], t1["duration"], t1["status"]), (3, 50, "FINISHED"))
        self.assertEqual(t1["average_score"], 81)  # nota da temporada (8,1)
        self.assertEqual(t1["description"], "O primeiro turno da fábrica.")
        self.assertEqual(t2["description"], "Uma fábrica que produz sonhos sob encomenda começa a falhar.")
        self.assertEqual(t1["cover_url"], "https://image.tmdb.org/t/p/w500/fabrica-t1.jpg")
        self.assertEqual(t1["genres"], ["Drama", "Mistério"])
        self.assertIsNone(t1["next_airing"])

    def test_releasing_season_knows_next_episode(self):
        raw = _raw()
        seasons = {int(k): v for k, v in raw["seasons"]["9002"].items()}
        s = tmdb.normalize_show(raw["tv"]["9002"], seasons, {}, today="2026-12-06")["seasons"][0]
        self.assertEqual(s["status"], "RELEASING")
        self.assertEqual(s["next_airing"], {"episode": 4, "airingAt": None, "airingDate": "2099-01-07"})
        self.assertEqual(s["episodes"], 4)
        self.assertEqual(s["description"], "A city wakes up under the sea.")  # sem sinopse em português

    def test_search_item(self):
        item = tmdb.normalize_search_item(_raw()["search"][0])
        self.assertEqual((item["id"], item["showId"], item["mediaType"]), (None, 9001, "tv"))
        self.assertEqual(item["averageScore"], 84)
        self.assertEqual(item["seasonYear"], 2019)
        self.assertIsNone(tmdb.normalize_search_item(_raw()["search"][2])["averageScore"])


class _TempDb(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="maratoma-tv-"))
        self._old_dir = config.DATA_DIR
        config.DATA_DIR = self.tmp / "data"
        store.init_db(seed=False)
        self.tv = tmdb.MockTMDBClient(str(TV_FIXTURE))
        self.lib = library.Library(MockAniListClient(str(FIXTURES / "anilist_mock.json")),
                                   MockEpisodeTitles(str(FIXTURES / "episodes_mock.json")), self.tv)

    def tearDown(self):
        config.DATA_DIR = self._old_dir
        shutil.rmtree(self.tmp, ignore_errors=True)


class LibraryTvTest(_TempDb):
    def test_open_show_saves_all_seasons_and_opens_t1(self):
        res = self.lib.resolve_show(9001)
        self.assertEqual(res["openId"], T1)
        self.assertEqual(res["seasons"], [{"id": T1, "number": 1}, {"id": T2, "number": 2}])
        self.assertEqual(res["anime"]["mediaType"], "tv")
        with store.db() as conn:
            self.assertEqual(len(store.tv_season_rows(conn, 9001)), 3)
            self.assertEqual(len(store.get_episode_rows(conn, T1)), 3)

    def test_open_show_goes_to_the_season_you_are_watching(self):
        self.lib.resolve_show(9001)
        with store.db() as conn:
            store.create_entry(conn, T1, "completed")
            store.create_entry(conn, T2, "watching")
        self.assertEqual(self.lib.resolve_show(9001)["openId"], T2)

    def test_open_show_uses_saved_data_when_fresh(self):
        self.lib.resolve_show(9001)
        calls = len(self.tv.calls)
        self.lib.resolve_show(9001)
        self.lib.episodes(T1)
        self.lib.franchise(T1)
        self.assertEqual(len(self.tv.calls), calls)

    def test_franchise_tabs_and_specials(self):
        self.lib.resolve_show(9001)
        fr = self.lib.franchise(T2)
        self.assertEqual([(s["id"], s["number"]) for s in fr["seasons"]], [(T1, 1), (T2, 2)])
        self.assertEqual([(e["id"], e["relation"]) for e in fr["extras"]], [(SPECIALS, "SPECIALS")])
        self.assertIsNone(fr["warning"])

    def test_episodes_mark_future_ones(self):
        self.lib.resolve_show(9002)
        data = self.lib.episodes(SUNKEN_T1)
        self.assertEqual([i["notAired"] for i in data["items"]], [False, False, False, True])
        self.assertEqual(data["source"], "TMDB")
        self.assertIsNone(data["items"][3]["title"])  # "Episódio 4" genérico vira sem título

    def test_watching_a_whole_season_completes_it_and_fills_the_diary(self):
        self.lib.resolve_show(9001)
        with store.db() as conn:
            entry_id, flags, _ = store.mark_episodes(conn, T1, [1, 2, 3], "2026-12-01")
            self.assertTrue(flags.get("added") and flags.get("completed"))
            items, _ = store.list_diary(conn)
            self.assertEqual(len(items), 3)
            self.assertEqual(items[0]["anime"]["mediaType"], "tv")
            self.assertEqual(items[0]["anime"]["seasonNumber"], 1)
            self.assertEqual(items[0]["episodeTitle"], "A Linha de Montagem")
            self.assertEqual(store.show_status_map(conn, [9001])[9001]["status"], "completed")

    def test_series_never_go_to_anilist_refresh(self):
        self.lib.resolve_show(9001)
        with store.db() as conn:
            store.create_entry(conn, T1, "watching")
            self.assertNotIn(T1, store.stale_anime_ids(conn, force=True))
            self.assertNotIn(T1, store.franchise_pending_ids(conn))
            self.assertEqual(store.stale_tv_show_ids(conn, force=True), [9001])

    def test_sync_refreshes_series_and_skips_without_key(self):
        self.lib.resolve_show(9001)
        with store.db() as conn:
            store.create_entry(conn, T1, "watching")
        before = len(self.tv.calls)
        self.lib.sync.refresh_tv(force=True)
        self.assertGreater(len(self.tv.calls), before)
        self.tv.key = None
        before = len(self.tv.calls)
        self.lib.sync.refresh_tv(force=True)  # sem chave: não faz nada e não dá erro
        self.assertEqual(len(self.tv.calls), before)

    def test_offline_keeps_saved_data_with_warning(self):
        self.lib.resolve_show(9001)
        with store.db() as conn:
            conn.execute("UPDATE anime SET fetched_at = '2000-01-01T00:00:00Z' WHERE media_type = 'tv'")
        self.tv.fail_with = tmdb.TMDBError("Sem conexão com o TMDB.", "offline")
        res = self.lib.resolve_show(9001)
        self.assertEqual(res["openId"], T1)
        self.assertIn("Sem conexão", res["warning"])
        row, err = self.lib.ensure_detail(T1)
        self.assertIsNotNone(row)
        self.assertIsNotNone(err)

    def test_backup_round_trip_keeps_series(self):
        self.lib.resolve_show(9001)
        with store.db() as conn:
            store.mark_episodes(conn, T2, [1], "2026-12-02")
            payload = store.export_all(conn)
        shutil.rmtree(config.DATA_DIR)
        store.init_db(seed=False)
        with store.db() as conn:
            store.import_all(conn, json.loads(json.dumps(payload)))
            row = store.get_anime_row(conn, T2)
            self.assertEqual((row["media_type"], row["show_id"], row["season_number"]), ("tv", 9001, 2))
            self.assertEqual(store.list_diary(conn)[0][0]["anime"]["mediaType"], "tv")


class ApiTvTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="maratoma-tvapi-"))
        cls._old_dir = config.DATA_DIR
        config.DATA_DIR = cls.tmp / "data"
        cls._old_download = library.download_cover
        library.download_cover = lambda *a, **k: None
        store.init_db(seed=False)
        cls.tv = tmdb.MockTMDBClient(str(TV_FIXTURE))
        app.LIB = library.Library(MockAniListClient(str(FIXTURES / "anilist_mock.json")),
                                  MockEpisodeTitles(str(FIXTURES / "episodes_mock.json")), cls.tv)
        cls.httpd = app.Server(("127.0.0.1", 0), app.Handler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        app.LIB.sync.wait(15)
        cls.httpd.shutdown()
        cls.httpd.server_close()
        library.download_cover = cls._old_download
        config.DATA_DIR = cls._old_dir
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.tv.key = "mock-key"
        self.tv.fail_with = None

    def call(self, method, path, body=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def test_search_series_open_add_and_mark(self):
        status, data = self.call("GET", "/api/search?q=cidade&type=tv")
        self.assertEqual(status, 200)
        self.assertEqual(data["type"], "tv")
        self.assertEqual([(r["showId"], r["entry"]) for r in data["results"]], [(9002, None)])

        status, opened = self.call("POST", "/api/tv/9002/open", {})
        self.assertEqual((status, opened["openId"]), (200, SUNKEN_T1))

        status, added = self.call("POST", "/api/entries", {"animeId": SUNKEN_T1, "status": "planning"})
        self.assertEqual(status, 201)
        self.assertEqual(added["entry"]["anime"]["mediaType"], "tv")

        status, marked = self.call("POST", f"/api/anime/{SUNKEN_T1}/watches",
                                   {"episodes": [1], "watchedOn": "2026-12-05"})
        self.assertEqual((status, marked["entry"]["status"]), (200, "watching"))

        _, data = self.call("GET", "/api/search?q=cidade&type=tv")
        self.assertEqual(data["results"][0]["entry"]["status"], "watching")
        self.assertEqual(data["results"][0]["entry"]["animeId"], SUNKEN_T1)

        _, eps = self.call("GET", f"/api/anime/{SUNKEN_T1}/episodes")
        self.assertTrue(eps["items"][3]["notAired"])
        _, fr = self.call("GET", f"/api/anime/{SUNKEN_T1}/franchise")
        self.assertEqual([s["number"] for s in fr["seasons"]], [1])
        _, detail = self.call("GET", f"/api/anime/{SUNKEN_T1}")
        self.assertEqual(detail["anime"]["siteUrl"], "https://www.themoviedb.org/tv/9002/season/1")
        _, diary = self.call("GET", "/api/diary")
        self.assertTrue(any(i["anime"]["mediaType"] == "tv" for i in diary["items"]))

    def test_anime_search_still_uses_anilist(self):
        status, data = self.call("GET", "/api/search?q=dorohedoro")
        self.assertEqual((status, data["type"]), (200, "anime"))
        self.assertTrue(data["results"])
        self.assertTrue(all("showId" not in r for r in data["results"]))

    def test_series_search_without_key_explains_what_to_do(self):
        self.tv.key = None
        status, data = self.call("GET", "/api/search?q=cidade&type=tv")
        self.assertEqual((status, data["kind"]), (409, "no_key"))
        self.assertIn("TMDB", data["error"])

    def test_unknown_season_id_is_404(self):
        status, _ = self.call("GET", f"/api/anime/{tmdb.tv_id(999999)}")
        self.assertEqual(status, 404)
        status, _ = self.call("POST", "/api/entries", {"animeId": tmdb.tv_id(999999), "status": "planning"})
        self.assertEqual(status, 404)

    def test_tmdb_key_settings(self):
        status, data = self.call("GET", "/api/settings/tmdb")
        self.assertEqual((status, data["configured"]), (200, True))
        status, data = self.call("POST", "/api/settings/tmdb", {"key": "curta"})
        self.assertEqual(status, 400)
        status, data = self.call("POST", "/api/settings/tmdb", {"key": "chave-errada" * 2})
        self.assertEqual(status, 200)  # o mock só recusa a chave exatamente igual a "chave-errada"
        status, data = self.call("POST", "/api/settings/tmdb", {"key": "abcdef0123456789abcdef0123456789"})
        self.assertEqual((status, data["source"], data["hint"]), (200, "app", "…6789"))
        self.assertNotIn("abcdef0123456789", json.dumps(data))  # nunca devolve a chave inteira
        with store.db() as conn:
            self.assertEqual(store.get_meta(conn, "tmdb_key"), "abcdef0123456789abcdef0123456789")
        status, data = self.call("DELETE", "/api/settings/tmdb")
        self.assertEqual((status, data["source"]), (200, "mock"))

    def test_rejected_key_is_not_saved(self):
        with store.db() as conn:
            store.set_meta(conn, "tmdb_key", None)
        orig = self.tv.check_key
        self.tv.check_key = lambda key: (_ for _ in ()).throw(tmdb.TMDBError("O TMDB recusou a chave.", "auth"))
        try:
            status, data = self.call("POST", "/api/settings/tmdb", {"key": "abcdef0123456789abcdef0123456789"})
        finally:
            self.tv.check_key = orig
        self.assertEqual((status, data["kind"]), (400, "auth"))
        with store.db() as conn:
            self.assertIsNone(store.get_meta(conn, "tmdb_key"))


if __name__ == "__main__":
    unittest.main()
