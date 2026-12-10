from datetime import datetime, timezone
import gc
import hashlib
import json
from pathlib import Path
from typing import Any, Sequence
import uuid

from fastapi import HTTPException, UploadFile, status
from sqlalchemy import delete, insert, select, update
from sqlalchemy.orm import Session

from app.config import get_settings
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
from app.schemas.ingestion import (
    CommandCandidateSchema,
    CommitRequest,
    CommitResponse,
    FileParseSummary,
    PreviewResponse,
    RegisterCandidateSchema,
    RegisterOut,
    RegisterUpdateRequest,
)
from app.services.parsers.base import (
    ExtractedCommandCandidate,
    ExtractedRegisterCandidate,
    normalize_access_mode,
    normalize_data_type,
    parse_range_bounds,
)
from app.services.parsers.excel_parser import parse_excel_file
from app.services.parsers.llm_fallback import extract_registers_via_llm
from app.services.parsers.pdf_parser import extract_pdf_pages_text, parse_pdf_file
from app.services.selection_service import (
    select_and_classify_candidates,
    select_and_classify_commands,
)

EXCEL_EXTENSIONS = {".xlsx", ".xlsm", ".xls", ".csv"}
PDF_EXTENSIONS = {".pdf"}


async def stage_uploaded_files(
    files: Sequence[UploadFile],
) -> tuple[uuid.UUID, list[Path]]:
    """Validate and persist uploaded files into a per-job staging directory."""
    if not files:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="At least one file is required.")

    settings = get_settings()
    job_id = uuid.uuid4()
    job_dir = settings.upload_dir / str(job_id)
    job_dir.mkdir(parents=True, exist_ok=True)

    max_bytes = settings.max_upload_mb * 1024 * 1024
    saved_paths: list[Path] = []
    for upload in files:
        filename = Path(upload.filename or "upload").name
        suffix = Path(filename).suffix.lower()
        if suffix not in EXCEL_EXTENSIONS and suffix not in PDF_EXTENSIONS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unsupported file type '{suffix}' for '{filename}'. Allowed: .xlsx, .xlsm, .xls, .csv, .pdf",
            )

        content = await upload.read()
        if len(content) > max_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_ENTITY_TOO_LARGE,
                detail=f"File '{filename}' exceeds max upload size of {settings.max_upload_mb} MB.",
            )

        saved_path = job_dir / filename
        saved_path.write_bytes(content)
        saved_paths.append(saved_path)
    return job_id, saved_paths


async def create_preview_job(
    files: Sequence[UploadFile],
    vendor_name: str,
    range_name: str,
    requested_models: list[str],
    db: Session,
) -> PreviewResponse:
    """
    Extract uploaded files, dynamically determine important fields, auto-commit
    complete valid rows directly to DB ('accepted') + auto-rejected rows ('rejected'),
    and stage only incomplete rows needing preview.
    """
    job_id, saved_paths = await stage_uploaded_files(files)
    return process_staged_files(
        job_id=job_id,
        saved_paths=saved_paths,
        vendor_name=vendor_name,
        range_name=range_name,
        requested_models=requested_models,
        db=db,
    )


def process_staged_files(
    job_id: uuid.UUID,
    saved_paths: Sequence[Path],
    vendor_name: str,
    range_name: str,
    requested_models: list[str],
    db: Session,
) -> PreviewResponse:
    """Parse already-staged files, run field triage, persist auto-classified rows, and return preview."""
    settings = get_settings()
    raw_candidates: list[ExtractedRegisterCandidate] = []
    raw_commands: list[ExtractedCommandCandidate] = []
    merged_ref_tables: dict[str, list[dict[str, Any]]] = {}
    file_metadata: list[dict] = []
    per_file_info: dict[str, tuple[str, list[str], list[str]]] = {}

    for saved_path in saved_paths:
        filename = saved_path.name
        suffix = saved_path.suffix.lower()

        if suffix in EXCEL_EXTENSIONS:
            file_type = "csv" if suffix == ".csv" else "excel"
            cands, cmds, ref_tables, detected_models, warnings = parse_excel_file(
                saved_path, requested_models
            )
            raw_commands.extend(cmds)
            for ref_key, entries in ref_tables.items():
                merged_ref_tables.setdefault(ref_key, []).extend(entries)
        else:
            file_type = "pdf"
            pdf_model = _resolve_pdf_product_model(filename, requested_models, range_name)
            cands, cmds, ref_tables, detected_models, low_conf_pages, warnings = parse_pdf_file(
                saved_path, pdf_model, requested_models=requested_models
            )
            if low_conf_pages and settings.llm_fallback_enabled and settings.llm_api_key:
                page_texts = extract_pdf_pages_text(saved_path, low_conf_pages)
                llm_cands, llm_warnings = extract_registers_via_llm(page_texts, filename, pdf_model)
                cands.extend(llm_cands)
                warnings.extend(llm_warnings)
                if llm_cands and pdf_model not in detected_models:
                    detected_models.append(pdf_model)
            raw_commands.extend(cmds)
            for ref_key, entries in ref_tables.items():
                merged_ref_tables.setdefault(ref_key, []).extend(entries)

        raw_candidates.extend(cands)
        cands.clear()
        per_file_info[filename] = (file_type, detected_models, warnings)
        file_metadata.append(
            {
                "filename": filename,
                "file_type": file_type,
                "path": str(saved_path),
                "detected_models": detected_models,
            }
        )

    triaged_candidates, reg_reports = select_and_classify_candidates(raw_candidates)
    triaged_commands, cmd_report = select_and_classify_commands(raw_commands)
    raw_candidates.clear()
    raw_commands.clear()
    gc.collect()

    analysis_list = [r.to_dict() for r in reg_reports.values()]
    if cmd_report is not None:
        analysis_list.append(cmd_report.to_dict())

    auto_accepted_regs = [c for c in triaged_candidates if c.triage_status == "auto_accepted"]
    preview_regs = [c for c in triaged_candidates if c.triage_status == "needs_preview"]
    auto_rejected_regs = [c for c in triaged_candidates if c.triage_status == "auto_rejected"]

    auto_accepted_cmds = [c for c in triaged_commands if c.triage_status == "auto_accepted"]
    preview_cmds = [c for c in triaged_commands if c.triage_status == "needs_preview"]
    auto_rejected_cmds = [c for c in triaged_commands if c.triage_status == "auto_rejected"]

    total_candidates = len(triaged_candidates)
    total_commands = len(triaged_commands)
    auto_accepted_reg_count = len(auto_accepted_regs)
    preview_reg_count = len(preview_regs)
    auto_rejected_reg_count = len(auto_rejected_regs)
    auto_accepted_cmd_count = len(auto_accepted_cmds)
    preview_cmd_count = len(preview_cmds)

    file_summaries: list[FileParseSummary] = []
    for filename, (file_type, detected_models, warnings) in per_file_info.items():
        matching = [c for c in triaged_candidates if c.source_file == filename]
        matching_cmds = [cm for cm in triaged_commands if cm.source_file == filename]
        acc_count = sum(1 for c in matching if c.triage_status == "auto_accepted")
        pend_count = sum(1 for c in matching if c.triage_status == "needs_preview")
        rej_count = sum(1 for c in matching if c.triage_status == "auto_rejected")
        file_summaries.append(
            FileParseSummary(
                filename=filename,
                file_type=file_type,
                detected_models=detected_models,
                total_extracted=len(matching),
                selected_count=acc_count,
                pending_preview_count=pend_count,
                rejected_count=rej_count,
                commands_extracted=len(matching_cmds),
                warnings=warnings,
            )
        )

    triaged_candidates.clear()
    triaged_commands.clear()

    has_pending_preview = bool(preview_regs or preview_cmds)
    now = datetime.now(timezone.utc)
    staged_payload = {
        "candidates": [c.model_dump(mode="json") for c in preview_regs],
        "commands": [cm.model_dump(mode="json") for cm in preview_cmds],
        "reference_tables": merged_ref_tables,
        "files": [f.model_dump(mode="json") for f in file_summaries],
        "important_fields_analysis": analysis_list,
    }
    summary = {
        "total_candidates": total_candidates,
        "auto_accepted_registers": auto_accepted_reg_count,
        "pending_preview_registers": preview_reg_count,
        "auto_rejected_registers": auto_rejected_reg_count,
        "total_commands": total_commands,
        "auto_accepted_commands": auto_accepted_cmd_count,
        "pending_preview_commands": preview_cmd_count,
    }

    job = IngestionJob(
        id=job_id,
        status="staged" if has_pending_preview else "committed",
        vendor_name=vendor_name.strip(),
        range_name=range_name.strip(),
        requested_models=requested_models,
        source_files=file_metadata,
        staged_payload=staged_payload,
        summary=summary,
        committed_at=None if has_pending_preview else now,
    )
    db.add(job)
    db.flush()

    direct_reg_batch = [(c, "accepted") for c in auto_accepted_regs] + [
        (c, "rejected") for c in auto_rejected_regs
    ]
    direct_cmd_batch = [(c, "accepted") for c in auto_accepted_cmds] + [
        (c, "rejected") for c in auto_rejected_cmds
    ]
    auto_accepted_regs.clear()
    auto_rejected_regs.clear()
    auto_accepted_cmds.clear()
    auto_rejected_cmds.clear()

    if direct_reg_batch or direct_cmd_batch or merged_ref_tables:
        persist_res = _persist_records_batch(
            db=db,
            vendor_name=vendor_name.strip(),
            range_name=range_name.strip(),
            register_items=direct_reg_batch,
            command_items=direct_cmd_batch,
            reference_tables=merged_ref_tables,
            job_id=job.id,
        )
        direct_reg_batch.clear()
        direct_cmd_batch.clear()
        job.summary = {
            **job.summary,
            "direct_registers_upserted": persist_res["registers_upserted"],
            "direct_relations_saved": persist_res["relations_saved"],
            "direct_commands_upserted": persist_res["commands_upserted"],
            "direct_command_relations_saved": persist_res["command_relations_saved"],
        }

    db.commit()
    gc.collect()

    return PreviewResponse(
        job_id=job.id,
        status=job.status,
        vendor_name=job.vendor_name,
        range_name=job.range_name,
        requested_models=job.requested_models,
        files=file_summaries,
        total_candidates=total_candidates,
        selected_candidates=auto_accepted_reg_count + preview_reg_count,
        auto_accepted_registers=auto_accepted_reg_count,
        pending_preview_registers=preview_reg_count,
        auto_rejected_registers=auto_rejected_reg_count,
        total_commands=total_commands,
        selected_commands=auto_accepted_cmd_count + preview_cmd_count,
        auto_accepted_commands=auto_accepted_cmd_count,
        pending_preview_commands=preview_cmd_count,
        important_fields_analysis=analysis_list,
        candidates=preview_regs,
        commands=preview_cmds,
        reference_tables=merged_ref_tables,
    )


def commit_job(
    job_id: uuid.UUID,
    commit_req: CommitRequest,
    db: Session,
) -> CommitResponse:
    """Persist human preview decisions into PostgreSQL (checked -> accepted, unchecked -> rejected)."""
    job = db.get(IngestionJob, job_id)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Job {job_id} not found.")
    if job.status == "committed":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Job {job_id} has already been committed.",
        )

    candidates = [
        RegisterCandidateSchema.model_validate(item)
        for item in job.staged_payload.get("candidates", [])
    ]
    commands = [
        CommandCandidateSchema.model_validate(item)
        for item in job.staged_payload.get("commands", [])
    ]

    decision_map = {d.candidate_id: d for d in (commit_req.decisions or [])}
    cmd_decision_map = {d.candidate_id: d for d in (commit_req.command_decisions or [])}

    reg_batch: list[tuple[RegisterCandidateSchema, str]] = []
    for cand in candidates:
        decision = decision_map.get(cand.candidate_id)
        edited_fields = False
        if decision is not None:
            edited_fields = _apply_register_edits(cand, decision, decision.model_fields_set)
            if "review_status" in decision.model_fields_set and decision.review_status is not None:
                review_status = decision.review_status
                cand.is_selected = review_status == "accepted"
            else:
                cand.is_selected = decision.is_selected
                review_status = "accepted" if cand.is_selected else "rejected"
        else:
            review_status = "accepted" if cand.is_selected else "rejected"

        if review_status == "accepted" and (edited_fields or cand.selection_reason.startswith("missing:")):
            cand.selection_reason = "user_edited_accepted" if edited_fields else "user_accepted"
        elif review_status == "rejected":
            cand.selection_reason = "user_rejected"
        reg_batch.append((cand, review_status))

    cmd_batch: list[tuple[CommandCandidateSchema, str]] = []
    for cmd in commands:
        c_dec = cmd_decision_map.get(cmd.candidate_id)
        if c_dec is not None:
            cmd.is_selected = c_dec.is_selected
        review_status = "accepted" if cmd.is_selected else "rejected"
        if review_status == "accepted" and cmd.selection_reason.startswith("missing:"):
            cmd.selection_reason = "user_accepted"
        elif review_status == "rejected":
            cmd.selection_reason = "user_rejected"
        cmd_batch.append((cmd, review_status))

    if not reg_batch and not cmd_batch:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No preview registers or commands pending commit.",
        )

    vendor_name = (commit_req.vendor_name or job.vendor_name).strip()
    range_name = (commit_req.range_name or job.range_name).strip()

    persist_res = _persist_records_batch(
        db=db,
        vendor_name=vendor_name,
        range_name=range_name,
        register_items=reg_batch,
        command_items=cmd_batch,
        reference_tables=job.staged_payload.get("reference_tables") or {},
        job_id=job.id,
    )

    now = datetime.now(timezone.utc)
    job.status = "committed"
    job.committed_at = now
    job.summary = {
        **job.summary,
        "committed_preview_registers": len(reg_batch),
        "registers_upserted": persist_res["registers_upserted"],
        "relations_saved": persist_res["relations_saved"],
        "commands_upserted": persist_res["commands_upserted"],
        "command_relations_saved": persist_res["command_relations_saved"],
    }
    db.commit()

    products_saved = [
        {"product_id": p.id, "model_name": p.model_name}
        for p in persist_res["products_by_model"].values()
    ]

    return CommitResponse(
        job_id=job.id,
        status=job.status,
        vendor_id=persist_res["vendor"].id,
        vendor_name=persist_res["vendor"].name,
        range_id=persist_res["product_range"].id,
        range_name=persist_res["product_range"].name,
        products_saved=products_saved,
        registers_upserted=persist_res["registers_upserted"],
        relations_saved=persist_res["relations_saved"],
        commands_upserted=persist_res["commands_upserted"],
        command_relations_saved=persist_res["command_relations_saved"],
        committed_at=now,
    )


def _persist_records_batch(
    db: Session,
    vendor_name: str,
    range_name: str,
    register_items: list[tuple[RegisterCandidateSchema, str]],
    command_items: list[tuple[CommandCandidateSchema, str]],
    reference_tables: dict[str, list[dict[str, Any]]],
    job_id: uuid.UUID,
) -> dict[str, Any]:
    """Batch-upsert Vendor, Range, Products, Registers, Commands, ReferenceData, and relations."""
    vendor = _get_or_create_vendor(db, vendor_name)
    product_range = _get_or_create_range(db, vendor.id, range_name)

    products_by_model: dict[str, Product] = {}
    for cand, _ in register_items:
        if cand.product_model not in products_by_model:
            products_by_model[cand.product_model] = _get_or_create_product(
                db, product_range.id, cand.product_model
            )
    for cmd, _ in command_items:
        if cmd.product_model not in products_by_model:
            products_by_model[cmd.product_model] = _get_or_create_product(
                db, product_range.id, cmd.product_model
            )
    db.flush()

    # Batch-upsert Register rows using lightweight SQLAlchemy Core inserts
    cand_hashes = [
        (cand, rev_status, compute_register_content_hash(cand))
        for cand, rev_status in register_items
    ]
    unique_hashes = list({h for _, _, h in cand_hashes})
    reg_id_by_hash: dict[str, int] = {}
    for i in range(0, len(unique_hashes), 800):
        chunk = unique_hashes[i : i + 800]
        for reg_id, chash in db.execute(
            select(Register.id, Register.content_hash).where(Register.content_hash.in_(chunk))
        ).all():
            reg_id_by_hash[chash] = reg_id

    new_reg_dicts: list[dict[str, Any]] = []
    seen_new_hashes: set[str] = set()
    for cand, _, content_hash in cand_hashes:
        if content_hash not in reg_id_by_hash and content_hash not in seen_new_hashes:
            seen_new_hashes.add(content_hash)
            new_reg_dicts.append(
                {
                    "address": cand.address,
                    "address_end": cand.address_end,
                    "register_type": cand.register_type,
                    "function_code": cand.function_code,
                    "name": cand.name,
                    "description": cand.description,
                    "data_type": cand.data_type,
                    "size_words": cand.size_words,
                    "scale_factor": cand.scale_factor,
                    "unit": cand.unit,
                    "access_mode": cand.access_mode,
                    "chapter": cand.chapter,
                    "category": cand.category,
                    "default_value": cand.default_value,
                    "range_min": cand.range_min,
                    "range_max": cand.range_max,
                    "range_raw": cand.range_raw,
                    "non_volatile": cand.non_volatile,
                    "reference_register": cand.reference_register,
                    "bit_position": cand.bit_position,
                    "enum_or_bitmask": cand.enum_or_bitmask,
                    "extra_fields": cand.extra_fields or None,
                    "content_hash": content_hash,
                }
            )

    registers_upserted = len(new_reg_dicts)
    for i in range(0, len(new_reg_dicts), 1000):
        chunk = new_reg_dicts[i : i + 1000]
        for reg_id, chash in db.execute(
            insert(Register).returning(Register.id, Register.content_hash), chunk
        ).all():
            reg_id_by_hash[chash] = reg_id

    # Upsert AcceptedRegister & RejectedRegister into separate PostgreSQL tables
    product_ids = [p.id for p in products_by_model.values()]
    accepted_items = [(c, h) for c, rev_status, h in cand_hashes if rev_status == "accepted"]
    rejected_items = [(c, h) for c, rev_status, h in cand_hashes if rev_status != "accepted"]

    relations_saved = _upsert_register_bucket(
        db=db,
        target_cls=AcceptedRegister,
        opposite_cls=RejectedRegister,
        items=accepted_items,
        products_by_model=products_by_model,
        reg_id_by_hash=reg_id_by_hash,
        product_ids=product_ids,
        job_id=job_id,
    )
    relations_saved += _upsert_register_bucket(
        db=db,
        target_cls=RejectedRegister,
        opposite_cls=AcceptedRegister,
        items=rejected_items,
        products_by_model=products_by_model,
        reg_id_by_hash=reg_id_by_hash,
        product_ids=product_ids,
        job_id=job_id,
    )

    # Batch-upsert ModbusCommand rows and single-table ProductCommand relations
    cmd_hashes = [
        (cmd, compute_command_content_hash(cmd))
        for cmd, _ in command_items
    ]
    unique_cmd_hashes = list({h for _, h in cmd_hashes})
    cmd_by_hash: dict[str, ModbusCommand] = {}
    for i in range(0, len(unique_cmd_hashes), 1000):
        chunk = unique_cmd_hashes[i : i + 1000]
        for db_cmd in db.scalars(
            select(ModbusCommand).where(ModbusCommand.content_hash.in_(chunk))
        ).all():
            cmd_by_hash[db_cmd.content_hash] = db_cmd

    new_commands: list[ModbusCommand] = []
    for cmd, cmd_hash in cmd_hashes:
        if cmd_hash not in cmd_by_hash:
            db_cmd = ModbusCommand(
                command_number=cmd.command_number,
                command_tag=cmd.command_tag,
                command_name=cmd.command_name,
                subsystem=cmd.subsystem,
                parameters=cmd.parameters,
                user_notes=cmd.user_notes,
                unprotected_allowed=cmd.unprotected_allowed,
                extra_fields=cmd.extra_fields or None,
                content_hash=cmd_hash,
            )
            new_commands.append(db_cmd)
            cmd_by_hash[cmd_hash] = db_cmd

    commands_upserted = len(new_commands)
    if new_commands:
        db.add_all(new_commands)
        db.flush()

    existing_cmd_rels: dict[tuple[int, int], ProductCommand] = {}
    if product_ids:
        for rel in db.scalars(
            select(ProductCommand).where(ProductCommand.product_id.in_(product_ids))
        ).all():
            existing_cmd_rels[(rel.product_id, rel.command_id)] = rel

    new_cmd_rels: list[ProductCommand] = []
    command_relations_saved = 0
    for cmd, cmd_hash in cmd_hashes:
        product = products_by_model[cmd.product_model]
        db_cmd = cmd_by_hash[cmd_hash]
        rel_key = (product.id, db_cmd.id)
        existing_cmd_rel = existing_cmd_rels.get(rel_key)
        if existing_cmd_rel is None:
            new_cmd_rel = ProductCommand(
                product_id=product.id,
                command_id=db_cmd.id,
                job_id=job_id,
                is_selected=cmd.is_selected,
                selection_reason=cmd.selection_reason[:118],
                support_marker=cmd.support_marker,
            )
            new_cmd_rels.append(new_cmd_rel)
            existing_cmd_rels[rel_key] = new_cmd_rel
            command_relations_saved += 1
        else:
            existing_cmd_rel.job_id = job_id
            existing_cmd_rel.is_selected = cmd.is_selected
            existing_cmd_rel.selection_reason = cmd.selection_reason[:118]
            existing_cmd_rel.support_marker = cmd.support_marker

    if new_cmd_rels:
        db.add_all(new_cmd_rels)

    for ref_type, entries in (reference_tables or {}).items():
        if not entries:
            continue
        existing_ref = db.scalar(
            select(RangeReferenceData).where(
                RangeReferenceData.range_id == product_range.id,
                RangeReferenceData.ref_type == ref_type,
            )
        )
        if existing_ref is None:
            db.add(RangeReferenceData(range_id=product_range.id, ref_type=ref_type, entries=entries))
        else:
            existing_ref.entries = entries

    db.flush()
    return {
        "vendor": vendor,
        "product_range": product_range,
        "products_by_model": products_by_model,
        "registers_upserted": registers_upserted,
        "relations_saved": relations_saved,
        "commands_upserted": commands_upserted,
        "command_relations_saved": command_relations_saved,
    }


def _upsert_register_bucket(
    db: Session,
    target_cls: type[AcceptedRegister] | type[RejectedRegister],
    opposite_cls: type[AcceptedRegister] | type[RejectedRegister],
    items: list[tuple[RegisterCandidateSchema, str]],
    products_by_model: dict[str, Product],
    reg_id_by_hash: dict[str, int],
    product_ids: list[int],
    job_id: uuid.UUID,
) -> int:
    """Upsert register links into accepted_registers or rejected_registers via Core bulk ops."""
    if not items:
        return 0

    existing_ids: dict[tuple[int, int], int] = {}
    if product_ids:
        for row_id, pid, rid in db.execute(
            select(target_cls.id, target_cls.product_id, target_cls.register_id).where(
                target_cls.product_id.in_(product_ids)
            )
        ).all():
            existing_ids[(pid, rid)] = row_id

    to_add: list[dict[str, Any]] = []
    seen_new: set[tuple[int, int]] = set()
    updates_by_meta: dict[tuple[str, str | None], list[int]] = {}
    opposite_by_prod: dict[int, list[int]] = {}

    for cand, content_hash in items:
        pid = products_by_model[cand.product_model].id
        rid = reg_id_by_hash[content_hash]
        rel_key = (pid, rid)
        opposite_by_prod.setdefault(pid, []).append(rid)

        reason = cand.selection_reason[:118]
        existing_id = existing_ids.get(rel_key)
        if existing_id is None:
            if rel_key not in seen_new:
                seen_new.add(rel_key)
                to_add.append(
                    {
                        "product_id": pid,
                        "register_id": rid,
                        "job_id": job_id,
                        "selection_reason": reason,
                        "support_marker": cand.support_marker,
                    }
                )
        else:
            updates_by_meta.setdefault((reason, cand.support_marker), []).append(existing_id)

    for i in range(0, len(to_add), 2000):
        db.execute(insert(target_cls), to_add[i : i + 2000])

    for (reason, marker), row_ids in updates_by_meta.items():
        for i in range(0, len(row_ids), 800):
            db.execute(
                update(target_cls)
                .where(target_cls.id.in_(row_ids[i : i + 800]))
                .values(job_id=job_id, selection_reason=reason, support_marker=marker)
            )

    # Remove any matching rows in the opposite table so a register is never in both
    for pid, rids in opposite_by_prod.items():
        for i in range(0, len(rids), 800):
            db.execute(
                delete(opposite_cls).where(
                    opposite_cls.product_id == pid,
                    opposite_cls.register_id.in_(rids[i : i + 800]),
                )
            )

    return len(to_add)


def update_register_review_status(
    product_id: int,
    register_id: int,
    review_status: str,
    db: Session,
) -> dict[str, Any]:
    """Physically move a saved register link between accepted_registers and rejected_registers."""
    source_cls = RejectedRegister if review_status == "accepted" else AcceptedRegister
    target_cls = AcceptedRegister if review_status == "accepted" else RejectedRegister

    source_row = db.scalar(
        select(source_cls).where(
            source_cls.product_id == product_id,
            source_cls.register_id == register_id,
        )
    )
    existing_target = db.scalar(
        select(target_cls).where(
            target_cls.product_id == product_id,
            target_cls.register_id == register_id,
        )
    )
    if source_row is None and existing_target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Register link not found.")

    reason = "user_accepted" if review_status == "accepted" else "user_rejected"
    if source_row is not None:
        if existing_target is None:
            db.add(
                target_cls(
                    product_id=product_id,
                    register_id=register_id,
                    job_id=source_row.job_id,
                    selection_reason=reason,
                    support_marker=source_row.support_marker,
                    product_overrides=source_row.product_overrides,
                )
            )
        else:
            existing_target.selection_reason = reason
        db.delete(source_row)
    elif existing_target is not None:
        existing_target.selection_reason = reason

    db.commit()
    return {"status": "updated", "product_id": product_id, "register_id": register_id, "review_status": review_status}


_EDITABLE_OPTIONAL_STR_FIELDS = (
    "function_code",
    "description",
    "scale_factor",
    "unit",
    "default_value",
    "range_min",
    "range_max",
    "range_raw",
    "chapter",
)
_EDITABLE_INT_FIELDS = ("address_end", "size_words", "reference_register", "bit_position")


def _apply_register_edits(
    cand: RegisterCandidateSchema,
    patch: Any,
    fields_set: set[str],
) -> bool:
    """Apply explicit user edits to a RegisterCandidateSchema; returns True if any value field changed."""
    changed = False
    if "address" in fields_set and patch.address is not None:
        if patch.address < 0:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Address must be >= 0.")
        cand.address = int(patch.address)
        changed = True
    if "name" in fields_set and patch.name is not None:
        cleaned_name = patch.name.strip()
        if not cleaned_name:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Register name cannot be empty.")
        cand.name = cleaned_name[:255]
        changed = True
    if "register_type" in fields_set and patch.register_type is not None:
        rtype = patch.register_type.strip().lower()
        if rtype not in ("holding", "input", "coil", "discrete_input"):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="register_type must be holding, input, coil, or discrete_input.",
            )
        cand.register_type = rtype
        changed = True
    if "category" in fields_set and patch.category is not None:
        cat = patch.category.strip().lower()
        if cat:
            cand.category = cat[:64]
            changed = True
    if "data_type" in fields_set:
        raw_dt = (patch.data_type or "").strip()
        cand.data_type = (normalize_data_type(raw_dt) or raw_dt.upper()[:64]) if raw_dt else None
        changed = True
    if "access_mode" in fields_set:
        raw_acc = (patch.access_mode or "").strip()
        cand.access_mode = (normalize_access_mode(raw_acc) or raw_acc.upper()[:16]) if raw_acc else None
        changed = True
    for field in _EDITABLE_OPTIONAL_STR_FIELDS:
        if field in fields_set:
            raw = getattr(patch, field)
            cleaned = str(raw).strip() if raw is not None else ""
            cand_val = cleaned or None
            if field in ("function_code", "scale_factor", "unit", "range_min", "range_max", "chapter") and cand_val:
                limit = 255 if field == "chapter" else (64 if field in ("scale_factor", "unit", "range_min", "range_max") else 32)
                cand_val = cand_val[:limit]
            setattr(cand, field, cand_val)
            changed = True
    for field in _EDITABLE_INT_FIELDS:
        if field in fields_set:
            setattr(cand, field, getattr(patch, field))
            changed = True
    if "non_volatile" in fields_set:
        cand.non_volatile = patch.non_volatile
        changed = True
    if "extra_fields" in fields_set:
        cleaned_extras = {
            str(k): v
            for k, v in (patch.extra_fields or {}).items()
            if v is not None and str(v).strip() != ""
        }
        cand.extra_fields = cleaned_extras
        changed = True
    if "range_raw" in fields_set and "range_min" not in fields_set and "range_max" not in fields_set:
        r_min, r_max, r_raw = parse_range_bounds(cand.range_raw)
        cand.range_min = r_min
        cand.range_max = r_max
        cand.range_raw = r_raw
    return changed


def _build_register_row_from_candidate(cand: RegisterCandidateSchema, content_hash: str) -> Register:
    return Register(
        address=cand.address,
        address_end=cand.address_end,
        register_type=cand.register_type,
        function_code=cand.function_code,
        name=cand.name,
        description=cand.description,
        data_type=cand.data_type,
        size_words=cand.size_words,
        scale_factor=cand.scale_factor,
        unit=cand.unit,
        access_mode=cand.access_mode,
        chapter=cand.chapter,
        category=cand.category,
        default_value=cand.default_value,
        range_min=cand.range_min,
        range_max=cand.range_max,
        range_raw=cand.range_raw,
        non_volatile=cand.non_volatile,
        reference_register=cand.reference_register,
        bit_position=cand.bit_position,
        enum_or_bitmask=cand.enum_or_bitmask,
        extra_fields=cand.extra_fields or None,
        content_hash=content_hash,
    )


def update_saved_register(
    product_id: int,
    register_id: int,
    payload: RegisterUpdateRequest,
    db: Session,
) -> RegisterOut:
    """
    Manually edit a saved register's values (and optionally its Accepted/Rejected destination).

    Uses content-hash copy-on-edit so modifying one product never mutates shared Register rows
    for other models.
    """
    product = db.get(Product, product_id)
    if product is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found.")

    source_link = db.scalar(
        select(AcceptedRegister).where(
            AcceptedRegister.product_id == product_id,
            AcceptedRegister.register_id == register_id,
        )
    )
    current_status = "accepted"
    if source_link is None:
        source_link = db.scalar(
            select(RejectedRegister).where(
                RejectedRegister.product_id == product_id,
                RejectedRegister.register_id == register_id,
            )
        )
        current_status = "rejected"
    if source_link is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Register link not found.")

    reg = db.get(Register, register_id)
    if reg is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Register definition not found.")

    cand = RegisterCandidateSchema(
        candidate_id=f"edit_{register_id}",
        product_model=product.model_name,
        source_file="manual_edit",
        source_location=f"product:{product_id}:reg:{register_id}",
        address=reg.address,
        address_end=reg.address_end,
        register_type=reg.register_type,
        function_code=reg.function_code,
        name=reg.name,
        description=reg.description,
        data_type=reg.data_type,
        size_words=reg.size_words,
        scale_factor=reg.scale_factor,
        unit=reg.unit,
        access_mode=reg.access_mode,
        chapter=reg.chapter,
        category=reg.category,
        default_value=reg.default_value,
        range_min=reg.range_min,
        range_max=reg.range_max,
        range_raw=reg.range_raw,
        non_volatile=reg.non_volatile,
        reference_register=reg.reference_register,
        bit_position=reg.bit_position,
        enum_or_bitmask=reg.enum_or_bitmask,
        extra_fields=dict(reg.extra_fields or {}),
    )
    edited_values = _apply_register_edits(cand, payload, payload.model_fields_set)
    target_status = payload.review_status or current_status
    new_hash = compute_register_content_hash(cand)

    target_reg = db.scalar(select(Register).where(Register.content_hash == new_hash))
    if target_reg is None:
        target_reg = _build_register_row_from_candidate(cand, new_hash)
        db.add(target_reg)
        db.flush()

    target_cls = AcceptedRegister if target_status == "accepted" else RejectedRegister
    opposite_cls = RejectedRegister if target_status == "accepted" else AcceptedRegister

    if edited_values and target_status == "accepted":
        new_reason = "user_edited"
    elif target_status != current_status:
        new_reason = "user_accepted" if target_status == "accepted" else "user_rejected"
    else:
        new_reason = "user_edited" if edited_values else source_link.selection_reason

    if target_reg.id == register_id and target_status == current_status:
        source_link.selection_reason = new_reason
    else:
        job_id = source_link.job_id
        support_marker = source_link.support_marker
        overrides = source_link.product_overrides
        db.delete(source_link)
        db.flush()

        db.execute(
            delete(opposite_cls).where(
                opposite_cls.product_id == product_id,
                opposite_cls.register_id == target_reg.id,
            )
        )
        existing_target = db.scalar(
            select(target_cls).where(
                target_cls.product_id == product_id,
                target_cls.register_id == target_reg.id,
            )
        )
        if existing_target is None:
            db.add(
                target_cls(
                    product_id=product_id,
                    register_id=target_reg.id,
                    job_id=job_id,
                    selection_reason=new_reason[:118],
                    support_marker=support_marker,
                    product_overrides=overrides,
                )
            )
        else:
            existing_target.selection_reason = new_reason[:118]

    db.flush()
    _cleanup_orphaned_definitions(db)
    db.commit()
    db.refresh(target_reg)

    out = RegisterOut.model_validate(target_reg)
    out.review_status = target_status
    out.selection_reason = new_reason[:118]
    return out


def compute_register_content_hash(cand: RegisterCandidateSchema) -> str:
    """Compute deterministic SHA-256 hash over normalized register attributes."""
    payload = {
        "address": cand.address,
        "address_end": cand.address_end,
        "register_type": cand.register_type,
        "function_code": cand.function_code,
        "name": cand.name,
        "description": cand.description,
        "data_type": cand.data_type,
        "size_words": cand.size_words,
        "scale_factor": cand.scale_factor,
        "unit": cand.unit,
        "access_mode": cand.access_mode,
        "chapter": cand.chapter,
        "category": cand.category,
        "default_value": cand.default_value,
        "range_min": cand.range_min,
        "range_max": cand.range_max,
        "range_raw": cand.range_raw,
        "non_volatile": cand.non_volatile,
        "reference_register": cand.reference_register,
        "bit_position": cand.bit_position,
        "enum_or_bitmask": cand.enum_or_bitmask,
        "extra_fields": cand.extra_fields or {},
    }
    serialized = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def compute_command_content_hash(cmd: CommandCandidateSchema) -> str:
    """Compute deterministic SHA-256 hash over command instruction fields."""
    payload = {
        "command_number": cmd.command_number,
        "command_tag": cmd.command_tag,
        "command_name": cmd.command_name,
        "subsystem": cmd.subsystem,
        "parameters": cmd.parameters,
        "user_notes": cmd.user_notes,
        "unprotected_allowed": cmd.unprotected_allowed,
        "extra_fields": cmd.extra_fields or {},
    }
    serialized = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _resolve_pdf_product_model(filename: str, requested_models: list[str], range_name: str) -> str:
    if requested_models:
        if len(requested_models) == 1:
            return requested_models[0]
        stem_lower = Path(filename).stem.lower()
        for model in requested_models:
            if model.lower() in stem_lower:
                return model
        return requested_models[0]
    return Path(filename).stem or range_name


def _get_or_create_vendor(db: Session, name: str) -> Vendor:
    vendor = db.scalar(select(Vendor).where(Vendor.name == name))
    if vendor is None:
        vendor = Vendor(name=name)
        db.add(vendor)
        db.flush()
    return vendor


def _get_or_create_range(db: Session, vendor_id: int, name: str) -> ProductRange:
    product_range = db.scalar(
        select(ProductRange).where(ProductRange.vendor_id == vendor_id, ProductRange.name == name)
    )
    if product_range is None:
        product_range = ProductRange(vendor_id=vendor_id, name=name)
        db.add(product_range)
        db.flush()
    return product_range


def _get_or_create_product(db: Session, range_id: int, model_name: str) -> Product:
    product = db.scalar(
        select(Product).where(Product.range_id == range_id, Product.model_name == model_name)
    )
    if product is None:
        product = Product(range_id=range_id, model_name=model_name)
        db.add(product)
        db.flush()
    return product


def _cleanup_orphaned_definitions(db: Session) -> tuple[int, int]:
    """Delete unreferenced Register and ModbusCommand definitions after product/link deletion."""
    orphan_regs = db.execute(
        delete(Register).where(
            ~Register.id.in_(select(AcceptedRegister.register_id))
            & ~Register.id.in_(select(RejectedRegister.register_id))
        )
    ).rowcount or 0
    orphan_cmds = db.execute(
        delete(ModbusCommand).where(~ModbusCommand.id.in_(select(ProductCommand.command_id)))
    ).rowcount or 0
    return orphan_regs, orphan_cmds


def _cleanup_empty_parents(db: Session, range_id: int) -> None:
    """Remove empty ProductRange and Vendor records once all child products are deleted."""
    remaining_products = db.scalar(select(Product.id).where(Product.range_id == range_id).limit(1))
    if remaining_products is not None:
        return
    product_range = db.get(ProductRange, range_id)
    if product_range is None:
        return
    vendor_id = product_range.vendor_id
    db.execute(delete(RangeReferenceData).where(RangeReferenceData.range_id == range_id))
    db.delete(product_range)
    db.flush()

    remaining_ranges = db.scalar(select(ProductRange.id).where(ProductRange.vendor_id == vendor_id).limit(1))
    if remaining_ranges is None:
        db.execute(delete(Vendor).where(Vendor.id == vendor_id))


def delete_product_from_db(product_id: int, db: Session) -> dict[str, Any]:
    """Delete a stored product, its links, and any orphaned register/command/range/vendor rows."""
    product = db.get(Product, product_id)
    if product is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found.")

    model_name = product.model_name
    range_id = product.range_id

    acc_links_deleted = (
        db.execute(delete(AcceptedRegister).where(AcceptedRegister.product_id == product_id)).rowcount or 0
    )
    rej_links_deleted = (
        db.execute(delete(RejectedRegister).where(RejectedRegister.product_id == product_id)).rowcount or 0
    )
    reg_links_deleted = acc_links_deleted + rej_links_deleted
    cmd_links_deleted = (
        db.execute(delete(ProductCommand).where(ProductCommand.product_id == product_id)).rowcount or 0
    )
    db.delete(product)
    db.flush()

    orphan_regs, orphan_cmds = _cleanup_orphaned_definitions(db)
    _cleanup_empty_parents(db, range_id)
    db.commit()
    return {
        "status": "deleted",
        "product_id": product_id,
        "model_name": model_name,
        "register_links_deleted": reg_links_deleted,
        "command_links_deleted": cmd_links_deleted,
        "orphaned_registers_deleted": orphan_regs,
        "orphaned_commands_deleted": orphan_cmds,
    }


def delete_product_register_from_db(product_id: int, register_id: int, db: Session) -> dict[str, Any]:
    """Remove a register link from accepted_registers/rejected_registers and prune Register if unused."""
    deleted_acc = (
        db.execute(
            delete(AcceptedRegister).where(
                AcceptedRegister.product_id == product_id,
                AcceptedRegister.register_id == register_id,
            )
        ).rowcount
        or 0
    )
    deleted_rej = (
        db.execute(
            delete(RejectedRegister).where(
                RejectedRegister.product_id == product_id,
                RejectedRegister.register_id == register_id,
            )
        ).rowcount
        or 0
    )
    if deleted_acc + deleted_rej == 0:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Register link not found for this product.",
        )
    db.flush()
    orphan_regs, _ = _cleanup_orphaned_definitions(db)
    db.commit()
    return {
        "status": "deleted",
        "product_id": product_id,
        "register_id": register_id,
        "register_deleted": orphan_regs > 0,
    }


def delete_product_command_from_db(product_id: int, command_id: int, db: Session) -> dict[str, Any]:
    """Remove a command link for a product and prune the ModbusCommand definition if unreferenced."""
    deleted_links = (
        db.execute(
            delete(ProductCommand).where(
                ProductCommand.product_id == product_id,
                ProductCommand.command_id == command_id,
            )
        ).rowcount
        or 0
    )
    if deleted_links == 0:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Command link not found for this product.",
        )
    db.flush()
    _, orphan_cmds = _cleanup_orphaned_definitions(db)
    db.commit()
    return {
        "status": "deleted",
        "product_id": product_id,
        "command_id": command_id,
        "command_deleted": orphan_cmds > 0,
    }


def clear_all_records_from_db(db: Session) -> dict[str, Any]:
    """Delete all persisted Modbus registry and committed job records from PostgreSQL."""
    counts = {
        "accepted_registers": db.execute(delete(AcceptedRegister)).rowcount or 0,
        "rejected_registers": db.execute(delete(RejectedRegister)).rowcount or 0,
        "product_commands": db.execute(delete(ProductCommand)).rowcount or 0,
        "range_reference_data": db.execute(delete(RangeReferenceData)).rowcount or 0,
        "registers": db.execute(delete(Register)).rowcount or 0,
        "modbus_commands": db.execute(delete(ModbusCommand)).rowcount or 0,
        "products": db.execute(delete(Product)).rowcount or 0,
        "product_ranges": db.execute(delete(ProductRange)).rowcount or 0,
        "vendors": db.execute(delete(Vendor)).rowcount or 0,
        "ingestion_jobs": db.execute(
            delete(IngestionJob).where(IngestionJob.status != "staged")
        ).rowcount
        or 0,
    }
    db.commit()
    return {"status": "cleared", "deleted": counts}
