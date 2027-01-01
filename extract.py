"""Turn one file into plain text. Runs inside worker processes, always without admin rights."""
import os
import zipfile
from pathlib import Path
from xml.etree import ElementTree

from scan import long_path

# shortcut: text beyond this many characters per file is not indexed, raise if users hit it
MAX_CHARS = 20_000_000
# A PDF page with less text than this is treated as a scan
MIN_PAGE_CHARS = 16
# Smaller images are icons
MIN_IMAGE_SIDE = 64

os.environ["OPENBLAS_NUM_THREADS"] = "1"  # otherwise NumPy reserves 600 MB in every worker

MODELS = Path(__file__).parent / "models"
OCR_OPTIONS = {
    "Global.log_level": "error",
    "Det.model_path": str(MODELS / "PP-OCRv6_det_tiny.onnx"),
    # The stock PaddleOCR models lack about 90 Vietnamese letters, see models/README.md
    "Rec.model_path": str(MODELS / "ppocrv5_vi_rec.onnx"),
    "Rec.rec_keys_path": str(MODELS / "vi_dict.txt"),
    # RapidOCR enlarges small images by default, which splits one text line into two boxes
    "Det.limit_type": "max",
    "Det.limit_side_len": 1600,
    # Many single-threaded workers read 2-3 times more images per second than a few multi-threaded ones
    "EngineConfig.onnxruntime.intra_op_num_threads": 1,
    "EngineConfig.openvino.inference_num_threads": 1,
}

_ocr = None
_engines = ["openvino", "cpu"]


def init_worker(gpu=False):
    """Set up a worker: low priority, and the OCR engines to try, best first."""
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    kernel32.SetPriorityClass(ctypes.c_void_p(kernel32.GetCurrentProcess()), 0x4000)  # below normal
    _engines[:] = ["gpu", "openvino", "cpu"] if gpu else ["openvino", "cpu"]


def _load(engine):
    import cv2
    from rapidocr import EngineType, RapidOCR

    cv2.setNumThreads(1)
    if engine == "openvino":
        from rapidocr.inference_engine.openvino.device_config import CPUConfig

        # By default OpenVINO caches work for every image size it meets: 6 GB per worker after 160
        # images. RapidOCR has no option for this, so add it to the settings it passes on.
        if not hasattr(CPUConfig, "original"):
            CPUConfig.original = CPUConfig.get_config
            CPUConfig.get_config = lambda self: {**self.original(), "CPU_RUNTIME_CACHE_CAPACITY": "0"}
    kind = EngineType.OPENVINO if engine == "openvino" else EngineType.ONNXRUNTIME
    return RapidOCR(params={**OCR_OPTIONS, "Det.engine_type": kind, "Cls.engine_type": kind,
                            "Rec.engine_type": kind,
                            # a batch pads all lines to the longest: wasted work on a CPU, but GPUs need batches
                            "Rec.rec_batch_num": 6 if engine == "gpu" else 1,
                            "EngineConfig.onnxruntime.use_dml": engine == "gpu"})


def ocr(image):
    """Text of a PIL image, one space between lines."""
    global _ocr
    import numpy

    pixels = numpy.asarray(image.convert("RGB"))[:, :, ::-1]  # RapidOCR expects BGR
    while True:
        try:
            _ocr = _ocr or _load(_engines[0])
            return " ".join(_ocr(pixels).txts or ())
        except Exception:
            # Out of video memory, a driver reset, an unsupported CPU: go on with the next engine
            if len(_engines) == 1:
                raise
            _ocr = None
            del _engines[0]


def seconds_per_image(engine):
    """Time one worker needs for a typical picture, after warming up. Used to pick GPU or CPU."""
    import time

    import numpy
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", (1000, 420), "white")
    font = ImageFont.load_default(28)
    for i in range(7):
        ImageDraw.Draw(image).text((30, 20 + i * 55), "Sample text 0123456789 " * (1 + i % 3), "black", font)
    pixels = numpy.asarray(image)
    run = _load(engine)
    run(pixels)
    start = time.perf_counter()
    for _ in range(3):
        run(pixels)
    return (time.perf_counter() - start) / 3


def read_image(f, with_ocr):
    if not with_ocr:
        return "", True
    from PIL import Image, ImageOps, ImageSequence

    texts = []
    with Image.open(f) as image:
        # multi-page TIFF is a common scanner format; animated GIF/WebP only needs its first frame
        frames = ImageSequence.Iterator(image) if image.format == "TIFF" else [image]
        for frame in frames:
            if max(frame.size) < MIN_IMAGE_SIDE:
                continue
            frame = ImageOps.exif_transpose(frame)
            if frame.mode in ("RGBA", "LA", "P", "PA"):  # transparent would otherwise turn black
                frame = frame.convert("RGBA")
                frame = Image.alpha_composite(Image.new("RGBA", frame.size, "white"), frame)
            texts.append(ocr(frame))
    return " ".join(texts), False


def read_pdf(f, with_ocr):
    import pypdfium2

    texts, pending = [], False
    with pypdfium2.PdfDocument(f) as pdf:
        for page in pdf:
            textpage = page.get_textpage()
            text = textpage.get_text_bounded()
            textpage.close()
            if len(text.strip()) < MIN_PAGE_CHARS:
                if with_ocr:
                    # 200 dpi, but never more than 3500 px on the long side
                    scale = min(200 / 72, 3500 / max(page.get_size()))
                    text += " " + ocr(page.render(scale=scale).to_pil())
                else:
                    pending = True
            texts.append(text)
            page.close()
    return " ".join(texts), pending


def read_docx(f, _):
    word = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    parts = []
    with zipfile.ZipFile(f) as z:
        for name in z.namelist():
            if name.startswith("word/") and name.endswith(".xml") and name[5:].startswith(
                    ("document", "header", "footer", "footnotes", "endnotes", "comments")):
                with z.open(name) as xml:
                    for _, node in ElementTree.iterparse(xml):
                        if node.tag == word + "t":
                            parts.append(node.text or "")
                        elif node.tag in (word + "p", word + "tab", word + "br"):
                            parts.append(" ")
                            if node.tag == word + "p":
                                node.clear()  # keeps memory flat on huge documents
    return "".join(parts), False


def _cell(value):
    if hasattr(value, "strftime"):  # dates: the form people type, and ISO
        try:
            return value.strftime("%d/%m/%Y %Y-%m-%d") if hasattr(value, "year") else str(value)
        except ValueError:
            return str(value)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def read_xlsx(f, _):
    import openpyxl

    parts, size = [], 0
    book = openpyxl.load_workbook(f, read_only=True, data_only=True)
    try:
        for sheet in book.worksheets:
            sheet.reset_dimensions()  # some exporters write a wrong size, which hides rows
            parts.append(sheet.title)
            for row in sheet.iter_rows(values_only=True):
                line = " ".join(_cell(v) for v in row if v is not None)
                parts.append(line)
                size += len(line)
                if size > MAX_CHARS:
                    return " ".join(parts), False
    finally:
        book.close()
    return " ".join(parts), False


def read_csv(f, _):
    raw = f.read(MAX_CHARS)
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = raw.decode("utf-16", "replace")
    else:
        try:
            # a character cut in half at the size limit must not fail the whole file
            text = raw.decode("utf-8-sig", "ignore" if len(raw) == MAX_CHARS else "strict")
        except UnicodeDecodeError:
            text = raw.decode("cp1258", "replace")  # Vietnamese Windows code page
    return text, False


READERS = {"image": read_image, "pdf": read_pdf, "docx": read_docx, "xlsx": read_xlsx, "csv": read_csv}


def extract(path, kind, with_ocr):
    """Return (text, needs_ocr, error, retry). Never raises, so one bad file cannot stop a scan."""
    try:
        with open(long_path(path), "rb") as f:
            text, pending = READERS[kind](f, with_ocr)
        return text[:MAX_CHARS], pending, None, False
    except OSError as e:
        # errno set: the file is locked or unreadable right now. Otherwise the content is broken.
        return "", False, f"{type(e).__name__}: {e}", e.errno is not None
    except Exception as e:
        return "", False, f"{type(e).__name__}: {e}", False
