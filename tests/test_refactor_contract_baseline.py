import hashlib
import inspect
import json
import subprocess
import textwrap
import unittest
from pathlib import Path

from backend.api import manual_dispatch as api_module
from backend.repositories.in_memory_manual_dispatch_repository import (
    InMemoryManualDispatchRepository,
)
from backend.repositories.sqlite_manual_dispatch_repository import (
    SQLiteManualDispatchRepository,
)
from backend.services.manual_dispatch_service import ManualDispatchService


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class RefactorContractBaselineTest(unittest.TestCase):
    @staticmethod
    def _contract_digest(value):
        canonical = json.dumps(
            value,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        return hashlib.sha256(canonical).hexdigest()

    @staticmethod
    def _public_methods(subject):
        return [
            {
                "name": name,
                "signature": str(inspect.signature(member)),
            }
            for name, member in inspect.getmembers(
                subject,
                predicate=inspect.isfunction,
            )
            if not name.startswith("_")
        ]

    def test_api_module_keeps_stable_router_and_service_exports(self):
        self.assertIsNotNone(api_module.router)
        self.assertIsInstance(api_module._get_service(), ManualDispatchService)

    def test_api_path_and_method_contract_fingerprint(self):
        routes = sorted(
            (
                route.path,
                tuple(sorted(route.methods or [])),
            )
            for route in api_module.router.routes
            if getattr(route, "path", None)
        )

        self.assertEqual(107, len(routes))
        planning_routes = {
            ("/api/manual-dispatch/opshop/advance-planning", ("GET",)),
            ("/api/manual-dispatch/opshop/advance-planning", ("POST",)),
        }
        self.assertTrue(planning_routes.issubset(routes))
        day_routes = {
            ("/api/manual-dispatch/delivery/day-vehicle-assignments", ("POST",)),
            ("/api/manual-dispatch/delivery/day-vehicle-assignments/clear", ("POST",)),
        }
        self.assertFalse(day_routes & set(routes))
        lookup_route = ("/api/manual-dispatch/delivery/orders/lookup", ("GET",))
        self.assertIn(lookup_route, routes)
        cancellation_route = ("/api/manual-dispatch/delivery/orders/{order_id}/cancellation-eligibility", ("GET",))
        self.assertIn(cancellation_route, routes)
        self.assertIn(
            (
                "/api/manual-dispatch/opshop/pickups/countryside-order",
                ("POST",),
            ),
            routes,
        )
        self.assertIn(
            (
                "/api/manual-dispatch/delivery/orders/import-attache-direct-preview",
                ("POST",),
            ),
            routes,
        )
        self.assertIn(
            (
                "/api/manual-dispatch/delivery/orders/import-attache-current-future-preview",
                ("POST",),
            ),
            routes,
        )
        self.assertIn(
            (
                "/api/manual-dispatch/delivery/orders/import-attache-current-future-commit",
                ("POST",),
            ),
            routes,
        )
        self.assertIn(
            (
                "/api/manual-dispatch/delivery/orders/import-delivery-docket-docx-preview",
                ("POST",),
            ),
            routes,
        )
        self.assertIn(
            (
                "/api/manual-dispatch/delivery/orders/import-delivery-docket-docx-commit",
                ("POST",),
            ),
            routes,
        )
        self.assertIn(
            (
                "/api/manual-dispatch/delivery/area-classification",
                ("POST",),
            ),
            routes,
        )
        self.assertIn(
            (
                "/api/manual-dispatch/delivery/orders/{order_id}/delivery-area",
                ("PATCH",),
            ),
            routes,
        )
        route_extensions = {lookup_route, cancellation_route} | day_routes | planning_routes
        self.assertEqual(
            "159e9852377a51178aedfe583951f866ee9154d4f0cc6a86c0cdb96ee00fe903",
            self._contract_digest([route for route in routes if route not in route_extensions]),
        )

    def test_manual_dispatch_service_facade_contract(self):
        repository = InMemoryManualDispatchRepository()
        service = ManualDispatchService(repository=repository)

        self.assertEqual(
            "(repository=None, logbook=None)",
            str(inspect.signature(ManualDispatchService)),
        )
        self.assertIs(repository, service.repository)
        self.assertTrue(
            {
                "repository",
                "logbook",
                "opshop_pickup_service",
                "board_service",
                "validator",
                "opshop_template_service",
                "id_generator",
                "auth_service",
                "assignment_service",
                "order_service",
                "specification_service",
                "final_summary_service",
                "delivery_run_sheet_service",
                "opshop_pickup_collection_service",
                "delivery_workspace_board_service",
                "opshop_workspace_board_service",
                "delivery_workspace_mutation_service",
                "opshop_workspace_mutation_service",
                "workspace_migration_readiness_service",
            }.issubset(vars(service)),
        )

        public_methods = self._public_methods(ManualDispatchService)
        self.assertEqual(100, len(public_methods))
        cancellation_method = {"name": "get_delivery_order_cancellation_eligibility", "signature": "(self, order_id)"}
        self.assertIn(cancellation_method, public_methods)
        day_methods = {"assign_delivery_day_vehicle", "clear_delivery_day_vehicle"}
        for name in day_methods:
            self.assertNotIn({"name": name, "signature": "(self, request)"}, public_methods)
        self.assertIn(
            {"name": "clear_driver_vehicle_assignment",
             "signature": "(self, dispatch_date, driver_id, delivery_date=None, trip_no=None)"},
            public_methods,
        )
        self.assertIn(
            {"name": "lookup_delivery_orders_by_invoice", "signature": "(self, invoice_number)"},
            public_methods,
        )
        self.assertTrue(
            {
                "classify_delivery_area",
                "reorder_countryside_pickup_order",
                "update_delivery_order_area",
            }.issubset(
                {method["name"] for method in public_methods}
            )
        )
        self.assertEqual(
            "adb8cd90b4285ef425ba96e9100583b44fafce201357e56a0fe865ec7d4d2f76",
            self._contract_digest([
                {**method, "signature": method["signature"].replace(", trip_no=None)", ")")
                 if method["name"] == "clear_driver_vehicle_assignment" else method["signature"]}
                for method in public_methods
                if method["name"] not in {"lookup_delivery_orders_by_invoice", cancellation_method["name"]} and method["name"] not in day_methods
            ]),
        )

    def test_repository_facades_keep_identical_public_contracts(self):
        sqlite_methods = self._public_methods(SQLiteManualDispatchRepository)
        in_memory_methods = self._public_methods(
            InMemoryManualDispatchRepository,
        )

        self.assertEqual(sqlite_methods, in_memory_methods)
        per_trip_methods = {
            "list_delivery_vehicle_assignments": "(self, dispatch_date=None, delivery_date=None)",
            "create_delivery_run_sheet": "(self, run_sheet)",
            "get_delivery_per_trip_schema_status": "(self)",
            "require_delivery_per_trip_schema": "(self)",
            "list_delivery_trip_vehicle_assignments": "(self, delivery_date)",
            "get_delivery_trip_vehicle_assignment": "(self, delivery_date, driver_id, trip_no)",
            "upsert_delivery_trip_vehicle_assignment": "(self, dispatch_date, delivery_date, driver_id, vehicle_id, trip_no)",
            "remove_delivery_trip_vehicle_assignment": "(self, delivery_date, driver_id, trip_no)",
        }
        extended_trip_methods = {
            "get_delivery_run_sheet_for_driver": "(self, dispatch_date, delivery_date, driver_id, trip_no=None)",
            "has_saved_delivery_run_sheet": "(self, dispatch_date, driver_id, delivery_date, trip_no=None)",
        }
        selected_assignment_query = {
            "name": "list_delivery_order_assignments_for_delivery_date",
            "signature": "(self, delivery_date, driver_id=None, trip_no=None)",
        }
        self.assertIn(selected_assignment_query, sqlite_methods)
        self.assertEqual(121 + len(per_trip_methods), len(sqlite_methods))
        for name, signature in {**per_trip_methods, **extended_trip_methods}.items():
            self.assertIn({"name": name, "signature": signature}, sqlite_methods)
        lookup_methods = {
            "delivery_order_lookup_snapshot": "(self)",
            "find_orders_by_invoice_number": "(self, invoice_number)",
            "list_delivery_run_sheet_history_for_order": "(self, order_id)",
        }
        for name, signature in lookup_methods.items():
            self.assertIn({"name": name, "signature": signature}, sqlite_methods)
        self.assertIn(
            "list_saved_opshop_pickup_dates_by_opshop_ids",
            {method["name"] for method in sqlite_methods},
        )
        self.assertIn(
            "list_opshop_pickup_collection_reservations_for_task_ids",
            {method["name"] for method in sqlite_methods},
        )
        self.assertTrue(
            {
                "get_delivery_order_area_override",
                "set_delivery_order_area_override",
                "clear_delivery_order_area_override",
                "roll_forward_unassigned_delivery_order_dates",
                "update_countryside_pickup_trip_sequences",
            }.issubset({method["name"] for method in sqlite_methods})
        )
        self.assertEqual(
            "02116dee69e13de9f443c87d486778df994ee8edea7f8352d5cf5a24256f4ab0",
            self._contract_digest([
                {
                    **method,
                    "signature": method["signature"].replace(
                        ", trip_no=None)", ")"
                    ) if method["name"] in extended_trip_methods else
                    method["signature"].replace(", driver_id=None, trip_no=None)", ")")
                    if method["name"] == selected_assignment_query["name"] else method["signature"],
                }
                for method in sqlite_methods
                if method["name"] not in lookup_methods and method["name"] not in per_trip_methods
            ]),
        )

    def test_frontend_facade_and_state_contracts(self):
        action_uri = (
            PROJECT_ROOT / "frontend" / "js" / "actions" / "workspace-actions.js"
        ).as_uri()
        api_uri = (
            PROJECT_ROOT / "frontend" / "js" / "api" / "manual-dispatch-api.js"
        ).as_uri()
        state_uri = (
            PROJECT_ROOT / "frontend" / "js" / "state" / "app-state.js"
        ).as_uri()
        delivery_renderer_uri = (
            PROJECT_ROOT
            / "frontend"
            / "js"
            / "render"
            / "delivery-workspace-renderer.js"
        ).as_uri()
        opshop_renderer_uri = (
            PROJECT_ROOT
            / "frontend"
            / "js"
            / "render"
            / "opshop-workspace-renderer.js"
        ).as_uri()
        script = textwrap.dedent(
            f"""
            globalThis.window = {{
              MANUAL_DISPATCH_API_BASE_URL: "",
              location: {{ protocol: "http:", origin: "http://127.0.0.1", hash: "" }},
              history: {{
                pushState: (_state, _title, url) => {{
                  window.location.hash = String(url || "");
                }},
              }},
            }};
            const api = await import({api_uri!r});
            const {{ createWorkspaceActions }} = await import({action_uri!r});
            const {{ state }} = await import({state_uri!r});
            const {{ renderDeliveryWorkspace }} = await import({delivery_renderer_uri!r});
            const {{ renderOpShopWorkspace }} = await import({opshop_renderer_uri!r});

            const actions = createWorkspaceActions({{
              state,
              renderWorkspace() {{}},
              api: {{}},
              confirmAction() {{ return true; }},
              navigateWorkspaceRoute: null,
            }});

            console.log(JSON.stringify({{
              apiExportNames: Object.keys(api),
              actionNames: Object.keys(actions),
              stateFields: Object.keys(state),
              rendererTypes: [
                typeof renderDeliveryWorkspace,
                typeof renderOpShopWorkspace,
              ],
            }}));
            """
        )
        completed = subprocess.run(
            ["node", "--input-type=module", "-e", script],
            cwd=PROJECT_ROOT,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(0, completed.returncode, completed.stderr)
        contract = json.loads(completed.stdout)

        self.assertEqual(["function", "function"], contract["rendererTypes"])
        self.assertEqual(112, len(contract["apiExportNames"]))
        planning_exports = {"apiGetOpShopAdvancePlanning", "apiGenerateOpShopAdvancePickups"}
        self.assertTrue(planning_exports.issubset(contract["apiExportNames"]))
        self.assertIn("apiGetDeliveryOrderCancellationEligibility", contract["apiExportNames"])
        day_api_names = {"apiAssignDeliveryDayVehicle", "apiClearDeliveryDayVehicle"}
        self.assertFalse(day_api_names & set(contract["apiExportNames"]))
        self.assertIn("apiLookupDeliveryOrdersByInvoice", contract["apiExportNames"])
        self.assertIn("apiPreviewDirectAttacheInvoice", contract["apiExportNames"])
        self.assertIn(
            "apiPreviewDeliveryAttacheCurrentFutureInvoices",
            contract["apiExportNames"],
        )
        self.assertIn(
            "apiCommitDeliveryAttacheCurrentFutureInvoices",
            contract["apiExportNames"],
        )
        self.assertIn("apiPreviewDeliveryDockets", contract["apiExportNames"])
        self.assertIn("apiCommitDeliveryDockets", contract["apiExportNames"])
        self.assertIn("apiClassifyDeliveryArea", contract["apiExportNames"])
        self.assertIn("apiUpdateDeliveryOrderArea", contract["apiExportNames"])
        self.assertIn(
            "apiReorderOpShopCountrysidePickups",
            contract["apiExportNames"],
        )
        self.assertEqual(
            "a04f41e7d5467dff4982de13bbc8495755452e3c63367110c1d8bb0b5b16e269",
            self._contract_digest([name for name in contract["apiExportNames"]
                                   if name not in {"apiLookupDeliveryOrdersByInvoice", "apiGetDeliveryOrderCancellationEligibility"}
                                   and name not in day_api_names | planning_exports]),
        )
        self.assertEqual(140, len(contract["actionNames"]))
        planning_actions = {
            "openOpShopAdvancePlanning", "closeOpShopAdvancePlanning", "updateOpShopAdvanceDate",
            "submitOpShopAdvancePlanning", "reopenOpShopAdvanceRange", "showStandardOpShopView",
        }
        self.assertTrue(planning_actions.issubset(contract["actionNames"]))
        self.assertNotIn("updateDeliveryDayVehicleSelection", contract["actionNames"])
        self.assertIn("ensureDeliveryVehicleSelectionSettled", contract["actionNames"])
        lookup_actions = {
            "openDeliveryOrderLookup", "closeDeliveryOrderLookup",
            "updateDeliveryOrderLookupQuery", "searchDeliveryOrderLookup",
        }
        self.assertTrue(lookup_actions.issubset(contract["actionNames"]))
        self.assertIn("lookupDeliveryDirectAttacheInvoice", contract["actionNames"])
        self.assertIn("updateDeliveryDirectAttacheInvoiceNumber", contract["actionNames"])
        self.assertIn("previewDeliveryDocketImport", contract["actionNames"])
        self.assertIn("commitDeliveryDocketImport", contract["actionNames"])
        self.assertIn("reorderCountrysidePickups", contract["actionNames"])
        self.assertTrue(
            {
                "classifyDeliveryOrderForm",
                "classifyDeliveryAttacheImportRow",
                "classifyDeliveryDocketImportRow",
                "moveDeliveryOrderToArea",
                "resetDeliveryOrderArea",
            }.issubset(contract["actionNames"])
        )
        self.assertTrue(
            {
                "addDeliveryAttacheCurrentFutureProductLine",
                "classifyDeliveryAttacheCurrentFutureRow",
                "clearDeliveryAttacheCurrentFutureSelection",
                "commitDeliveryAttacheCurrentFutureImport",
                "loadDeliveryAttacheCurrentFutureInvoices",
                "refreshDeliveryAttacheCurrentFutureInvoices",
                "removeDeliveryAttacheCurrentFutureProductLine",
                "selectAllReadyDeliveryAttacheCurrentFutureRows",
                "toggleDeliveryAttacheCurrentFutureExpanded",
                "toggleDeliveryAttacheCurrentFutureRow",
                "updateDeliveryAttacheCurrentFutureFilter",
                "updateDeliveryAttacheCurrentFutureImportRow",
                "updateDeliveryAttacheCurrentFutureProductLine",
                "updateDeliveryAttacheCurrentFutureSearch",
            }.issubset(contract["actionNames"])
        )
        self.assertEqual(
            "4c884899f951370a5d4a8e7defa1e9459b05dd19db70f41b3a70aafcd0a4e55b",
            self._contract_digest([name for name in contract["actionNames"] if name not in lookup_actions | planning_actions
                                   and name != "ensureDeliveryVehicleSelectionSettled"]),
        )
        self.assertEqual(197, len(contract["stateFields"]))
        planning_fields = {"opshopAdvancePlanning", "opshopAdvanceRange", "opshopAdvanceResult"}
        self.assertTrue(planning_fields.issubset(contract["stateFields"]))
        self.assertIn("deliveryOrderLookup", contract["stateFields"])
        self.assertIn("deliveryDocumentImportState", contract["stateFields"])
        self.assertIn("deliveryDocketImportState", contract["stateFields"])
        self.assertIn(
            "deliveryAttacheCurrentFutureImportState",
            contract["stateFields"],
        )
        self.assertEqual(
            "c3002ec241ae23604bab3bbe3aedc39c867cff8a262527fd825221d2307eb97c",
            self._contract_digest([name for name in contract["stateFields"] if name not in planning_fields | {"deliveryOrderLookup"}]),
        )


if __name__ == "__main__":
    unittest.main()
