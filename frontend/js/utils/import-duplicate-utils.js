export function importDuplicateConflictMessage(response) {
  const reasons = (response.skipped_rows || [])
    .filter((row) => row.duplicate_conflict && row.reason)
    .map((row) => row.reason);
  return [...new Set(reasons)].join(" ");
}
