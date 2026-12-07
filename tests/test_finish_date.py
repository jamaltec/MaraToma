"""Data de término em Assistidos: vem do último episódio com data; sem data nenhuma fica vazia.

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


class FinishDateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="maratoma-fim-"))
        self._old_dir = config.DATA_DIR
        config.DATA_DIR = self.tmp / "data"
        store.init_db(seed=False)
        with store.db() as conn:
            store.upsert_anime(conn, {"id": 1, "title_romaji": "Um", "episodes": 3})

    def tearDown(self):
        config.DATA_DIR = self._old_dir
        shutil.rmtree(self.tmp, ignore_errors=True)

    def entry(self, conn):
        return store.get_entry_by_anime(conn, 1)

    def test_ja_vi_without_date_has_no_finish_date(self):
        with store.db() as conn:
            store.create_entry(conn, 1, "completed")
            e = self.entry(conn)
            diary, _ = store.list_diary(conn)
        self.assertEqual(e["status"], "completed")
        self.assertIsNone(e["completed_at"])
        self.assertEqual(diary, [])

    def test_mark_completed_without_date_stays_out_of_diary(self):
        with store.db() as conn:
            entry_id = store.create_entry(conn, 1, "watching")
            store.update_entry(conn, entry_id, {"status": "completed", "watchedOn": None})
            e = self.entry(conn)
            diary, _ = store.list_diary(conn)
        self.assertEqual((e["status"], e["progress"]), ("completed", 3))
        self.assertIsNone(e["completed_at"])
        self.assertEqual(diary, [])

    def test_finish_date_is_last_dated_episode(self):
        with store.db() as conn:
            store.mark_episodes(conn, 1, [1], "2026-03-01")
            entry_id = self.entry(conn)["id"]
            store.update_entry(conn, entry_id, {"progress": 3, "watchedOn": "2026-03-04"})
            e = self.entry(conn)
        self.assertEqual(e["status"], "completed")
        self.assertEqual(e["completed_at"], "2026-03-04T15:00:00Z")

    def test_finish_today_uses_current_time(self):
        with store.db() as conn:
            store.mark_episodes(conn, 1, [1, 2, 3], store.today_local())
            e = self.entry(conn)
        self.assertEqual(e["status"], "completed")
        self.assertIsNotNone(e["completed_at"])
        self.assertNotEqual(e["completed_at"][11:], "15:00:00Z")  # hora de agora, não a de um dia antigo


if __name__ == "__main__":
    unittest.main()
