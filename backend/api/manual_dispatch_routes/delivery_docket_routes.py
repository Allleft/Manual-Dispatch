from collections.abc import Callable
from typing import List

from fastapi import APIRouter, File, HTTPException, Request, UploadFile

from backend.schemas import (
    CommitDeliveryDocketDocxImportRequest,
    CreateOrderRequest,
    DeliveryDocketDocxPreviewResponse,
    to_dict,
)
from backend.services.manual_dispatch.delivery_docket_docx_parser import (
    DELIVERY_DOCKET_DUPLICATE_WARNING,
    current_melbourne_business_date,
    parse_delivery_docket_word_bytes,
    validate_delivery_docket_import_row,
    verified_split_docket_identity,
    with_duplicate_warning,
)
from backend.services.manual_dispatch.legacy_word_text import MAX_WORD_BYTES
from backend.services.manual_dispatch.import_duplicate_policy import find_import_duplicate_reason
from backend.services.manual_dispatch.delivery_suburb_region_service import (
    apply_delivery_area_preview,
)
from backend.services.manual_dispatch.workspace_migration_readiness_service import (
    WorkspaceMigrationRequiredError,
)
from backend.services.manual_dispatch_service import ManualDispatchService

from .common import operator_cookie_secret, to_http_exception, with_logbook_actor


MAX_DELIVERY_DOCKET_DOCX_FILES = 30
MAX_DELIVERY_DOCKET_IMPORT_ROWS = 30
SUPPORTED_DELIVERY_DOCKET_CONTENT_TYPES = {
    ".docx": {"application/vnd.openxmlformats-officedocument.wordprocessingml.document", "application/zip"},
    ".doc": {"application/msword", "application/x-ole-storage", "application/vnd.ms-word"},
}


def create_delivery_docket_router(
    get_service: Callable[[], ManualDispatchService],
    router: APIRouter = None,
) -> APIRouter:
    router = router or APIRouter()

    async def _preview_delivery_docket_docx_import(files):
        if not files:
            raise HTTPException(status_code=400, detail="At least one DOC or DOCX file is required.")
        if len(files) > MAX_DELIVERY_DOCKET_DOCX_FILES:
            raise HTTPException(
                status_code=413,
                detail=(
                    "Delivery Docket import accepts at most "
                    f"{MAX_DELIVERY_DOCKET_DOCX_FILES} files per batch."
                ),
            )

        rows = []
        repository = get_service().repository
        secret = operator_cookie_secret()
        seen_split_ids = set()
        seen_row_ids = set()
        import_date = current_melbourne_business_date()
        for uploaded_file in files:
            filename = uploaded_file.filename or "delivery-docket.docx"
            try:
                _validate_delivery_docket_upload_type(uploaded_file, filename)
                payload = await uploaded_file.read(MAX_WORD_BYTES + 1)
                if len(payload) > MAX_WORD_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail=(
                            "Delivery Docket file exceeds the "
                            f"{MAX_WORD_BYTES} byte limit: {filename}"
                        ),
                    )
                if not payload:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Delivery Docket file is empty: {filename}",
                    )
                parsed = parse_delivery_docket_word_bytes(payload, filename, import_date, split_proof_secret=secret)
                prefix, order_id = verified_split_docket_identity(parsed, secret)
                reason = find_import_duplicate_reason(
                    repository, parsed.invoice_number, split_prefix=prefix, split_order_id=order_id,
                )
                if reason or order_id in seen_split_ids:
                    parsed = with_duplicate_warning(parsed, reason or DELIVERY_DOCKET_DUPLICATE_WARNING)
                if order_id:
                    seen_split_ids.add(order_id)
                if parsed.row_id in seen_row_ids:
                    parsed.row_id += f"-{len(rows)}"
                seen_row_ids.add(parsed.row_id)
                rows.append(apply_delivery_area_preview(parsed))
            except ValueError as error:
                raise HTTPException(
                    status_code=400,
                    detail=f"Invalid Delivery Docket file {filename}: {error}",
                ) from error
            finally:
                await uploaded_file.close()
        return DeliveryDocketDocxPreviewResponse(rows=rows)

    def _commit_delivery_docket_docx_import(request, service):
        if len(request.rows or []) > MAX_DELIVERY_DOCKET_IMPORT_ROWS:
            raise HTTPException(
                status_code=413,
                detail=(
                    "Delivery Docket import accepts at most "
                    f"{MAX_DELIVERY_DOCKET_IMPORT_ROWS} rows per batch."
                ),
            )
        created_orders = []
        skipped_rows = []
        repository = service.repository
        secret = operator_cookie_secret()
        for row in request.rows or []:
            row_id = row.row_id or row.docket_number or row.source_filename or "row"
            if not row.selected:
                skipped_rows.append({"row_id": row_id, "reason": "Row was not selected for import."})
                continue
            validation = validate_delivery_docket_import_row(row)
            try:
                prefix, order_id = verified_split_docket_identity(row, secret)
                # Serialize duplicate checks and creation for each docket. The
                # order primary key also protects a split retry after cancellation.
                with repository._immediate_transaction():
                    reason = find_import_duplicate_reason(
                        repository, row.invoice_number, split_prefix=prefix, split_order_id=order_id,
                    )
                    if reason or row.is_duplicate:
                        skipped_rows.append({
                            "row_id": row_id, "reason": reason or DELIVERY_DOCKET_DUPLICATE_WARNING,
                            "duplicate_conflict": True,
                        })
                        continue
                    if not validation.importable:
                        skipped_rows.append({"row_id": row_id, "reason": "; ".join(validation.blocking_warnings)})
                        continue
                    order_request = CreateOrderRequest(
                        invoice_number=row.invoice_number,
                        invoice_date=row.invoice_date,
                        order_no=row.order_no,
                        company_name=row.company_name,
                        phone=row.phone,
                        delivery_address=row.delivery_address,
                        suburb=row.suburb,
                        postcode=row.postcode,
                        delivery_date=row.delivery_date,
                        zone=row.zone,
                        urgency=row.urgency,
                        preferred_driver_id=row.preferred_driver_id,
                        pallet_quantity=row.pallet_quantity,
                        loose_bags_quantity=row.loose_bags_quantity,
                        carton_quantity=row.carton_quantity,
                        start_time=row.start_time,
                        end_time=row.end_time,
                        note=row.note,
                        product_lines=row.product_lines,
                    )
                    if order_id:
                        created = service.delivery_application_service.create_delivery_order(
                            order_request, docket_order_id=order_id,
                        )
                    else:
                        created = service.create_delivery_order(order_request)
                created_orders.append(to_dict(created))
            except WorkspaceMigrationRequiredError:
                raise
            except ValueError as error:
                skipped_rows.append({"row_id": row_id, "reason": str(error)})

        return {
            "created_orders": created_orders,
            "skipped_rows": skipped_rows,
            "imported_count": len(created_orders),
            "skipped_count": len(skipped_rows),
        }

    @router.post(
        "/delivery/orders/import-delivery-docket-docx-preview",
    )
    async def preview_delivery_docket_docx_import(
        files: List[UploadFile] = File(...),
    ):
        return to_dict(await _preview_delivery_docket_docx_import(files))

    @router.post(
        "/delivery/orders/import-delivery-docket-docx-commit",
    )
    def commit_delivery_docket_docx_import(
        request: CommitDeliveryDocketDocxImportRequest,
        http_request: Request = None,
    ):
        service = get_service()
        try:
            service._ensure_workspace_ready("delivery")
            return with_logbook_actor(
                service,
                http_request,
                lambda: _commit_delivery_docket_docx_import(request, service),
            )
        except ValueError as error:
            raise to_http_exception(error) from error

    return router


def _validate_delivery_docket_upload_type(uploaded_file, filename):
    content_type = (uploaded_file.content_type or "").split(";", 1)[0].strip().lower()
    extension = "." + filename.lower().rsplit(".", 1)[-1] if "." in filename else ""
    allowed_types = SUPPORTED_DELIVERY_DOCKET_CONTENT_TYPES.get(extension)
    if allowed_types is None or content_type not in allowed_types | {"", "application/octet-stream"}:
        raise HTTPException(
            status_code=400,
            detail=(
                "Unsupported Delivery Docket upload type; DOC or DOCX files are required: "
                f"{filename}"
            ),
        )
