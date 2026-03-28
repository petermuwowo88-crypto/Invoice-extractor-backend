from sqlalchemy import (Column, Integer, String, Float, Boolean,
                         DateTime, ForeignKey, Text, Enum as SAEnum)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
import enum
from app.database import Base

class VATType(str, enum.Enum):
    INPUT = "INPUT"   # Purchases
    OUTPUT = "OUTPUT" # Sales

class ProcessingStatus(str, enum.Enum):
    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"
    NEEDS_REVIEW = "needs_review"

class Invoice(Base):
    __tablename__ = "invoices"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    vat_type = Column(SAEnum(VATType), nullable=False)
    original_filename = Column(String, nullable=False)
    file_path = Column(String, nullable=True)
    file_type = Column(String, nullable=True)  # pdf, png, jpg
    status = Column(SAEnum(ProcessingStatus), default=ProcessingStatus.PENDING)
    error_message = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    owner = relationship("User", back_populates="invoices")
    extracted_data = relationship("ExtractedData", back_populates="invoice",
                                   uselist=False, cascade="all, delete-orphan")

class ExtractedData(Base):
    __tablename__ = "extracted_data"

    id = Column(Integer, primary_key=True, index=True)
    invoice_id = Column(Integer, ForeignKey("invoices.id"), nullable=False)

    # Common fields (ZRA standard)
    invoice_number = Column(String, nullable=True)
    invoice_date = Column(String, nullable=True)
    description_of_goods_services = Column(Text, nullable=True)
    amount_before_tax = Column(Float, nullable=True)
    local_excise_duty = Column(Float, default=0.0)
    total = Column(Float, nullable=True)
    vat_charged = Column(Float, nullable=True)

    # VAT INPUT specific (supplier info)
    tpin_of_supplier = Column(String(10), nullable=True)
    name_of_supplier = Column(String, nullable=True)

    # VAT OUTPUT specific (purchaser info)
    tpin_of_purchaser = Column(String(10), nullable=True)
    name_of_purchaser = Column(String, nullable=True)

    # Validation flags
    tpin_valid = Column(Boolean, nullable=True)
    vat_recalc_match = Column(Boolean, nullable=True)
    is_duplicate = Column(Boolean, default=False)
    missing_fields = Column(Text, nullable=True)  # JSON list

    # Confidence & method
    extraction_confidence = Column(Float, nullable=True)
    extraction_method = Column(String, nullable=True)  # regex, ai, manual

    # Editable by user
    is_reviewed = Column(Boolean, default=False)
    reviewer_notes = Column(Text, nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    invoice = relationship("Invoice", back_populates="extracted_data")
