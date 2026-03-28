"""
ZRA-compliant CSV and Excel export service.
Column order matches ZRA VAT Return requirements.
"""
import io
from typing import List, Dict, Any
import pandas as pd
from app.models.invoice import ExtractedData, VATType

ZRA_INPUT_COLUMNS = [
    "tpinOfSupplier",
    "nameOfSupplier",
    "invoiceNumber",
    "invoiceDate",
    "descriptionOfGoodsServices",
    "amountBeforeTax",
    "localExciseDuty",
    "total",
    "vatCharged",
]

ZRA_OUTPUT_COLUMNS = [
    "tpinOfPurchaser",
    "nameOfPurchaser",
    "invoiceNumber",
    "invoiceDate",
    "descriptionOfGoodsServices",
    "amountBeforeTax",
    "localExciseDuty",
    "total",
    "vatCharged",
]

def _row_to_dict(ed: ExtractedData, vat_type: str) -> Dict[str, Any]:
    base = {
        "invoiceNumber": ed.invoice_number or "",
        "invoiceDate": ed.invoice_date or "",
        "descriptionOfGoodsServices": ed.description_of_goods_services or "",
        "amountBeforeTax": ed.amount_before_tax or 0.0,
        "localExciseDuty": ed.local_excise_duty or 0.0,
        "total": ed.total or 0.0,
        "vatCharged": ed.vat_charged or 0.0,
    }
    if vat_type == "INPUT":
        base["tpinOfSupplier"] = ed.tpin_of_supplier or ""
        base["nameOfSupplier"] = ed.name_of_supplier or ""
    else:
        base["tpinOfPurchaser"] = ed.tpin_of_purchaser or ""
        base["nameOfPurchaser"] = ed.name_of_purchaser or ""
    return base

def build_dataframe(records: List[ExtractedData], vat_type: str) -> pd.DataFrame:
    rows = [_row_to_dict(r, vat_type) for r in records]
    if not rows:
        cols = ZRA_INPUT_COLUMNS if vat_type == "INPUT" else ZRA_OUTPUT_COLUMNS
        return pd.DataFrame(columns=cols)
    df = pd.DataFrame(rows)
    cols = ZRA_INPUT_COLUMNS if vat_type == "INPUT" else ZRA_OUTPUT_COLUMNS
    # Ensure all expected columns exist
    for col in cols:
        if col not in df.columns:
            df[col] = ""
    return df[cols]

def export_csv(records: List[ExtractedData], vat_type: str) -> bytes:
    df = build_dataframe(records, vat_type)
    buf = io.StringIO()
    df.to_csv(buf, index=False)
    return buf.getvalue().encode("utf-8")

def export_excel(records: List[ExtractedData], vat_type: str) -> bytes:
    df = build_dataframe(records, vat_type)
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        sheet_name = "VAT Input" if vat_type == "INPUT" else "VAT Output"
        df.to_excel(writer, sheet_name=sheet_name, index=False)
        ws = writer.sheets[sheet_name]
        # Style header row
        from openpyxl.styles import Font, PatternFill, Alignment
        header_fill = PatternFill(start_color="1F4E79", end_color="1F4E79", fill_type="solid")
        header_font = Font(color="FFFFFF", bold=True)
        for cell in ws[1]:
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal="center")
        # Auto-fit columns
        for col in ws.columns:
            max_len = max(len(str(c.value or "")) for c in col)
            ws.column_dimensions[col[0].column_letter].width = min(max_len + 4, 50)
        # Add summary row
        ws.append([])
        ws.append(["", "", "", "", "TOTALS",
                   f"=SUM(F2:F{len(df)+1})",
                   f"=SUM(G2:G{len(df)+1})",
                   f"=SUM(H2:H{len(df)+1})",
                   f"=SUM(I2:I{len(df)+1})"])
        total_row = ws.max_row
        for cell in ws[total_row]:
            cell.font = Font(bold=True)
    return buf.getvalue()
