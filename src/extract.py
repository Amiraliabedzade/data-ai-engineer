"""Rule-based extraction of organisations, people, dates, amounts and relations.

Everything returned here is a *raw* record: the text exactly as found (after
normalisation), its type, where it came from, and the rule that produced it.
Nothing is merged or cleaned here; that is the job of builddb.py.
"""
import re

from .readers import normalize

# ----------------------------------------------------------------- helpers
ORG_KW = ("شرکت", "موسسه", "مؤسسه", "بانک", "صندوق", "گروه")
STOP_TOKENS = {
    "نمایندگی", "نماینده", "از", "عنوان", "بعنوان", "اصلی", "البدل", "سمت", "انتخاب",
    "گردیدند", "شد", "شدند", "تصویب", "رسید", "تغییرات", "اتخاذ", "ذیل", "تعیین", "بازرس",
}
TITLES = {"آقای", "خانم", "آقایان", "خانمها", "دکتر", "مهندس"}
NAME_STOP = STOP_TOKENS | {"و", "به", "با", "سمت", "مدیره", "مدیرعامل", "عضو", "رئیس", "رییس",
                           "نایب", "هیات", "هیئت", "اصلی", "در", "که", "را", "است", ":", ",", "،", "/"}

# person cue: national code of a natural person (10 digits)
PERSON_CUE = re.compile(r"(?:(?:به|با)\s+)?(?:شماره\s*ملی|کد\s*ملی|ک\s*م)\s*:?\s*(\d{10})(?!\d)")
# organisation cue: national id of a legal entity (11 digits)
ORG_CUE = re.compile(r"(?:(?:به)\s+)?(?:شناسه\s*ملی|شماره\s*ملی|ش\s*م)\s*:?\s*(\d{11})(?!\d)")

DATE_YMD = re.compile(r"(?<![\d/])(1[34]\d{2})/(\d{1,2})/(\d{1,2})(?![\d/])")
DATE_DMY = re.compile(r"(?<![\d/])(\d{1,2})/(\d{1,2})/(\d{4}|\d{2})(?![\d/])")
AMOUNT = re.compile(
    r"(?<![\d/])(?P<num>\d[\d,.]*)\s*(?P<mult>میلیارد|میلیون|هزار)?\s*(?P<unit>ریالی|ریال|سهم|درصد)")
PERCENT = re.compile(r"(?<![\d/.,])(\d+(?:\.\d+)?)\s*%")

ROLE_MAP = [  # order matters: more specific first
    ("نایب رئیس", "vice_chair"), ("رئیس هیات مدیره", "chair"), ("مدیرعامل", "ceo"),
    ("عضو", "board_member"), ("بازرس علی البدل", "auditor_alternate"),
    ("بازرس اصلی", "auditor_principal"), ("رئیس مجمع", "agm_chair"),
    ("ناظر", "agm_observer"), ("نظار", "agm_observer"), ("منشی", "agm_secretary"),
    ("دبیر", "agm_secretary"),
]


def norm_role(raw):
    r = normalize(raw).replace("رییس", "رئیس").replace("هیئت", "هیات").strip(" ,:.")
    for key, val in ROLE_MAP:
        if key in r:
            return val
    return "other"


def split_roles(raw):
    raw = raw.strip(" ,:.")
    raw = re.sub(r"\s+و$", "", raw)
    parts = re.split(r"\s+و\s+(?=مدیرعامل|عضو|رئیس|رییس|نایب)", raw)
    return [p.strip() for p in parts if p.strip()]


def jalali_iso(y, m, d):
    y = int(y)
    if y < 100:
        y += 1300 if y >= 50 else 1400
    return f"{y:04d}/{int(m):02d}/{int(d):02d}"


def parse_number(num):
    n = num.strip(",.")
    if re.fullmatch(r"\d{1,3}(\.\d{3})+", n):      # 4.000 -> 4000 (dot as thousands sep)
        n = n.replace(".", "")
    n = n.replace(",", "")
    try:
        return float(n) if "." in n else int(n)
    except ValueError:
        return None


MULT = {None: 1, "هزار": 10**3, "میلیون": 10**6, "میلیارد": 10**9}


def clean_org_name(name):
    name = re.sub(r"\s+", " ", name).strip(" ,.:;،-")
    form = None
    m = re.search(r"\(?\s*(سهامی\s*(?:خاص|عام)|با\s*مسئولیت\s*محدود)\s*\)?\s*$", name)
    if m:
        form = re.sub(r"\s+", " ", m.group(1))
        name = name[:m.start()].strip(" ,.:;،-(")
    return name, form


def prev_tokens(text, end, limit, stop):
    """Walk backwards from `end` collecting whitespace-separated tokens."""
    toks = [(m.start(), m.end(), m.group()) for m in re.finditer(r"\S+", text[:end])]
    out = []
    for s, e, t in reversed(toks[-limit:]):
        bare = t.strip("(),.:؛")
        if t in stop or bare in stop or t.endswith(".") or t.endswith(":") or re.search(r"\d", t):
            break
        out.append((s, e, t))
    out.reverse()
    return out


def find_org_before(text, end):
    """Name of the organisation that ends at `end` (just before an id cue)."""
    win = prev_tokens(text, end, 14, STOP_TOKENS)
    idx = next((i for i, (_, _, t) in enumerate(win) if t in ORG_KW), None)
    if idx is None:
        return None
    toks = win[idx:]
    name_raw = text[toks[0][0]:toks[-1][1]]
    return toks[0][0], name_raw


def find_person_before(text, cue_start, floor=0):
    """Return (start_of_title_or_name, name) for the person named before a code cue."""
    toks = [(m.start(), m.end(), m.group()) for m in re.finditer(r"\S+", text[floor:cue_start])]
    toks = [(s + floor, e + floor, t) for s, e, t in toks]
    name_toks, start = [], cue_start
    for s, e, t in reversed(toks[-8:]):
        if t in TITLES or (t.startswith("و") and t[1:] in TITLES):   # also "وآقای"
            start = s
            break
        if t in NAME_STOP or t.endswith(".") or re.search(r"[\d)(]", t):
            break
        name_toks.append(t)
        start = s
    name_toks.reverse()
    return start, " ".join(name_toks)


class Extractor:
    def __init__(self, doc, rd):
        self.doc, self.rd = doc, rd
        self.text = rd["text"]
        self.flat = self.text.replace("\n", " ")       # same length -> same offsets
        self.recs, self.n = [], 0
        self.main = None                               # {"name","id","form","reg"}
        self.kind = "unknown"

    # ---- record helpers
    def add(self, typ, text, pos, method, **attrs):
        self.n += 1
        rec = {"id": f"{self.doc}#{self.n}", "doc": self.doc, "type": typ, "text": text,
               "position": pos, "method": method}
        rec["attrs"] = {k: v for k, v in attrs.items() if v not in (None, "", [])}
        if self.rd["status"] == "ocr":          # OCR text is never trusted blindly
            rec["attrs"]["confidence"] = "low"
            rec["attrs"]["source"] = "ocr"
        self.recs.append(rec)
        return rec

    # ---- document kind
    def detect_kind(self):
        t = self.text
        if self.rd["status"] == "ocr":
            if "شناسه ملی" in t and "شماره ثبت" in t:
                return "ocr_registry_notice"
            return "ocr_unclassified"
        if self.rd["status"] != "ok":
            return "unreadable"
        if t.startswith("آگهی تغییرات") and "روزنامه رسمی" in t:
            return "gazette_notice"
        if "اطلاعیه صدور مجوز" in t[:400]:
            return "authority_notice"
        if "آگهی دعوت به مجمع" in t:
            return "codal_agm_invitation"
        if "تصمیمات عمومی مجمع" in t:
            return "codal_agm_summary"
        if "آگهی ثبت افزایش سرمایه" in t[:200]:
            return "codal_capital_registration"
        if "مشخصات مدیرعامل" in t:
            return "codal_ceo_change"
        if any("هیات مدیره" in " ".join(r) and any(re.fullmatch(r"\d{11}", c) for c in r)
               for tb in self.rd["tables"] for r in tb["rows"]):
            return "codal_board_table"
        if "تغییر در مفاد" in t:
            return "codal_disclosure_amendment"
        if "ترازنامه" in t and "صورت سود و زیان" in t:
            return "financial_statement"
        return "unknown"

    # ---- generic: dates, amounts, references
    def dates_amounts(self):
        taken = []
        for m in DATE_YMD.finditer(self.flat):
            taken.append(m.span())
            self._date(m, jalali_iso(m.group(1), m.group(2), m.group(3)), "ymd")
        for m in DATE_DMY.finditer(self.flat):
            if any(s <= m.start() < e for s, e in taken):
                continue
            if int(m.group(2)) > 12 or int(m.group(1)) > 31:
                continue
            self._date(m, jalali_iso(m.group(3), m.group(2), m.group(1)), "dmy")
        for m in AMOUNT.finditer(self.flat):
            val = parse_number(m.group("num"))
            if val is None:
                continue
            unit = m.group("unit")
            mult = MULT[m.group("mult")]
            attrs = {"value": val, "unit": {"ریال": "rial", "ریالی": "rial_per_share",
                                            "سهم": "shares", "درصد": "percent"}[unit],
                     "multiplier_word": m.group("mult"), "context": self._ctx(m.start())}
            if unit == "ریال":
                attrs["value_rial"] = val * mult
            elif unit == "سهم":
                attrs["value_count"] = val * mult
            self.add("amount", m.group(0).strip(), m.start(), "regex:number+unit", **attrs)
        for m in PERCENT.finditer(self.flat):
            self.add("amount", m.group(0), m.start(), "regex:percent",
                     value=float(m.group(1)), unit="percent", context=self._ctx(m.start()))
        for m in re.finditer(r"سرمایه ثبت (شده|نشده):\s*(\d+)", self.flat):
            self.add("amount", m.group(0), m.start(), "regex:codal_capital",
                     value=int(m.group(2)), unit="unspecified (Codal field)",
                     context="registered" if m.group(1) == "شده" else "unregistered")
        for m in re.finditer(r"DPM-[A-Z]+-\w+-\d+|مجوز شماره\s*[\d,/]+", self.flat):
            self.add("reference", m.group(0), m.start(), "regex:permit_no")

    def _ctx(self, pos):
        return " ".join(self.flat[max(0, pos - 40):pos].split()[-4:])

    def _date(self, m, iso, fmt):
        self.add("date", m.group(0), m.start(), f"regex:date_{fmt}", iso=iso, calendar="jalali",
                 label=self._ctx(m.start()))

    # ---- main organisation of the document
    def main_org(self):
        t, k = self.flat, self.kind
        mo = None
        if k == "gazette_notice":
            m = re.match(r"آگهی تغییرات شرکت\s+(?P<name>.+?)\s+(?:شرکت\s+)?(?P<form>سهامی\s*(?:خاص|عام))\s*"
                         r"(?:به\s+)?شماره ثبت\s*(?P<reg>\d+)\s*(?:و\s+)?شناسه ملی\s*(?P<nid>\d{11})", t)
            if m:
                mo = {"name": m.group("name").strip(), "form": re.sub(r"\s+", " ", m.group("form")),
                      "id": m.group("nid"), "reg": m.group("reg"), "pos": m.start("name")}
            g = re.search(r"روزنامه رسمی شماره\s*(\d+)\s*(\S+)?\s*[—-]\s*تاریخ انتشار\s*(\d{4}/\d{2}/\d{2})", t)
            if g:
                self.add("reference", g.group(0), g.start(), "regex:gazette_footer",
                         gazette_no=g.group(1), publication_date=g.group(3))
                self.pub_date = g.group(3)
        elif k in ("codal_board_table", "codal_ceo_change", "codal_capital_registration"):
            m = re.search(r"شرکت\s+(?P<name>.+?)\s*-\s*نماد\s*:\s*(?P<sym>[^\s()]+)", t)
            if m:
                mo = {"name": m.group("name").strip(), "symbol": m.group("sym"), "pos": m.start("name")}
        elif k in ("codal_disclosure_amendment", "codal_agm_summary"):
            m = re.search(r"شرکت\s*:\s*(?:شرکت\s+)?(?P<name>.+?)(?:\s+(?:سرمایه ثبت|نماد\s*:|کد صنعت)|$)", t, re.M)
            if m:
                mo = {"name": m.group("name").strip(), "pos": m.start("name")}
                s = re.search(r"نماد\s*:\s*(\S+)", t)
                if s:
                    mo["symbol"] = s.group(1)
        elif k == "codal_agm_invitation":
            m = re.search(r"نام شرکت\s*:\s*(?P<name>.+)", self.text)
            n = re.search(r"شناسه ملی\s*:\s*(\d{11})", t)
            if m:
                mo = {"name": m.group("name").strip(), "pos": m.start("name"), "id": n.group(1) if n else None}
        elif k == "ocr_registry_notice":
            reg = re.search(r"شماره\s*ثبت\s*:?\s*(\d{3,})", t)
            nid = re.search(r"شناسه\s*ملی\s*:?\s*(\d{11})(?!\d)", t)
            nm = (re.search(r"آگهی\s*تغییرات\s*شرکت\s+(?P<n>.+?)\s+(?:شرکت\s+)?سهامی\s*(?P<f>عام|خاص)", t)
                  or re.search(r"نام\s*:\s*(?P<n>.+?)\s+نوع\s*شخصیت", t))
            if nm and (reg or nid):
                form = nm.groupdict().get("f")
                mo = {"name": nm.group("n").strip(), "form": ("سهامی " + form) if form else None,
                      "id": nid.group(1) if nid else None, "reg": reg.group(1) if reg else None,
                      "pos": nm.start("n")}
        elif k == "authority_notice":
            m = re.search(r"تأمین مالی\s+(?:شرکت\s+)?(?P<name>.+?)\s*\(\s*(?P<form>سهامی\s*(?:عام|خاص))\s*\)", t)
            if m:
                mo = {"name": m.group("name").strip(), "form": m.group("form"), "pos": m.start("name")}
        if mo:
            self.main = mo
            self.add("organisation", mo["name"], mo["pos"], f"header:{k}", role_hint="document_subject",
                     national_id=mo.get("id"), registration_no=mo.get("reg"), legal_form=mo.get("form"),
                     symbol=mo.get("symbol"))
        return mo

    # ---- organisations followed by an 11-digit id
    def orgs_with_ids(self):
        out = []
        for m in ORG_CUE.finditer(self.flat):
            nid = m.group(1)
            found = find_org_before(self.flat, m.start())
            if not found:
                continue
            spos, raw = found
            name, form = clean_org_name(raw)
            role = None
            r = re.match(r"\s*(?:به\s*عنوان|بعنوان)?\s*(بازرس\s+(?:اصلی|علی البدل))", self.flat[m.end():m.end() + 40])
            if r:
                role = r.group(1)
            out.append({"id": nid, "name": name, "form": form, "pos": spos, "end": m.end(), "role": role})
            if self.main and nid == self.main.get("id") and self.kind == "gazette_notice":
                continue  # same company as header; avoid duplicate mention
            self.add("organisation", name, spos, "regex:org+national_id", national_id=nid,
                     legal_form=form, raw_span=raw)
        return out

    # ---- people with a 10-digit code (+ role / representation clause)
    def people(self, org_ids):
        cues = list(PERSON_CUE.finditer(self.flat))
        pr = []
        for i, m in enumerate(cues):
            floor = cues[i - 1].end() if i else 0
            spos, name = find_person_before(self.flat, m.start(), floor)
            pr.append((m, spos, name))
        cands = []
        for i, (m, spos, name) in enumerate(pr):
            if not name:
                continue
            nxt = pr[i + 1][1] if i + 1 < len(pr) else len(self.flat)
            clause = self.flat[m.end():nxt]
            code = m.group(1)
            self.add("person", name, spos, "regex:name+national_code", national_code=code)
            role_raw = None
            rm = re.search(r"(?:به\s+سمت|به\s*عنوان|بعنوان)\s+(.+?)(?=\s+(?:به\s+نمایندگی|نماینده|به\s+شماره|با\s+کد|"
                           r"به\s+شناسه|انتخاب|برای\s+مدت|تا\s+تاریخ|به\s+مدت|کلیه)|$)", clause)
            if rm:
                role_raw = rm.group(1)
            if role_raw is None:                      # doc_02 style: role follows the org id without "به سمت"
                rm = re.search(r"(?:(?:نایب\s+)?رئیس\s+هیات\s+مدیره|عضو\s+(?:اصلی\s+)?هیات\s+مدیره|مدیرعامل)"
                               r"(?:\s+و\s+(?:عضو\s+(?:اصلی\s+)?هیات\s+مدیره|مدیرعامل|(?:نایب\s+)?رئیس\s+هیات\s+مدیره))*", clause)
                role_raw = rm.group(0) if rm else None
            if role_raw is None:                      # doc_10 style: "ک م 126.. بعنوان بازرس علی البدل"
                rm = re.search(r"بازرس\s+(?:اصلی|علی البدل)", clause)
                role_raw = rm.group(0) if rm else None
            rep_name = rep_id = None
            for o in org_ids:                          # id-bearing org inside the clause
                if m.end() <= o["pos"] < nxt:
                    rep_name, rep_id = o["name"], o["id"]
                    break
            if rep_name is None:
                rr = re.search(r"نماینده\s+((?:شرکت|بانک|موسسه|مؤسسه|صندوق|گروه).+?)\s+به\s+سمت", clause)
                if rr:
                    rep_name = clean_org_name(rr.group(1))[0]
            if rep_name is None:
                rr = re.search(r"به\s+نمایندگی(?:\s+از)?\s+(.+?)(?=\s+(?:به\s*عنوان|بعنوان|به\s+سمت)|\s*,|\s*$)", clause)
                if rr:
                    rep_name = clean_org_name(rr.group(1))[0]
            cands.append({"name": name, "code": code, "pos": spos, "role_raw": role_raw,
                          "rep_name": rep_name, "rep_id": rep_id, "clause": clause.strip()[:200]})
        return cands

    # ---- decision date used for relations
    def decision_date(self):
        m = re.search(r"(?:صورتجلسه|جلسه)[^.]{0,60}?مورخ\s*(\d{1,4}/\d{1,2}/\d{1,4})", self.flat)
        if m:
            d = m.group(1)
            p = d.split("/")
            if len(p[0]) == 4:
                return jalali_iso(*p), "decision"
            return jalali_iso(p[2], p[1], p[0]), "decision"
        return getattr(self, "pub_date", None), "publication"

    def relation_person(self, c, target, status="current", date=None, date_kind=None, source="clause"):
        roles = split_roles(c["role_raw"]) if c.get("role_raw") else [None]
        for role in roles:
            self.add("relation", f'{c["name"]} -> {role or "?"} @ {target["name"]}', c.get("pos"),
                     f"relation:person_role:{source}", kind="person_role", person_name=c["name"],
                     person_code=c.get("code"), role_raw=role, role=norm_role(role) if role else None,
                     target_name=target["name"], target_id=target.get("id"),
                     represents_name=c.get("rep_name"), represents_id=c.get("rep_id"),
                     status=status, date=date, date_kind=date_kind, evidence=c.get("clause"))

    def run(self):
        self.kind = self.detect_kind()
        if self.kind == "unreadable":
            return self.finish("no text could be extracted (" + "; ".join(self.rd["notes"]) + ")")
        self.dates_amounts()
        self.main_org()
        handler = getattr(self, "k_" + self.kind, None)
        if handler:
            handler()
        return self.finish(None)

    def finish(self, note):
        notes = list(self.rd["notes"]) + ([note] if note else [])
        if self.kind not in ("unreadable", "financial_statement") and not self.main:
            notes.append("no company could be tied to this document")
        if self.kind == "financial_statement":
            notes.append("statement names no company; only period dates extracted, not tied to any org")
        return {"doc": self.doc, "format": self.doc.rsplit(".", 1)[-1], "status": self.rd["status"],
                "kind": self.kind, "text_length": len(self.text), "notes": notes,
                "main_org": {k: v for k, v in (self.main or {}).items() if k != "pos"} or None,
                "extractions": self.recs}

    # ================= per-kind handlers
    def k_gazette_notice(self):
        orgs = self.orgs_with_ids()
        people = self.people(orgs)
        date, dkind = self.decision_date()
        target = self.main or {"name": "?"}
        for c in people:
            self.relation_person(c, target, date=date, date_kind=dkind)
        for o in orgs:
            if o["role"]:
                self.add("relation", f'{o["name"]} -> {o["role"]} @ {target["name"]}', o["pos"],
                         "relation:org_link:auditor", kind="org_link", subject_name=o["name"],
                         subject_id=o["id"], role_raw=o["role"], role=norm_role(o["role"]),
                         object_name=target["name"], object_id=target.get("id"), date=date, date_kind=dkind)

    def k_codal_board_table(self):
        target = self.main or {"name": "?"}
        mdates = re.findall(r"جلسه[^:]{0,6}\s*هیات\s*مدیره\s*مورخ\s*(\d{4}/\d{2}/\d{2})", self.flat)
        bd = mdates[-1] if mdates else None
        if not bd:
            ds = [r for r in self.recs if r["type"] == "date"]
            bd = ds[-1]["attrs"]["iso"] if ds else None
        for ti, tb in enumerate(self.rd["tables"]):
            for ri, row in enumerate(tb["rows"]):
                ents = [i for i, c in enumerate(row) if re.fullmatch(r"\d{11}", c)]
                pos_i = next((i for i, c in enumerate(row) if "هیات مدیره" in c.replace("هیئت", "هیات")), None)
                if not ents or pos_i is None:
                    continue
                ei = ents[0]
                role_raw = row[pos_i]
                code = next((c for c in row if re.fullmatch(r"\d{10}", c)), None)
                names = [c for c in row[pos_i + 1:ei] if c and not re.fullmatch(r"\d{10}", c)]
                new = names[0] if len(names) > 0 else None
                prev = names[1] if len(names) > 1 else None
                ename = row[ei + 1] if ei + 1 < len(row) else None
                duty = next((c for c in row[:pos_i] if "موظف" in c), None)
                where = f"table{ti}.row{ri}"
                if ename:
                    self.add("organisation", ename, where, "table:board_row", national_id=row[ei],
                             role_hint="represented_member")
                for nm, status, cd in ((new, "new", code), (prev, "previous", None)):
                    if not nm or "فاقد نماینده" in nm:
                        continue
                    if status == "previous" and nm == new:
                        continue
                    self.add("person", nm, where, "table:board_row", national_code=cd)
                    self.add("relation", f"{nm} -> {role_raw} @ {target['name']}", where, "relation:person_role:table",
                             kind="person_role", person_name=nm, person_code=cd, role_raw=role_raw,
                             role=norm_role(role_raw), target_name=target["name"], target_id=target.get("id"),
                             represents_name=ename, represents_id=row[ei], status=status, date=bd,
                             date_kind="board_meeting", duty=duty, evidence=" | ".join(row))

    def k_codal_ceo_change(self):
        target = self.main or {"name": "?"}
        d = re.search(r"صورتجلسه\s*هیات\s*مدیره\s*مورخ\s*(\d{4}/\d{2}/\d{2})", self.flat)
        date = d.group(1) if d else None
        for ti, tb in enumerate(self.rd["tables"]):
            for ri, row in enumerate(tb["rows"]):
                code = next((c for c in row if re.fullmatch(r"\d{10}", c)), None)
                if not code:
                    continue
                name = next((c for c in reversed(row) if c and c != code), None)
                where = f"table{ti}.row{ri}"
                self.add("person", name, where, "table:ceo_row", national_code=code)
                self.add("relation", f"{name} -> مدیرعامل @ {target['name']}", where,
                         "relation:person_role:table", kind="person_role", person_name=name, person_code=code,
                         role_raw="مدیرعامل", role="ceo", target_name=target["name"], target_id=target.get("id"),
                         status="new", date=date, date_kind="board_meeting", evidence=" | ".join(row))

    def k_codal_agm_summary(self):
        orgs = self.orgs_with_ids()
        narrative = self.people(orgs)
        by_key = {re.sub(r"\s+", "", c["name"]): c for c in narrative}
        target = self.main or {"name": "?"}
        date = None
        m = re.search(r"مورخ\s*(\d{4}/\d{2}/\d{2})\s*در محل", self.flat)
        if m:
            date = m.group(1)
        for m in re.finditer(r"آقای\s*/\s*خانم\s+(.+?)\s+به\s+عنوان\s+((?:رییس|رئیس|ناظر|منشی|دبیر)\s*مجمع)", self.flat):
            nm = m.group(1).strip()
            self.add("person", nm, m.start(1), "regex:agm_officer_list")
            c = dict(by_key.get(re.sub(r"\s+", "", nm), {}))
            c.update({"name": nm, "pos": m.start(1), "role_raw": m.group(2), "clause": m.group(0)})
            self.relation_person(c, target, date=date, date_kind="agm", source="agm_officer_list")
        # shareholders table lines: "<name> <shares> <percent>%"
        for m in re.finditer(r"^(?P<n>(?:شرکت|موسسه|مؤسسه|سرمایه گذاری|صندوق)[^\d\n]+?)\s+(?P<sh>\d[\d,]*)\s+(?P<pc>\d+(?:\.\d+)?)\s*%\s*$",
                             self.text, re.M):
            name, form = clean_org_name(m.group("n"))
            self.add("organisation", name, m.start("n"), "regex:shareholder_row", role_hint="shareholder")
            self.add("relation", f"{name} -> shareholder @ {target['name']}", m.start("n"),
                     "relation:org_link:shareholder", kind="org_link", subject_name=name, subject_id=None,
                     role_raw="سهامدار", role="shareholder", object_name=target["name"], object_id=target.get("id"),
                     shares=parse_number(m.group("sh")), percent=float(m.group("pc")), date=date, date_kind="agm")

    def k_codal_agm_invitation(self):
        pass  # subject org, dates, nothing else worth extracting

    def k_codal_capital_registration(self):
        pass

    def k_codal_disclosure_amendment(self):
        pass

    def k_ocr_registry_notice(self):
        pass  # header organisation + dates + amounts only (all flagged confidence=low)

    def k_authority_notice(self):
        target = self.main or {"name": "?"}
        d = re.search(r"تاریخ\s*:\s*(\d{1,2}/\d{1,2}/\d{4})", self.flat)
        date = jalali_iso(*reversed(d.group(1).split("/"))) if d else None
        labels = {"ناشر": "issuer", "ضامن": "guarantor", "حسابرس": "auditor", "متعهدین پذیره نویسی": "underwriter",
                  "بازارگردانان": "market_maker", "عامل فروش": "selling_agent", "عامل پرداخت": "paying_agent"}
        for ln_m in re.finditer(r"^(?:-\s*)?(?P<lab>[^:\n]+?)\s*:\s*(?P<val>.+)$", self.text, re.M):
            lab = ln_m.group("lab").strip()
            lab_key = lab.replace("‌", " ")
            role = next((v for k, v in labels.items() if k in lab_key), None)
            if not role:
                continue
            val = re.sub(r"^سندیکایی متشکل از\s*", "", ln_m.group("val")).strip(" ,;؛،")
            items = re.split(r"\s*(?:,|،|؛)\s*|\s+و\s+(?=شرکت|صندوق|موسسه|بانک)", val)
            for it in items:
                it = re.sub(r"^شرکت\s+", "", it.strip(" ,;؛،")) if not it.startswith("صندوق") else it.strip()
                name, form = clean_org_name(it)
                if not name:
                    continue
                pos = ln_m.start("val") + ln_m.group("val").find(it[:12]) if it[:12] in ln_m.group("val") else ln_m.start("val")
                self.add("organisation", name, pos, f"regex:authority_list:{role}", legal_form=form, role_hint=role)
                self.add("relation", f"{name} -> {role} @ {target['name']}", pos, "relation:org_link:authority_list",
                         kind="org_link", subject_name=name, subject_id=None, role_raw=lab, role=role,
                         object_name=target["name"], object_id=None, date=date, date_kind="notice")
        for tb in self.rd["tables"]:
            for ri, row in enumerate(tb["rows"]):
                if row and row[0].startswith("سهام شرکت"):
                    name, form = clean_org_name(re.sub(r"^سهام\s+شرکت\s+", "", row[0]))
                    where = f"table0.row{ri}"
                    self.add("organisation", name, where, "table:underlying_shares", legal_form=form,
                             role_hint="underlying_shares")
                    self.add("relation", f"{name} -> underlying_shares @ {target['name']}", where,
                             "relation:org_link:table", kind="org_link", subject_name=name, subject_id=None,
                             role_raw="سهام مبنای انتشار", role="underlying_shares", object_name=target["name"],
                             object_id=None, date=date, date_kind="notice")


def extract_document(doc_name, rd):
    return Extractor(doc_name, rd).run()
