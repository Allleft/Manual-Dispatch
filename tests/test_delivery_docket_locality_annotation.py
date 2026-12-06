import os
from datetime import date
from pathlib import Path
import unittest

from backend.schemas import CreateDriverRequest, DeliveryWorkspaceAssignOrderRequest
from backend.services.manual_dispatch.delivery_docket_docx_parser import (
    extract_delivery_docket_docx_text,
    parse_delivery_docket_docx_bytes,
)
from backend.services.manual_dispatch.delivery_suburb_region_service import classify_delivery_suburb
from tests.test_delivery_same_day_dates import API, SameDayDateFixture
from tests.test_delivery_split_word_docket import COMMIT, PREVIEW
from tests.test_manual_dispatch_delivery_docket_import import DOCX_CONTENT_TYPE, _docx_bytes


FILENAME = "4509-TOTAL TOOLS WARRNAMBOOL-VICT FREIGHT SPECIALIST.docx"
BUSINESS_DATE = "2026-12-07"
DELIVERY_DATE = "2026-12-08"


def original_locality_docket():
    folder = os.environ.get("MANUAL_DISPATCH_TEST_LOCALITY_DOC_DIR")
    if not folder:
        raise unittest.SkipTest("Set MANUAL_DISPATCH_TEST_LOCALITY_DOC_DIR to run the original docket regression")
    path = Path(folder) / FILENAME
    if not path.is_file():
        raise AssertionError(f"Original regression docket is required: {path.name}")
    return path


class DeliveryDocketLocalityParserTest(unittest.TestCase):
    def parse(self, address_lines, forward_lines=()):
        return parse_delivery_docket_docx_bytes(_docx_bytes([
            "DELIVERY DOCKET: 9807/190030", "DATED: 07/12/2026", "DELIVER TO:",
            "QA WAREHOUSE", *address_lines, *forward_lines, "STOCK:", "4 x 10kg sample rags", "1 pallet",
        ]), import_date=date.fromisoformat(BUSINESS_DATE))

    def test_plain_localities_and_pallet_height_variants(self):
        cases = (
            ("Truganina", "TRUGANINA", None, None),
            ("Truganina       (max pallet height 2 metres)", "TRUGANINA", None, "2 metres"),
            ("Truganina VIC\t(MAX PALLET HEIGHT 2M)", "TRUGANINA", None, "2m"),
            ("TRUGANINA VIC 3029   (MAX PALLET HEIGHT 2 METRES)", "TRUGANINA", "3029", "2 metres"),
            ("TRUGANINA 3029 (MAXIMUM PALLET HEIGHT: 2 METERS)", "TRUGANINA", "3029", "2 meters"),
            ("SUNSHINE WEST\t(Max pallet height 1.8M)", "SUNSHINE WEST", None, "1.8m"),
        )
        for text, suburb, postcode, height in cases:
            with self.subTest(locality=text):
                row = self.parse(["42 Sample Road", text])
                self.assertEqual(("DIRECT", suburb, postcode), (row.delivery_mode, row.suburb, row.postcode))
                self.assertTrue(row.importable)
                if height:
                    self.assertEqual(1, row.note.count(f"Max Pallet Height: {height}"))
                else:
                    self.assertNotIn("Max Pallet Height:", row.note)

    def test_pde_and_parade_preserve_unit_and_street_numbers(self):
        for street_type in ("PDE", "PARADE"):
            with self.subTest(street_type=street_type):
                street = f"UNIT 2B & 3/84 RAGLAN {street_type}"
                row = self.parse([f"{street} WARRNAMBOOL VIC 3280 (MAX PALLET HEIGHT 2M)"])
                self.assertTrue(row.importable)
                self.assertEqual((street, "WARRNAMBOOL", "3280"), (row.delivery_address, row.suburb, row.postcode))

    def test_parenthesized_entry_instructions_and_address_qualifiers(self):
        row = self.parse(["42 SAMPLE ROAD (REAR WAREHOUSE)",
                          "TRUGANINA (MAX PALLET HEIGHT 2M) (ENTRY VIA GATE 3)"])
        self.assertEqual("42 SAMPLE ROAD (REAR WAREHOUSE)", row.delivery_address)
        self.assertEqual("TRUGANINA", row.suburb)
        self.assertIn("ENTRY VIA GATE 3", row.note)
        self.assertIn("Max Pallet Height: 2m", row.note)

    def test_unknown_locality_qualifier_is_retained_for_review(self):
        for qualifier in ("NORTH INDUSTRIAL PRECINCT", "MAX PALLET HEIGHT TO BE CONFIRMED"):
            with self.subTest(qualifier=qualifier):
                locality = f"TRUGANINA ({qualifier})"
                row = self.parse(["42 SAMPLE ROAD", locality])
                self.assertIsNone(row.suburb)
                self.assertFalse(row.importable)
                self.assertIn(f"Deliver To locality needs review: {locality}", row.warnings)
                self.assertIn(f"Deliver To Locality for Review: {locality}", row.note)

    def test_on_forward_does_not_replace_the_physical_locality(self):
        row = self.parse(["42 SAMPLE ROAD", "SUNSHINE WEST VIC (MAX PALLET HEIGHT 1.8M)"], [
            "ON FWD TO:", "FINAL RECEIVER", "UNIT 2B & 3/84 RAGLAN PDE", "WARRNAMBOOL", "Ph:03 4513 1555",
        ])
        self.assertEqual(("ON_FORWARD", "FINAL RECEIVER", "42 SAMPLE ROAD", "SUNSHINE WEST", None),
                         (row.delivery_mode, row.company_name, row.delivery_address, row.suburb, row.postcode))
        self.assertIn("On Forward Address: UNIT 2B & 3/84 RAGLAN PDE / WARRNAMBOOL", row.note)
        self.assertIn("Max Pallet Height: 1.8m", row.note)


class DeliveryDocketLocalityImportTest(SameDayDateFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        os.environ["MANUAL_DISPATCH_TEST_BUSINESS_DATE"] = BUSINESS_DATE

    def test_original_document_extracts_and_persists_physical_suburb(self):
        path = original_locality_docket()
        payload = path.read_bytes()
        text = extract_delivery_docket_docx_text(payload)
        self.assertRegex(text, r"Truganina\s+\(max pallet height 2 metres\)")
        self.assertIn("Unit 2b & 3/84 raglan pde", text)
        self.assertEqual("TRUGANINA", parse_delivery_docket_docx_bytes(payload).suburb)

        preview = self.client.post(PREVIEW, files={"files": (path.name, payload, DOCX_CONTENT_TYPE)})
        self.assertEqual(200, preview.status_code, preview.text)
        row, = preview.json()["rows"]
        expected = {
            "docket_number": "4509", "invoice_number": "187905", "invoice_date": "2026-12-01",
            "delivery_mode": "ON_FORWARD", "company_name": "TOTAL TOOLS WARRNAMBOOL",
            "delivery_address": "143 FOUNDATION ROAD", "suburb": "TRUGANINA", "postcode": None,
            "phone": "03 4513 1555", "pallet_quantity": 1, "loose_bags_quantity": 0, "carton_quantity": 0,
            "delivery_date": DELIVERY_DATE, "start_time": None, "end_time": None,
            "product_lines": [{"product_code": None, "product_name": "COLOURED SINGLET RAGS",
                               "quantity": 620, "unit": "KG", "package_quantity": 62, "package_unit": "BAG10"}],
        }
        for name, value in expected.items():
            self.assertEqual(value, row[name], name)
        self.assertTrue(row["selected"] and row["importable"])
        classification = classify_delivery_suburb("TRUGANINA")
        self.assertEqual((classification.region, classification.auto_delivery_area),
                         (row["auto_delivery_region"], row["auto_delivery_area"]))
        contents = (
            "Deliver To Address: 143 FOUNDATION ROAD / TRUGANINA",
            "On Forward Address: UNIT 2B & 3/84 RAGLAN PDE / WARRNAMBOOL",
            "Booking Email: admin@patonstransport.com.au", "Max Pallet Height: 2 metres",
        )
        for line in contents:
            self.assertIn(line, row["note"])
        result = self.client.post(COMMIT, json={"rows": [row]})
        self.assertEqual(200, result.status_code, result.text)
        self.assertEqual(1, result.json()["imported_count"])
        order, = result.json()["created_orders"]
        order_id = order["order_id"]
        stored = self.repository.get_order(order_id)
        self.assertEqual(("TRUGANINA", "", row["note"]), (stored.suburb, stored.postcode, stored.note))
        reloaded = self.refreshed(order_id)
        self.assertEqual(("TRUGANINA", "", row["note"]), (reloaded["suburb"], reloaded["postcode"], reloaded["note"]))
        driver = self.service.create_delivery_driver(CreateDriverRequest(name="Locality regression QA"))
        self.service.assign_delivery_workspace_order(DeliveryWorkspaceAssignOrderRequest(
            order_id=order_id, driver_id=driver.driver_id, trip_no="trip1",
        ))
        response = self.client.get(API + "/delivery/trip-summary", params={"delivery_date": DELIVERY_DATE})
        self.assertEqual(200, response.status_code, response.text)
        trip_order, = response.json()["orders"]
        self.assertEqual((order_id, "TRUGANINA", ""), (trip_order["order_id"], trip_order["suburb"], trip_order["postcode"]))
