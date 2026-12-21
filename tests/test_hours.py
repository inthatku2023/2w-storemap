import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from build import hours_summary


class HoursTests(unittest.TestCase):
    def test_weekly_hours_are_grouped(self):
        hours = "จ 08:00–18:00; อ 08:00–18:00; พ 08:00–18:00; พฤ 08:00–18:00; ศ 08:00–18:00; ส 09:00–12:00; อา ปิด"
        self.assertEqual(hours_summary(hours), ("จ–ศ 08:00–18:00 · ส 09:00–12:00 · อา ปิด", 6))

    def test_incomplete_hours_are_not_displayed(self):
        self.assertEqual(hours_summary("จ 08:00–18:00"), ("", 0))


if __name__ == "__main__":
    unittest.main()
