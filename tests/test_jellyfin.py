"""Testes da integração com o Jellyfin (beta): webhook, palpite do anime e avaliação pendente.

Rodar:  python -m unittest discover -s tests -v
"""
import json
import os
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
import jellyfin  # noqa: E402
import library  # noqa: E402
import store  # noqa: E402
from anilist import MockAniListClient  # noqa: E402
from episode_titles import MockEpisodeTitles  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "anilist_mock.json"
EPISODES = ROOT / "tests" / "fixtures" / "episodes_mock.json"
TOKEN = "teste-token-123"

# Animes e uma série inventados, com IDs altos para não bater com os dados iniciais.
SAGA_T1 = {"id": 900001, "title_romaji": "Kaze no Saga", "title_english": "Wind Saga", "synonyms": [],
           "format": "TV", "episodes": 12}
SAGA_T2 = {"id": 900002, "title_romaji": "Kaze no Saga Season 2", "title_english": "Wind Saga Season 2",
           "synonyms": [], "format": "TV", "episodes": 10}
SAGA_FILME = {"id": 900003, "title_romaji": "Kaze no Saga Movie", "title_english": "Wind Saga: The Movie",
              "synonyms": [], "format": "MOVIE", "episodes": 1, "season_year": 2024}
SERIE_T1 = {"id": config.TV_ID_BASE + 7001, "title_english": "Ruas de Neon", "title_romaji": "Neon Streets",
            "synonyms": [], "format": "TV", "episodes": 8, "media_type": "tv", "show_id": 555}
SERIE_T2 = {"id": config.TV_ID_BASE + 7002, "title_english": "Ruas de Neon", "title_romaji": "Neon Streets",
            "synonyms": [], "format": "TV", "episodes": 8, "media_type": "tv", "show_id": 555}


def stop_payload(**over):
    base = {"NotificationType": "PlaybackStop", "ItemType": "Episode", "ItemId": "abc",
            "SeriesName": "Wind Saga", "Name": "O vento", "SeasonNumber": "1", "EpisodeNumber": "3",
            "PlayedToCompletion": "True", "NotificationUsername": "jamal"}
    base.update(over)
    return base


def seed_library(conn):
    for data, season in ((SAGA_T1, 1), (SAGA_T2, 2), (SAGA_FILME, None), (SERIE_T1, 1), (SERIE_T2, 2)):
        store.upsert_anime(conn, data)
        conn.execute("UPDATE anime SET season_number = ? WHERE id = ?", (season, data["id"]))
    store.create_entry(conn, SAGA_T1["id"], "watching")
    store.create_entry(conn, SERIE_T1["id"], "watching")


class ParseEventTest(unittest.TestCase):
    def test_finished_episode(self):
        event, reason = jellyfin.parse_event(stop_payload())
        self.assertEqual(reason, "ok")
        self.assertEqual((event["kind"], event["season"], event["episode"]), ("episode", 1, 3))

    def test_stopped_early_is_ignored(self):
        event, reason = jellyfin.parse_event(stop_payload(PlayedToCompletion="False",
                                                          PlaybackPositionTicks=100, RunTimeTicks=1000))
        self.assertIsNone(event)
        self.assertEqual(reason, "parou antes do fim")

    def test_almost_finished_counts(self):
        event, _ = jellyfin.parse_event(stop_payload(PlayedToCompletion="False",
                                                     PlaybackPositionTicks=900, RunTimeTicks=1000))
        self.assertIsNotNone(event)

    def test_other_events_and_types_are_ignored(self):
        self.assertIsNone(jellyfin.parse_event(stop_payload(NotificationType="PlaybackStart"))[0])
        self.assertIsNone(jellyfin.parse_event(stop_payload(ItemType="Audio"))[0])

    def test_movie(self):
        event, _ = jellyfin.parse_event({"NotificationType": "PlaybackStop", "ItemType": "Movie",
                                         "Name": "Wind Saga: The Movie", "Year": "2024",
                                         "PlayedToCompletion": True})
        self.assertEqual((event["kind"], event["episode"]), ("movie", 1))


class MatchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="maratoma-jf-"))
        self._old = config.DATA_DIR
        config.DATA_DIR = self.tmp / "data"
        store.init_db(seed=False)
        with store.db() as conn:
            seed_library(conn)

    def tearDown(self):
        config.DATA_DIR = self._old
        shutil.rmtree(self.tmp, ignore_errors=True)

    def guess(self, **over):
        event, _ = jellyfin.parse_event(stop_payload(**over))
        with store.db() as conn:
            return jellyfin.match(conn, event)

    def test_same_season(self):
        g = self.guess()
        self.assertEqual((g["anime_id"], g["episode"]), (SAGA_T1["id"], 3))

    def test_second_season_even_outside_the_list(self):
        g = self.guess(SeasonNumber="2", EpisodeNumber="4")
        self.assertEqual((g["anime_id"], g["episode"]), (SAGA_T2["id"], 4))

    def test_absolute_numbering_goes_to_next_season(self):
        # Jellyfin diz S01E15; T1 tem 12 eps, então é a T2 E3.
        g = self.guess(EpisodeNumber="15")
        self.assertEqual((g["anime_id"], g["episode"]), (SAGA_T2["id"], 3))

    def test_tv_show_by_portuguese_name(self):
        g = self.guess(SeriesName="Ruas de Neon", SeasonNumber="2", EpisodeNumber="1")
        self.assertEqual((g["anime_id"], g["episode"]), (SERIE_T2["id"], 1))

    def test_unknown_series(self):
        g = self.guess(SeriesName="Nada a Ver")
        self.assertIsNone(g["anime_id"])

    def test_movie(self):
        event, _ = jellyfin.parse_event({"NotificationType": "PlaybackStop", "ItemType": "Movie",
                                         "Name": "Wind Saga: The Movie", "Year": "2024",
                                         "PlayedToCompletion": "True"})
        with store.db() as conn:
            g = jellyfin.match(conn, event)
        self.assertEqual(g["anime_id"], SAGA_FILME["id"])


class WebhookApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="maratoma-jfapi-"))
        cls._old_dir = config.DATA_DIR
        config.DATA_DIR = cls.tmp / "data"
        cls._old_download = library.download_cover
        library.download_cover = lambda *a, **k: None
        cls._old_env = {k: os.environ.get(k) for k in (jellyfin.TOKEN_ENV, jellyfin.TELEGRAM_TOKEN_ENV)}
        os.environ[jellyfin.TOKEN_ENV] = TOKEN
        os.environ.pop(jellyfin.TELEGRAM_TOKEN_ENV, None)
        store.init_db(seed=False)
        with store.db() as conn:
            seed_library(conn)
        app.LIB = library.Library(MockAniListClient(str(FIXTURE)), MockEpisodeTitles(str(EPISODES)))
        cls.httpd = app.Server(("127.0.0.1", 0), app.Handler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        app.LIB.wait_franchises(15)
        cls.httpd.shutdown()
        cls.httpd.server_close()
        library.download_cover = cls._old_download
        config.DATA_DIR = cls._old_dir
        for k, v in cls._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def call(self, method, path, body=None, headers=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, method=method)
        req.add_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def hook(self, payload, token=TOKEN):
        return self.call("POST", "/api/jellyfin/webhook", payload, {"X-Maratoma-Token": token})

    def test_wrong_token(self):
        status, _ = self.hook(stop_payload(), token="errado")
        self.assertEqual(status, 401)

    def test_full_flow_rate(self):
        status, data = self.hook(stop_payload(ItemId="flow-1", EpisodeNumber="5"))
        self.assertEqual(status, 200)
        self.assertTrue(data["matched"])
        pid = data["pendingId"]
        # Repetido (parou de novo nos créditos): reaproveita a mesma pendência.
        _, again = self.hook(stop_payload(ItemId="flow-1", EpisodeNumber="5"))
        self.assertEqual(again["pendingId"], pid)

        _, pending = self.call("GET", "/api/jellyfin/pending")
        item = next(i for i in pending["items"] if i["id"] == pid)
        self.assertEqual((item["animeId"], item["episode"]), (SAGA_T1["id"], 5))

        status, res = self.call("POST", f"/api/jellyfin/pending/{pid}",
                                {"action": "rate", "reaction": "cinema", "watchedOn": "2026-12-20"})
        self.assertEqual(status, 200, res)
        self.assertEqual((res["watch"]["episode"], res["watch"]["reaction"]), (5, "cinema"))
        self.assertEqual(res["watch"]["watchedOn"], "2026-12-20")
        self.assertIsNotNone(res["undo"])

        _, pending = self.call("GET", "/api/jellyfin/pending")
        self.assertNotIn(pid, [i["id"] for i in pending["items"]])
        # Mesmo item de novo logo depois: ignorado.
        _, later = self.hook(stop_payload(ItemId="flow-1", EpisodeNumber="5"))
        self.assertEqual(later.get("ignored"), "repetido")

    def test_already_watched_only_adds_reaction(self):
        with store.db() as conn:
            store.mark_episodes(conn, SAGA_T1["id"], [7], "2026-12-01")
        _, data = self.hook(stop_payload(ItemId="flow-2", EpisodeNumber="7"))
        status, res = self.call("POST", f"/api/jellyfin/pending/{data['pendingId']}",
                                {"action": "rate", "reaction": "desejar"})
        self.assertEqual(status, 200, res)
        self.assertEqual((res["watch"]["reaction"], res["watch"]["watchedOn"]), ("desejar", "2026-12-01"))

    def test_unmatched_needs_choice_then_dismiss(self):
        _, data = self.hook(stop_payload(ItemId="flow-3", SeriesName="Desconhecido"))
        self.assertFalse(data["matched"])
        pid = data["pendingId"]
        status, _ = self.call("POST", f"/api/jellyfin/pending/{pid}", {"action": "rate", "reaction": "cumpriu"})
        self.assertEqual(status, 400)
        status, _ = self.call("POST", f"/api/jellyfin/pending/{pid}", {"action": "dismiss"})
        self.assertEqual(status, 200)
        status, _ = self.call("POST", f"/api/jellyfin/pending/{pid}", {"action": "dismiss"})
        self.assertEqual(status, 409)

    def test_stopped_early_creates_nothing(self):
        _, data = self.hook(stop_payload(ItemId="flow-4", PlayedToCompletion="False"))
        self.assertEqual(data.get("ignored"), "parou antes do fim")


if __name__ == "__main__":
    unittest.main()
