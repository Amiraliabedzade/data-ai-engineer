"""File readers: every reader returns a dict {text, tables, status, notes}.

PDF note: the PDFs store Persian in *visual* order, so pdfplumber returns each
line reversed.  We reverse the line back and then re-reverse runs of digits/latin
letters so numbers stay readable.
"""
import html as _html
import re
import unicodedata
import zipfile
from html.parser import HTMLParser
from xml.etree import ElementTree as ET

ZW = "\u200c\u200d\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\ufeff"
_MAP = str.maketrans({
    "ي": "ی", "ى": "ی", "ك": "ک", "ھ": "ه", "ە": "ه", "ۀ": "ه", "ة": "ه",
    "۰": "0", "۱": "1", "۲": "2", "۳": "3", "۴": "4", "۵": "5", "۶": "6", "۷": "7", "۸": "8", "۹": "9",
    "٠": "0", "١": "1", "٢": "2", "٣": "3", "٤": "4", "٥": "5", "٦": "6", "٧": "7", "٨": "8", "٩": "9",
    "،": ",", "٬": ",", "٫": ".",
})


def normalize(text: str) -> str:
    """NFKC + unify Arabic/Persian letters and digits, drop bidi/ZW marks."""
    text = unicodedata.normalize("NFKC", text)
    text = text.translate(_MAP)
    text = "".join(" " if c in ZW else c for c in text)
    text = re.sub(r"[\u064b-\u065f\u0670\u0640]", "", text)  # harakat, tatweel
    text = text.replace("\r", "")
    text = text.replace("رییس", "رئیس").replace("هیئت", "هیات")
    text = re.sub(r"[ \t\xa0]+", " ", text)
    return text.strip()


_SWAP = str.maketrans("()[]{}«»", ")(][}{»«")


# lam-alef ligature glyphs are already in logical order inside the glyph itself;
# a plain reversal would turn "لا" into "ال" (e.g. اطلاعیه -> اطالعیه)
_LIG = {"\ufefb": "لا", "\ufefc": "لا", "\ufef5": "لآ", "\ufef6": "لآ",
        "\ufef7": "لأ", "\ufef8": "لأ", "\ufef9": "لإ", "\ufefa": "لإ"}


def visual_to_logical(line: str) -> str:
    keep = []
    for ch in line:
        if ch in _LIG:
            keep.append(_LIG[ch])
            line = line.replace(ch, "\x01", 1)
    line = unicodedata.normalize("NFKC", line)
    rev = line[::-1]   # brackets are stored as logical characters; no mirroring needed
    rev = re.sub(r"[0-9A-Za-z][0-9A-Za-z,./:\-]*",
                 lambda m: m.group()[::-1], rev)
    # placeholders were reversed too, so restore them from the end
    keep.reverse()
    out = []
    for ch in rev:
        out.append(keep.pop(0) if ch == "\x01" and keep else ch)
    return "".join(out)


def read_txt(path):
    raw = open(path, "rb").read()
    for enc in ("utf-8-sig", "utf-16", "cp1256"):
        try:
            return {"text": normalize(raw.decode(enc)), "tables": [], "status": "ok", "notes": []}
        except UnicodeDecodeError:
            continue
    return {"text": "", "tables": [], "status": "failed", "notes": ["cannot decode"]}


def ocr_pdf(path, lang="fas", dpi=300):
    """OCR a scanned PDF with Tesseract. Returns the text, or None if OCR is
    unavailable (missing packages / tesseract / language data) or fails."""
    import shutil
    try:
        import pytesseract
        import pypdfium2 as pdfium
    except ImportError:
        return None
    if not shutil.which("tesseract"):
        return None
    try:
        if lang not in pytesseract.get_languages(config=""):
            return None
        pdf = pdfium.PdfDocument(str(path))
    except Exception:
        return None
    try:
        pages = []
        for i in range(len(pdf)):
            page = pdf[i]
            try:
                img = page.render(scale=dpi / 72.0).to_pil()
                pages.append(pytesseract.image_to_string(img, lang=lang).strip())
            finally:
                page.close()
        return "\n".join(pages)
    except Exception:
        return None
    finally:
        pdf.close()


def read_pdf(path):
    import pdfplumber
    lines, tables, notes = [], [], []
    with pdfplumber.open(path) as pdf:
        for pno, page in enumerate(pdf.pages, 1):
            t = page.extract_text() or ""
            for ln in t.split("\n"):
                if ln.strip():
                    lines.append(normalize(visual_to_logical(ln)))
            for tb in page.extract_tables():
                rows = []
                for row in tb:
                    cells = []
                    for c in row:
                        c = unicodedata.normalize("NFKC", c or "").strip()
                        # cells are stored in visual order too; reverse line by line
                        # (a wrapped cell has one visual line per row of text).
                        lines_ = [l.strip() for l in c.split("\n") if l.strip()]
                        lines_ = [l if re.fullmatch(r"[\d/:. ,]+", l) else visual_to_logical(l)
                                  for l in lines_]
                        cells.append(normalize(" ".join(lines_)))
                    rows.append(cells)
                tables.append({"page": pno, "rows": rows})
    text = "\n".join(lines)
    if len(text.strip()) < 30:
        has_img = False
        try:
            with pdfplumber.open(path) as pdf:
                has_img = any(p.images for p in pdf.pages)
        except Exception:
            pass
        ocr = ocr_pdf(path) if has_img else None
        if ocr and len(ocr.strip()) >= 30:
            notes.append("no text layer; text from OCR (tesseract, fas): values unverified, spelling errors expected")
            return {"text": normalize(ocr), "tables": [], "status": "ocr", "notes": notes}
        notes.append("no text layer" + (" (page is an image/scan; OCR unavailable or returned nothing: "
                                        "needs tesseract, tesseract-ocr-fas, pytesseract, pypdfium2)" if has_img else ""))
        return {"text": "", "tables": [], "status": "no_text_layer", "notes": notes}
    return {"text": text, "tables": tables, "status": "ok", "notes": notes}


def read_docx(path):
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    W = "{%s}" % ns["w"]
    with zipfile.ZipFile(path) as z:
        root = ET.fromstring(z.read("word/document.xml"))
    paras, tables = [], []
    body = root.find("w:body", ns)
    for el in body:
        if el.tag == W + "p":
            paras.append("".join(t.text or "" for t in el.iter(W + "t")))
        elif el.tag == W + "tbl":
            rows = []
            for tr in el.iter(W + "tr"):
                rows.append([normalize("".join(t.text or "" for t in tc.iter(W + "t")))
                             for tc in tr.findall("w:tc", ns)])
            tables.append({"page": None, "rows": rows})
    return {"text": normalize("\n".join(paras)).replace(" \n", "\n"), "tables": tables, "status": "ok", "notes": []}


class _TextHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.out, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script"):
            self.skip += 1
        if tag in ("tr", "br", "p", "div"):
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in ("style", "script"):
            self.skip -= 1
        if tag in ("td", "th"):
            self.out.append(" | ")

    def handle_data(self, d):
        if not self.skip:
            self.out.append(d)


def read_html_xls(path):
    raw = open(path, "rb").read()
    head = raw[:300].lower()
    if b"<html" not in head and b"<?xml" not in head:
        return {"text": "", "tables": [], "status": "unsupported", "notes": ["real binary .xls: not handled"]}
    p = _TextHTML()
    p.feed(raw.decode("utf-8", "ignore"))
    text = normalize(_html.unescape("".join(p.out)))
    text = re.sub(r"\n\s*\n+", "\n", text)
    return {"text": text, "tables": [], "status": "ok",
            "notes": ["file has .xls extension but is HTML"]}


def read_any(path):
    ext = str(path).rsplit(".", 1)[-1].lower()
    try:
        if ext == "txt":
            return read_txt(path)
        if ext == "pdf":
            return read_pdf(path)
        if ext == "docx":
            return read_docx(path)
        if ext in ("xls", "html", "htm"):
            return read_html_xls(path)
    except Exception as e:  # keep going: one bad file must not stop the run
        return {"text": "", "tables": [], "status": "failed", "notes": [f"{type(e).__name__}: {e}"]}
    return {"text": "", "tables": [], "status": "unsupported", "notes": [f"unknown extension .{ext}"]}
