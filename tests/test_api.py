"""Testes da API com o servidor de verdade numa thread e o AniList simulado.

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
from anilist import MockAniListClient  # noqa: E402
from episode_titles import MockEpisodeTitles  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "anilist_mock.json"
EPISODES = ROOT / "tests" / "fixtures" / "episodes_mock.json"


class ApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="maratoma-api-"))
        cls._old_dir = config.DATA_DIR
        config.DATA_DIR = cls.tmp / "data"
        # Sem rede nos testes: nada de baixar capas.
        cls._old_download = library.download_cover
        library.download_cover = lambda *a, **k: None
        store.init_db(seed=True)
        app.LIB = library.Library(MockAniListClient(str(FIXTURE)), MockEpisodeTitles(str(EPISODES)))
        cls.httpd = app.Server(("127.0.0.1", 0), app.Handler)
        cls.port = cls.httpd.server_address[1]
        app.STATE["port"] = cls.port
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        cls.thread.start()
        app.LIB.sync.trigger()
        app.LIB.sync.wait(15)
        app.LIB.wait_franchises(15)

    @classmethod
    def tearDownClass(cls):
        app.LIB.wait_franchises(15)
        cls.httpd.shutdown()
        cls.httpd.server_close()
        library.download_cover = cls._old_download
        config.DATA_DIR = cls._old_dir
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # ---- ajudantes ----

    def call(self, method, path, body=None, raw=False):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                payload = resp.read()
                status, headers = resp.status, resp.headers
        except urllib.error.HTTPError as err:
            payload = err.read()
            status, headers = err.code, err.headers
        if raw:
            return status, headers, payload
        return status, json.loads(payload.decode("utf-8")) if payload else None

    def entry_for(self, anime_id):
        _, lib = self.call("GET", "/api/library")
        return next((e for e in lib["entries"] if e["animeId"] == anime_id), None)

    # ---- testes ----

    def test_health(self):
        status, data = self.call("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual((data["app"], data["anilist"]), ("Maratoma", "mock"))

    def test_seeds_resolved(self):
        status, data = self.call("GET", "/api/library")
        self.assertEqual(status, 200)
        ids = {e["animeId"] for e in data["entries"]}
        self.assertEqual(len(data["entries"]), 14)
        # Resolvidos por ID do MAL (Dorohedoro, Gachiakuta) e pela busca (Akudama Drive).
        for expected in (105636, 178025, 116566, 13125, 213457):
            self.assertIn(expected, ids)
        self.assertTrue(all(i > 0 for i in ids))
        self.assertFalse(any(e["anime"]["pendingSync"] for e in data["entries"]))
        self.assertEqual(data["sync"]["notFound"], [])
        self.assertFalse(data["sync"]["running"])

    def test_plus_one_and_complete(self):
        entry = self.entry_for(13125)
        status, res = self.call("PATCH", f"/api/entries/{entry['id']}", {"progressDelta": 1})
        self.assertEqual(status, 200)
        self.assertEqual(res["entry"]["progress"], entry["progress"] + 1)
        status, res = self.call("PATCH", f"/api/entries/{entry['id']}", {"progress": 25})
        self.assertEqual(res["entry"]["status"], "completed")
        self.assertTrue(res["flags"].get("completed"))
        # Desfazer: volta para como estava.
        status, res = self.call("PATCH", f"/api/entries/{entry['id']}",
                                {"status": entry["status"], "progress": entry["progress"]})
        self.assertEqual((res["entry"]["status"], res["entry"]["progress"]), (entry["status"], entry["progress"]))

    def test_patch_errors(self):
        self.assertEqual(self.call("PATCH", "/api/entries/999999", {"progress": 1})[0], 404)
        entry = self.entry_for(790)
        self.assertEqual(self.call("PATCH", f"/api/entries/{entry['id']}", {})[0], 400)
        self.assertEqual(self.call("PATCH", f"/api/entries/{entry['id']}", {"rating": 9})[0], 400)

    def test_search_add_remove(self):
        status, data = self.call("GET", "/api/search?q=chainsaw")
        self.assertEqual(status, 200)
        hit = next(r for r in data["results"] if r["id"] == 127230)
        self.assertIsNone(hit["entry"])

        status, res = self.call("POST", "/api/entries", {"animeId": 127230, "status": "planning"})
        self.assertEqual(status, 201)
        entry = res["entry"]
        self.assertEqual((entry["status"], entry["anime"]["title"]["english"]), ("planning", "Chainsaw Man"))
        self.assertEqual(self.call("POST", "/api/entries", {"animeId": 127230, "status": "watching"})[0], 409)

        _, data = self.call("GET", "/api/search?q=chainsaw")
        self.assertEqual(next(r for r in data["results"] if r["id"] == 127230)["entry"]["status"], "planning")

        status, res = self.call("DELETE", f"/api/entries/{entry['id']}")
        self.assertEqual(status, 200)
        self.assertEqual(res["removed"]["animeId"], 127230)
        self.assertEqual(self.call("DELETE", f"/api/entries/{entry['id']}")[0], 404)

    def test_search_short_query(self):
        status, data = self.call("GET", "/api/search?q=a")
        self.assertEqual((status, data["results"]), (200, []))

    def test_add_validation(self):
        self.assertEqual(self.call("POST", "/api/entries", {"animeId": "x", "status": "planning"})[0], 400)
        self.assertEqual(self.call("POST", "/api/entries", {"animeId": 127230, "status": "lixo"})[0], 400)

    def test_anime_detail_with_relations(self):
        status, data = self.call("GET", "/api/anime/97986")
        self.assertEqual(status, 200)
        self.assertEqual(data["anime"]["id"], 97986)
        self.assertIsInstance(data["anime"]["relations"], list)
        self.assertTrue(data["anime"]["description"])
        self.assertIsNotNone(data["entry"])
        self.assertTrue(data["events"])
        for rel in data["anime"]["relations"]:
            self.assertIn("entry", rel)
        self.assertEqual(self.call("GET", "/api/anime/424242")[0], 404)

    def test_export_import(self):
        status, headers, payload = self.call("GET", "/api/export", raw=True)
        self.assertEqual(status, 200)
        self.assertIn("attachment", headers.get("Content-Disposition", ""))
        backup = json.loads(payload.decode("utf-8"))
        self.assertGreaterEqual(len(backup["entries"]), 14)
        status, res = self.call("POST", "/api/import", backup)
        self.assertEqual(status, 200)
        self.assertEqual(res["imported"]["added"], 0)
        self.assertEqual(self.call("POST", "/api/import", {"x": 1})[0], 400)

    def test_server_info(self):
        status, data = self.call("GET", "/api/server-info")
        self.assertEqual(status, 200)
        self.assertEqual(data["localUrl"], f"http://localhost:{self.port}")
        self.assertIsInstance(data["lanUrls"], list)

    def test_static_files(self):
        status, headers, body = self.call("GET", "/", raw=True)
        self.assertEqual(status, 200)
        self.assertTrue(headers["Content-Type"].startswith("text/html"))
        self.assertIn("script-src 'self'", headers["Content-Security-Policy"])
        self.assertIn(b'src="js/app.js"', body)
        self.assertNotIn(b"<script>", body)  # nada de script inline (a CSP bloqueia)

        for path, ctype in (("/js/app.js", "text/javascript"), ("/css/app.css", "text/css"),
                            ("/manifest.webmanifest", "application/manifest+json"),
                            ("/icons/icon-192.png", "image/png"), ("/icons/icon.svg", "image/svg+xml")):
            status, headers, _ = self.call("GET", path, raw=True)
            self.assertEqual(status, 200, path)
            self.assertTrue(headers["Content-Type"].startswith(ctype), path)

    def test_static_security(self):
        for path in ("/../server/app.py", "/%2e%2e/server/app.py", "/nao-existe.js"):
            self.assertEqual(self.call("GET", path, raw=True)[0], 404, path)
        self.assertEqual(self.call("GET", "/api/nao-existe")[0], 404)
        self.assertEqual(self.call("PUT", "/api/library", {})[0], 405)
        self.assertEqual(self.call("POST", "/api/library", {})[0], 405)

    def test_seasons_resolved_after_sync(self):
        _, data = self.call("GET", "/api/library")
        by_id = {e["animeId"]: e for e in data["entries"]}
        self.assertEqual(by_id[105636]["anime"]["seasonNumber"], 1)
        self.assertEqual(by_id[116589]["anime"]["seasonNumber"], 1)

    def test_episodes_and_franchise_routes(self):
        status, data = self.call("GET", "/api/anime/105636/episodes")
        self.assertEqual(status, 200)
        self.assertEqual((data["total"], len(data["items"])), (12, 12))
        self.assertEqual(data["items"][0]["title"], "Cabeça de Lagarto")
        status, data = self.call("GET", "/api/anime/105636/franchise")
        self.assertEqual(status, 200)
        self.assertEqual([s["number"] for s in data["seasons"]], [1, 2, 3])
        self.assertEqual(data["seasons"][1]["id"], 173172)
        self.assertEqual(self.call("GET", "/api/anime/424242/episodes")[0], 404)
        self.assertEqual(self.call("GET", "/api/anime/424242/franchise")[0], 404)

    def test_watches_diary_and_undo(self):
        # Chainsaw Man não está na lista: marcar episódio já coloca em Assistindo.
        status, res = self.call("POST", "/api/anime/127230/watches", {"episodes": [1, 2], "watchedOn": "2026-12-01"})
        self.assertEqual(status, 200)
        self.assertTrue(res["flags"].get("added"))
        self.assertEqual((res["entry"]["status"], res["entry"]["progress"]), ("watching", 2))
        first_undo = res["undo"]

        _, diary = self.call("GET", "/api/diary")
        mine = [i for i in diary["items"] if i["animeId"] == 127230]
        self.assertEqual([i["episode"] for i in mine], [2, 1])
        self.assertEqual(mine[0]["anime"]["title"]["english"], "Chainsaw Man")

        wid = mine[0]["id"]
        status, res = self.call("PATCH", f"/api/watches/{wid}", {"rating": 4.5, "watchedOn": "2026-11-20"})
        self.assertEqual((status, res["watch"]["rating"], res["watch"]["watchedOn"]), (200, 4.5, "2026-11-20"))
        self.assertEqual(self.call("PATCH", f"/api/watches/{wid}", {"watchedOn": "ontem"})[0], 400)

        status, res = self.call("DELETE", f"/api/watches/{wid}")
        self.assertEqual((status, res["entry"]["progress"]), (200, 1))
        status, res = self.call("POST", "/api/undo", {"token": res["undo"]})
        self.assertEqual((status, res["entry"]["progress"]), (200, 2))

        status, res = self.call("POST", "/api/undo", {"token": first_undo})
        self.assertEqual(status, 200)
        self.assertIsNone(res["entry"])
        _, diary = self.call("GET", "/api/diary")
        self.assertFalse([i for i in diary["items"] if i["animeId"] == 127230])

    def test_watches_validation(self):
        self.assertEqual(self.call("POST", "/api/anime/127230/watches", {"episodes": []})[0], 400)
        self.assertEqual(self.call("POST", "/api/anime/127230/watches", {"episodes": [13]})[0], 400)
        self.assertEqual(self.call("POST", "/api/anime/127230/watches",
                                   {"episodes": [1], "watchedOn": "2099-01-01"})[0], 400)
        self.assertEqual(self.call("POST", "/api/undo", {"token": "lixo"})[0], 400)
        self.assertEqual(self.call("DELETE", "/api/watches/999999")[0], 404)
        self.assertIsNone(self.entry_for(127230))

    def test_entry_undo_token(self):
        entry = self.entry_for(790)
        status, res = self.call("PATCH", f"/api/entries/{entry['id']}", {"progressDelta": 3})
        self.assertEqual(res["entry"]["progress"], entry["progress"] + 3)
        status, res = self.call("POST", "/api/undo", {"token": res["undo"]})
        self.assertEqual(status, 200)
        self.assertEqual((res["entry"]["status"], res["entry"]["progress"]), (entry["status"], entry["progress"]))

    def test_cover_missing_is_404(self):
        # Download desligado nos testes: sem capa em cache -> 404 (o front usa a URL do AniList).
        self.assertEqual(self.call("GET", "/covers/13125", raw=True)[0], 404)
        self.assertEqual(self.call("GET", "/covers/abc", raw=True)[0], 404)


if __name__ == "__main__":
    unittest.main()
