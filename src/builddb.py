"""Build the clean SQLite layer from the raw JSON extractions.

The database is rebuilt from scratch on every run (DROP + CREATE), so running
the program twice can never duplicate rows.  Entity resolution rules:

  organisations  key = 11-digit national id when any mention has one;
                 id-less mentions join an id-org only if their normalised name
                 matches exactly ONE id-org, otherwise they become their own row.
  people         key = 10-digit national code; code-less mentions join a coded
                 person only on an exact normalised-name match that is unique.
"""
import collections
import json
import re
import sqlite3
from pathlib import Path

SCHEMA = """
DROP VIEW IF EXISTS connections;
DROP VIEW IF EXISTS person_org_links;
DROP TABLE IF EXISTS amounts;
DROP TABLE IF EXISTS dates;
DROP TABLE IF EXISTS org_links;
DROP TABLE IF EXISTS person_roles;
DROP TABLE IF EXISTS person_names;
DROP TABLE IF EXISTS people;
DROP TABLE IF EXISTS org_names;
DROP TABLE IF EXISTS organisations;
DROP TABLE IF EXISTS documents;

CREATE TABLE documents (
  doc TEXT PRIMARY KEY, format TEXT, kind TEXT, status TEXT, notes TEXT,
  main_org_id INTEGER REFERENCES organisations(org_id), publication_date TEXT);

CREATE TABLE organisations (
  org_id INTEGER PRIMARY KEY, national_id TEXT UNIQUE, registration_no TEXT,
  canonical_name TEXT NOT NULL, legal_form TEXT, name_key TEXT,
  id_source TEXT CHECK (id_source IN ('document','none')));

CREATE TABLE org_names (          -- every spelling seen, with where
  org_id INTEGER REFERENCES organisations(org_id), name TEXT, doc TEXT, raw_id TEXT,
  UNIQUE (org_id, name, doc));

CREATE TABLE people (
  person_id INTEGER PRIMARY KEY, national_code TEXT UNIQUE, canonical_name TEXT NOT NULL,
  name_key TEXT);

CREATE TABLE person_names (
  person_id INTEGER REFERENCES people(person_id), name TEXT, doc TEXT,
  match_method TEXT CHECK (match_method IN ('national_code','name','new')),
  UNIQUE (person_id, name, doc));

CREATE TABLE person_roles (       -- person -> role at a company, maybe on behalf of another company
  role_id INTEGER PRIMARY KEY,
  person_id INTEGER NOT NULL REFERENCES people(person_id),
  org_id INTEGER REFERENCES organisations(org_id),            -- the company the role is in
  role TEXT, role_raw TEXT,
  represents_org_id INTEGER REFERENCES organisations(org_id), -- "on behalf of"
  status TEXT, date TEXT, date_kind TEXT, doc TEXT NOT NULL, evidence TEXT,
  UNIQUE (person_id, org_id, role, doc, status));

CREATE TABLE org_links (          -- organisation -> role -> organisation
  link_id INTEGER PRIMARY KEY,
  subject_org_id INTEGER NOT NULL REFERENCES organisations(org_id),
  role TEXT, role_raw TEXT,
  object_org_id INTEGER REFERENCES organisations(org_id),
  date TEXT, date_kind TEXT, doc TEXT NOT NULL, detail TEXT,
  UNIQUE (subject_org_id, role, object_org_id, doc));

CREATE TABLE dates (doc TEXT, raw_text TEXT, iso_jalali TEXT, label TEXT, position TEXT);
CREATE TABLE amounts (doc TEXT, raw_text TEXT, value REAL, unit TEXT,
                      value_normalised REAL,   -- rial -> rials, shares -> count, percent as written
                      context TEXT, position TEXT);

CREATE VIEW person_org_links AS      -- every (person, organisation) pair, either side of "on behalf of"
  SELECT person_id, org_id, role, doc, 'member_of' AS via FROM person_roles WHERE org_id IS NOT NULL
  UNION
  SELECT person_id, represents_org_id, role, doc, 'represents' FROM person_roles WHERE represents_org_id IS NOT NULL;

CREATE VIEW connections AS           -- who is connected to whom, in one place
  SELECT 'person' AS subject_type, p.canonical_name AS subject, pr.role, 'organisation' AS object_type,
         o.canonical_name AS object, COALESCE(r.canonical_name, '') AS on_behalf_of, pr.date, pr.doc
    FROM person_roles pr JOIN people p USING (person_id)
    LEFT JOIN organisations o ON o.org_id = pr.org_id
    LEFT JOIN organisations r ON r.org_id = pr.represents_org_id
  UNION ALL
  SELECT 'organisation', s.canonical_name, l.role, 'organisation', o.canonical_name, '', l.date, l.doc
    FROM org_links l JOIN organisations s ON s.org_id = l.subject_org_id
    LEFT JOIN organisations o ON o.org_id = l.object_org_id;
"""


def name_key(name):
    n = name or ""
    n = re.sub(r"\((?:سهامی|با مسئولیت)[^)]*\)", "", n)
    n = n.replace("أ", "ا").replace("ؤ", "و").replace("ئ", "ی")
    n = re.sub(r"^(?:شرکت|موسسه|مؤسسه)\s+", "", n.strip())
    return re.sub(r"[\s\u200c().,:;،\-]+", "", n)


def person_key(name):
    return re.sub(r"[\s\u200c.,]+", "", (name or "").replace("أ", "ا").replace("ئ", "ی"))


def best(names):
    """Most frequent spelling; ties -> fewest words (PDF text often has stray
    spaces inside words), then the one seen first."""
    c = collections.Counter(names)
    order = {n: i for i, n in reversed(list(enumerate(names)))}
    return min(c, key=lambda n: (-c[n], len(re.sub(r"^شرکت\s+", "", n).split()), order[n]))


def canon_org(names):
    return re.sub(r"^شرکت\s+", "", best(names))


def build(raw_dir, db_path):
    docs = [json.loads(p.read_text(encoding="utf8")) for p in sorted(Path(raw_dir).glob("*.json"))]
    con = sqlite3.connect(db_path)
    con.executescript(SCHEMA)
    cur = con.cursor()

    # ---------------- organisations: pass 1 (with id), pass 2 (without id)
    mentions = []                                   # (doc, name, id, reg, form)
    for d in docs:
        for r in d["extractions"]:
            a = r["attrs"]
            if r["type"] == "organisation":
                mentions.append((d["doc"], r["text"], a.get("national_id"), a.get("registration_no"), a.get("legal_form")))
            elif r["type"] == "relation":
                if a.get("kind") == "person_role" and a.get("represents_name"):
                    mentions.append((d["doc"], a["represents_name"], a.get("represents_id"), None, None))
                if a.get("kind") == "person_role" and a.get("target_name"):
                    mentions.append((d["doc"], a["target_name"], a.get("target_id"), None, None))
                if a.get("kind") == "org_link":
                    mentions.append((d["doc"], a["subject_name"], a.get("subject_id"), None, None))
                    if a.get("object_name"):
                        mentions.append((d["doc"], a["object_name"], a.get("object_id"), None, None))

    org_by_id, org_names, org_meta = {}, collections.defaultdict(list), {}
    for doc, name, nid, reg, form in mentions:
        if nid and nid not in org_by_id:
            org_by_id[nid] = len(org_by_id) + 1
    next_id = len(org_by_id) + 1
    key_to_ids = collections.defaultdict(set)
    for doc, name, nid, reg, form in mentions:
        if nid:
            key_to_ids[name_key(name)].add(org_by_id[nid])
    org_by_key = {}
    resolved = {}                                    # (doc, name, nid) -> org_id

    def resolve(doc, name, nid):
        k = (doc, name, nid)
        if k in resolved:
            return resolved[k]
        if nid:
            oid = org_by_id[nid]
        else:
            nk = name_key(name)
            ids = key_to_ids.get(nk, set())
            if len(ids) == 1:
                oid = next(iter(ids))
            elif nk in org_by_key:
                oid = org_by_key[nk]
            else:
                nonlocal next_id
                oid = next_id
                next_id += 1
                org_by_key[nk] = oid
        resolved[k] = oid
        return oid

    for doc, name, nid, reg, form in mentions:
        oid = resolve(doc, name, nid)
        meta = org_meta.setdefault(oid, {"nid": nid, "reg": None, "form": None})
        meta["nid"] = meta["nid"] or nid
        meta["reg"] = meta["reg"] or reg
        meta["form"] = meta["form"] or form
        org_names[oid].append((name, doc, nid))
    for oid, names in org_names.items():
        meta = org_meta[oid]
        cname = canon_org([n for n, _, _ in names])
        cur.execute("INSERT INTO organisations VALUES (?,?,?,?,?,?,?)",
                    (oid, meta["nid"], meta["reg"], cname, meta["form"], name_key(cname),
                     "document" if meta["nid"] else "none"))
        for n, doc, nid in sorted(set(names), key=lambda t: tuple(str(x) for x in t)):
            cur.execute("INSERT OR IGNORE INTO org_names VALUES (?,?,?,?)", (oid, n, doc, nid))

    # ---------------- people
    pm = []                                          # (doc, name, code)
    for d in docs:
        for r in d["extractions"]:
            a = r["attrs"]
            if r["type"] == "person":
                pm.append((d["doc"], r["text"], a.get("national_code")))
            elif r["type"] == "relation" and a.get("kind") == "person_role":
                pm.append((d["doc"], a["person_name"], a.get("person_code")))
    person_by_code, code_keys = {}, collections.defaultdict(set)
    for doc, name, code in pm:
        if code:
            person_by_code.setdefault(code, len(person_by_code) + 1)
            code_keys[person_key(name)].add(code)
    next_pid = len(person_by_code) + 1
    person_by_key, presolved, names_of, method_of = {}, {}, collections.defaultdict(list), {}

    def presolve(doc, name, code):
        nonlocal next_pid
        k = (doc, name, code)
        if k in presolved:
            return presolved[k]
        if code:
            pid, how = person_by_code[code], "national_code"
        else:
            pk = person_key(name)
            codes = code_keys.get(pk, set())
            if len(codes) == 1:
                pid, how = person_by_code[next(iter(codes))], "name"
            elif pk in person_by_key:
                pid, how = person_by_key[pk], "name"
            else:
                pid, how = next_pid, "new"
                person_by_key[pk] = pid
                next_pid += 1
        presolved[k] = (pid, how)
        return pid, how

    for doc, name, code in pm:
        pid, how = presolve(doc, name, code)
        names_of[pid].append((name, doc, how))
        method_of.setdefault(pid, code)
    code_of = {v: k for k, v in person_by_code.items()}
    for pid, names in names_of.items():
        cur.execute("INSERT INTO people VALUES (?,?,?,?)",
                    (pid, code_of.get(pid), best([n for n, _, _ in names]), person_key(names[0][0])))
        for n, doc, how in sorted(set(names), key=lambda t: tuple(str(x) for x in t)):
            cur.execute("INSERT OR IGNORE INTO person_names VALUES (?,?,?,?)", (pid, n, doc, how))

    # ---------------- relations, documents, dates, amounts
    roles = {}
    for d in docs:
        pub = None
        for r in d["extractions"]:
            a = r["attrs"]
            if r["type"] == "reference" and a.get("publication_date"):
                pub = a["publication_date"]
            if r["type"] == "date":
                cur.execute("INSERT INTO dates VALUES (?,?,?,?,?)",
                            (d["doc"], r["text"], a["iso"], a.get("label"), str(r["position"])))
            if r["type"] == "amount":
                cur.execute("INSERT INTO amounts VALUES (?,?,?,?,?,?,?)",
                            (d["doc"], r["text"], a.get("value"), a.get("unit"),
                             a.get("value_rial", a.get("value_count", a.get("value"))),
                             a.get("context"), str(r["position"])))
            if r["type"] != "relation":
                continue
            if a["kind"] == "person_role":
                pid, _ = presolve(d["doc"], a["person_name"], a.get("person_code"))
                oid = resolve(d["doc"], a["target_name"], a.get("target_id"))
                rid = resolve(d["doc"], a["represents_name"], a.get("represents_id")) if a.get("represents_name") else None
                key = (pid, oid, a.get("role"), d["doc"], a.get("status"))
                if key in roles:                     # same fact seen twice in a doc: fill gaps only
                    old = roles[key]
                    if old["rid"] is None and rid is not None:
                        old["rid"] = rid
                    continue
                roles[key] = {"rid": rid, "a": a}
            else:
                sid = resolve(d["doc"], a["subject_name"], a.get("subject_id"))
                oid = resolve(d["doc"], a["object_name"], a.get("object_id")) if a.get("object_name") else None
                detail = ", ".join(f"{k}={a[k]}" for k in ("shares", "percent") if k in a) or None
                cur.execute("INSERT OR IGNORE INTO org_links (subject_org_id, role, role_raw, object_org_id, date, date_kind, doc, detail) "
                            "VALUES (?,?,?,?,?,?,?,?)",
                            (sid, a.get("role"), a.get("role_raw"), oid, a.get("date"), a.get("date_kind"), d["doc"], detail))
        mo = d.get("main_org")
        main_oid = resolve(d["doc"], mo["name"], mo.get("id")) if mo else None
        cur.execute("INSERT INTO documents VALUES (?,?,?,?,?,?,?)",
                    (d["doc"], d["format"], d["kind"], d["status"], "; ".join(d["notes"]) or None, main_oid, pub))
    for (pid, oid, role, doc, status), v in roles.items():
        a = v["a"]
        cur.execute("INSERT INTO person_roles (person_id, org_id, role, role_raw, represents_org_id, status, date, date_kind, doc, evidence) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (pid, oid, role, a.get("role_raw"), v["rid"], status, a.get("date"), a.get("date_kind"), doc,
                     (a.get("evidence") or "")[:300]))
    con.commit()
    counts = {t: cur.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
              for t in ("documents", "organisations", "people", "person_roles", "org_links", "dates", "amounts")}
    con.close()
    return counts
