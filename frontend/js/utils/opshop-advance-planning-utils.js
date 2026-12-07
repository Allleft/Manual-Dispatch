const LAST_RANGE_KEY = "manual-dispatch.opshop-advance-range";

function isIsoDate(value) {
  if (!/^(?!0000)\d{4}-\d{2}-\d{2}$/.test(value)) return false;
  const date = new Date(`${value}T00:00:00Z`);
  return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === value;
}

export function validOpShopAdvanceRange(range, limits) {
  if (!range || !isIsoDate(range.start_date) || !isIsoDate(range.end_date)) return false;
  const { start_date: start, end_date: end } = range;
  return start <= end && (limits
    ? start >= limits.business_date && end <= limits.latest_date
    : (Date.parse(end) - Date.parse(start)) / 86400000 <= 30);
}

export function savedOpShopAdvanceRange() {
  try {
    const range = JSON.parse(globalThis.sessionStorage?.getItem(LAST_RANGE_KEY) || "null");
    return validOpShopAdvanceRange(range) ? { start_date: range.start_date, end_date: range.end_date } : null;
  } catch {
    return null;
  }
}

export function rememberOpShopAdvanceRange(range) {
  try {
    globalThis.sessionStorage?.setItem(LAST_RANGE_KEY, JSON.stringify(range));
  } catch {
    // The active range still works when browser storage is unavailable.
  }
}
