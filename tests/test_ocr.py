"""OCR path test. Tesseract itself is not needed: ocr_pdf is replaced by a fake
that returns text shaped like real Tesseract output (with typical errors).
Run: python -m unittest tests.test_ocr
"""
import json
import unittest
from pathlib import Path
from unittest import mock

from src import readers
from src.extract import extract_document

FAKE_OCR = """اداره ثبت شرکت ها و موسسات غیرتجاری تهران
آگهی تغییرات شرکت توسعه اقتصادی آرین سهامی عام به شماره ثبت 399331 و شناسه ملی 10320504669
به استناد صورتجلسه هیئت مدیره مورخ 1399/12/17 و اجازه مجمع عمومی فوق العاده مورخ 1399/3/20
افزایش سرمایه شرکت از مبلغ 14000000000000 ریال به مبلغ 23800000000000 ریال"""


class OcrPath(unittest.TestCase):
    def test_without_ocr_stays_unprocessed(self):
        with mock.patch.object(readers, "ocr_pdf", return_value=None):
            rd = readers.read_pdf(Path("corpus/doc_08.pdf"))
        self.assertEqual(rd["status"], "no_text_layer")
        self.assertEqual(extract_document("doc_08.pdf", rd)["kind"], "unreadable")

    def test_with_ocr_is_extracted_and_flagged(self):
        with mock.patch.object(readers, "ocr_pdf", return_value=FAKE_OCR):
            rd = readers.read_pdf(Path("corpus/doc_08.pdf"))
        self.assertEqual(rd["status"], "ocr")
        doc = extract_document("doc_08.pdf", rd)
        self.assertEqual(doc["kind"], "ocr_registry_notice")
        org = [r for r in doc["extractions"] if r["type"] == "organisation"][0]
        self.assertEqual(org["attrs"]["national_id"], "10320504669")
        self.assertEqual(org["attrs"]["registration_no"], "399331")
        self.assertTrue(all(r["attrs"].get("confidence") == "low" for r in doc["extractions"]))


if __name__ == "__main__":
    unittest.main()
