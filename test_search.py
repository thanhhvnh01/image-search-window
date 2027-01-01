"""Run: python -m unittest"""
import os
import tempfile
import unicodedata
import unittest

import db
import scan

ALL = list(scan.KINDS)


class Search(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.con = db.connect(os.path.join(self.dir.name, "t.db"))

    def tearDown(self):
        self.con.close()
        self.dir.cleanup()

    def add(self, name, text, kind="pdf"):
        with self.con:
            db.save(self.con, "C:\\d\\" + name, kind, 1, 1, text)

    def names(self, query, exact=False, kinds=ALL):
        return sorted(os.path.basename(p) for p, _ in db.search(self.con, query, kinds, exact))

    def test_default_ignores_case_diacritics_and_word_edges(self):
        self.add("a.pdf", "HÓA ĐƠN số xABCy")
        for query in ("hoa don", "Hóa đơn", "abc", "HOA  DON", "số x", "a đ"):
            self.assertEqual(self.names(query), ["a.pdf"], query)
        self.assertEqual(self.names(unicodedata.normalize("NFD", "hóa đơn")), ["a.pdf"])
        self.assertEqual(self.names("hoa dan"), [])

    def test_exact_needs_diacritics_and_whole_words(self):
        self.add("a.pdf", "Hóa đơn xABCy")
        self.assertEqual(self.names("hóa đơn", exact=True), ["a.pdf"])
        self.assertEqual(self.names("hoa don", exact=True), [])
        self.assertEqual(self.names("ABC", exact=True), [])

    def test_short_query_symbols_and_file_name(self):
        self.add("báo cáo.pdf", 'mã "X" 50% (a*b)')
        for query in ("X", "0%", '"x"', "(a*b)", "bao cao"):
            self.assertEqual(self.names(query), ["báo cáo.pdf"], query)

    def test_kind_filter_update_and_delete(self):
        self.add("a.pdf", "first")
        self.add("b.csv", "first", "csv")
        self.assertEqual(self.names("first", kinds=["csv"]), ["b.csv"])
        self.add("a.pdf", "second")
        self.assertEqual(self.names("first"), ["b.csv"])
        with self.con:
            db.delete(self.con, self.con.execute("SELECT id FROM files WHERE kind='pdf'").fetchone()[0])
        self.assertEqual(self.names("second"), [])

    def test_snippet_shows_original_text(self):
        self.add("a.pdf", "x " * 200 + "Tổng Cộng" + " y" * 200)
        self.assertIn("Tổng Cộng", db.search(self.con, "tong cong", ALL)[0][1])

    def test_name_or_content_only(self):
        self.add("hóa đơn.pdf", "tiền điện")
        self.add("b.pdf", "xem hóa đơn")
        self.add("trống.pdf", "")

        def find(query, **where):
            return sorted(os.path.basename(p) for p, _ in db.search(self.con, query, ALL, **where))

        for exact in (False, True):
            self.assertEqual(find("hóa đơn", exact=exact), ["b.pdf", "hóa đơn.pdf"])
            self.assertEqual(find("hóa đơn", exact=exact, content=False), ["hóa đơn.pdf"])
            self.assertEqual(find("hóa đơn", exact=exact, names=False), ["b.pdf"])
        self.assertEqual(find("tiền điện", content=False), [])
        self.assertEqual(find("tiền điện", names=False), ["hóa đơn.pdf"])
        self.assertEqual(find("trong", names=False), [])
        self.assertEqual(find("b.", content=False), ["b.pdf"])  # short query

    def test_odd_characters_do_not_break_storage(self):
        self.add("a.pdf", "a\0b \ud800 한글 İstanbul tail")
        self.assertEqual(self.names("tail"), ["a.pdf"])


class Walk(unittest.TestCase):
    def test_walk_filters_and_handles_long_paths(self):
        with tempfile.TemporaryDirectory() as root:
            deep = os.path.join(root, *["d" * 60] * 5)
            for folder in (root, deep, os.path.join(root, "node_modules")):
                os.makedirs(scan.long_path(folder), exist_ok=True)
                for name in ("A.PNG", "b.docx", "~$b.docx", "c.exe"):
                    open(scan.long_path(os.path.join(folder, name)), "w").close()
            found = [path for path, *_ in scan.walk(root, ALL)]
            expected = [os.path.join(f, n) for f in (root, deep) for n in ("A.PNG", "b.docx")]
            self.assertEqual(sorted(found), sorted(expected))
            # TemporaryDirectory cannot remove paths this long by itself
            import shutil
            shutil.rmtree(scan.long_path(os.path.join(root, "d" * 60)))


class TimeLeft(unittest.TestCase):
    def test_estimates(self):
        from app import time_left

        for samples, total, text in (
            ([(0, 0)], 100, "Đang tính"),            # a single sample
            ([(0, 5), (10, 5)], 100, "Đang tính"),   # nothing finished yet
            ([(0, 0), (10, 10)], 30, "dưới 1 phút"),
            ([(0, 0), (10, 10)], 310, "5 phút"),
            ([(0, 50), (10, 60)], 7560, "2 giờ 5 phút"),
        ):
            self.assertIn(text, time_left(samples, total))


if __name__ == "__main__":
    unittest.main()
