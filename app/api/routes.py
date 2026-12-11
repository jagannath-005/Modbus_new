import threading
import time
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, Query, UploadFile, status
from fastapi.responses import JSONResponse
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import (
    AcceptedRegister,
    IngestionJob,
    ModbusCommand,
    Product,
    ProductCommand,
    ProductRange,
    RangeReferenceData,
    Register,
    RejectedRegister,
    Vendor,
)
from app.db.session import get_db
from app.schemas.ingestion import (
    CommandOut,
    CommandUpdateRequest,
    CommitRequest,
    CommitResponse,
    PreviewResponse,
    ProductSummaryOut,
    RegisterOut,
    RegisterUpdateRequest,
    ReviewStatusUpdateRequest,
)
from app.services.ingestion_service import (
    clear_all_records_from_db,
    commit_job,
    create_preview_job,
    delete_product_command_from_db,
    delete_product_from_db,
    delete_product_register_from_db,
    process_staged_files,
    stage_uploaded_files,
    update_register_review_status,
    update_saved_command,
    update_saved_register,
)

router = APIRouter(prefix="/api", tags=["modbus-ingestion"])
_ASYNC_PREVIEW_LOCK = threading.Lock()
_ASYNC_PREVIEW_JOBS: dict[str, dict[str, Any]] = {}
_ASYNC_JOB_TTL_SECONDS = 1800.0


def _prune_async_jobs(now: float) -> None:
    expired = [
        jid
        for jid, info in _ASYNC_PREVIEW_JOBS.items()
        if info.get("status") != "processing" and (now - info.get("created_at", now)) > _ASYNC_JOB_TTL_SECONDS
    ]
    for jid in expired:
        _ASYNC_PREVIEW_JOBS.pop(jid, None)


def _run_async_preview_worker(
    job_id: UUID,
    saved_paths: list,
    vendor_name: str,
    range_name: str,
    parsed_models: list[str],
    bind: Any,
) -> None:
    WorkerSession = sessionmaker(bind=bind, autoflush=False, autocommit=False, expire_on_commit=False)
    worker_db = WorkerSession()
    job_key = str(job_id)
    try:
        preview = process_staged_files(
            job_id=job_id,
            saved_paths=saved_paths,
            vendor_name=vendor_name,
            range_name=range_name,
            requested_models=parsed_models,
            db=worker_db,
        )
        payload = preview.model_dump(mode="json")
        with _ASYNC_PREVIEW_LOCK:
            _ASYNC_PREVIEW_JOBS[job_key] = {
                "status": "done",
                "preview": payload,
                "created_at": time.monotonic(),
            }
    except HTTPException as exc:
        with _ASYNC_PREVIEW_LOCK:
            _ASYNC_PREVIEW_JOBS[job_key] = {
                "status": "error",
                "detail": str(exc.detail),
                "created_at": time.monotonic(),
            }
    except Exception as exc:
        with _ASYNC_PREVIEW_LOCK:
            _ASYNC_PREVIEW_JOBS[job_key] = {
                "status": "error",
                "detail": f"Processing failed: {exc}",
                "created_at": time.monotonic(),
            }
    finally:
        worker_db.close()


@router.get("/health")
def health_check(db: Session = Depends(get_db)) -> dict[str, str]:
    """Verify service and database connectivity."""
    try:
        db.execute(text("SELECT 1"))
        return {"status": "ok", "database": "connected"}
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Database unavailable: {exc}",
        ) from exc


@router.post("/ingest/preview", response_model=PreviewResponse)
async def ingest_preview(
    files: list[UploadFile] = File(...),
    vendor: str = Form(..., min_length=1),
    range_name: str = Form(..., min_length=1),
    models: str = Form("", description="Comma-separated product model names"),
    db: Session = Depends(get_db),
) -> PreviewResponse:
    """Upload Excel/CSV/PDF files, extract registers/coils/commands, run selection, and stage."""
    parsed_models = [m.strip() for m in models.split(",") if m.strip()]
    return await create_preview_job(
        files=files,
        vendor_name=vendor,
        range_name=range_name,
        requested_models=parsed_models,
        db=db,
    )


@router.post("/ingest/preview-async", status_code=status.HTTP_202_ACCEPTED)
async def ingest_preview_async(
    files: list[UploadFile] = File(...),
    vendor: str = Form(..., min_length=1),
    range_name: str = Form(..., min_length=1),
    models: str = Form("", description="Comma-separated product model names"),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """Stage uploads immediately, run parsing/triage/persistence in background, and return job_id."""
    parsed_models = [m.strip() for m in models.split(",") if m.strip()]
    job_id, saved_paths = await stage_uploaded_files(files)
    job_key = str(job_id)
    now = time.monotonic()
    with _ASYNC_PREVIEW_LOCK:
        _prune_async_jobs(now)
        _ASYNC_PREVIEW_JOBS[job_key] = {"status": "processing", "created_at": now}

    worker = threading.Thread(
        target=_run_async_preview_worker,
        args=(job_id, saved_paths, vendor, range_name, parsed_models, db.get_bind()),
        daemon=True,
    )
    worker.start()
    return {"job_id": job_key, "status": "processing"}


@router.get("/ingest/preview-status/{job_id}")
def get_async_preview_status(job_id: UUID) -> JSONResponse:
    """Poll background ingestion status and return the completed PreviewResponse once ready."""
    job_key = str(job_id)
    with _ASYNC_PREVIEW_LOCK:
        entry = _ASYNC_PREVIEW_JOBS.get(job_key)
        if entry is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Job {job_id} not found.")
        state = entry["status"]
        if state == "processing":
            return JSONResponse({"job_id": job_key, "status": "processing"})
        _ASYNC_PREVIEW_JOBS.pop(job_key, None)
        if state == "error":
            return JSONResponse({"job_id": job_key, "status": "error", "detail": entry.get("detail", "Preview failed")})
        return JSONResponse({"job_id": job_key, "status": "done", "preview": entry["preview"]})


@router.post("/ingest/commit/{job_id}", response_model=CommitResponse)
def ingest_commit(
    job_id: UUID,
    payload: CommitRequest = Body(default_factory=CommitRequest),
    db: Session = Depends(get_db),
) -> CommitResponse:
    """Confirm staged register/command selections and insert relational records into PostgreSQL."""
    return commit_job(job_id=job_id, commit_req=payload, db=db)


@router.get("/jobs/{job_id}")
def get_job(job_id: UUID, db: Session = Depends(get_db)) -> dict:
    """Retrieve a staged or committed ingestion job."""
    job = db.get(IngestionJob, job_id)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Job {job_id} not found.")
    return {
        "job_id": str(job.id),
        "status": job.status,
        "vendor_name": job.vendor_name,
        "range_name": job.range_name,
        "requested_models": job.requested_models,
        "source_files": job.source_files,
        "summary": job.summary,
        "staged_payload": job.staged_payload,
        "created_at": job.created_at,
        "committed_at": job.committed_at,
    }


@router.get("/products", response_model=list[ProductSummaryOut])
def list_products(
    vendor: str | None = Query(default=None),
    range_name: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> list[ProductSummaryOut]:
    """List persisted products with accepted_registers, rejected_registers, and command counts."""
    acc_reg_subq = (
        select(func.count(AcceptedRegister.id))
        .where(AcceptedRegister.product_id == Product.id)
        .correlate(Product)
        .scalar_subquery()
    )
    rej_reg_subq = (
        select(func.count(RejectedRegister.id))
        .where(RejectedRegister.product_id == Product.id)
        .correlate(Product)
        .scalar_subquery()
    )
    cmd_count_subq = (
        select(func.count(ProductCommand.id))
        .where(ProductCommand.product_id == Product.id)
        .correlate(Product)
        .scalar_subquery()
    )

    stmt = (
        select(
            Product.id,
            Product.model_name,
            Product.version,
            ProductRange.id.label("range_id"),
            ProductRange.name.label("range_name"),
            Vendor.id.label("vendor_id"),
            Vendor.name.label("vendor_name"),
            acc_reg_subq.label("accepted_register_count"),
            rej_reg_subq.label("rejected_register_count"),
            cmd_count_subq.label("command_count"),
        )
        .join(ProductRange, Product.range_id == ProductRange.id)
        .join(Vendor, ProductRange.vendor_id == Vendor.id)
        .order_by(Vendor.name, ProductRange.name, Product.model_name)
    )
    if vendor:
        stmt = stmt.where(Vendor.name.ilike(f"%{vendor.strip()}%"))
    if range_name:
        stmt = stmt.where(ProductRange.name.ilike(f"%{range_name.strip()}%"))

    rows = db.execute(stmt).all()
    return [
        ProductSummaryOut(
            product_id=row.id,
            model_name=row.model_name,
            version=row.version,
            range_id=row.range_id,
            range_name=row.range_name,
            vendor_id=row.vendor_id,
            vendor_name=row.vendor_name,
            register_count=(row.accepted_register_count or 0) + (row.rejected_register_count or 0),
            accepted_register_count=row.accepted_register_count or 0,
            rejected_register_count=row.rejected_register_count or 0,
            command_count=row.command_count or 0,
        )
        for row in rows
    ]


def _query_product_register_table(
    db: Session,
    table_cls: type[AcceptedRegister] | type[RejectedRegister],
    rev_status: str,
    product_id: int,
    register_type: str | None = None,
    category: str | None = None,
    chapter: str | None = None,
    access_mode: str | None = None,
    search: str | None = None,
) -> list[RegisterOut]:
    stmt = (
        select(Register, table_cls.selection_reason)
        .join(table_cls, table_cls.register_id == Register.id)
        .where(table_cls.product_id == product_id)
        .order_by(Register.register_type, Register.address, Register.id)
    )
    if register_type:
        stmt = stmt.where(Register.register_type == register_type.strip().lower())
    if access_mode:
        stmt = stmt.where(Register.access_mode == access_mode.strip().upper())
    if search:
        term = f"%{search.strip()}%"
        stmt = stmt.where(Register.display_name.ilike(term))

    out_list: list[RegisterOut] = []
    for reg, reason in db.execute(stmt).all():
        item = RegisterOut.model_validate(reg)
        item.review_status = rev_status
        item.selection_reason = reason
        out_list.append(item)
    return out_list


@router.get("/products/{product_id}/accepted-registers", response_model=list[RegisterOut])
def list_product_accepted_registers(
    product_id: int,
    register_type: str | None = Query(default=None),
    category: str | None = Query(default=None),
    chapter: str | None = Query(default=None),
    access_mode: str | None = Query(default=None),
    search: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> list[RegisterOut]:
    """List rows stored in accepted_registers for a product."""
    if db.get(Product, product_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found.")
    return _query_product_register_table(
        db, AcceptedRegister, "accepted", product_id, register_type, category, chapter, access_mode, search
    )


@router.get("/products/{product_id}/rejected-registers", response_model=list[RegisterOut])
def list_product_rejected_registers(
    product_id: int,
    register_type: str | None = Query(default=None),
    category: str | None = Query(default=None),
    chapter: str | None = Query(default=None),
    access_mode: str | None = Query(default=None),
    search: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> list[RegisterOut]:
    """List rows stored in rejected_registers for a product."""
    if db.get(Product, product_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found.")
    return _query_product_register_table(
        db, RejectedRegister, "rejected", product_id, register_type, category, chapter, access_mode, search
    )


@router.get("/products/{product_id}/registers", response_model=list[RegisterOut])
def list_product_registers(
    product_id: int,
    review_status: Literal["accepted", "rejected"] | None = Query(default=None),
    register_type: str | None = Query(default=None),
    category: str | None = Query(default=None),
    chapter: str | None = Query(default=None),
    access_mode: str | None = Query(default=None),
    search: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> list[RegisterOut]:
    """List registers from accepted_registers, rejected_registers, or both tables."""
    if db.get(Product, product_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found.")

    results: list[RegisterOut] = []
    if review_status in (None, "accepted"):
        results.extend(
            _query_product_register_table(
                db, AcceptedRegister, "accepted", product_id, register_type, category, chapter, access_mode, search
            )
        )
    if review_status in (None, "rejected"):
        results.extend(
            _query_product_register_table(
                db, RejectedRegister, "rejected", product_id, register_type, category, chapter, access_mode, search
            )
        )
    results.sort(key=lambda r: (r.register_type, r.address, r.id))
    return results


@router.get("/products/{product_id}/commands", response_model=list[CommandOut])
def list_product_commands(
    product_id: int,
    subsystem: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> list[CommandOut]:
    """List stored Modbus command instructions for a product."""
    if db.get(Product, product_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found.")

    stmt = (
        select(ModbusCommand, ProductCommand.selection_reason)
        .join(ProductCommand, ProductCommand.command_id == ModbusCommand.id)
        .where(ProductCommand.product_id == product_id)
        .order_by(ModbusCommand.command_number, ModbusCommand.id)
    )
    if subsystem:
        stmt = stmt.where(ModbusCommand.subsystem.ilike(f"%{subsystem.strip()}%"))

    results: list[CommandOut] = []
    for cmd, sel_reason in db.execute(stmt).all():
        out = CommandOut.model_validate(cmd)
        out.selection_reason = sel_reason
        results.append(out)
    return results


@router.patch("/products/{product_id}/registers/{register_id}", response_model=RegisterOut)
def patch_product_register(
    product_id: int,
    register_id: int,
    payload: RegisterUpdateRequest,
    db: Session = Depends(get_db),
) -> RegisterOut:
    """Manually edit a saved register's values (and optionally move between Accepted/Rejected)."""
    return update_saved_register(
        product_id=product_id,
        register_id=register_id,
        payload=payload,
        db=db,
    )


@router.patch("/products/{product_id}/registers/{register_id}/status")
def patch_product_register_status(
    product_id: int,
    register_id: int,
    payload: ReviewStatusUpdateRequest,
    db: Session = Depends(get_db),
) -> dict:
    """Physically move a register between accepted_registers and rejected_registers."""
    return update_register_review_status(
        product_id=product_id,
        register_id=register_id,
        review_status=payload.review_status,
        db=db,
    )


@router.patch("/products/{product_id}/commands/{command_id}", response_model=CommandOut)
def patch_product_command(
    product_id: int,
    command_id: int,
    payload: CommandUpdateRequest,
    db: Session = Depends(get_db),
) -> CommandOut:
    """Manually edit a saved command instruction's fields."""
    return update_saved_command(
        product_id=product_id,
        command_id=command_id,
        payload=payload,
        db=db,
    )


@router.get("/ranges/{range_id}/reference-data")
def list_range_reference_data(range_id: int, db: Session = Depends(get_db)) -> dict:
    """Return reference lookup tables (data types, unit codes) stored for a product range."""
    rows = db.scalars(
        select(RangeReferenceData).where(RangeReferenceData.range_id == range_id)
    ).all()
    return {row.ref_type: row.entries for row in rows}


@router.delete("/products/{product_id}")
def delete_product(product_id: int, db: Session = Depends(get_db)) -> dict:
    """Delete a stored product and prune unreferenced registers, commands, and empty parents."""
    return delete_product_from_db(product_id=product_id, db=db)


@router.delete("/products/{product_id}/registers/{register_id}")
def delete_product_register(
    product_id: int,
    register_id: int,
    db: Session = Depends(get_db),
) -> dict:
    """Delete a single register link for a product (and prune orphaned register definition)."""
    return delete_product_register_from_db(product_id=product_id, register_id=register_id, db=db)


@router.delete("/products/{product_id}/commands/{command_id}")
def delete_product_command(
    product_id: int,
    command_id: int,
    db: Session = Depends(get_db),
) -> dict:
    """Delete a single command link for a product (and prune orphaned command definition)."""
    return delete_product_command_from_db(product_id=product_id, command_id=command_id, db=db)


@router.delete("/records")
def clear_all_records(db: Session = Depends(get_db)) -> dict:
    """Delete all stored Modbus records and ingestion jobs from PostgreSQL."""
    return clear_all_records_from_db(db=db)
