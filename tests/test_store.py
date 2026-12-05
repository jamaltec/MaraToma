"""Testes do banco e das regras da lista (sem rede).

Rodar:  python -m unittest discover -s tests -v
"""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server"))

import config  # noqa: E402
import store  # noqa: E402

NOW = "2026-01-01T12:00:00Z"


def entry(status="planning", progress=0, rating=None, started_at=None, completed_at=None):
    return {"status": status, "progress": progress, "rating": rating,
            "started_at": started_at, "completed_at": completed_at}


class ComputeUpdateTest(unittest.TestCase):
    def test_plus_one_on_planning_moves_to_watching(self):
        new, flags = store.compute_update(entry("planning", 0), 12, {"progressDelta": 1}, NOW)
        self.assertEqual(new["status"], "watching")
        self.assertEqual(new["progress"], 1)
        self.assertEqual(new["started_at"], NOW)
        self.assertTrue(flags.get("started"))

    def test_last_episode_completes(self):
        new, flags = store.compute_update(entry("watching", 11, started_at=NOW), 12, {"progressDelta": 1}, NOW)
        self.assertEqual(new["status"], "completed")
        self.assertEqual(new["progress"], 12)
        self.assertEqual(new["completed_at"], NOW)
        self.assertTrue(flags.get("completed"))
        self.assertNotIn("started", flags)

    def test_progress_is_capped_at_total(self):
        new, _ = store.compute_update(entry("watching", 5), 12, {"progress": 99}, NOW)
        self.assertEqual(new["progress"], 12)
        self.assertEqual(new["status"], "completed")

    def test_progress_never_negative(self):
        new, _ = store.compute_update(entry("watching", 0), 12, {"progressDelta": -3}, NOW)
        self.assertEqual(new["progress"], 0)

    def test_unknown_total_never_autocompletes(self):
        new, _ = store.compute_update(entry("watching", 500), None, {"progressDelta": 1}, NOW)
        self.assertEqual((new["status"], new["progress"]), ("watching", 501))

    def test_marking_completed_fills_progress(self):
        new, flags = store.compute_update(entry("watching", 3), 24, {"status": "completed"}, NOW)
        self.assertEqual(new["progress"], 24)
        self.assertTrue(flags.get("completed"))

    def test_back_to_planning_resets_progress(self):
        new, _ = store.compute_update(entry("watching", 7), 24, {"status": "planning"}, NOW)
        self.assertEqual((new["status"], new["progress"]), ("planning", 0))

    def test_explicit_progress_with_status_is_kept(self):
        # O "Desfazer" manda status + progresso juntos.
        new, _ = store.compute_update(entry("watching", 1, started_at=NOW), 12, {"status": "planning", "progress": 0}, NOW)
        self.assertEqual((new["status"], new["progress"]), ("planning", 0))
        new, _ = store.compute_update(entry("completed", 12, completed_at=NOW), 12,
                                      {"status": "watching", "progress": 11}, NOW)
        self.assertEqual((new["status"], new["progress"], new["completed_at"]), ("watching", 11, None))

    def test_lowering_progress_of_completed_goes_back_to_watching(self):
        new, _ = store.compute_update(entry("completed", 12, completed_at=NOW), 12, {"progressDelta": -1}, NOW)
        self.assertEqual((new["status"], new["progress"]), ("watching", 11))
        self.assertIsNone(new["completed_at"])

    def test_rating(self):
        new, _ = store.compute_update(entry("completed", 12), 12, {"rating": 3.5}, NOW)
        self.assertEqual(new["rating"], 7)
        new, _ = store.compute_update(entry("completed", 12, rating=7), 12, {"rating": None}, NOW)
        self.assertIsNone(new["rating"])

    def test_invalid_status(self):
        with self.assertRaises(store.StoreError):
            store.compute_update(entry(), 12, {"status": "lixo"}, NOW)


class ParseRatingTest(unittest.TestCase):
    def test_values(self):
        self.assertEqual(store.parse_rating(0.5), 1)
        self.assertEqual(store.parse_rating(5), 10)
        self.assertEqual(store.parse_rating("4.5"), 9)
        self.assertIsNone(store.parse_rating(0))
        self.assertIsNone(store.parse_rating(None))
        self.assertIsNone(store.parse_rating(""))
        for bad in (6, -1, "abc", 0.1):
            with self.assertRaises(store.StoreError, msg=bad):
                store.parse_rating(bad)


class StoreDbTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="maratona-test-"))
        self._old_dir = config.DATA_DIR
        config.DATA_DIR = self.tmp / "data"
        store.init_db(seed=True)

    def tearDown(self):
        config.DATA_DIR = self._old_dir
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_seed(self):
        with store.db() as conn:
            entries = store.list_entries(conn)
        self.assertEqual(len(entries), 14)
        by_status = {}
        for e in entries:
            by_status[e["status"]] = by_status.get(e["status"], 0) + 1
        self.assertEqual(by_status, {"watching": 1, "planning": 7, "completed": 6})
        for e in entries:
            if e["status"] == "completed":
                self.assertEqual(e["progress"], e["anime"]["episodes"])
            else:
                self.assertEqual(e["progress"], 0)
            self.assertTrue(e["anime"]["pendingSync"])

    def test_seed_only_once(self):
        store.init_db(seed=True)
        with store.db() as conn:
            self.assertEqual(len(store.list_entries(conn)), 14)

    def test_create_update_delete(self):
        with store.db() as conn:
            store.upsert_anime(conn, {"id": 127230, "title_romaji": "Chainsaw Man", "episodes": 12, "duration": 24})
            entry_id = store.create_entry(conn, 127230, "planning")
            with self.assertRaises(store.StoreError) as ctx:
                store.create_entry(conn, 127230, "watching")
            self.assertEqual(ctx.exception.status, 409)

            flags = store.update_entry(conn, entry_id, {"progressDelta": 1})
            self.assertTrue(flags.get("started"))
            e = store.get_entry_api(conn, entry_id)
            self.assertEqual((e["status"], e["progress"]), ("watching", 1))

            flags = store.update_entry(conn, entry_id, {"progress": 12, "rating": 4.5})
            self.assertTrue(flags.get("completed"))
            e = store.get_entry_api(conn, entry_id)
            self.assertEqual((e["status"], e["rating"]), ("completed", 4.5))

            kinds = [ev["kind"] for ev in store.list_events(conn, 127230)]
            self.assertEqual(kinds.count("progress"), 2)
            self.assertIn("rating", kinds)
            self.assertIn("added", kinds)

            snap = store.delete_entry(conn, entry_id)
            self.assertEqual(snap["animeId"], 127230)
            self.assertIsNone(store.get_entry_row(conn, entry_id))
            with self.assertRaises(store.StoreError):
                store.update_entry(conn, entry_id, {"progress": 1})

    def test_create_unknown_anime(self):
        with store.db() as conn:
            with self.assertRaises(store.StoreError) as ctx:
                store.create_entry(conn, 999999, "planning")
        self.assertEqual(ctx.exception.status, 404)

    def test_repoint_keeps_entry(self):
        with store.db() as conn:
            row = conn.execute("SELECT id FROM anime WHERE seed_query = 'Akudama Drive'").fetchone()
            old = row["id"]
            self.assertLess(old, 0)
            store.repoint_anime(conn, old, 116566)
            self.assertIsNotNone(store.get_entry_by_anime(conn, 116566))
            self.assertIsNone(store.get_anime_row(conn, old))

    def test_export_import_roundtrip(self):
        with store.db() as conn:
            e = store.get_entry_by_anime(conn, 13125)
            store.update_entry(conn, e["id"], {"progress": 5})
            data = store.export_all(conn)
        self.assertEqual(len(data["entries"]), 14)

        # Banco novo e vazio recebe o backup.
        config.DATA_DIR = self.tmp / "data2"
        store.init_db(seed=False)
        with store.db() as conn:
            counts = store.import_all(conn, data)
            self.assertEqual(counts["added"], 14)
            restored = store.get_entry_by_anime(conn, 13125)
            self.assertEqual(restored["progress"], 5)
            # Importar de novo não duplica nada.
            again = store.import_all(conn, data)
            self.assertEqual(again["added"], 0)
            self.assertEqual(again["events"], 0)
            self.assertEqual(len(store.list_entries(conn)), 14)

    def test_import_rejects_garbage(self):
        with store.db() as conn:
            with self.assertRaises(store.StoreError):
                store.import_all(conn, {"nada": 1})


if __name__ == "__main__":
    unittest.main()
