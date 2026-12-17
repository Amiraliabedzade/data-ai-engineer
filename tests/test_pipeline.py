"""Run: python -m unittest discover tests -v   (needs corpus/ next to this repo root)"""
import hashlib
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def run(out):
    subprocess.run([sys.executable, "run.py", "corpus/", "--out", str(out)], cwd=ROOT, check=True,
                   capture_output=True)


def dump(db):
    con = sqlite3.connect(db)
    return hashlib.sha256("\n".join(con.iterdump()).encode()).hexdigest()


class Pipeline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        run(cls.tmp)
        cls.con = sqlite3.connect(cls.tmp / "entities.db")

    def test_idempotent(self):
        first = dump(self.tmp / "entities.db")
        run(self.tmp)                                   # second run, same output folder
        self.assertEqual(first, dump(self.tmp / "entities.db"))

    def test_one_org_many_spellings(self):
        n = self.con.execute("""SELECT COUNT(DISTINCT name) FROM org_names n JOIN organisations o USING(org_id)
                                WHERE o.national_id='10101548510'""").fetchone()[0]
        self.assertGreaterEqual(n, 3)

    def test_person_in_two_companies(self):
        rows = self.con.execute("""SELECT p.national_code, COUNT(DISTINCT pr.org_id) FROM person_roles pr
                                   JOIN people p USING(person_id) GROUP BY p.person_id
                                   HAVING COUNT(DISTINCT pr.org_id) > 1""").fetchall()
        self.assertIn(("0035385121", 2), rows)

    def test_unreadable_scan_is_reported_not_guessed(self):
        row = self.con.execute("SELECT status, main_org_id FROM documents WHERE doc='doc_08.pdf'").fetchone()
        self.assertEqual(row, ("no_text_layer", None))

    def test_codes_are_not_org_ids(self):
        bad = self.con.execute("SELECT COUNT(*) FROM people WHERE LENGTH(national_code)<>10").fetchone()[0]
        bad += self.con.execute("SELECT COUNT(*) FROM organisations WHERE national_id IS NOT NULL AND LENGTH(national_id)<>11").fetchone()[0]
        self.assertEqual(bad, 0)


if __name__ == "__main__":
    unittest.main()
