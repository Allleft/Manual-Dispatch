import { createWorkspaceModal } from "../delivery/delivery-renderer-utils.js";
import { createActionButton, createStatus } from "./opshop-renderer-utils.js";
import { savedOpShopAdvanceRange } from "../../utils/opshop-advance-planning-utils.js";

export function appendAdvancePlanningControls(toolbar, state, actions) {
  toolbar.append(createActionButton("Advance Planning", actions.openOpShopAdvancePlanning));
  if (savedOpShopAdvanceRange()) {
    toolbar.append(createActionButton("Reopen last range", actions.reopenOpShopAdvanceRange));
  }
  if (state.opshopAdvanceRange) {
    toolbar.append(createActionButton("Standard View", actions.showStandardOpShopView));
  }
}

export function createAdvancePlanningSummary(range, result) {
  const content = document.createElement("section");
  content.className = "workspace-context-panel workspace-context-panel-opshop";
  const title = document.createElement("h3");
  title.textContent = `Advance Planning View · ${range.start_date} to ${range.end_date}`;
  content.append(title);
  if (result) {
    const message = result.occurrences_due === 0
      ? "No Regular pickups due in this range."
      : `${result.tasks_created} Regular pickups created. ${result.tasks_existing} existing pickups preserved. `
        + `${result.tasks_assigned} assigned by template defaults.`;
    content.append(createStatus(message, "success"));
    const details = { ...result.skip_reasons, ...result.warnings };
    delete details.EXISTING_TASK;
    if (Object.keys(details).length) {
      const list = document.createElement("ul");
      for (const [reason, count] of Object.entries(details)) {
        const item = document.createElement("li");
        item.textContent = `${reason.replaceAll("_", " ").toLowerCase()}: ${count}`;
        list.append(item);
      }
      content.append(list);
    }
  }
  return content;
}

export function createAdvancePlanningModal(draft, busy, actions) {
  const modal = createWorkspaceModal("Advance Pickup Planning", actions.closeOpShopAdvancePlanning, {
    eyebrow: "OP SHOP Pickup",
    subtitle: "Prepare scheduled Regular pickups for future dates. Existing pickups and saved collections are preserved.",
    iconName: "calendar",
    closeDisabled: busy,
  });
  const body = modal.querySelector(".workspace-modal-body");
  if (draft.loading) body.append(createStatus("Loading Melbourne date limits…", "loading"));
  if (draft.error) body.append(createStatus(draft.error, "error"));
  const controls = document.createElement("div");
  controls.className = "workspace-action-row";
  controls.append(createActionButton("Cancel", actions.closeOpShopAdvancePlanning, { disabled: busy }));
  if (draft.limits) {
    const form = document.createElement("form");
    form.className = "workspace-stack";
    const summary = document.createElement("p");
    const dates = {};
    const updateSummary = () => {
      summary.textContent = `${dates.start_date.value || "From Date"} to ${dates.end_date.value || "To Date"} (inclusive)`;
    };
    const fields = document.createElement("div");
    fields.className = "workspace-action-row";
    for (const [key, labelText] of [["start_date", "From Date"], ["end_date", "To Date"]]) {
      const label = document.createElement("label");
      label.className = "workspace-date-control";
      label.textContent = labelText;
      const date = document.createElement("input");
      dates[key] = date;
      date.type = "date";
      date.value = draft[key];
      date.min = draft.limits.business_date;
      date.max = draft.limits.latest_date;
      date.required = true;
      date.disabled = busy;
      date.addEventListener("input", () => {
        actions.updateOpShopAdvanceDate(key, date.value);
        updateSummary();
      });
      label.append(date);
      fields.append(label);
    }
    const submit = (generate) => {
      if (form.reportValidity()) actions.submitOpShopAdvancePlanning(generate);
    };
    form.addEventListener("submit", (event) => { event.preventDefault(); submit(true); });
    summary.setAttribute("aria-live", "polite");
    updateSummary();
    controls.append(
      createActionButton("View Pickups", () => submit(false), { disabled: busy }),
      createActionButton(busy ? "Generating…" : "Generate Pickups", () => submit(true), { primary: true, disabled: busy }),
    );
    form.append(fields, summary, controls);
    body.append(form);
  } else {
    body.append(controls);
  }
  return modal;
}
