"""読み取り専用整合性レポートの一時データテスト。"""
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from wildcard_deck.integrity import collect_integrity_report, startup_integrity_warnings


class IntegrityReportTests(unittest.TestCase):
    def test_report_finds_orphans_and_mismatches_without_writing(self):
        root = Path(tempfile.mkdtemp(prefix="wildcard_deck_integrity_"))
        library = root / "wildcards"
        thumbnails = root / "thumbnails"
        (library / "A").mkdir(parents=True)
        (library / "A" / "kept.txt").write_text("body", encoding="utf-8")
        (library / "A" / "ambiguous.g2.txt").write_text("body", encoding="utf-8")
        (library / "A" / "unindexed.txt").write_text("body", encoding="utf-8")
        (thumbnails / "A").mkdir(parents=True)
        (thumbnails / "A" / "kept.preview.webp").write_bytes(b"image")
        (thumbnails / "A" / "ambiguous.g2.webp").write_bytes(b"image")
        (thumbnails / "A" / "orphan.preview.webp").write_bytes(b"image")
        (library / "A" / "kept.txt.wcm.json").write_text("{}", encoding="utf-8")
        missing_db = root / "wildcards" / "gone.txt"
        favorite_missing = root / "deleted-favorite.txt"
        before = (thumbnails / "A" / "orphan.preview.webp").read_bytes()
        entries = [
            SimpleNamespace(rel_path="A/kept.txt", abs_path=str(library / "A" / "kept.txt")),
            SimpleNamespace(rel_path="A/gone.txt", abs_path=str(missing_db)),
        ]

        report = collect_integrity_report(library, thumbnails, entries, {str(favorite_missing)})

        self.assertEqual(report["disk_card_count"], 3)
        self.assertEqual(report["db_card_count"], 2)
        self.assertEqual(report["missing_db_cards"], [str(missing_db)])
        self.assertEqual(report["unindexed_cards"], [str(library / "A" / "ambiguous.g2.txt"), str(library / "A" / "unindexed.txt")])
        self.assertEqual(report["orphan_thumbnails"], [str(thumbnails / "A" / "orphan.preview.webp")])
        self.assertEqual(report["missing_sidecars"], [str(library / "A" / "ambiguous.g2.txt"), str(library / "A" / "unindexed.txt")])
        self.assertEqual(report["missing_favorites"], [str(favorite_missing)])
        self.assertEqual((thumbnails / "A" / "orphan.preview.webp").read_bytes(), before)

    def test_startup_check_reports_bad_config_count_mismatch_and_missing_favorite(self):
        root = Path(tempfile.mkdtemp(prefix="wildcard_deck_startup_check_"))
        (root / "config.json").write_text("{broken", encoding="utf-8")
        library = root / "wildcards"
        library.mkdir()
        (library / "one.txt").write_text("body", encoding="utf-8")
        warnings = startup_integrity_warnings(root, library, [], {str(root / "missing.txt")})

        self.assertEqual(len(warnings), 3)
        self.assertTrue(any("config.json" in item for item in warnings))
        self.assertTrue(any("DB 0件／ファイル 1件" in item for item in warnings))
        self.assertTrue(any("存在しないお気に入り" in item for item in warnings))


if __name__ == "__main__":
    unittest.main()
