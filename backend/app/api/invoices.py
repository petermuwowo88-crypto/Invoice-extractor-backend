import os, json, logging
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session
import io

from app.database import get_db
from app.models.user import User
from app.models.invoice import Invoice, ExtractedData, VATType, ProcessingStatus
from app.services.ocr import extract_text
from app.services.extractor import extract_invoice_data, check_duplicate
from app.services.export import export_csv, export_excel
from app.api.deps import get_current_user
from pydantic import BaseModel

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/invoices", tags=["invoices"])

MAX_FILE_SIZE = 10 * 1024 * 1024  # 10MB

ALLOWED_TYPES = {
    "application/pdf", "image/png", "image/jpeg", "image/jpg",
    "image/pjpeg"
}

# ── Upload & process ──────────────────────────────────────────────────────────

@router.post("/upload", status_code=202)
async def upload_invoice(
    file: UploadFile = File(...),
    vat_type: str = Form(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    # Validate type
    if vat_type not in ("INPUT", "OUTPUT"):
        raise HTTPException(400, "vat_type must be INPUT or OUTPUT")

    # Validate file
    if file.content_type not in ALLOWED_TYPES and not file.filename.lower().endswith((".pdf",".png",".jpg",".jpeg")):
        raise HTTPException(400, f"Unsupported file type: {file.content_type}")

    file_bytes = await file.read()
    if len(file_bytes) > MAX_FILE_SIZE:
        raise HTTPException(400, "File too large (max 10MB)")

    # Create Invoice record
    invoice = Invoice(
        user_id=current_user.id,
        vat_type=VATType(vat_type),
        original_filename=file.filename,
        file_type=file.content_type,
        status=ProcessingStatus.PROCESSING,
    )
    db.add(invoice)
    db.commit()
    db.refresh(invoice)

    try:
        # Extract text
        raw_text = extract_text(file_bytes, file.content_type, file.filename)
        if not raw_text.strip():
            invoice.status = ProcessingStatus.FAILED
            invoice.error_message = "Could not extract text from file"
            db.commit()
            return {"invoice_id": invoice.id, "status": "failed",
                    "error": "No text could be extracted from the file"}

        # Extract structured data
        extracted = await extract_invoice_data(raw_text, vat_type)

        # Duplicate check
        extracted["is_duplicate"] = check_duplicate(
            db, current_user.id,
            extracted.get("invoice_number"),
            extracted.get("invoice_date")
        )

        # Save extracted data
        ed = ExtractedData(invoice_id=invoice.id, **{
            k: v for k, v in extracted.items()
            if k in ExtractedData.__table__.columns.keys()
        })
        db.add(ed)

        missing = json.loads(extracted.get("missing_fields", "[]"))
        invoice.status = (ProcessingStatus.NEEDS_REVIEW
                          if missing or extracted.get("is_duplicate")
                          else ProcessingStatus.COMPLETED)
        db.commit()
        db.refresh(ed)

        return {
            "invoice_id": invoice.id,
            "status": invoice.status.value,
            "extracted_data_id": ed.id,
            "confidence": extracted.get("extraction_confidence"),
            "is_duplicate": extracted.get("is_duplicate"),
            "missing_fields": missing,
        }

    except Exception as e:
        logger.error(f"Processing failed for invoice {invoice.id}: {e}", exc_info=True)
        invoice.status = ProcessingStatus.FAILED
        invoice.error_message = str(e)
        db.commit()
        raise HTTPException(500, f"Processing failed: {str(e)}")


# ── List invoices ─────────────────────────────────────────────────────────────

@router.get("/")
def list_invoices(
    vat_type: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    q = db.query(Invoice).filter(Invoice.user_id == current_user.id)
    if vat_type:
        q = q.filter(Invoice.vat_type == VATType(vat_type))
    if status:
        q = q.filter(Invoice.status == ProcessingStatus(status))
    total = q.count()
    invoices = q.order_by(Invoice.created_at.desc()).offset((page-1)*page_size).limit(page_size).all()

    result = []
    for inv in invoices:
        ed = inv.extracted_data
        result.append({
            "id": inv.id,
            "vat_type": inv.vat_type.value,
            "original_filename": inv.original_filename,
            "status": inv.status.value,
            "created_at": inv.created_at.isoformat() if inv.created_at else None,
            "invoice_number": ed.invoice_number if ed else None,
            "invoice_date": ed.invoice_date if ed else None,
            "total": ed.total if ed else None,
            "confidence": ed.extraction_confidence if ed else None,
            "is_duplicate": ed.is_duplicate if ed else False,
            "missing_fields": json.loads(ed.missing_fields) if (ed and ed.missing_fields) else [],
            "tpin_valid": ed.tpin_valid if ed else None,
        })
    return {"total": total, "page": page, "page_size": page_size, "items": result}


# ── Single invoice detail ─────────────────────────────────────────────────────

@router.get("/{invoice_id}")
def get_invoice(
    invoice_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    inv = db.query(Invoice).filter(Invoice.id == invoice_id,
                                    Invoice.user_id == current_user.id).first()
    if not inv:
        raise HTTPException(404, "Invoice not found")
    ed = inv.extracted_data
    return {
        "id": inv.id,
        "vat_type": inv.vat_type.value,
        "original_filename": inv.original_filename,
        "status": inv.status.value,
        "created_at": inv.created_at.isoformat() if inv.created_at else None,
        "extracted_data": {
            "id": ed.id,
            "invoice_number": ed.invoice_number,
            "invoice_date": ed.invoice_date,
            "description_of_goods_services": ed.description_of_goods_services,
            "amount_before_tax": ed.amount_before_tax,
            "local_excise_duty": ed.local_excise_duty,
            "total": ed.total,
            "vat_charged": ed.vat_charged,
            "tpin_of_supplier": ed.tpin_of_supplier,
            "name_of_supplier": ed.name_of_supplier,
            "tpin_of_purchaser": ed.tpin_of_purchaser,
            "name_of_purchaser": ed.name_of_purchaser,
            "tpin_valid": ed.tpin_valid,
            "vat_recalc_match": ed.vat_recalc_match,
            "is_duplicate": ed.is_duplicate,
            "missing_fields": json.loads(ed.missing_fields) if ed.missing_fields else [],
            "extraction_confidence": ed.extraction_confidence,
            "extraction_method": ed.extraction_method,
            "is_reviewed": ed.is_reviewed,
            "reviewer_notes": ed.reviewer_notes,
        } if ed else None
    }


# ── Update extracted data (manual correction) ─────────────────────────────────

class UpdateExtractedData(BaseModel):
    invoice_number: Optional[str] = None
    invoice_date: Optional[str] = None
    description_of_goods_services: Optional[str] = None
    amount_before_tax: Optional[float] = None
    local_excise_duty: Optional[float] = None
    total: Optional[float] = None
    vat_charged: Optional[float] = None
    tpin_of_supplier: Optional[str] = None
    name_of_supplier: Optional[str] = None
    tpin_of_purchaser: Optional[str] = None
    name_of_purchaser: Optional[str] = None
    reviewer_notes: Optional[str] = None

@router.patch("/{invoice_id}/data")
def update_invoice_data(
    invoice_id: int,
    updates: UpdateExtractedData,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    inv = db.query(Invoice).filter(Invoice.id == invoice_id,
                                    Invoice.user_id == current_user.id).first()
    if not inv:
        raise HTTPException(404, "Invoice not found")
    ed = inv.extracted_data
    if not ed:
        raise HTTPException(404, "No extracted data found")

    for field, value in updates.dict(exclude_none=True).items():
        setattr(ed, field, value)
    ed.is_reviewed = True

    # Re-validate
    from app.services.extractor import _validate_tpin, _check_vat_recalc
    tpin = ed.tpin_of_supplier if inv.vat_type.value == "INPUT" else ed.tpin_of_purchaser
    ed.tpin_valid = _validate_tpin(tpin)
    ed.vat_recalc_match = _check_vat_recalc(ed.amount_before_tax, ed.vat_charged, ed.total)
    inv.status = ProcessingStatus.COMPLETED
    db.commit()
    return {"message": "Updated successfully"}


@router.delete("/{invoice_id}")
def delete_invoice(
    invoice_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    inv = db.query(Invoice).filter(Invoice.id == invoice_id,
                                    Invoice.user_id == current_user.id).first()
    if not inv:
        raise HTTPException(404, "Invoice not found")
    db.delete(inv)
    db.commit()
    return {"message": "Deleted"}


# ── Export ────────────────────────────────────────────────────────────────────

@router.get("/export/csv")
def export_invoices_csv(
    vat_type: str = Query(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    records = (db.query(ExtractedData)
               .join(Invoice)
               .filter(Invoice.user_id == current_user.id,
                       Invoice.vat_type == VATType(vat_type),
                       Invoice.status != ProcessingStatus.FAILED)
               .all())
    csv_bytes = export_csv(records, vat_type)
    fname = f"ZRA_VAT_{vat_type}_{__import__('datetime').datetime.now().strftime('%Y%m%d')}.csv"
    return StreamingResponse(io.BytesIO(csv_bytes),
                              media_type="text/csv",
                              headers={"Content-Disposition": f"attachment; filename={fname}"})

@router.get("/export/excel")
def export_invoices_excel(
    vat_type: str = Query(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    records = (db.query(ExtractedData)
               .join(Invoice)
               .filter(Invoice.user_id == current_user.id,
                       Invoice.vat_type == VATType(vat_type),
                       Invoice.status != ProcessingStatus.FAILED)
               .all())
    excel_bytes = export_excel(records, vat_type)
    fname = f"ZRA_VAT_{vat_type}_{__import__('datetime').datetime.now().strftime('%Y%m%d')}.xlsx"
    return StreamingResponse(io.BytesIO(excel_bytes),
                              media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                              headers={"Content-Disposition": f"attachment; filename={fname}"})
