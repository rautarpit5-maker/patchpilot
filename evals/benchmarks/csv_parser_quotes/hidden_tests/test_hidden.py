import unittest

from parser import parse_csv_rows


class TestCSVParserHidden(unittest.TestCase):
    def test_escaped_quotes(self):
        raw = 'title,quote\nBook,"He said ""hello"", then left"\n'
        self.assertEqual(parse_csv_rows(raw), [{"title": "Book", "quote": 'He said "hello", then left'}])

    def test_short_row_padded(self):
        raw = "a,b,c\n1,2\n"
        self.assertEqual(parse_csv_rows(raw), [{"a": "1", "b": "2", "c": ""}])

    def test_whitespace_only_input(self):
        self.assertEqual(parse_csv_rows("   \n\n  "), [])


if __name__ == "__main__":
    unittest.main()
