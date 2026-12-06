import re


DUPLICATE_INVOICE_WARNING = "Duplicate invoice number already exists."
SPLIT_DOCKET_ORDER_ID_PREFIX = "ORD-DOCKET-"
_SPLIT_ORDER_ID = re.compile(rf"{SPLIT_DOCKET_ORDER_ID_PREFIX}[0-9a-f]{{32}}-[1-9][0-9]?")


def find_import_duplicate_reason(repository, invoice_number, *, split_prefix=None, split_order_id=None):
    """Return the current blocker for an invoice import, if any."""
    if split_order_id and repository.get_order(split_order_id):
        return DUPLICATE_INVOICE_WARNING
    if not invoice_number:
        return None

    orders = repository.find_orders_by_invoice_number(invoice_number)
    if split_prefix:
        # Only verified members of the same group may coexist. Other orders
        # can represent cargo already delivered or frozen in a Run Sheet.
        conflict = next((order for order in orders if not order.order_id.startswith(split_prefix)), None)
        if conflict:
            return _conflict_warning(conflict)
    else:
        split_order = next((order for order in orders if _SPLIT_ORDER_ID.fullmatch(order.order_id)), None)
        if split_order:
            return _conflict_warning(split_order)
        if any(order.status == "ACTIVE" for order in orders):
            return DUPLICATE_INVOICE_WARNING
    return None


def _conflict_warning(order):
    kind = "split Delivery Docket order" if _SPLIT_ORDER_ID.fullmatch(order.order_id) else "order"
    return (
        f"Duplicate import blocked for invoice {order.invoice_number}: "
        f"existing {kind} {order.order_id} ({order.status}). "
        "Review the existing order and confirm which deliveries it covers before importing."
    )
