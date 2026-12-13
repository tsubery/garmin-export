import unittest
from datetime import date

from garmin_export.archive import merge, uncovered


def d(day: int) -> date:
    return date(2026, 1, day)


class IntervalTest(unittest.TestCase):
    def test_merge_joins_overlapping_and_adjacent(self):
        self.assertEqual(merge([(d(5), d(9)), (d(1), d(3)), (d(4), d(4)), (d(20), d(21))]),
                         [(d(1), d(9)), (d(20), d(21))])

    def test_uncovered(self):
        covered = [(d(3), d(5)), (d(10), d(12))]
        self.assertEqual(uncovered(covered, d(1), d(15)), [(d(1), d(2)), (d(6), d(9)), (d(13), d(15))])
        self.assertEqual(uncovered(covered, d(3), d(5)), [])
        self.assertEqual(uncovered(covered, d(4), d(11)), [(d(6), d(9))])
        self.assertEqual(uncovered([], d(1), d(2)), [(d(1), d(2))])


if __name__ == "__main__":
    unittest.main()
