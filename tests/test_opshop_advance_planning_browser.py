import os
import re
import unittest
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

from openpyxl import load_workbook
from playwright.sync_api import expect

from backend.schemas import CreateDriverRequest
from tests.manual_dispatch_api_test_helpers import TEST_PASSWORD
from tests.test_delivery_same_day_browser import SameDayBrowserFixture
from tests.test_opshop_advance_assignment_scope import ASSIGNMENTS, FRIDAY, TUESDAY, pickup_state
from tests.test_opshop_advance_planning import MONDAY, TODAY, add_schedule


HISTORY_INITIAL_DATE = "2026-11-11"


def matches_saved_history_response(response, pickup_date):
    url = urlsplit(response.url)
    return (
        response.request.method == "GET"
        and url.path.endswith("/opshop/pickup-collections")
        and parse_qs(url.query) == {"pickup_date": [pickup_date], "status": ["SAVED"]}
    )


class OpShopAdvancePlanningBrowserTest(SameDayBrowserFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        os.environ["MANUAL_DISPATCH_TEST_BUSINESS_DATE"] = TODAY
        self.page.goto("http://same-day-delivery.test/", wait_until="networkidle")
        self.open_regular()

    def open_regular(self):
        home_card = self.page.locator("a.workspace-home-card-opshop")
        if home_card.is_visible():
            home_card.click()
        expect(self.button("Advance Planning")).to_be_visible()

    def button(self, name):
        return self.page.get_by_role("button", name=name, exact=True)

    def tab(self, name):
        tab = self.page.get_by_role("link", name=name, exact=True)
        tab.click()
        expect(tab).to_have_attribute("aria-current", "page")

    def select_date(self, label, value):
        field = self.page.get_by_label(label, exact=True)
        expect(field).to_be_enabled()
        field.fill(value)
        expect(field).to_have_value(value)

    def select_range(self, start, end, action="Generate Pickups"):
        self.button("Advance Planning").click()
        modal = self.page.get_by_role("dialog", name="Advance Pickup Planning")
        expect(modal.get_by_label("From Date")).to_have_attribute("min", TODAY)
        expect(modal.get_by_label("To Date")).to_have_attribute("max", "2027-01-23")
        self.select_date("From Date", start)
        self.select_date("To Date", end)
        modal.get_by_role("button", name=action, exact=True).click()
        expect(modal).to_have_count(0)
        expect(self.page.get_by_role("heading", name=f"Advance Planning View · {start} to {end}")).to_be_visible()

    def test_friday_workspace_assignment_only_touches_the_selected_monday(self):
        default = self.service.create_delivery_driver(CreateDriverRequest(name="Tuesday Default"))
        selected = self.service.create_delivery_driver(CreateDriverRequest(name="Monday Selection"))
        add_schedule(self.repository)
        add_schedule(self.repository, "TUE", "TUESDAY", driver_id=default.driver_id)
        self.select_date("Pickup workspace date", TODAY)
        self.select_range(MONDAY, MONDAY)
        scope = self.page.get_by_role("heading", name=f"Advance Planning View · {MONDAY} to {MONDAY}")
        monday = self.page.locator(f"#workspace-regular-opshop-date-card-list-{MONDAY}")
        standard_requests = []
        self.page.on("request", lambda request: standard_requests.append(request.url)
                     if "/opshop/board?" in request.url else None)
        self.select_date("Pickup workspace date", FRIDAY)
        expect(scope).to_be_visible()
        expect(monday).to_be_visible()
        before_tasks, before_assignments, before_collections = pickup_state(self.repository)
        self.assertNotIn(TUESDAY, {task.pickup_date for task in before_tasks.values()})
        task_id, = (key for key, task in before_tasks.items() if task.pickup_date == MONDAY)

        monday.get_by_role("combobox").select_option(selected.driver_id)
        with self.page.expect_response(lambda response: response.url.endswith(ASSIGNMENTS + "/apply")) as pending:
            self.button("Apply Assignment Changes").click()
        response = pending.value
        self.assertEqual(200, response.status)
        self.assertEqual({"start_date": MONDAY, "end_date": MONDAY}, response.request.post_data_json["planning_range"])
        self.assertEqual([task_id], [row["pickup_task_id"] for row in response.json()["opshop_pickups"]])
        expect(monday.get_by_text("Current Assignee: Monday Selection")).to_be_visible()
        expect(scope).to_be_visible()
        expect(self.page.get_by_label("Pickup workspace date")).to_have_value(FRIDAY)
        self.assertEqual([], standard_requests)

        tasks, assignments, collections = pickup_state(self.repository)
        self.assertEqual(before_tasks.keys(), tasks.keys())
        self.assertEqual(selected.driver_id, tasks[task_id].driver_id)
        self.assertEqual([selected.driver_id], [item.driver_id for item in assignments[task_id]])
        self.assertEqual(before_collections, collections)
        self.assertEqual({key: task for key, task in before_tasks.items() if key != task_id},
                         {key: task for key, task in tasks.items() if key != task_id})
        self.assertEqual({key: items for key, items in before_assignments.items() if key != task_id},
                         {key: items for key, items in assignments.items() if key != task_id})

        self.button("Standard View").click()
        expect(scope).to_have_count(0)
        expect(self.page.locator(f"#workspace-regular-opshop-date-card-list-{TUESDAY}")).to_be_visible()
        tuesday = self.repository.find_opshop_pickup_task_by_schedule_and_date("TUE", TUESDAY)
        self.assertEqual(default.driver_id, tuesday.driver_id)
        self.assertEqual(1, len(standard_requests))
        self.assertEqual([], self.errors)

    def test_plan_assign_collect_export_save_and_reopen(self):
        add_schedule(self.repository)
        driver = self.service.create_delivery_driver(CreateDriverRequest(name="Planning Chromium Driver"))
        self.select_date("Pickup workspace date", TODAY)
        next_monday = self.page.locator(f"#workspace-regular-opshop-date-card-list-{MONDAY}")
        expect(next_monday).to_have_count(0)

        self.select_range(MONDAY, MONDAY, "View Pickups")
        expect(next_monday).to_have_count(0)
        self.select_range(MONDAY, MONDAY)
        expect(self.page.get_by_text(re.compile(r"1 Regular pickups created\. 0 existing pickups preserved"))).to_be_visible()
        expect(self.page.get_by_label("Pickup workspace date")).to_have_value(TODAY)
        expect(next_monday.get_by_text("Planning shop SHOP-MON", exact=True)).to_be_visible()

        self.page.reload(wait_until="networkidle")
        self.open_regular()
        expect(self.button("Standard View")).to_have_count(0)
        self.select_date("Pickup workspace date", TODAY)
        self.button("Reopen last range").click()
        expect(next_monday).to_be_visible()
        self.select_range(MONDAY, MONDAY)
        expect(self.page.get_by_text(re.compile(r"0 Regular pickups created\. 1 existing pickups preserved"))).to_be_visible()
        next_monday.get_by_role("combobox").select_option(driver.driver_id)
        self.button("Apply Assignment Changes").click()
        expect(next_monday.get_by_text("Current Assignee: Planning Chromium Driver")).to_be_visible()

        self.tab("Trip Summary")
        self.select_date("Pickup date", MONDAY)
        expect(self.page.get_by_role("heading", name="Planning Chromium Driver")).to_be_visible()
        self.button("Generate Pickup Collection").click()
        confirmation = self.page.get_by_role("dialog", name="Confirm Pickup Collection")
        expect(confirmation.get_by_text(TODAY, exact=True)).to_be_visible()
        expect(confirmation.get_by_text(MONDAY, exact=True)).to_be_visible()
        confirmation.get_by_role("button", name="Confirm Generate Pickup Collection").click()
        expect(confirmation).to_have_count(0)
        collection, = self.repository.list_opshop_pickup_collections(pickup_date=MONDAY)
        self.assertEqual(TODAY, collection.dispatch_date)
        self.assertLess(abs((datetime.now(timezone.utc) - datetime.fromisoformat(collection.generated_at)).total_seconds()), 60)

        self.tab("Pickup Collections")
        self.select_date("Pickup date", MONDAY)
        with self.page.expect_download() as exported:
            self.button("Export Excel").click()
        with exported.value.path().open("rb") as stream:
            workbook = load_workbook(stream)
            try:
                values = [str(value) for row in workbook.active.values for value in row if value is not None]
                self.assertTrue(any("28/12/2026" in value or MONDAY in value for value in values), values[:20])
            finally:
                workbook.close()
        self.button("Save Collection").click()
        collection_meta = self.page.locator(".workspace-collection-card-meta")
        expect(collection_meta).to_contain_text("Status: SAVED")
        saved, = self.repository.list_opshop_pickup_collections(pickup_date=MONDAY)
        self.assertEqual((collection.collection_id, "SAVED"), (saved.collection_id, saved.status))

        # History opens on the fixture's browser-local date, independent of Melbourne's business date.
        with self.page.expect_response(lambda response: matches_saved_history_response(response, HISTORY_INITIAL_DATE)) as initial:
            self.tab("Saved History")
        self.assertTrue(initial.value.ok)
        history = self.page.locator(".workspace-saved-history")
        expect(history.get_by_role("heading", name="Saved Pickup Collection History")).to_be_visible()
        field = history.get_by_label("Pickup date", exact=True)
        expect(field).to_be_enabled()
        expect(field).to_have_value(HISTORY_INITIAL_DATE)
        with self.page.expect_response(lambda response: matches_saved_history_response(response, MONDAY)) as selected:
            field.fill(MONDAY)
        self.assertTrue(selected.value.ok)
        self.assertEqual([saved.collection_id], [item["collection_id"] for item in selected.value.json()])
        expect(field).to_have_value(MONDAY)
        expect(history.locator(".workspace-collection-card-meta")).to_contain_text(f"Pickup date: {MONDAY}")
        expect(history.get_by_role("button", name="Export Excel", exact=True)).to_be_visible()
        self.assertEqual([saved], self.repository.list_opshop_pickup_collections(pickup_date=MONDAY))

        self.tab("Task Pool")
        expect(self.page.get_by_role("heading", name=re.compile("Advance Planning View"))).to_be_visible()
        self.select_range(MONDAY, "2027-01-08")
        expect(self.page.get_by_text(re.compile(r"1 Regular pickups created\. 1 existing pickups preserved"))).to_be_visible()
        expect(self.page.locator("#workspace-regular-opshop-date-card-list-2027-01-04")).to_be_visible()
        expect(next_monday).to_have_count(0)
        self.button("Standard View").click()
        expect(self.page.get_by_role("heading", name=re.compile("Advance Planning View"))).to_have_count(0)
        expect(self.page.get_by_label("Pickup workspace date")).to_have_value(TODAY)

        self.button("Logout").click()
        self.page.get_by_label("Account Name / Username", exact=True).fill("Same-day QA")
        self.page.get_by_label("Password", exact=True).fill(TEST_PASSWORD)
        self.button("Login").click()
        self.page.locator("a.workspace-home-card-opshop").click()
        self.button("Reopen last range").click()
        expect(self.page.locator("#workspace-regular-opshop-date-card-list-2027-01-04")).to_be_visible()
        self.assertEqual([], self.errors)
