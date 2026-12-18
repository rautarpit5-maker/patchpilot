import unittest

from parser import parse_csv_rows


class TestCSVParser(unittest.TestCase):
    def test_quoted_comma(self):
        raw = 'name,city\nAlice,"Austin, TX"\nBob,"San Jose, CA"\n'
        rows = parse_csv_rows(raw)
        self.assertEqual(rows, [
            {"name": "Alice", "city": "Austin, TX"},
            {"name": "Bob", "city": "San Jose, CA"},
        ])

    def test_skips_blank_lines(self):
        raw = "a,b\n\n1,2\n   \n3,4\n"
        self.assertEqual(parse_csv_rows(raw), [{"a": "1", "b": "2"}, {"a": "3", "b": "4"}])


if __name__ == "__main__":
    unittest.main()
