"""End-to-end: real files of every kind, real OCR. Run: python -m unittest"""
import os
import tempfile
import unittest
import zipfile

import openpyxl
from PIL import Image, ImageDraw, ImageFont

import db
import indexer
import scan


def picture(text):
    image = Image.new("RGB", (900, 160), "white")
    ImageDraw.Draw(image).text((30, 50), text, font=ImageFont.truetype("arial.ttf", 40), fill="black")
    return image


def text_pdf(text):
    """Smallest PDF with a real text layer."""
    stream = f"BT /F1 12 Tf 20 100 Td ({text}) Tj ET"
    objects = ["<</Type/Catalog/Pages 2 0 R>>", "<</Type/Pages/Kids[3 0 R]/Count 1>>",
               "<</Type/Page/Parent 2 0 R/MediaBox[0 0 400 200]/Contents 4 0 R"
               "/Resources<</Font<</F1 5 0 R>>>>>>",
               f"<</Length {len(stream)}>>stream\n{stream}\nendstream",
               "<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"]
    body = "".join(f"{i} 0 obj{o}endobj\n" for i, o in enumerate(objects, 1))
    return f"%PDF-1.4\n{body}trailer<</Root 1 0 R/Size 6>>\n%%EOF".encode()


class Index(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.dir.name, "files")
        os.mkdir(self.root)
        self.con = db.connect(os.path.join(self.dir.name, "t.db"))

    def tearDown(self):
        self.con.close()
        self.dir.cleanup()

    def file(self, name, data=b""):
        path = os.path.join(self.root, name)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def update(self, kinds=tuple(scan.KINDS), **options):
        self.events = []
        indexer.update(self.con, [self.root], list(kinds), report=lambda *e: self.events.append(e), **options)

    def find(self, query, exact=False):
        return sorted(os.path.basename(p) for p, _ in db.search(self.con, query, list(scan.KINDS), exact))

    def test_every_kind_of_file(self):
        picture("Hóa đơn tiền điện").save(self.file("1.png"))
        picture("Hóa đơn tiền điện").convert("RGBA").save(self.file("2.webp"))
        picture("Hợp đồng thuê nhà").save(self.file("scan.pdf"), "PDF")
        picture("Trang đầu").save(self.file("fax.tif"), save_all=True, append_images=[picture("Trang cuối")])
        self.file("text.pdf", text_pdf("Quarterly revenue report"))
        with zipfile.ZipFile(self.file("w.docx"), "w") as z:
            z.writestr("word/document.xml",
                       '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                       "<w:p><w:r><w:t>Biên </w:t></w:r><w:r><w:t>bản họp</w:t></w:r></w:p>"
                       "<w:p><w:r><w:t>Kết thúc</w:t></w:r></w:p></w:document>")
        book = openpyxl.Workbook()
        import datetime
        book.active.append(["Lương tháng", 12500000.0, datetime.date(2026, 8, 15)])
        book.save(self.file("s.xlsx"))
        self.file("u8.csv", "tên,Nguyễn Văn A".encode("utf-8-sig"))
        self.file("u16.csv", "tên,Nguyễn Văn B".encode("utf-16"))
        self.update()
        for query, names in {
            "hóa đơn tiền điện": ["1.png", "2.webp"], "hợp đồng thuê nhà": ["scan.pdf"],
            "trang cuoi": ["fax.tif"], "quarterly revenue": ["text.pdf"], "biên bản họp": ["w.docx"],
            "họp kết thúc": ["w.docx"], "12500000": ["s.xlsx"], "15/08/2026": ["s.xlsx"],
            "nguyen van": ["u16.csv", "u8.csv"],
        }.items():
            self.assertEqual(self.find(query), names, query)
        self.assertEqual(self.find("hóa đơn", exact=True), ["1.png", "2.webp"])

    def test_only_changes_are_read_again(self):
        path = self.file("a.csv", b"first")
        self.file("b.csv", b"other")
        self.update()
        self.update()
        self.assertEqual(self.events, [])
        self.file("a.csv", b"second!")
        self.update()
        self.assertEqual(self.events, [("text", 1, 1)])
        self.assertEqual((self.find("first"), self.find("second")), ([], ["a.csv"]))
        os.remove(path)
        self.update(kinds=["image"])  # a scan of other kinds must not drop it
        self.assertEqual(self.find("second"), ["a.csv"])
        self.update()
        self.assertEqual(self.find("second"), [])

    def test_moved_files_keep_their_text(self):
        old = self.file("old.png")
        picture("Phiếu thu").save(old)
        self.file("a.csv", b"12345")
        self.update()
        # a marker that OCR could never produce proves that the stored text was reused
        row = self.con.execute("SELECT path, kind, mtime, size, hash FROM files WHERE kind='image'").fetchone()
        with self.con:
            db.save(self.con, *row[:4], "marker", digest=row[4])
        os.mkdir(os.path.join(self.root, "sub"))
        os.rename(old, os.path.join(self.root, "sub", "new.png"))
        os.rename(os.path.join(self.root, "a.csv"), os.path.join(self.root, "b.csv"))
        self.update(stopped=lambda: bool(self.events))  # interrupted before the image is handled
        self.update()
        self.assertEqual(self.find("marker"), ["new.png"])
        self.assertEqual(self.find("12345"), ["b.csv"])
        self.assertEqual(self.con.execute("SELECT count(*) FROM files").fetchone()[0], 2)

    def test_missing_root_keeps_index(self):
        self.file("a.csv", b"first")
        self.update()
        indexer.update(self.con, [self.root + "-unplugged"], ["csv"])
        self.assertEqual(self.find("first"), ["a.csv"])

    def test_broken_files_do_not_stop_the_scan(self):
        for name in ("x.pdf", "x.docx", "x.xlsx", "x.png", "empty.pdf", "empty.png"):
            self.file(name, b"" if "empty" in name else b"garbage")
        self.file("ok.csv", b"survivor")
        self.update()
        self.assertEqual(self.find("survivor"), ["ok.csv"])
        states = dict(self.con.execute("SELECT state, count(*) FROM files GROUP BY state"))
        self.assertEqual(states, {db.DONE: 1, db.FAILED: 6})
        self.update()
        self.assertEqual(self.events, [])  # broken files are not retried until they change

    def test_stop_then_resume(self):
        for i in range(4):
            picture(f"Phiếu số {i}").save(self.file(f"{i}.png"))
        self.update(stopped=lambda: any(e[0].startswith("ocr") and e[1] >= 1 for e in self.events))
        waiting = self.con.execute("SELECT count(*) FROM files WHERE state=?", (db.PENDING_OCR,)).fetchone()[0]
        self.assertGreater(waiting, 0)
        self.update()
        self.assertEqual(self.find("phieu so"), [f"{i}.png" for i in range(4)])


def crash(path, kind, with_ocr):
    if "bad" in path:
        os._exit(1)
    return path, False, None, False


class Engine(unittest.TestCase):
    def test_cpu_uses_openvino_with_bounded_memory(self):
        import extract
        from rapidocr.inference_engine.openvino.device_config import CPUConfig

        extract.init_worker(gpu=False)
        self.assertIn("Phiếu thu", extract.ocr(picture("Phiếu thu")))
        self.assertEqual(extract._engines[0], "openvino")  # did not fall back to the slow engine
        self.assertEqual(CPUConfig({}).get_config()["CPU_RUNTIME_CACHE_CAPACITY"], "0")


class Pool(unittest.TestCase):
    def test_worker_crash_is_blamed_on_the_right_file(self):
        from unittest import mock

        jobs = [(f"{'bad' if i == 3 else 'ok'}{i}", "csv") for i in range(12)]
        with mock.patch("extract.extract", crash):
            results = {job[0]: result for job, result in indexer.run_pool(jobs, False, 3, (), lambda: False)}
        self.assertEqual(len(results), 12)
        self.assertEqual([p for p, r in results.items() if r[2]], ["bad3"])


if __name__ == "__main__":
    unittest.main()
