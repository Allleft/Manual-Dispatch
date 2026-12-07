from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from io import BytesIO
import json
import os
from threading import Barrier
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from backend.repositories.in_memory_manual_dispatch_repository import InMemoryManualDispatchRepository
from backend.repositories.sqlite_manual_dispatch_repository import SQLiteManualDispatchRepository
from backend.schemas import (
    CreateDriverRequest, OpShopAdvancePlanningRequest, OpShopPickupSchedule, UpdateOpShopPickupTaskRequest,
)
from backend.services.manual_dispatch.opshop_pickup_service import OpShopPickupService
from tests.test_delivery_same_day_dates import API, SameDayDateFixture
from tests import test_opshop_pickup_generation as generation_fixtures
from tools.check_logbook_integrity import check_logbook_integrity


TODAY = "2026-12-24"
MONDAY = "2026-12-28"
PLANNING = API + "/opshop/advance-planning"
COLLECTIONS = API + "/opshop/pickup-collections"


def add_schedule(repository, schedule_id="MON", weekday="MONDAY", frequency="Weekly", *,
                 location_id=None, driver_id=None, run_type="REGULAR", category="NORMAL", active=True):
    location_id = location_id or f"SHOP-{schedule_id}"
    location = generation_fixtures.RegularOpShopPickupGenerationTest._location()
    repository.upsert_opshop_location(replace(location, opshop_id=location_id, name=f"Planning shop {location_id}"))
    repository.upsert_opshop_pickup_schedule(OpShopPickupSchedule(
        schedule_id=schedule_id, opshop_id=location_id, run_day=weekday, run_type=run_type,
        pickup_frequency=frequency, fortnight_group="A", time_window=None,
        call_before_arrival=False, call_timing=None, default_driver_id=driver_id,
        default_driver_alias=None, default_driver_name_snapshot=None,
        status="Active", active_flag=active, review_required=False, review_reason=None,
        pickup_category=category, created_at="2026-01-01T00:00:00+00:00", updated_at="2026-01-01T00:00:00+00:00",
    ))


class OpShopAdvancePlanningTest(SameDayDateFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        os.environ["MANUAL_DISPATCH_TEST_BUSINESS_DATE"] = TODAY

    def generate(self, start=MONDAY, end=MONDAY):
        response = self.client.post(PLANNING, json={"start_date": start, "end_date": end})
        self.assertEqual(200, response.status_code, response.text)
        return response.json()

    def planning_board(self, start=MONDAY, end=MONDAY):
        response = self.client.get(PLANNING, params={"dispatch_date": TODAY, "start_date": start, "end_date": end})
        self.assertEqual(200, response.status_code, response.text)
        return response.json()["board"]

    def test_target_date_visibility_assignment_collection_export_and_history(self):
        add_schedule(self.repository)
        add_schedule(self.repository, "THU", "THURSDAY")
        driver = self.service.create_delivery_driver(CreateDriverRequest(name="Planning QA Driver"))
        standard = self.client.get(API + "/opshop/board", params={"dispatch_date": TODAY}).json()
        self.assertEqual(["2026-12-21", TODAY], sorted(row["pickup_date"] for row in standard["opshop_pickups"]))
        self.assertEqual([], self.planning_board()["opshop_pickups"])
        result = self.generate()
        self.assertEqual((1, 1, 0), (result["occurrences_due"], result["tasks_created"], result["tasks_existing"]))
        board = self.planning_board()
        pickup, = board["opshop_pickups"]
        self.assertEqual((TODAY, MONDAY), (board["dispatch_date"], pickup["pickup_date"]))
        task_id = pickup["pickup_task_id"]
        restarted_repo = SQLiteManualDispatchRepository(self.db_path)
        self.assertEqual(MONDAY, restarted_repo.get_opshop_pickup_task(task_id).pickup_date)
        self.assertEqual(3, len(restarted_repo.list_opshop_pickup_tasks()))
        repeated = self.generate()
        self.assertEqual((0, 1), (repeated["tasks_created"], repeated["tasks_existing"]))
        self.assertNotIn("PROTECTED_EXISTING_OCCURRENCES", repeated["warnings"])

        assigned = self.client.post(API + "/opshop/pickups/assignments/apply", json={
            "dispatch_date": TODAY, "assignments": [{"pickup_task_id": task_id, "driver_id": driver.driver_id}],
        })
        self.assertEqual(200, assigned.status_code, assigned.text)
        trip = self.client.get(API + "/opshop/trip-summary", params={"pickup_date": MONDAY})
        self.assertEqual(200, trip.status_code, trip.text)
        self.assertEqual([task_id], [row["pickup_task_id"] for row in trip.json()["opshop_pickups"]])
        request = {"dispatch_date": TODAY, "pickup_date": MONDAY, "driver_id": driver.driver_id}
        with patch("backend.services.manual_dispatch.opshop_pickup_collection_service._timestamp", return_value="2026-12-24T02:05:00+00:00"):
            response = self.client.post(COLLECTIONS + "/generated", json=request)
            self.assertEqual(200, response.status_code, response.text)
            sheet = response.json()
            self.assertEqual((TODAY, MONDAY, "2026-12-24T02:05:00+00:00"),
                             (sheet["dispatch_date"], sheet["pickup_date"], sheet["generated_at"]))
            self.assertEqual(409, self.client.post(COLLECTIONS + "/generated", json={**request, "dispatch_date": MONDAY}).status_code)
            self.assertTrue(self.planning_board()["opshop_pickups"][0]["assigned_to_locked"])
            self.assertEqual(1, self.generate()["warnings"]["PROTECTED_EXISTING_OCCURRENCES"])
            url = COLLECTIONS + "/" + sheet["collection_id"]
            excel = self.client.get(url + "/export-excel")
            self.assertEqual(200, excel.status_code)
            workbook = load_workbook(BytesIO(excel.content))
            values = [str(value) for row in workbook.active.values for value in row if value is not None]
            self.assertTrue(any("28/12/2026" in value or MONDAY in value for value in values), values[:20])
            workbook.close()
            saved = self.client.post(url + "/save", json={})
            self.assertEqual(200, saved.status_code, saved.text)
        history = self.client.get(COLLECTIONS, params={"pickup_date": MONDAY, "status": "SAVED"}).json()
        saved_sheet, = history
        self.assertEqual(sheet["collection_id"], saved_sheet["collection_id"])
        self.assertEqual([], self.planning_board()["opshop_pickups"])
        repeated = self.generate()
        self.assertEqual((0, 1), (repeated["tasks_created"], repeated["tasks_existing"]))
        self.assertEqual(1, repeated["warnings"]["PROTECTED_EXISTING_OCCURRENCES"])
        self.assertEqual(saved_sheet, self.client.get(COLLECTIONS, params={"pickup_date": MONDAY, "status": "SAVED"}).json()[0])

        os.environ["MANUAL_DISPATCH_TEST_BUSINESS_DATE"] = "2027-01-05"
        self.repository.upsert_opshop_pickup_task(replace(restarted_repo.get_opshop_pickup_task(task_id), status="ASSIGNED"))
        self.assertEqual({}, self.repository.list_saved_opshop_pickup_dates_by_opshop_ids({"SHOP-MON"}, "2027-01-06"))

    def test_cross_year_recurrence_matches_standard_generation(self):
        os.environ["MANUAL_DISPATCH_TEST_BUSINESS_DATE"] = "2026-12-23"
        shadow = InMemoryManualDispatchRepository()
        for repository in (self.repository, shadow):
            add_schedule(repository)
            add_schedule(repository, "TWICE-MON", "MONDAY", "Twice weekly (Monday & Thursday)", location_id="TWICE")
            add_schedule(repository, "TWICE-THU", "THURSDAY", "Twice weekly (Monday & Thursday)", location_id="TWICE")
            add_schedule(repository, "FORT", "FRIDAY", "Fortnight")
            add_schedule(repository, "MONTH", "THURSDAY", "Monthly (1st Thursday)")
            add_schedule(repository, "BAD", "MONDAY", "Unstructured frequency")
            add_schedule(repository, "INACTIVE", active=False)
            add_schedule(repository, "ONCALL", run_type="ON_CALL")
            add_schedule(repository, "COUNTRY", run_type="ON_CALL", category="COUNTRYSIDE")
        response = self.generate(MONDAY, "2027-01-08")
        standard = OpShopPickupService(shadow)
        for monday in (MONDAY, "2027-01-04"):
            standard.ensure_regular_opshop_pickup_tasks_for_week(monday)
        expected = {(task.schedule_id, task.pickup_date) for task in shadow.list_opshop_pickup_tasks()}
        actual = {(task.schedule_id, task.pickup_date) for task in self.repository.list_opshop_pickup_tasks()}
        self.assertEqual(expected, actual)
        self.assertEqual(len(expected), response["tasks_created"])
        self.assertEqual(1, response["warnings"]["UNKNOWN_PICKUP_FREQUENCY"])
        self.assertEqual({"2027-01-07"}, {day for schedule, day in actual if schedule == "MONTH"})
        self.assertIn(("FORT", "2027-01-01"), actual)

    def test_repeat_overlap_and_defaults_preserve_existing_rows(self):
        driver = self.service.create_delivery_driver(CreateDriverRequest(name="Planning default driver"))
        add_schedule(self.repository, driver_id=driver.driver_id)
        add_schedule(self.repository, "TUE", "TUESDAY", driver_id="MISSING-DRIVER")
        add_schedule(self.repository, "THU", "THURSDAY")
        first = self.generate(MONDAY, "2026-12-30")
        self.assertEqual((2, 1), (first["tasks_created"], first["tasks_assigned"]))
        monday = self.repository.find_opshop_pickup_task_by_schedule_and_date("MON", MONDAY)
        tuesday = self.repository.find_opshop_pickup_task_by_schedule_and_date("TUE", "2026-12-29")
        self.repository.upsert_opshop_pickup_task(replace(tuesday, status="COMPLETED", notes="QA unchanged"))
        second = self.generate("2026-12-29", "2027-01-01")
        self.assertEqual((1, 1, 0), (second["tasks_created"], second["tasks_existing"], second["tasks_assigned"]))
        self.assertEqual(monday, self.repository.get_opshop_pickup_task(monday.pickup_task_id))
        self.assertEqual("QA unchanged", self.repository.get_opshop_pickup_task(tuesday.pickup_task_id).notes)
        os.environ["MANUAL_DISPATCH_TEST_BUSINESS_DATE"] = "2026-12-25"
        self.service.get_opshop_workspace_board("2026-12-25")
        os.environ["MANUAL_DISPATCH_TEST_BUSINESS_DATE"] = MONDAY
        self.service.get_opshop_workspace_board(MONDAY)
        self.assertEqual(monday, self.repository.get_opshop_pickup_task(monday.pickup_task_id))
        self.assertEqual(3, len(self.repository.list_opshop_pickup_tasks()))

    def test_rescheduled_and_cancelled_occurrence_is_preserved_in_both_repositories(self):
        for repository in (self.repository, InMemoryManualDispatchRepository()):
            with self.subTest(repository=type(repository).__name__):
                add_schedule(repository)
                service = OpShopPickupService(repository)
                request = OpShopAdvancePlanningRequest(start_date=MONDAY, end_date=MONDAY)
                first = service.generate_advance_regular_pickups(request).created_tasks[0]
                moved = service.update_opshop_pickup_task(first.pickup_task_id, UpdateOpShopPickupTaskRequest(
                    pickup_date="2026-12-29", notes="QA manual move",
                ))
                result = service.generate_advance_regular_pickups(request)
                self.assertEqual((0, 1), (result.tasks_created, result.tasks_existing))
                self.assertEqual(1, result.warnings["RESCHEDULED_OCCURRENCE_PRESERVED"])
                self.assertEqual(moved, repository.get_opshop_pickup_task(first.pickup_task_id))
                service.delete_opshop_pickup_task(first.pickup_task_id)
                self.assertEqual(0, service.ensure_regular_opshop_pickup_tasks_for_week(MONDAY).tasks_created)
                self.assertEqual("CANCELLED", repository.get_opshop_pickup_task(first.pickup_task_id).status)

    def test_concurrent_requests_for_same_pickup_use_one_task_and_assignment(self):
        driver = self.service.create_delivery_driver(CreateDriverRequest(name="Concurrent default"))
        add_schedule(self.repository, driver_id=driver.driver_id)
        barrier = Barrier(2)

        def generate(end_date):
            barrier.wait(timeout=10)
            active_repo = SQLiteManualDispatchRepository(self.db_path)
            return OpShopPickupService(active_repo).generate_advance_regular_pickups(
                OpShopAdvancePlanningRequest(start_date=MONDAY, end_date=end_date),
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(generate, end_date) for end_date in (MONDAY, "2026-12-29")]
            results = [job.result(timeout=30) for job in jobs]
        self.assertEqual([0, 1], sorted(result.tasks_created for result in results))
        self.assertEqual([0, 1], sorted(result.tasks_existing for result in results))
        self.assertEqual(1, len(self.repository.list_opshop_pickup_tasks()))
        self.assertEqual(1, len(self.repository.list_assignments_for_task("OPSHOP_PICKUP", next(
            task.pickup_task_id for task in self.repository.list_opshop_pickup_tasks()
        ))))

    def test_rollback_preserves_no_partial_tasks_or_assignments(self):
        driver = self.service.create_delivery_driver(CreateDriverRequest(name="Rollback default"))
        for repository in (self.repository, InMemoryManualDispatchRepository()):
            with self.subTest(repository=type(repository).__name__):
                fixture_driver = driver if repository is self.repository else repository.create_driver(
                    replace(driver, driver_id="ROLLBACK-QA")
                )
                add_schedule(repository, driver_id=fixture_driver.driver_id)
                add_schedule(repository, "TUE", "TUESDAY")
                original = repository.insert_opshop_pickup_task
                inserted_ids = []

                def insert(task):
                    if task.schedule_id == "TUE":
                        raise RuntimeError("deliberate isolated write failure")
                    inserted_ids.append(task.pickup_task_id)
                    return original(task)

                with patch.object(repository, "insert_opshop_pickup_task", side_effect=insert):
                    with self.assertRaisesRegex(RuntimeError, "deliberate isolated"):
                        OpShopPickupService(repository).generate_advance_regular_pickups(
                            OpShopAdvancePlanningRequest(start_date=MONDAY, end_date="2026-12-29"),
                        )
                self.assertEqual([], repository.list_opshop_pickup_tasks())
                task_id, = inserted_ids
                self.assertEqual([], repository.list_assignments_for_task("OPSHOP_PICKUP", task_id))

    def test_date_validation_auth_and_logbook(self):
        with TestClient(self.client.app) as unauthorized:
            self.assertEqual(401, unauthorized.get(PLANNING, params={"dispatch_date": TODAY}).status_code)
            self.assertEqual(401, unauthorized.post(PLANNING, json={"start_date": MONDAY, "end_date": MONDAY}).status_code)
        bounds = self.client.get(PLANNING, params={"dispatch_date": TODAY}).json()
        self.assertEqual({"business_date": TODAY, "latest_date": "2027-01-23"}, bounds)
        self.assertEqual(400, self.client.get(PLANNING, params={
            "dispatch_date": TODAY, "start_date": TODAY, "end_date": "2027-01-24",
        }).status_code)
        for payload in (
            {}, {"start_date": "2026-02-30", "end_date": MONDAY},
            {"start_date": MONDAY, "end_date": TODAY}, {"start_date": "2026-12-23", "end_date": TODAY},
            {"start_date": TODAY, "end_date": "2027-01-24"}, {"start_date": 20261224, "end_date": TODAY},
            {"start_date": "20261224", "end_date": TODAY},
        ):
            with self.subTest(payload=payload):
                self.assertIn(self.client.post(PLANNING, json=payload).status_code, (400, 422))
        self.assertEqual(0, self.generate("2027-01-23", "2027-01-23")["occurrences_due"])
        add_schedule(self.repository)
        self.assertEqual(1, self.generate()["tasks_created"])
        records = [json.loads(line) for file in (self.root / "logbook").glob("*.txt")
                   for line in file.read_text(encoding="utf8").splitlines()]
        events = [row for row in records if row["action"] == "OPSHOP_ADVANCE_PICKUPS_GENERATED"]
        self.assertTrue(any(row["result"] == "FAILED" for row in events))
        event = next(row for row in events if row["metadata"].get("tasks_created") == 1)
        self.assertEqual("Same-day QA", event["actor"])
        self.assertEqual((MONDAY, MONDAY), (event["metadata"]["start_date"], event["metadata"]["end_date"]))
        self.assertLess(abs((datetime.now(timezone.utc) - datetime.fromisoformat(event["time"])).total_seconds()), 60)
        self.assertTrue(check_logbook_integrity(self.root / "logbook").ok)
