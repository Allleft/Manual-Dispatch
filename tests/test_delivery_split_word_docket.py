import os
from pathlib import Path
import unittest

from backend.repositories.sqlite_manual_dispatch_repository import SQLiteManualDispatchRepository
from backend.schemas import CreateDriverRequest, DeliveryWorkspaceAssignOrderRequest
from backend.services.manual_dispatch.legacy_word_text import OLE_SIGNATURE
from tests import test_delivery_same_day_dates as fixtures
from tests.test_manual_dispatch_delivery_docket_import import DOCX_CONTENT_TYPE, _docx_bytes


PREVIEW = fixtures.API + "/delivery/orders/import-delivery-docket-docx-preview"
COMMIT = fixtures.API + "/delivery/orders/import-delivery-docket-docx-commit"
EXPECTED = (
    ("4496-1", "2026-11-23", 72, 2, None),
    ("4496-2", "2026-11-24", 1008, 28, "08:00"),
    ("4496-3", "2026-12-02", 1008, 28, "08:00"),
)


def original_dockets():
    folder = os.environ.get("MANUAL_DISPATCH_TEST_PACCAR_DOC_DIR")
    if not folder:
        raise unittest.SkipTest("Set MANUAL_DISPATCH_TEST_PACCAR_DOC_DIR to run the original Word docket regression")
    root = Path(folder)
    paths = []
    for docket, *_ in EXPECTED:
        matches = list(root.glob(f"{docket}-*PACCAR BAYSWATER*.doc"))
        if len(matches) != 1:
            raise AssertionError(f"Expected exactly one original DOC for {docket}")
        paths.append(matches[0])
    return paths


class DeliverySplitWordDocketTest(fixtures.SameDayDateFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        os.environ["MANUAL_DISPATCH_TEST_BUSINESS_DATE"] = "2026-11-20"

    def preview_files(self, files):
        response = self.client.post(PREVIEW, files=[("files", file) for file in files])
        self.assertEqual(200, response.status_code, response.text)
        return response.json()["rows"]

    def confirm(self, rows):
        response = self.client.post(COMMIT, json={"rows": rows})
        self.assertEqual(200, response.status_code, response.text)
        return response.json()

    def test_all_three_originals_preview_confirm_reload_trip_summary_and_reimport(self):
        files = [(path.name, path.read_bytes(), "application/msword") for path in original_dockets()]
        rows = self.preview_files(files)
        self.assertEqual(3, len({row["row_id"] for row in rows}))
        for row, (docket, date, units, pallets, start) in zip(rows, EXPECTED, strict=True):
            self.assertEqual((docket, "187705", date, start, pallets, 0, None), tuple(
                row[field] for field in ("docket_number", "invoice_number", "delivery_date", "start_time",
                                         "pallet_quantity", "loose_bags_quantity", "order_no")))
            self.assertEqual(("PACCAR PARTS", "20 CANTERBURY RD", "BAYSWATER NORTH", "VIC", "3153"), tuple(
                row[field] for field in ("company_name", "delivery_address", "suburb", "delivery_state", "postcode")))
            self.assertIn("ENTER VIA GATE 6", row["note"])
            self.assertEqual(docket == "4496-3", "Final delivery - all stock from order has been delivered." in row["note"])
            self.assertEqual([{"product_code": "TRPTSH1RTAUS-10", "product_name": "CLEANING RAGS-COLOUR T-SHIRT 10KG",
                               "quantity": units * 10, "unit": "KG", "package_quantity": units,
                               "package_unit": "UNIT"}], row["product_lines"])
            self.assertTrue(row["importable"] and row["selected"] and row["split_delivery_proof"])
        # A retry using the original preview must also be rejected, even if
        # the client has not refreshed the duplicate flag.
        first = self.confirm(rows[:1])
        self.assertEqual(1, first["imported_count"], first)
        partial = self.preview_files(files)
        self.assertEqual([True, False, False], [row["is_duplicate"] for row in partial])
        result = self.confirm(rows)
        self.assertEqual((2, 1), (result["imported_count"], result["skipped_count"]))
        orders = first["created_orders"] + result["created_orders"]
        self.assertEqual(3, len({order["order_id"] for order in orders}))
        driver = self.service.create_delivery_driver(CreateDriverRequest(name="Synthetic split docket driver"))
        for order, (_, date, units, pallets, start) in zip(orders, EXPECTED, strict=True):
            reloaded = self.refreshed(order["order_id"])
            self.assertEqual((date, pallets, start, units), (reloaded["delivery_date"], reloaded["pallet_quantity"],
                reloaded["start_time"], reloaded["product_lines"][0]["package_quantity"]))
            self.service.assign_delivery_workspace_order(DeliveryWorkspaceAssignOrderRequest(
                order_id=order["order_id"], driver_id=driver.driver_id, trip_no="trip1"))
        for order, (_, date, _, _, _) in zip(orders, EXPECTED, strict=True):
            response = self.client.get(fixtures.API + "/delivery/trip-summary", params={"delivery_date": date})
            self.assertEqual(200, response.status_code, response.text)
            self.assertEqual([order["order_id"]], [item["order_id"] for item in response.json()["orders"]])
        renamed = [(f"renamed-{index}.doc", data, "application/octet-stream") for index, (_, data, _) in enumerate(files)]
        self.assertTrue(all(row["is_duplicate"] for row in self.preview_files(renamed)))
        self.assertEqual(0, self.confirm(rows)["imported_count"])
        self.assertEqual(3, len(SQLiteManualDispatchRepository(self.db_path).find_orders_by_invoice_number("187705")))
        ordinary = {**rows[0], "split_delivery_proof": None, "docket_number": "ordinary-docket"}
        self.assertEqual(0, self.confirm([ordinary])["imported_count"])
        response = self.client.post(fixtures.API + "/delivery/orders/import-attache-pdf-commit", json={"rows": [ordinary]})
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual(0, response.json()["imported_count"])

    def test_all_three_originals_confirm_in_one_batch_and_check_identity_conflicts(self):
        files = [(path.name, path.read_bytes(), "application/msword") for path in original_dockets()]
        rows = self.preview_files(files)
        for field, value in (("docket_number", "4496-4"), ("invoice_number", "187706"), ("split_delivery_proof", "invalid")):
            result = self.confirm([{**rows[0], field: value}])
            self.assertEqual(0, result["imported_count"])
            self.assertIn("identity could not be verified", result["skipped_rows"][0]["reason"])
        duplicate_upload = self.preview_files([files[0], files[0]])
        self.assertEqual([False, True], [row["is_duplicate"] for row in duplicate_upload])
        self.assertNotEqual(duplicate_upload[0]["row_id"], duplicate_upload[1]["row_id"])
        outcome = self.confirm(rows)
        self.assertEqual((3, 0), (outcome["imported_count"], outcome["skipped_count"]))
        self.service.cancel_delivery_order(outcome["created_orders"][0]["order_id"])
        self.assertEqual(0, self.confirm(rows)["imported_count"])

    def test_existing_ordinary_order_blocks_split_override(self):
        response = self.client.post(fixtures.API + "/delivery/orders", json={
            "invoice_number": "187705", "suburb": "BAYSWATER NORTH", "delivery_date": "2026-11-23",
        })
        self.assertEqual(200, response.status_code, response.text)
        path = original_dockets()[0]
        row, = self.preview_files([(path.name, path.read_bytes(), "application/msword")])
        self.assertTrue(row["is_duplicate"])
        self.assertEqual(0, self.confirm([{**row, "is_duplicate": False, "selected": True}])["imported_count"])

    def test_invalid_signatures_and_corrupt_word_files_are_rejected(self):
        cases = (
            ("fake.doc", b"ordinary text", "application/msword"),
            ("corrupt.doc", OLE_SIGNATURE + bytes(512), "application/msword"),
            ("renamed.doc", _docx_bytes(["Synthetic document"]), "application/msword"),
            ("renamed.docx", OLE_SIGNATURE + bytes(512), DOCX_CONTENT_TYPE),
            ("corrupt.docx", b"PK\x03\x04" + bytes(512), DOCX_CONTENT_TYPE),
            ("wrong.doc", b"ordinary text", "application/pdf"),
        )
        for upload in cases:
            with self.subTest(filename=upload[0]):
                response = self.client.post(PREVIEW, files={"files": upload})
                self.assertEqual(400, response.status_code, response.text)
        self.assertEqual([], self.repository.list_orders())

    def test_split_docx_requires_consistent_sequence_and_destination(self):
        def upload(part, *, label=None, container="TEST01", code="QA-10"):
            lines = [
                "DELIVERY DOCKET NO: DATE OF DELIVERY",
                f"9001-{part}/ 190001 DELIVERY MONDAY 23/11/26 DELIVERY {label or part} OF 3",
                "SHIP TO:", "SYNTHETIC CUSTOMER", "NEW ADDRESS:", "ENTER VIA GATE 2",
                "10 TEST RD", "HALLAM VIC 3803", f"CONTAINER# {container}",
                "PART NUMBER QTTY SUPPLIED", f"PART# {code} 72 UNITS",
                "DESCRIPTION: CLEANING RAGS 10KG 2 PALLETS",
            ]
            return "synthetic.docx", _docx_bytes(lines), DOCX_CONTENT_TYPE

        self.assertEqual(400, self.client.post(PREVIEW, files={"files": upload(1, label=2)}).status_code)
        first, = self.preview_files([upload(1)])
        self.assertEqual(1, self.confirm([first])["imported_count"])
        conflict, = self.preview_files([upload(2, container="OTHER02")])
        self.assertTrue(conflict["is_duplicate"])
        second, = self.preview_files([upload(2, code="QA-42")])
        self.assertFalse(second["is_duplicate"])
        self.assertEqual((72, "UNIT"), (second["product_lines"][0]["quantity"], second["product_lines"][0]["unit"]))
        self.assertEqual(1, self.confirm([second])["imported_count"])
