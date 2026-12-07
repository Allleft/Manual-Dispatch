import { getNextBusinessDayLocalDateString } from "../../utils/date-utils.js";
import { rememberOpShopAdvanceRange, savedOpShopAdvanceRange, validOpShopAdvanceRange }
  from "../../utils/opshop-advance-planning-utils.js";


export function createOpShopTaskPoolActions(context) {
  const {
    api,
    confirmAction,
    navigateWorkspaceRoute,
    renderWorkspace,
    state,
  } = context;

  const loadOpShopRoute = (...args) => context.actions.loadOpShopRoute(...args);
  const runOpShopAction = (...args) => context.actions.runOpShopAction(...args);
  const dispatchMetadataForContext = (...args) => context.actions.dispatchMetadataForContext(...args);
  const isOpShopMutationCurrent = (...args) => context.actions.isOpShopMutationCurrent(...args);

  async function openOpShopAdvancePlanning() {
    if (state.opshopAdvancePlanning) return;
    const draft = { loading: true };
    state.opshopAdvancePlanning = draft;
    await runOpShopAction("opshop-advance-limits", async (mutation) => {
      const limits = await api.getOpShopAdvancePlanning(mutation.dispatchDate);
      if (isOpShopMutationCurrent(mutation) && state.opshopAdvancePlanning === draft) {
        const previous = state.opshopAdvanceRange || savedOpShopAdvanceRange();
        const range = validOpShopAdvanceRange(previous, limits) ? previous : {
          start_date: limits.business_date, end_date: limits.business_date,
        };
        state.opshopAdvancePlanning = { limits, ...range };
      }
    }, (error) => {
      if (state.opshopAdvancePlanning === draft) {
        state.opshopAdvancePlanning = { error: error.message };
      }
    });
  }

  function closeOpShopAdvancePlanning() {
    if (state.opshopBusyActionKeys?.["opshop-advance-generate"]) return;
    state.opshopAdvancePlanning = null;
    renderWorkspace();
  }

  function updateOpShopAdvanceDate(field, value) {
    const draft = state.opshopAdvancePlanning;
    if (draft?.limits && !state.opshopBusyActionKeys?.["opshop-advance-generate"]) {
      state.opshopAdvancePlanning = { ...draft, [field]: value, error: "" };
    }
  }

  async function showOpShopAdvanceRange(range, result = null) {
    state.opshopAdvancePlanning = null;
    state.opshopAdvanceRange = range;
    state.opshopAdvanceResult = result;
    if (range) rememberOpShopAdvanceRange(range);
    await loadOpShopRoute(context.state.workspaceRoute);
  }

  function reopenOpShopAdvanceRange() {
    const range = savedOpShopAdvanceRange();
    if (range) return showOpShopAdvanceRange(range);
  }

  function showStandardOpShopView() {
    return showOpShopAdvanceRange(null);
  }

  async function submitOpShopAdvancePlanning(generate) {
    const draft = state.opshopAdvancePlanning;
    if (!draft?.limits || state.opshopBusyActionKeys?.["opshop-advance-generate"]) return;
    const range = { start_date: draft.start_date, end_date: draft.end_date };
    if (!validOpShopAdvanceRange(range, draft.limits)) {
      state.opshopAdvancePlanning = { ...draft, error: "Enter a valid planning range within the Melbourne date limits." };
      renderWorkspace();
      return;
    }
    if (!generate) {
      await showOpShopAdvanceRange(range);
      return;
    }
    await runOpShopAction("opshop-advance-generate", async (mutation) => {
      const result = await api.generateOpShopAdvancePickups(range);
      if (isOpShopMutationCurrent(mutation) && state.opshopAdvancePlanning === draft) {
        await showOpShopAdvanceRange(range, result);
      }
    }, (error) => {
      if (state.opshopAdvancePlanning === draft) {
        state.opshopAdvancePlanning = { ...draft, error: error.message };
      }
    });
  }

  function updateOpShopAssignmentDraft(pickupTaskId, driverId) {
    const pickup = (state.opshopBoard?.opshop_pickups || []).find(
      (item) => item.pickup_task_id === pickupTaskId,
    );
    if (pickup?.assigned_to_locked) {
      return;
    }
    state.opshopAssignmentDrafts = {
      ...state.opshopAssignmentDrafts,
      [pickupTaskId]: driverId,
    };
    renderWorkspace();
  }

  async function applyOpShopAssignmentChanges(pickups) {
    const changedPickups = changedOpShopAssignmentDrafts(pickups);
    const changedAssignments = changedPickups.map((pickup) => ({
      pickup_task_id: pickup.pickup_task_id,
      driver_id: state.opshopAssignmentDrafts[pickup.pickup_task_id] || null,
    }));
    const submittedPickupIds = new Set(
      changedAssignments.map((assignment) => assignment.pickup_task_id),
    );

    if (!changedAssignments.length) {
      state.opshopActionError = "";
      renderWorkspace();
      return;
    }

    await runOpShopAction("opshop-apply-assignments", async (context) => {
      await api.applyOpShopWorkspaceAssignments({
        ...dispatchMetadataForContext(context),
        assignments: changedAssignments,
      });
      if (isOpShopMutationCurrent(context)) {
        state.opshopAssignmentDrafts = Object.fromEntries(
          Object.entries(state.opshopAssignmentDrafts || {}).filter(
            ([pickupTaskId]) => !submittedPickupIds.has(pickupTaskId),
          ),
        );
        await loadOpShopRoute(context.route);
      }
    });
  }

  async function unassignOpShopPickup(pickupTaskId) {
    await runOpShopAction(`opshop-unassign:${pickupTaskId}`, async (context) => {
      const updatedBoard = await api.unassignOpShopWorkspacePickup({
        ...dispatchMetadataForContext(context),
        pickup_task_id: pickupTaskId,
      });
      if (isOpShopMutationCurrent(context)) {
        const { [pickupTaskId]: _removed, ...remaining } = state.opshopAssignmentDrafts;
        state.opshopAssignmentDrafts = remaining;
        if (context.route === "opshop/trip-summary") {
          state.opshopTripSummaryBoard = updatedBoard;
        } else {
          await loadOpShopRoute(context.route);
        }
      }
    }, null, { preserveScroll: true });
  }

  function updateCountrysideRouteGroupDraft(routeGroupId, field, value) {
    const currentPickupDate = (
      state.countrysideRouteGroupDrafts[routeGroupId]?.pickup_date
      || getNextBusinessDayLocalDateString()
    );
    if (lockedCountrysidePickup(routeGroupId, currentPickupDate)) {
      return;
    }
    const current = state.countrysideRouteGroupDrafts[routeGroupId] || {};
    state.countrysideRouteGroupDrafts = {
      ...state.countrysideRouteGroupDrafts,
      [routeGroupId]: {
        pickup_date: getNextBusinessDayLocalDateString(),
        assigned_driver_id: "",
        notes: "",
        ...current,
        [field]: value,
      },
    };
    renderWorkspace();
  }

  async function assignCountrysideRouteGroup(routeGroupId) {
    const draft = {
      pickup_date: getNextBusinessDayLocalDateString(),
      assigned_driver_id: "",
      notes: "",
      ...(state.countrysideRouteGroupDrafts[routeGroupId] || {}),
    };
    const lockedPickup = lockedCountrysidePickup(routeGroupId, draft.pickup_date);
    if (lockedPickup) {
      state.opshopActionError = (
        lockedPickup.assignment_lock_reason || "This pickup is locked."
      );
      renderWorkspace();
      return;
    }
    await runOpShopAction(`opshop-route-group:${routeGroupId}`, async (context) => {
      await api.assignOpShopWorkspaceCountrysideRouteGroup(
        routeGroupId,
        {
          dispatch_date: context.dispatchDate,
          pickup_date: draft.pickup_date,
          assigned_driver_id: draft.assigned_driver_id,
          notes: draft.notes,
        },
      );
      if (isOpShopMutationCurrent(context)) {
        const { [routeGroupId]: _removed, ...remaining } = state.countrysideRouteGroupDrafts;
        state.countrysideRouteGroupDrafts = remaining;
        await loadOpShopRoute(context.route);
      }
    });
  }

  function changedOpShopAssignmentDrafts(pickups) {
    return (pickups || []).filter((pickup) => {
      if (pickup.assigned_to_locked) {
        return false;
      }
      if (!Object.prototype.hasOwnProperty.call(
        state.opshopAssignmentDrafts,
        pickup.pickup_task_id,
      )) {
        return false;
      }
      return state.opshopAssignmentDrafts[pickup.pickup_task_id] !== currentOpShopDriverId(pickup);
    });
  }

  function currentOpShopDriverId(pickup) {
    return pickup?.assigned_driver_id || pickup?.driver_id || "";
  }

  function lockedCountrysidePickup(routeGroupId, pickupDate) {
    return (state.opshopBoard?.opshop_pickups || []).find(
      (pickup) =>
        pickup.route_group_id === routeGroupId
        && pickup.pickup_date === pickupDate
        && pickup.assigned_to_locked,
    );
  }

  return {
    openOpShopAdvancePlanning,
    closeOpShopAdvancePlanning,
    updateOpShopAdvanceDate,
    reopenOpShopAdvanceRange,
    showStandardOpShopView,
    submitOpShopAdvancePlanning,
    updateOpShopAssignmentDraft,
    applyOpShopAssignmentChanges,
    unassignOpShopPickup,
    updateCountrysideRouteGroupDraft,
    assignCountrysideRouteGroup,
    changedOpShopAssignmentDrafts,
    currentOpShopDriverId,
  };
}
