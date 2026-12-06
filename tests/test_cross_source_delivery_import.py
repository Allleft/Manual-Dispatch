from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import unittest

from backend.schemas import (
    CloseDeliveryRunSheetRequest, CloseDeliveryRunSheetRowRequest, CreateDriverRequest,
    DeliveryWorkspaceAssignOrderRequest, GenerateDeliveryRunSheetRequest, OperatorAccountIdentity,
    SaveGeneratedWorkspaceSnapshotRequest,
)
from tests.test_attache_carton_packaging import carton_payload, carton_pdf_bytes
from tests.test_delivery_same_day_dates import API, TODAY, SameDayDateFixture
from tests.test_delivery_split_word_docket import COMMIT, EXPECTED, PREVIEW, original_dockets


INVOICE = "187705"
ATTACHE_SOURCES = ("pdf", "direct", "current-future")
ORDERS = API + "/delivery/orders"


class CrossSourceDeliveryImportTest(SameDayDateFixture, unittest.TestCase):
    def _docket_preview(self, count=3):
        files = [("files", (path.name, path.read_bytes(), "application/msword"))
                 for path in original_dockets()[:count]]
        return self._post(PREVIEW, files=files)["rows"]

    def _attache_preview(self, source, invoice=INVOICE):
        if source == "pdf":
            # Same-length substitution preserves the PDF stream and xref offsets.
            pdf = carton_pdf_bytes().replace(b"187321", invoice.encode("ascii"))
            return self._post(f"{ORDERS}/import-attache-pdf-preview", files={
                "files": ("fixture.pdf", pdf, "application/pdf"),
            })["rows"][0]
        payload = carton_payload()
        payload.update(invoice_number=invoice, invoice_date=TODAY,
                       terms_description="30 DAYS", outstanding_balance=0)
        self.bridge.lookup_invoice.return_value = payload
        self.bridge.lookup_invoices_from_date.return_value = [payload]
        kwargs = {"json": {"invoice_number": invoice}} if source == "direct" else {}
        return self._post(f"{ORDERS}/import-attache-{source}-preview", **kwargs)["rows"][0]

    def _attache_commit(self, source, *rows):
        body = {"rows": rows}
        if source == "current-future":
            body["from_date"] = TODAY
        endpoint = "current-future" if source == "current-future" else "pdf"
        return self._post(f"{ORDERS}/import-attache-{endpoint}-commit", json=body)

    def _confirm_dockets(self, rows):
        return self._post(COMMIT, json={"rows": rows})

    def _post(self, endpoint, **kwargs):
        response = self.client.post(endpoint, **kwargs)
        self.assertEqual(200, response.status_code, response.text)
        return response.json()

    def _assert_blocked_preview(self, row, existing_order):
        self.assertEqual((True, False, False), (row["is_duplicate"], row["importable"], row["selected"]))
        self._assert_conflict(" ".join(row["warnings"]), existing_order)

    def _assert_blocked_commit(self, outcome, count, existing_order):
        self.assertEqual((0, count), (outcome["imported_count"], outcome["skipped_count"]))
        for row in outcome["skipped_rows"]:
            self.assertTrue(row["duplicate_conflict"], row)
            self._assert_conflict(row["reason"], existing_order)

    def _assert_conflict(self, reason, existing_order):
        self.assertIn(f"Duplicate import blocked for invoice {INVOICE}", reason)
        self.assertIn(existing_order, reason)
        self.assertIn("Review the existing order", reason)

    def _assert_attache_first(self, source):
        stale_rows = self._docket_preview()
        invoice = self._attache_preview(source)
        order, = self._attache_commit(source, invoice)["created_orders"]
        for row in self._docket_preview():
            self._assert_blocked_preview(row, order["order_id"])
        self._assert_blocked_commit(self._confirm_dockets(stale_rows), 3, order["order_id"])
        stored, = self.repository.find_orders_by_invoice_number(INVOICE)
        self.assertEqual(order["order_id"], stored.order_id)

    def test_pdf_first_blocks_all_three_dockets(self):
        self._assert_attache_first("pdf")

    def test_direct_first_blocks_all_three_dockets(self):
        self._assert_attache_first("direct")

    def test_today_and_future_first_blocks_all_three_dockets(self):
        self._assert_attache_first("current-future")

    def test_dockets_first_blocks_all_attache_sources_and_retry(self):
        stale = {source: self._attache_preview(source) for source in ATTACHE_SOURCES}
        rows = self._docket_preview()
        outcome = self._confirm_dockets(rows)
        self.assertEqual(3, outcome["imported_count"])
        orders = outcome["created_orders"]
        for order, (_, date, units, pallets, start) in zip(orders, EXPECTED, strict=True):
            stored = self.repository.get_order(order["order_id"])
            self.assertEqual((date, units, pallets, start), (stored.delivery_date,
                stored.product_lines[0].package_quantity, stored.pallet_quantity, stored.start_time))
        before = self.repository.find_orders_by_invoice_number(INVOICE)
        for source in ATTACHE_SOURCES:
            with self.subTest(source=source):
                self._assert_blocked_preview(self._attache_preview(source), orders[0]["order_id"])
                self._assert_blocked_commit(self._attache_commit(source, stale[source]), 1, orders[0]["order_id"])
        retry = self._confirm_dockets(rows)
        self.assertEqual((0, 3), (retry["imported_count"], retry["skipped_count"]))
        self.assertEqual(before, self.repository.find_orders_by_invoice_number(INVOICE))

    def _race(self, left, right):
        start = Barrier(2)

        def confirm(callback):
            start.wait(timeout=10)
            return callback()["imported_count"]

        with ThreadPoolExecutor(max_workers=2) as executor:
            requests = [executor.submit(confirm, callback) for callback in (left, right)]
            return tuple(request.result(timeout=30) for request in requests)

    def test_concurrent_attache_and_dockets_allow_only_one_representation(self):
        rows = self._docket_preview()
        invoice = self._attache_preview("current-future")
        counts = self._race(lambda: self._attache_commit("current-future", invoice),
                            lambda: self._confirm_dockets(rows))
        self.assertIn(counts, ((1, 0), (0, 3)))
        self.assertEqual(sum(counts), len(self.repository.find_orders_by_invoice_number(INVOICE)))

    def test_concurrent_docket_retries_create_only_three_orders(self):
        rows = self._docket_preview()
        counts = self._race(lambda: self._confirm_dockets(rows), lambda: self._confirm_dockets(rows))
        self.assertEqual(3, sum(counts))
        self.assertEqual(3, len(self.repository.find_orders_by_invoice_number(INVOICE)))

    def test_concurrent_ordinary_attache_commit_and_unrelated_regular_invoice(self):
        first = self._attache_preview("direct", "187706")
        second = self._attache_preview("current-future", "187706")
        counts = self._race(lambda: self._attache_commit("direct", first),
                            lambda: self._attache_commit("current-future", second))
        self.assertEqual([0, 1], sorted(counts))
        other = self._attache_preview("pdf", "187707")
        result = self._attache_commit("pdf", other)
        self.assertEqual(1, result["imported_count"])
        self.assertEqual({"187706", "187707"}, {order.invoice_number for order in self.repository.list_orders()})

    def test_two_verified_members_and_ambiguous_identity(self):
        first, second = self._docket_preview(2)
        self.assertEqual(1, self._confirm_dockets([first])["imported_count"])
        for unverified in ({**second, "split_delivery_proof": None}, {**second, "docket_number": "4496-3"}):
            self.assertEqual(0, self._confirm_dockets([unverified])["imported_count"])
        self.assertEqual(1, self._confirm_dockets([second])["imported_count"])
        self.assertEqual(2, len(self.repository.find_orders_by_invoice_number(INVOICE)))

    def test_generated_saved_and_closed_run_sheet_state_is_preserved(self):
        attache = self._attache_preview("direct")
        order, = self._confirm_dockets(self._docket_preview(1))["created_orders"]
        order_id = order["order_id"]
        driver = self.service.create_delivery_driver(CreateDriverRequest(name="Import conflict driver"))
        self.service.assign_delivery_workspace_order(DeliveryWorkspaceAssignOrderRequest(
            order_id=order_id, driver_id=driver.driver_id, trip_no="trip1",
        ))
        sheet = self.service.create_generated_delivery_run_sheet(GenerateDeliveryRunSheetRequest(
            delivery_date=order["delivery_date"], driver_id=driver.driver_id, trip_no="trip1",
        ))
        sheet_id = sheet.run_sheet_id

        def snapshot():
            return (self.repository.get_delivery_run_sheet(sheet_id),
                    self.repository.find_orders_by_invoice_number(INVOICE),
                    self.repository.list_assignments_for_task("ORDER", order_id),
                    self.repository.get_delivery_run_sheet_reserving_order(order_id))

        def check_conflict(expected_status, expected_execution_status):
            before = snapshot()
            self.assertEqual((expected_status, expected_execution_status), (before[0].status, before[0].execution_status))
            self._assert_blocked_preview(self._attache_preview("direct"), order_id)
            self._assert_blocked_commit(self._attache_commit("direct", attache), 1, order_id)
            self.assertEqual(before, snapshot())

        check_conflict("GENERATED", "OPEN")
        operator = self.repository.get_operator_account_by_name("Same-day QA")
        sheet = self.service.save_generated_delivery_run_sheet(sheet_id, SaveGeneratedWorkspaceSnapshotRequest(
            saved_by_account_id=operator.account_id, saved_by_account_name=operator.account_name,
        ))
        check_conflict("SAVED", "OPEN")
        self.service.close_saved_delivery_run_sheet(sheet_id, CloseDeliveryRunSheetRequest(rows=[
            CloseDeliveryRunSheetRowRequest(run_sheet_row_id=sheet.trips[0].orders[0].row_id, outcome="DELIVERED"),
        ]), OperatorAccountIdentity(account_id=operator.account_id, account_name=operator.account_name))
        self.assertEqual("FINALIZED", self.repository.get_order(order_id).status)
        check_conflict("SAVED", "CLOSED")
