"""
OCR and text extraction service.
Supports: PDF (pdfplumber + PyMuPDF fallback), PNG/JPG (pytesseract)
"""
import io
import os
import logging
from pathlib import Path
from typing import Optional

from PIL import Image
import pytesseract
import pdfplumber

logger = logging.getLogger(__name__)

def extract_text_from_image(file_bytes: bytes, filename: str = "") -> str:
    """Extract text from image using pytesseract OCR."""
    try:
        img = Image.open(io.BytesIO(file_bytes))
        # Improve OCR quality: convert to grayscale, resize if small
        if img.mode != "L":
            img = img.convert("L")
        width, height = img.size
        if width < 1000:
            scale = 1000 / width
            img = img.resize((int(width * scale), int(height * scale)), Image.LANCZOS)
        text = pytesseract.image_to_string(img, config="--psm 6")
        logger.info(f"OCR extracted {len(text)} chars from {filename}")
        return text
    except Exception as e:
        logger.error(f"OCR failed for {filename}: {e}")
        return ""

def extract_text_from_pdf(file_bytes: bytes, filename: str = "") -> str:
    """Extract text from PDF using pdfplumber (falls back to PyMuPDF for scanned PDFs)."""
    text = ""
    try:
        with pdfplumber.open(io.BytesIO(file_bytes)) as pdf:
            for page in pdf.pages:
                page_text = page.extract_text() or ""
                text += page_text + "\n"
        if len(text.strip()) > 50:
            logger.info(f"pdfplumber extracted {len(text)} chars from {filename}")
            return text
    except Exception as e:
        logger.warning(f"pdfplumber failed: {e}")

    # Fallback: PyMuPDF for scanned PDFs — render pages as images
    try:
        import fitz  # PyMuPDF
        doc = fitz.open(stream=file_bytes, filetype="pdf")
        for page in doc:
            # Try text extraction first
            page_text = page.get_text()
            if len(page_text.strip()) > 20:
                text += page_text + "\n"
            else:
                # Render to image and OCR
                mat = fitz.Matrix(2, 2)  # 2x zoom for better OCR
                pix = page.get_pixmap(matrix=mat)
                img_bytes = pix.tobytes("png")
                text += extract_text_from_image(img_bytes) + "\n"
        doc.close()
        logger.info(f"PyMuPDF extracted {len(text)} chars from {filename}")
        return text
    except Exception as e:
        logger.error(f"PyMuPDF failed for {filename}: {e}")

    return text

def extract_text(file_bytes: bytes, content_type: str, filename: str = "") -> str:
    """Main entry: route to correct extractor based on file type."""
    ext = Path(filename).suffix.lower()
    if content_type == "application/pdf" or ext == ".pdf":
        return extract_text_from_pdf(file_bytes, filename)
    elif content_type in ("image/png", "image/jpeg", "image/jpg") or ext in (".png", ".jpg", ".jpeg"):
        return extract_text_from_image(file_bytes, filename)
    else:
        logger.warning(f"Unsupported file type: {content_type}")
        return ""
