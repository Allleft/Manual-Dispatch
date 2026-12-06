import os
from dataclasses import asdict
from datetime import date
from pathlib import Path
import unittest

from backend.schemas import CreateDriverRequest, DeliveryWorkspaceAssignOrderRequest, GenerateDeliveryRunSheetRequest
from backend.services.manual_dispatch.delivery_docket_docx_parser import parse_delivery_docket_docx_bytes
from tests.test_attache_carton_packaging import carton_payload
from tests.test_delivery_same_day_dates import API, SameDayDateFixture
from tests.test_delivery_split_word_docket import COMMIT, PREVIEW
from tests.test_manual_dispatch_delivery_docket_import import DOCX_CONTENT_TYPE, _docx_bytes


EXPECTED = (
    ("4507-NISSAN 5 PALLETS.docx", "4507", "187867", "L41570", "09:00", 5, "508796", (
        ("PMPANEL", "WHITE SINGLET 10KG", 225, 2250),
    )),
    ("4508-NISSAN 20 PALLETS.docx", "4508", "187877", "L41322", "10:00", 20, "508824", (
        ("PMPANEL", "WHITE SINGLET 10KG", 225, 2250),
        ("PMRAGS", "WORKSHOP/SINGLET 10KG", 675, 6750),
    )),
)
DELIVERY_DATE = "2026-12-04"


def original_columnar_dockets():
    folder = os.environ.get("MANUAL_DISPATCH_TEST_NISSAN_DOC_DIR")
    if not folder:
        raise unittest.SkipTest("Set MANUAL_DISPATCH_TEST_NISSAN_DOC_DIR to run the Nissan originals regression")
    paths = [Path(folder) / expected[0] for expected in EXPECTED]
    if not all(path.is_file() for path in paths):
        raise AssertionError("Both original Nissan DOCX files are required")
    return paths


def columnar_fixture(*, appointment="FRIDAY 4.12.26 @ 9AM", repeated="FRIDAY 04.12.2026 @ 9.00AM",
                     products=None, weight="12,340", po_row="V-44\t123456\t  PO-123\t03/12/2026",
                     address=None):
    return _docx_bytes([
        "DELIVERY DOCKET NO:\t\tDATE OF DELIVERY", f"9801 / 190024\t\t{appointment}",
        "SHIP TO:\t\tINVOICE TO:",
        *(address or ["Synthetic receiving centre\tSynthetic billing department", "\tAccounts only",
                      "42 Synthetic Road\tLOCKED BAG 1234", "DANDENONG SOUTH  VIC 3175\tHALLAM VIC 3803"]),
        "VENDOR CODE\tACCT NO#\tPURCHASE ORDER#\tORDER DATE:", po_row,
        "PART NO#\tCUSTOMER PART #\tDESCRIPTION\tORDER QTY\tSHIP QTY",
        *(products if products is not None else [
            "SKU10 \t SAME-REF       WHITE CLOTH / SINGLET 10KG BAGS\t1,400      1,234\t",
        ]),
        "PENDING STOCK:", "SKU10\tSAME-REF\tDO NOT DISPATCH 10KG\t166\t166",
        "COMMENTS: First note", "Additional delivery note", "Ship via: Synthetic supplier",
        f"Approx Weight {weight} KGS", "Number of Pallets:", f"7 PALLETS {repeated}",
        "SHIPTIFY ID# 998821", "Driver Signature:", "Supplier footer without customer data",
    ])


class ColumnarWordParserTest(unittest.TestCase):
    def parse(self, **kwargs):
        return parse_delivery_docket_docx_bytes(columnar_fixture(**kwargs), "unbranded-layout.docx", date(2026, 12, 3))

    def test_mixed_columns_billing_pending_and_shipped_quantity(self):
        row = self.parse()
        self.assertTrue(row.importable and row.selected)
        self.assertEqual(("9801", "190024", "PO-123"), (row.docket_number, row.invoice_number, row.order_no))
        self.assertEqual(("Synthetic receiving centre", "42 Synthetic Road", "DANDENONG SOUTH", "VIC", "3175"),
                         (row.company_name, row.delivery_address, row.suburb, row.delivery_state, row.postcode))
        self.assertEqual((DELIVERY_DATE, "09:00", None, None), (row.delivery_date, row.start_time, row.end_time, row.invoice_date))
        self.assertEqual((7, 0, 0), (row.pallet_quantity, row.loose_bags_quantity, row.carton_quantity))
        self.assertEqual([{"product_code": "SKU10", "product_name": "WHITE CLOTH / SINGLET 10KG BAGS",
                           "quantity": 12340, "unit": "KG", "package_quantity": 1234, "package_unit": "BAG10"}], row.product_lines)
        self.assertIn("SHIPTIFY ID: 998821", row.note)
        self.assertIn("First note\nAdditional delivery note", row.note)
        self.assertNotIn("Synthetic supplier", row.note)
        self.assertEqual([], row.warnings)

    def test_all_supported_date_and_clock_spellings(self):
        for date_text, time_text, expected in (
            ("4.12.26", "9AM", "09:00"), ("04.12.2026", "9.00AM", "09:00"),
            ("04/12/2026", "9:00AM", "09:00"), ("2026-12-04", "10AM", "10:00"),
            ("04/12/2026", "10.00AM", "10:00"),
        ):
            with self.subTest(date=date_text, time=time_text):
                row = self.parse(appointment=f"FRIDAY {date_text} @ {time_text}", repeated=f"@ {time_text}")
                self.assertEqual((DELIVERY_DATE, expected, True), (row.delivery_date, row.start_time, row.importable))

    def test_repeat_date_and_time_conflicts_never_choose_a_value(self):
        for repeated, field, warning in (
            ("5.12.26 @ 9AM", "delivery_date", "Conflicting delivery dates"),
            ("4.12.26 @ 10AM", "start_time", "Conflicting appointment times"),
        ):
            with self.subTest(repeated=repeated):
                row = self.parse(repeated=repeated)
                self.assertFalse(row.importable or row.selected)
                self.assertIsNone(getattr(row, field))
                self.assertTrue(any(warning in text for text in row.warnings))

    def test_blank_or_ambiguous_shipment_quantities_require_review(self):
        for shipped in ("", "10 / 20", "1.5", "1,23"):
            with self.subTest(shipped=shipped):
                row = self.parse(products=[f"SKU10\tREF\tRags 10KG\t1,500\t{shipped}"])
                self.assertEqual([], row.product_lines)
                self.assertFalse(row.importable)
                self.assertTrue(any("ambiguous SHIP QTY" in warning for warning in row.warnings))

    def test_unknown_packaging_and_weight_do_not_become_bags_or_kilos(self):
        row = self.parse(products=["SKU\tSKU\tKit 2 x 10KG\t50\t40", "SKU\tSKU\tUnknown packaging\t90\t60"])
        self.assertTrue(row.importable)
        self.assertEqual([(40, "UNIT", "UNIT"), (60, "UNIT", "UNIT")], [
            (p["quantity"], p["unit"], p["package_unit"]) for p in row.product_lines
        ])
        self.assertEqual((0, 0), (row.loose_bags_quantity, row.carton_quantity))

    def test_approximate_weight_warns_without_changing_product_totals(self):
        row = self.parse(weight="10,000")
        self.assertTrue(row.importable)
        self.assertEqual(12340, row.product_lines[0]["quantity"])
        self.assertTrue(any("differs from calculated shipped weight" in warning for warning in row.warnings))

    def test_missing_physical_locality_never_uses_billing_address(self):
        row = self.parse(address=["Receiving centre\tBilling department", "42 Synthetic Road\tLOCKED BAG 1234",
                                  "\tHALLAM VIC 3803"])
        self.assertFalse(row.importable)
        self.assertIsNone(row.suburb)
        self.assertIsNone(row.postcode)


class ColumnarWordImportTest(SameDayDateFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        os.environ["MANUAL_DISPATCH_TEST_BUSINESS_DATE"] = "2026-12-03"

    def upload(self, files):
        response = self.client.post(PREVIEW, files=[("files", (name, payload, DOCX_CONTENT_TYPE)) for name, payload in files])
        self.assertEqual(200, response.status_code, response.text)
        return response.json()["rows"]

    def confirm(self, rows):
        response = self.client.post(COMMIT, json={"rows": rows})
        self.assertEqual(200, response.status_code, response.text)
        return response.json()

    def test_original_documents_keep_separate_appointments_loads_and_run_sheets(self):
        files = [(path.name, path.read_bytes()) for path in original_columnar_dockets()]
        rows = self.upload(files)
        for row, (_, docket, invoice, po, start, pallets, shiptify, products) in zip(rows, EXPECTED, strict=True):
            self.assertEqual((docket, invoice, po, DELIVERY_DATE, start, None, None), tuple(row[field] for field in (
                "docket_number", "invoice_number", "order_no", "delivery_date", "start_time", "end_time", "invoice_date",
            )))
            self.assertEqual(("NISSAN NATIONAL PARTS DISTRIBUTION CENTRE", "24 ARCHER RD", "TRUGANINA", "VIC", "3029"),
                             tuple(row[field] for field in ("company_name", "delivery_address", "suburb", "delivery_state", "postcode")))
            self.assertEqual((pallets, 0, 0), tuple(row[field] for field in ("pallet_quantity", "loose_bags_quantity", "carton_quantity")))
            self.assertEqual(list(products), [tuple(line[field] for field in ("product_code", "product_name", "package_quantity", "quantity"))
                                               for line in row["product_lines"]])
            self.assertEqual({("KG", "UNIT")}, {(line["unit"], line["package_unit"]) for line in row["product_lines"]})
            self.assertIn(f"SHIPTIFY ID: {shiptify}", row["note"])
            self.assertIn("DELIVERY DOCKET ONLY TO ACCOMPANY GOODS", row["note"])
            self.assertEqual((True, [], None), (row["selected"], row["warnings"], row["split_delivery_proof"]))

        result = self.confirm(rows)
        self.assertEqual((2, 0), (result["imported_count"], result["skipped_count"]))
        self.assertEqual(2, len({o["order_id"] for o in result["created_orders"]}))
        driver = self.service.create_delivery_driver(CreateDriverRequest(name="Columnar Docket QA"))
        for trip, order, row in zip(("trip1", "trip2"), result["created_orders"], rows, strict=True):
            refreshed = self.refreshed(order["order_id"])
            for field in ("delivery_date", "start_time", "pallet_quantity", "product_lines", "invoice_number", "order_no", "note"):
                self.assertEqual(row[field], refreshed[field], field)
            self.service.assign_delivery_workspace_order(DeliveryWorkspaceAssignOrderRequest(
                order_id=order["order_id"], driver_id=driver.driver_id, trip_no=trip,
            ))
        summary = self.client.get(API + "/delivery/trip-summary", params={"delivery_date": DELIVERY_DATE})
        self.assertEqual(200, summary.status_code, summary.text)
        self.assertEqual({order["order_id"] for order in result["created_orders"]}, {order["order_id"] for order in summary.json()["orders"]})
        for trip, order in zip(("trip1", "trip2"), result["created_orders"], strict=True):
            sheet = self.service.create_generated_delivery_run_sheet(GenerateDeliveryRunSheetRequest(
                delivery_date=DELIVERY_DATE, driver_id=driver.driver_id, trip_no=trip,
            ))
            frozen, = sheet.trips[0].orders
            self.assertEqual((order["order_id"], order["pallet_quantity"], order["note"]),
                             (frozen.order_id_snapshot, frozen.pallet_quantity_snapshot, frozen.note_snapshot))
            self.assertEqual(order["product_lines"], [asdict(line) for line in frozen.product_lines_snapshot])
        self.assertTrue(all(row["is_duplicate"] for row in self.upload(files)))
        self.assertEqual(0, self.confirm(rows[:1])["imported_count"])
        self.assertEqual(0, self.confirm(rows)["imported_count"])
        self.assertEqual(2, len(self.repository.list_orders()))

    def test_source_review_remains_blocked_if_confirm_marks_it_selected(self):
        row, = self.upload([("synthetic.docx", columnar_fixture(repeated="4.12.26 @ 10AM"))])
        outcome = self.confirm([{**row, "selected": True, "importable": True, "start_time": "09:00"}])
        self.assertEqual(0, outcome["imported_count"])
        self.assertIn("Conflicting appointment times", outcome["skipped_rows"][0]["reason"])

    def test_conflicting_attaché_import_and_renamed_docket_are_blocked(self):
        payload = carton_payload()
        payload.update(invoice_number="190024", invoice_date="2026-12-03")
        self.bridge.lookup_invoice.return_value = payload
        peek = self.client.post(API + "/delivery/orders/import-attache-direct-preview", json={"invoice_number": "190024"})
        self.assertEqual(200, peek.status_code, peek.text)
        files = [("new-template.docx", columnar_fixture())]
        stale = self.upload(files)
        attache = self.client.post(API + "/delivery/orders/import-attache-pdf-commit", json=peek.json())
        self.assertEqual(200, attache.status_code, attache.text)
        self.assertEqual(1, attache.json()["imported_count"])
        self.assertEqual(0, self.confirm(stale)["imported_count"])
        row, = self.upload([("renamed.docx", files[0][1])])
        self.assertTrue(row["is_duplicate"])
        self.assertEqual(1, len(self.repository.find_orders_by_invoice_number("190024")))
