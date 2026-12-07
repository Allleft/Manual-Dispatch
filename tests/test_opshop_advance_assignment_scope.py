from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
import os
import sqlite3
from threading import Barrier
import unittest

from backend.repositories.in_memory_manual_dispatch_repository import InMemoryManualDispatchRepository
from backend.schemas import CreateDriverRequest, OpShopAdvancePlanningRequest, OpShopWorkspaceAssignmentBatchRequest
from backend.services.manual_dispatch.opshop_pickup_service import OpShopPickupService
from backend.services.manual_dispatch.opshop_workspace_board_service import OpShopWorkspaceBoardService
from backend.services.manual_dispatch.opshop_workspace_mutation_service import OpShopWorkspaceMutationService
from backend.services.manual_dispatch.validation import ManualDispatchValidator
from tests.test_delivery_same_day_dates import SameDayDateFixture
from tests.test_opshop_advance_planning import API, COLLECTIONS, MONDAY, PLANNING, TODAY, add_schedule


FRIDAY = "2026-12-25"
TUESDAY = "2026-12-29"
WEDNESDAY = "2026-12-30"
ASSIGNMENTS = API + "/opshop/pickups/assignments"


def pickup_state(repository):
    tasks = {task.pickup_task_id: task for task in repository.list_opshop_pickup_tasks()}
    assignments = {task_id: repository.list_assignments_for_task("OPSHOP_PICKUP", task_id) for task_id in tasks}
    return tasks, assignments, repository.list_opshop_pickup_collections()


class OpShopAdvanceAssignmentScopeTest(SameDayDateFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        os.environ["MANUAL_DISPATCH_TEST_BUSINESS_DATE"] = TODAY
        self.driver = self.service.create_delivery_driver(CreateDriverRequest(name="Scheduled QA Driver"))
        self.other_driver = self.service.create_delivery_driver(CreateDriverRequest(name="Other QA Driver"))
        add_schedule(self.repository)
        add_schedule(self.repository, "TUE", "TUESDAY", driver_id=self.other_driver.driver_id)
        self.window = {"start_date": MONDAY, "end_date": MONDAY}
        self.generate(MONDAY, MONDAY)
        self.monday = self.repository.find_opshop_pickup_task_by_schedule_and_date("MON", MONDAY)

    def generate(self, start, end):
        response = self.client.post(PLANNING, json={"start_date": start, "end_date": end})
        self.assertEqual(200, response.status_code, response.text)
        return response.json()

    def apply(self, assignments, *, dispatch=FRIDAY, **extra):
        return self.client.post(ASSIGNMENTS + "/apply", json={"dispatch_date": dispatch, "assignments": assignments, **extra})

    def selection(self, task, driver=None):
        return {"pickup_task_id": task.pickup_task_id, "driver_id": driver.driver_id if driver else None}

    def test_assignment_response_reads_only_and_friday_generation_is_explicit(self):
        add_schedule(self.repository, "FRI", "FRIDAY")
        before_tasks, _, before_collections = pickup_state(self.repository)
        assignment = self.selection(self.monday, self.driver)
        for extras in ({"planning_range": self.window}, {}):
            response = self.apply([assignment], **extras)
            self.assertEqual(200, response.status_code, response.text)
            board = response.json()
            self.assertEqual(FRIDAY, board["dispatch_date"])
            self.assertEqual([MONDAY], [pickup["pickup_date"] for pickup in board["opshop_pickups"]])
            tasks, assignments, collections = pickup_state(self.repository)
            self.assertEqual(before_tasks.keys(), tasks.keys())
            self.assertEqual(self.driver.driver_id, tasks[self.monday.pickup_task_id].driver_id)
            self.assertEqual(1, len(assignments[self.monday.pickup_task_id]))
            self.assertEqual(before_collections, collections)
            self.assertIsNone(self.repository.find_opshop_pickup_task_by_schedule_and_date("TUE", TUESDAY))

        standard = self.client.get(API + "/opshop/board", params={"dispatch_date": FRIDAY})
        self.assertEqual(200, standard.status_code, standard.text)
        self.assertEqual([FRIDAY, MONDAY, TUESDAY, "2027-01-01"],
                         [pickup["pickup_date"] for pickup in standard.json()["opshop_pickups"]])
        tuesday = self.repository.find_opshop_pickup_task_by_schedule_and_date("TUE", TUESDAY)
        self.assertEqual(self.other_driver.driver_id, tuesday.driver_id)

    def test_scope_rejects_mixed_batch_and_preserves_an_existing_outside_task(self):
        self.generate(TUESDAY, TUESDAY)
        outside = self.repository.find_opshop_pickup_task_by_schedule_and_date("TUE", TUESDAY)
        self.assertEqual(200, self.apply([self.selection(outside, self.driver)],
                                        planning_range={"start_date": TUESDAY, "end_date": TUESDAY}).status_code)
        outside = self.repository.get_opshop_pickup_task(outside.pickup_task_id)
        self.repository.upsert_opshop_pickup_task(replace(outside, notes="QA manual notes", trip_sequence=3))
        before_tasks, before_assignments, before_collections = pickup_state(self.repository)
        change_inside = self.selection(self.monday, self.driver)
        change_outside = self.selection(outside, self.other_driver)
        for payload in (
            {"assignments": [change_outside], "planning_range": self.window},
            {"assignments": [change_inside, change_outside], "planning_range": self.window},
            {"assignments": [change_inside], "planning_range": None},
            {"assignments": [change_inside], "planning_range": {"start_date": MONDAY}},
            {"assignments": [change_inside], "planning_range": {**self.window, "end_date": "2027-01-24"}},
            {"assignments": [change_inside], "planning_range": self.window, "dispatch_date": TUESDAY},
            {"assignments": [change_inside], "planning_range": self.window, "dispatch_date": None},
        ):
            with self.subTest(payload=payload):
                response = self.client.post(ASSIGNMENTS + "/apply", json={"dispatch_date": FRIDAY, **payload})
                self.assertEqual(400, response.status_code, response.text)
                self.assertEqual((before_tasks, before_assignments, before_collections), pickup_state(self.repository))
        self.assertEqual(200, self.apply([change_inside], planning_range=self.window).status_code)
        after_tasks, after_assignments, after_collections = pickup_state(self.repository)
        self.assertEqual(before_tasks.keys(), after_tasks.keys())
        self.assertEqual(before_tasks[outside.pickup_task_id], after_tasks[outside.pickup_task_id])
        self.assertEqual(before_assignments[outside.pickup_task_id], after_assignments[outside.pickup_task_id])
        self.assertEqual("QA manual notes", after_tasks[outside.pickup_task_id].notes)
        self.assertEqual(3, after_tasks[outside.pickup_task_id].trip_sequence)
        self.assertEqual(before_collections, after_collections)

    def test_reassign_and_unassign_return_the_read_only_planning_board(self):
        key = self.monday.pickup_task_id
        for driver in (self.driver, self.other_driver):
            response = self.apply([self.selection(self.monday, driver)], planning_range=self.window)
            self.assertEqual(200, response.status_code, response.text)
            self.assertEqual(driver.driver_id, self.repository.get_opshop_pickup_task(key).driver_id)
        unassigned = self.client.post(ASSIGNMENTS + "/unassign", json={
            "dispatch_date": FRIDAY, "planning_range": self.window, "pickup_task_id": key,
        })
        self.assertEqual(200, unassigned.status_code, unassigned.text)
        self.assertEqual([key], [row["pickup_task_id"] for row in unassigned.json()["opshop_pickups"]])
        self.assertEqual([], self.repository.list_assignments_for_task("OPSHOP_PICKUP", key))
        self.assertEqual([key], [task.pickup_task_id for task in self.repository.list_opshop_pickup_tasks()])

    def test_reserved_tasks_reject_scoped_assignment_and_unassignment_across_dispatch_dates(self):
        self.assertEqual(200, self.apply([self.selection(self.monday, self.driver)], planning_range=self.window).status_code)
        created = self.client.post(COLLECTIONS + "/generated", json={
            "dispatch_date": TODAY, "pickup_date": MONDAY, "driver_id": self.driver.driver_id,
        })
        self.assertEqual(200, created.status_code, created.text)
        collection_id = created.json()["collection_id"]
        for status in ("GENERATED", "SAVED"):
            if status == "SAVED":
                self.assertEqual(200, self.client.post(f"{COLLECTIONS}/{collection_id}/save", json={}).status_code)
            snapshot = pickup_state(self.repository)
            self.assertEqual(status, snapshot[2][0].status)
            for dispatch in (FRIDAY, MONDAY):
                response = self.apply([self.selection(self.monday, self.other_driver)],
                                      dispatch=dispatch, planning_range=self.window)
                self.assertEqual(409, response.status_code, response.text)
                blocked_unassign = self.client.post(ASSIGNMENTS + "/unassign", json={
                    "dispatch_date": dispatch, "planning_range": self.window, "pickup_task_id": self.monday.pickup_task_id,
                })
                self.assertEqual(409, blocked_unassign.status_code, blocked_unassign.text)
            self.assertEqual(snapshot, pickup_state(self.repository))

    def test_workspace_reads_leave_the_database_unchanged(self):
        def business_snapshot():
            with closing(sqlite3.connect(self.db_path)) as connection:
                return tuple(connection.iterdump())

        before = business_snapshot()
        for endpoint, params in (
            (PLANNING, {"dispatch_date": FRIDAY, **self.window}),
            (PLANNING, {"dispatch_date": FRIDAY, **self.window}),
            (API + "/opshop/trip-summary", {"pickup_date": MONDAY}),
            (COLLECTIONS, {"pickup_date": MONDAY}),
            (COLLECTIONS, {"pickup_date": MONDAY, "status": "SAVED"}),
        ):
            response = self.client.get(endpoint, params=params)
            self.assertEqual(200, response.status_code, response.text)
            self.assertTrue(before == business_snapshot(), f"A read changed stored data: {endpoint}")

    def test_concurrent_assignment_and_explicit_generation_in_both_repositories(self):
        for repository in (self.repository, InMemoryManualDispatchRepository()):
            with self.subTest(repository=type(repository).__name__):
                driver = self.driver
                pickup_service = OpShopPickupService(repository)
                window = OpShopAdvancePlanningRequest(**self.window)
                if repository is not self.repository:
                    driver = repository.create_driver(replace(driver, driver_id="SCOPE-QA"))
                    add_schedule(repository)
                    add_schedule(repository, "TUE", "TUESDAY")
                    pickup_service.generate_advance_regular_pickups(window)
                add_schedule(repository, "WED", "WEDNESDAY")
                monday = repository.find_opshop_pickup_task_by_schedule_and_date("MON", MONDAY)
                mutations = OpShopWorkspaceMutationService(repository, ManualDispatchValidator(repository),
                                                           OpShopWorkspaceBoardService(repository, pickup_service))
                batch = OpShopWorkspaceAssignmentBatchRequest(FRIDAY, [self.selection(monday, driver)], window)
                barrier = Barrier(3)

                def assign():
                    barrier.wait(timeout=10)
                    return mutations.apply_assignments(batch)

                def generate():
                    barrier.wait(timeout=10)
                    return pickup_service.generate_advance_regular_pickups(OpShopAdvancePlanningRequest(
                        start_date=MONDAY, end_date=TUESDAY,
                    ))

                with ThreadPoolExecutor(max_workers=3) as pool:
                    assignments = [pool.submit(assign), pool.submit(assign)]
                    generation = pool.submit(generate)
                    for response in assignments:
                        board = response.result(timeout=30)
                        self.assertEqual([monday.pickup_task_id], [row.pickup_task_id for row in board.opshop_pickups])
                    result = generation.result(timeout=30)
                self.assertEqual((1, 1), (result.tasks_created, result.tasks_existing))
                self.assertEqual([MONDAY, TUESDAY], sorted(task.pickup_date for task in repository.list_opshop_pickup_tasks()))
                self.assertEqual(1, len(repository.list_assignments_for_task("OPSHOP_PICKUP", monday.pickup_task_id)))
                self.assertIsNone(repository.find_opshop_pickup_task_by_schedule_and_date("WED", WEDNESDAY))
