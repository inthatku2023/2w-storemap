import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from classify import exclusion_reason


class RelevanceTests(unittest.TestCase):
    def test_existing_relevance_rules(self):
        cases = [
            ("ร้านซ่อมมอเตอร์ไซค์", "car repair", False),
            ("ร้านอาหาร", "restaurant", True),
            ("Honda", "motorcycle rental", True),
            ("Honda repair", "motorcycle rental", False),
            ("Honda automobile", "honda dealer", True),
            ("Yamaha", "motorcycle dealer", False),
        ]
        for name, category, excluded in cases:
            with self.subTest(name=name, category=category):
                row = {"place_key": "id", "name": name, "gmaps_category": category}
                self.assertEqual(bool(exclusion_reason(row, {})), excluded)

    def test_manual_overrides_preserve_inclusion_and_exclusion(self):
        row = {"place_key": "id", "name": "ร้านอาหาร", "gmaps_category": "restaurant"}
        self.assertEqual(exclusion_reason(row, {"id": "traditional"}), "")
        self.assertEqual(exclusion_reason(row, {"id": "excluded"}), "manual override")


if __name__ == "__main__":
    unittest.main()
