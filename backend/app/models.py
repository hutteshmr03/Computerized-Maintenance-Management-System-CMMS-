from datetime import datetime, date
from sqlalchemy import String, Integer, Float, Boolean, DateTime, Date, ForeignKey, Text, CheckConstraint, JSON, Column, LargeBinary, UniqueConstraint, Index, text
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates
from .db import Base, utcnow

VALID_ROLES = (
    "admin",
    "plant_head",
    "maintenance_manager",
    "maintenance_engineer",
    "technician",
    "store_manager",
    "production_manager",
    "purchase_manager",
    "quality_manager",
    "auditor",
)


class Organization(Base):
    """
    Multi-tenant customer company entity (URS-001).
    """
    __tablename__ = "organizations"
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(30), unique=True)
    name: Mapped[str] = mapped_column(String(140))
    domain: Mapped[str] = mapped_column(String(120), default="")
    tax_id: Mapped[str] = mapped_column(String(60), default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    sites: Mapped[list["Site"]] = relationship(back_populates="organization", cascade="all, delete-orphan")


class Site(Base):
    """
    Manufacturing plant / physical factory site (URS-002).
    """
    __tablename__ = "sites"
    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    code: Mapped[str] = mapped_column(String(30), unique=True)
    name: Mapped[str] = mapped_column(String(140))
    city: Mapped[str] = mapped_column(String(100), default="")
    country: Mapped[str] = mapped_column(String(100), default="Germany")
    address: Mapped[str] = mapped_column(String(200), default="")
    timezone: Mapped[str] = mapped_column(String(60), default="Europe/Berlin")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    organization: Mapped[Organization] = relationship(back_populates="sites")


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint(
            "role IN ('admin', 'plant_head', 'maintenance_manager', 'maintenance_engineer', "
            "'technician', 'store_manager', 'production_manager', 'purchase_manager', 'quality_manager', 'auditor') OR length(role) > 0",
            name="check_valid_user_role",
        ),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    username: Mapped[str | None] = mapped_column(String(60), unique=True, nullable=True)
    full_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    email: Mapped[str] = mapped_column(String(120), unique=True)
    password_hash: Mapped[str] = mapped_column(String(200))
    # Built-in or custom roles
    role: Mapped[str] = mapped_column(String(60))
    organization_id: Mapped[int | None] = mapped_column(ForeignKey("organizations.id"), nullable=True, index=True)
    site_id: Mapped[int | None] = mapped_column(ForeignKey("sites.id"), nullable=True)
    locations: Mapped[list] = mapped_column(JSON, default=list, nullable=True)
    units: Mapped[list] = mapped_column(JSON, default=list, nullable=True)
    departments: Mapped[list] = mapped_column(JSON, default=list, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="active", nullable=True)  # active / inactive
    contractor_company: Mapped[str] = mapped_column(String(120), default="")
    phone: Mapped[str] = mapped_column(String(40), default="")
    failed_logins: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    must_reset_password: Mapped[bool] = mapped_column(Boolean, default=False, nullable=True)
    site_access_review_required: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    last_activity_at: Mapped[datetime | None] = mapped_column(DateTime, default=utcnow, nullable=True)
    password_changed_at: Mapped[datetime | None] = mapped_column(DateTime, default=utcnow, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    access_scopes: Mapped[list["UserAccessScope"]] = relationship(
        back_populates="user", cascade="all, delete-orphan", passive_deletes=True
    )

    @validates("role")
    def validate_role(self, key, value):
        if not value:
            raise ValueError("Role cannot be empty")
        return value


class UserAccessScope(Base):
    """Organization-scoped ID references for user plant and location assignments."""
    __tablename__ = "user_access_scopes"
    __table_args__ = (
        CheckConstraint(
            "(site_id IS NOT NULL AND location_id IS NULL) OR (site_id IS NULL AND location_id IS NOT NULL)",
            name="ck_user_access_scopes_single_target",
        ),
        Index(
            "uq_user_access_scopes_user_site",
            "user_id",
            "site_id",
            unique=True,
            sqlite_where=text("site_id IS NOT NULL"),
            postgresql_where=text("site_id IS NOT NULL"),
        ),
        Index(
            "uq_user_access_scopes_user_loc",
            "user_id",
            "location_id",
            unique=True,
            sqlite_where=text("location_id IS NOT NULL"),
            postgresql_where=text("location_id IS NOT NULL"),
        ),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True, nullable=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    site_id: Mapped[int | None] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), nullable=True)
    location_id: Mapped[int | None] = mapped_column(ForeignKey("locations.id", ondelete="CASCADE"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    user: Mapped["User"] = relationship(back_populates="access_scopes")


class CostCentre(Base):
    __tablename__ = "cost_centres"
    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    code: Mapped[str] = mapped_column(String(30), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    budget_annual: Mapped[float] = mapped_column(Float, default=0.0)
    budget_spent: Mapped[float] = mapped_column(Float, default=0.0)


class Location(Base):
    __tablename__ = "locations"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    site_id: Mapped[int | None] = mapped_column(ForeignKey("sites.id"), nullable=True)


class Asset(Base):
    """
    Asset hierarchy node compliant with ISO 55001.
    Tiers: site -> location -> system -> asset -> component (tree structure)
    Criticality: A (Critical/High risk), B (Important/Medium), C (Low risk/Run-to-failure)
    """
    __tablename__ = "assets"
    __table_args__ = (
        Index("ix_assets_org_code", "organization_id", "code"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(30), unique=True)
    name: Mapped[str] = mapped_column(String(140))
    tier: Mapped[str] = mapped_column(String(20), default="asset")  # site | location | system | asset | component
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("assets.id"), nullable=True)
    criticality: Mapped[str] = mapped_column(String(5), default="B")  # A | B | C
    category: Mapped[str] = mapped_column(String(80), default="")
    status: Mapped[str] = mapped_column(String(20), default="operational")  # operational | degraded | in_maintenance | decommissioned
    is_movable: Mapped[bool] = mapped_column(Boolean, default=False)
    under_warranty: Mapped[bool] = mapped_column(Boolean, default=False)
    replacement_value: Mapped[float] = mapped_column(Float, default=0.0)
    purchase_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    purchased_from: Mapped[str] = mapped_column(String(140), default="")
    purchase_cost: Mapped[float] = mapped_column(Float, default=0.0)
    requires_calibration: Mapped[bool] = mapped_column(Boolean, default=True)
    install_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    expected_life_years: Mapped[int] = mapped_column(Integer, default=10)
    serial_number: Mapped[str] = mapped_column(String(80), default="")
    manufacturer: Mapped[str] = mapped_column(String(100), default="")
    running_hours: Mapped[float] = mapped_column(Float, default=0.0)
    location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"), default=1)
    location: Mapped[Location] = relationship()
    site_id: Mapped[int | None] = mapped_column(ForeignKey("sites.id"), nullable=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    cost_centre_id: Mapped[int | None] = mapped_column(ForeignKey("cost_centres.id"), nullable=True)
    cost_centre: Mapped[CostCentre | None] = relationship()
    # Utility type enum or custom label: compressor | boiler | chiller | generator | <custom> | None
    utility_type: Mapped[str | None] = mapped_column(String(60), nullable=True, default=None)
    oee_performance_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=None)
    oee_quality_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    parent: Mapped["Asset | None"] = relationship("Asset", remote_side=[id], back_populates="children")
    children: Mapped[list["Asset"]] = relationship("Asset", back_populates="parent", cascade="all, delete-orphan")
    documents: Mapped[list["AssetDocument"]] = relationship(back_populates="asset", cascade="all, delete-orphan")
    boms: Mapped[list["BOMItem"]] = relationship(back_populates="asset", cascade="all, delete-orphan")
    readings: Mapped[list["ConditionReading"]] = relationship(back_populates="asset", cascade="all, delete-orphan")
    contracts: Mapped[list["Contract"]] = relationship(back_populates="asset", cascade="all, delete-orphan")
    calibrations: Mapped[list["Calibration"]] = relationship(back_populates="asset", cascade="all, delete-orphan")


class AssetDocument(Base):
    """Document management for manuals, CE certificates, calibration records per asset."""
    __tablename__ = "asset_documents"
    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    site_id: Mapped[int | None] = mapped_column(ForeignKey("sites.id"), nullable=True)
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id"))
    asset: Mapped[Asset] = relationship(back_populates="documents")
    title: Mapped[str] = mapped_column(String(160))
    doc_type: Mapped[str] = mapped_column(String(40))  # manual | ce_certificate | calibration | schematic | report
    version: Mapped[str] = mapped_column(String(20), default="1.0")
    filename: Mapped[str] = mapped_column(String(250))
    file_size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    uploaded_by: Mapped[str] = mapped_column(String(100), default="system")
    uploaded_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    notes: Mapped[str] = mapped_column(Text, default="")


class SOPDocument(Base):
    """Controlled Standard Operating Procedures (SOP) with approval & revision workflow (SCR-054)."""
    __tablename__ = "sop_documents"
    __table_args__ = (
        UniqueConstraint("organization_id", "sop_code", name="uq_sop_documents_org_code"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    site_id: Mapped[int | None] = mapped_column(ForeignKey("sites.id"), nullable=True)
    sop_code: Mapped[str] = mapped_column(String(40), index=True)
    title: Mapped[str] = mapped_column(String(180))
    category: Mapped[str] = mapped_column(String(60), default="Maintenance")
    asset_id: Mapped[int | None] = mapped_column(ForeignKey("assets.id"), nullable=True)
    asset: Mapped[Asset | None] = relationship()
    version: Mapped[str] = mapped_column(String(20), default="1.0")
    purpose: Mapped[str] = mapped_column(Text, default="")
    safety_precautions: Mapped[str] = mapped_column(Text, default="")
    procedure_steps: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(20), default="draft")  # draft | approved | rejected | archived
    author_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_edited_by_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    author_name: Mapped[str] = mapped_column(String(100), default="Maintenance Engineer")
    approved_by: Mapped[str] = mapped_column(String(100), default="")
    approved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    rejected_by: Mapped[str] = mapped_column(String(100), default="")
    rejection_reason: Mapped[str] = mapped_column(String(300), default="")
    review_due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    content_rev: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    legacy_review_required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    legacy_review_notes: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class SOPVersion(Base):
    """Immutable revision snapshot history for controlled SOP documents."""
    __tablename__ = "sop_versions"
    __table_args__ = (
        Index("ix_sop_versions_org_sop", "organization_id", "sop_id"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    sop_id: Mapped[int] = mapped_column(ForeignKey("sop_documents.id", ondelete="CASCADE"), index=True)
    version: Mapped[str] = mapped_column(String(20))
    title: Mapped[str] = mapped_column(String(180))
    category: Mapped[str] = mapped_column(String(60), default="Maintenance")
    purpose: Mapped[str] = mapped_column(Text, default="")
    safety_precautions: Mapped[str] = mapped_column(Text, default="")
    procedure_steps: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(20), default="draft")
    author_name: Mapped[str] = mapped_column(String(100), default="Maintenance Engineer")
    approved_by: Mapped[str] = mapped_column(String(100), default="")
    approved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    change_notes: Mapped[str] = mapped_column(String(240), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class SOPRevision(Base):
    """Linked working revision (draft/rejected) for an approved SOPDocument, preserving the active approved SOP."""
    __tablename__ = "sop_revisions"
    __table_args__ = (
        Index("ix_sop_revisions_org_sop", "organization_id", "sop_id"),
        Index(
            "uq_sop_revisions_active_draft",
            "sop_id",
            unique=True,
            sqlite_where=text("status = 'draft'"),
            postgresql_where=text("status = 'draft'"),
        ),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    sop_id: Mapped[int] = mapped_column(ForeignKey("sop_documents.id", ondelete="CASCADE"), index=True)
    version: Mapped[str] = mapped_column(String(20))
    title: Mapped[str] = mapped_column(String(180))
    category: Mapped[str] = mapped_column(String(60), default="Maintenance")
    asset_id: Mapped[int | None] = mapped_column(ForeignKey("assets.id"), nullable=True)
    asset: Mapped[Asset | None] = relationship()
    purpose: Mapped[str] = mapped_column(Text, default="")
    safety_precautions: Mapped[str] = mapped_column(Text, default="")
    procedure_steps: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(20), default="draft")  # draft | rejected | superseded | promoted
    author_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_edited_by_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    author_name: Mapped[str] = mapped_column(String(100), default="Maintenance Engineer")
    rejected_by: Mapped[str] = mapped_column(String(100), default="")
    rejection_reason: Mapped[str] = mapped_column(String(300), default="")
    review_due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    content_rev: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    legacy_review_required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    legacy_review_notes: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class SOPContributor(Base):
    """Tracks every contributor (author, reviser, editor) for a draft SOP or draft revision."""
    __tablename__ = "sop_contributors"
    __table_args__ = (
        Index("ix_sop_contributors_org_sop", "organization_id", "sop_id"),
        Index(
            "uq_sop_contributors_sop_user",
            "sop_id",
            "user_id",
            unique=True,
            sqlite_where=text("sop_id IS NOT NULL AND revision_id IS NULL"),
            postgresql_where=text("sop_id IS NOT NULL AND revision_id IS NULL"),
        ),
        Index(
            "uq_sop_contributors_rev_user",
            "revision_id",
            "user_id",
            unique=True,
            sqlite_where=text("revision_id IS NOT NULL"),
            postgresql_where=text("revision_id IS NOT NULL"),
        ),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    sop_id: Mapped[int | None] = mapped_column(ForeignKey("sop_documents.id", ondelete="CASCADE"), nullable=True, index=True)
    revision_id: Mapped[int | None] = mapped_column(ForeignKey("sop_revisions.id", ondelete="CASCADE"), nullable=True, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    first_edited_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Vendor(Base):
    """External maintenance vendors & spare part suppliers (SCR-048)."""
    __tablename__ = "vendors"
    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    code: Mapped[str] = mapped_column(String(30), unique=True)
    name: Mapped[str] = mapped_column(String(140))
    service_category: Mapped[str] = mapped_column(String(60), default="AMC Service")
    contact_person: Mapped[str] = mapped_column(String(100), default="")
    phone: Mapped[str] = mapped_column(String(40), default="")
    email: Mapped[str] = mapped_column(String(120), default="")
    tax_id: Mapped[str] = mapped_column(String(60), default="")
    address: Mapped[str] = mapped_column(String(200), default="")
    sla_rating: Mapped[float] = mapped_column(Float, default=4.5)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Contract(Base):
    """Warranty, AMC & SLA service contracts linked to assets and vendors (SCR-049, SCR-050)."""
    __tablename__ = "contracts"
    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    site_id: Mapped[int | None] = mapped_column(ForeignKey("sites.id"), nullable=True)
    contract_number: Mapped[str] = mapped_column(String(40), default="")
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id"))
    asset: Mapped[Asset] = relationship(back_populates="contracts")
    vendor_id: Mapped[int | None] = mapped_column(ForeignKey("vendors.id"), nullable=True)
    vendor: Mapped[Vendor | None] = relationship()
    vendor_name: Mapped[str] = mapped_column(String(120))
    contract_type: Mapped[str] = mapped_column(String(40))  # annual_amc | warranty | service_sla | preventive_sla
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)
    sla_response_hours: Mapped[float] = mapped_column(Float, default=4.0)
    visit_frequency: Mapped[str] = mapped_column(String(30), default="quarterly")
    auto_renew: Mapped[bool] = mapped_column(Boolean, default=False)
    cost: Mapped[float] = mapped_column(Float, default=0.0)
    terms: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="active")  # active | expired | warning
    last_alert_sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class FailureCode(Base):
    """ISO 14224 failure code library (failure mode, cause, effect per asset category)."""
    __tablename__ = "failure_codes"
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(30), unique=True)
    asset_category: Mapped[str] = mapped_column(String(80))
    failure_mode: Mapped[str] = mapped_column(String(120))
    failure_cause: Mapped[str] = mapped_column(String(160))
    failure_effect: Mapped[str] = mapped_column(String(160))
    detection_method: Mapped[str] = mapped_column(String(100), default="Inspection")


class MaintenancePlan(Base):
    """
    Multi-trigger maintenance plan (DIN 31051).
    Triggers: calendar interval | running hours | condition threshold | event.
    Auto-generates work orders on due threshold.
    """
    __tablename__ = "maintenance_plans"
    __table_args__ = (
        Index("ix_maintenance_plans_org_asset", "organization_id", "asset_id"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    site_id: Mapped[int | None] = mapped_column(ForeignKey("sites.id"), nullable=True)
    code: Mapped[str] = mapped_column(String(30), unique=True)
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id"))
    asset: Mapped[Asset] = relationship()
    # DIN 31051 Activity: inspection | servicing | repair | improvement
    din_type: Mapped[str] = mapped_column(String(20), default="servicing")
    title: Mapped[str] = mapped_column(String(160))
    description: Mapped[str] = mapped_column(Text, default="")
    # Trigger: calendar | running_hours | condition | event
    trigger_type: Mapped[str] = mapped_column(String(30), default="calendar")
    frequency_preset: Mapped[str] = mapped_column(String(20), default="monthly")  # daily | weekly | monthly | quarterly | yearly | custom
    interval_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    interval_hours: Mapped[float | None] = mapped_column(Float, nullable=True)
    condition_metric: Mapped[str | None] = mapped_column(String(50), nullable=True)
    condition_operator: Mapped[str] = mapped_column(String(10), default=">=")  # >= | <=
    condition_threshold: Mapped[float | None] = mapped_column(Float, nullable=True)
    condition_cooldown_hours: Mapped[int] = mapped_column(Integer, default=24)
    event_trigger: Mapped[str] = mapped_column(String(60), default="")  # post_breakdown | after_shift | changeover | shutdown
    last_performed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_triggered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_reading_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    next_due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    last_escalated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    escalation_count: Mapped[int] = mapped_column(Integer, default=0)
    trigger_seq: Mapped[int] = mapped_column(Integer, default=0)
    priority: Mapped[str] = mapped_column(String(10), default="medium")
    estimated_hours: Mapped[float] = mapped_column(Float, default=2.0)
    assigned_to: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    loto_required: Mapped[bool] = mapped_column(Boolean, default=False)
    requires_approval: Mapped[bool] = mapped_column(Boolean, default=False)
    checklist_template: Mapped[str] = mapped_column(Text, default="[]")  # JSON list of task descriptions
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ConditionReading(Base):
    """Condition monitoring manual or sensor readings."""
    __tablename__ = "condition_readings"
    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    site_id: Mapped[int | None] = mapped_column(ForeignKey("sites.id"), nullable=True)
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id"))
    asset: Mapped[Asset] = relationship(back_populates="readings")
    metric: Mapped[str] = mapped_column(String(50))  # vibration | temperature | pressure | running_hours | oil_level
    value: Mapped[float] = mapped_column(Float)
    unit: Mapped[str] = mapped_column(String(20))
    threshold_warning: Mapped[float | None] = mapped_column(Float, nullable=True)
    threshold_critical: Mapped[float | None] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="normal")  # normal | warning | critical
    recorded_by: Mapped[str] = mapped_column(String(100), default="Technician")
    recorded_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    notes: Mapped[str] = mapped_column(String(200), default="")


class IoTSensor(Base):
    """IoT & Gateway Sensor Master (SCR-045)."""
    __tablename__ = "iot_sensors"
    __table_args__ = (
        UniqueConstraint("organization_id", "sensor_code", name="uq_iot_sensors_org_code"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    site_id: Mapped[int | None] = mapped_column(ForeignKey("sites.id"), nullable=True)
    sensor_code: Mapped[str] = mapped_column(String(40), index=True)
    name: Mapped[str] = mapped_column(String(120))
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id"))
    asset: Mapped[Asset] = relationship()
    metric: Mapped[str] = mapped_column(String(50))
    unit: Mapped[str] = mapped_column(String(20), default="")
    operator: Mapped[str] = mapped_column(String(10), default=">=")  # >= | <=
    warning_threshold: Mapped[float | None] = mapped_column(Float, nullable=True)
    critical_threshold: Mapped[float | None] = mapped_column(Float, nullable=True)
    gateway_id: Mapped[str] = mapped_column(String(60), default="GW-PLANT-A-01")
    polling_interval_sec: Mapped[int] = mapped_column(Integer, default=60)
    last_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    last_status: Mapped[str] = mapped_column(String(20), default="normal")
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class SensorAlert(Base):
    """Threshold breach alerts generated by IoT sensors & condition monitoring (SCR-047)."""
    __tablename__ = "sensor_alerts"
    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    site_id: Mapped[int | None] = mapped_column(ForeignKey("sites.id"), nullable=True)
    sensor_id: Mapped[int | None] = mapped_column(ForeignKey("iot_sensors.id"), nullable=True)
    sensor: Mapped[IoTSensor | None] = relationship()
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id"))
    asset: Mapped[Asset] = relationship()
    severity: Mapped[str] = mapped_column(String(20), default="warning")  # warning | critical
    metric: Mapped[str] = mapped_column(String(50))
    value: Mapped[float] = mapped_column(Float)
    threshold: Mapped[float | None] = mapped_column(Float, nullable=True)
    unit: Mapped[str] = mapped_column(String(20), default="")
    message: Mapped[str] = mapped_column(String(250), default="")
    status: Mapped[str] = mapped_column(String(20), default="active")  # active | acknowledged | resolved
    occurrence_count: Mapped[int] = mapped_column(Integer, default=1)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=utcnow)
    acknowledged_by: Mapped[str] = mapped_column(String(100), default="")
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    resolved_by: Mapped[str] = mapped_column(String(100), default="")
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class UtilityMeterReading(Base):
    """Utility consumption & meter monitoring log for compressors, chillers, boilers, generators (SCR-043, SCR-044)."""
    __tablename__ = "utility_meter_readings"
    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    site_id: Mapped[int | None] = mapped_column(ForeignKey("sites.id"), nullable=True)
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id"))
    asset: Mapped[Asset] = relationship()
    utility_type: Mapped[str] = mapped_column(String(30), default="compressor")
    meter_name: Mapped[str] = mapped_column(String(100), default="Main Power Meter")
    reading_value: Mapped[float] = mapped_column(Float)
    delta_consumption: Mapped[float] = mapped_column(Float, default=0.0)
    unit: Mapped[str] = mapped_column(String(20), default="kWh")
    recorded_by: Mapped[str] = mapped_column(String(100), default="Operator")
    recorded_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    notes: Mapped[str] = mapped_column(String(200), default="")


class LocationHistory(Base):
    __tablename__ = "location_history"
    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    site_id: Mapped[int | None] = mapped_column(ForeignKey("sites.id"), nullable=True)
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id"))
    from_location: Mapped[str] = mapped_column(String(100), default="")
    to_location: Mapped[str] = mapped_column(String(100))
    moved_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Transfer(Base):
    __tablename__ = "transfers"
    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    site_id: Mapped[int | None] = mapped_column(ForeignKey("sites.id"), nullable=True)
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id"))
    asset: Mapped[Asset] = relationship()
    from_location_id: Mapped[int | None] = mapped_column(ForeignKey("locations.id"), nullable=True)
    from_location: Mapped[Location | None] = relationship(foreign_keys=[from_location_id])
    from_location_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    to_location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"))
    to_location: Mapped[Location] = relationship(foreign_keys=[to_location_id])
    to_location_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending | approved | rejected
    requested_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    decided_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    reason: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Warehouse(Base):
    """Multi-warehouse master for spare parts storerooms across plant sites (SCR-032)."""
    __tablename__ = "warehouses"
    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    code: Mapped[str] = mapped_column(String(30), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    site_id: Mapped[int | None] = mapped_column(ForeignKey("sites.id"), nullable=True)
    location_area: Mapped[str] = mapped_column(String(120), default="Main Plant Store")
    manager_name: Mapped[str] = mapped_column(String(100), default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class SparePart(Base):
    __tablename__ = "spare_parts"
    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    sku: Mapped[str] = mapped_column(String(30), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    category: Mapped[str] = mapped_column(String(60), default="General")
    unit: Mapped[str] = mapped_column(String(20), default="pcs")
    stock: Mapped[int] = mapped_column(Integer, default=0)
    min_level: Mapped[int] = mapped_column(Integer, default=0)
    max_level: Mapped[int] = mapped_column(Integer, default=0)
    vendor: Mapped[str] = mapped_column(String(120), default="")
    unit_cost: Mapped[float] = mapped_column(Float, default=0.0)
    location_bin: Mapped[str] = mapped_column(String(40), default="Warehouse A-1")


class InventoryStock(Base):
    """Per-warehouse stock balance & Work Order reservation tracking (SCR-030)."""
    __tablename__ = "inventory_stock"
    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    site_id: Mapped[int | None] = mapped_column(ForeignKey("sites.id"), nullable=True)
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id"))
    warehouse: Mapped[Warehouse] = relationship()
    part_id: Mapped[int] = mapped_column(ForeignKey("spare_parts.id"))
    part: Mapped[SparePart] = relationship()
    on_hand: Mapped[int] = mapped_column(Integer, default=0)
    reserved_qty: Mapped[int] = mapped_column(Integer, default=0)
    bin_code: Mapped[str] = mapped_column(String(40), default="A-1")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class InventoryTransaction(Base):
    """Immutable inventory movement ledger: stock_in, reserve, unreserve, issue, return, transfer (SCR-031)."""
    __tablename__ = "inventory_transactions"
    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    site_id: Mapped[int | None] = mapped_column(ForeignKey("sites.id"), nullable=True)
    tx_type: Mapped[str] = mapped_column(String(30))
    part_id: Mapped[int] = mapped_column(ForeignKey("spare_parts.id"))
    part: Mapped[SparePart] = relationship()
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id"))
    warehouse: Mapped[Warehouse] = relationship(foreign_keys=[warehouse_id])
    to_warehouse_id: Mapped[int | None] = mapped_column(ForeignKey("warehouses.id"), nullable=True)
    to_warehouse: Mapped[Warehouse | None] = relationship(foreign_keys=[to_warehouse_id])
    qty: Mapped[int] = mapped_column(Integer)
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id"), nullable=True)
    reference: Mapped[str] = mapped_column(String(120), default="")
    notes: Mapped[str] = mapped_column(String(240), default="")
    performed_by: Mapped[str] = mapped_column(String(100), default="System")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class BOMItem(Base):
    """Bill of Materials linking SpareParts to an Asset node."""
    __tablename__ = "bom_items"
    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id"))
    asset: Mapped[Asset] = relationship(back_populates="boms")
    part_id: Mapped[int] = mapped_column(ForeignKey("spare_parts.id"))
    part: Mapped[SparePart] = relationship()
    qty_recommended: Mapped[int] = mapped_column(Integer, default=1)
    notes: Mapped[str] = mapped_column(String(200), default="")


class PurchaseRequest(Base):
    """Procurement workflow: reorder -> purchase request -> approval -> ordered -> received."""
    __tablename__ = "purchase_requests"
    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    site_id: Mapped[int | None] = mapped_column(ForeignKey("sites.id"), nullable=True)
    pr_number: Mapped[str] = mapped_column(String(30), unique=True)
    part_id: Mapped[int] = mapped_column(ForeignKey("spare_parts.id"))
    part: Mapped[SparePart] = relationship()
    qty: Mapped[int] = mapped_column(Integer, default=1)
    estimated_cost: Mapped[float] = mapped_column(Float, default=0.0)
    vendor: Mapped[str] = mapped_column(String(120), default="")
    requested_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    approved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="requested")  # requested | approved | ordered | received | rejected
    rejection_reason: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    ordered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    received_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Job(Base):
    """
    Work Order model compliant with DIN 31051 and EN 13306.
    Lifecycle: created -> planned -> approved -> in_progress -> review -> closed
    """
    __tablename__ = "jobs"
    __table_args__ = (
        Index("ix_jobs_org_status", "organization_id", "status"),
        Index("ix_jobs_org_created_at", "organization_id", "created_at"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    site_id: Mapped[int | None] = mapped_column(ForeignKey("sites.id"), nullable=True)
    wo_number: Mapped[str] = mapped_column(String(30), unique=True, default="")
    # DIN 31051 activity: inspection | servicing | repair | improvement
    din_type: Mapped[str] = mapped_column(String(20), default="repair")
    type: Mapped[str] = mapped_column(String(20), default="repair")  # backwards compatible: repair | scheduled | condition | improvement
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id"))
    asset: Mapped[Asset] = relationship()
    plan_id: Mapped[int | None] = mapped_column(ForeignKey("maintenance_plans.id"), nullable=True)
    cost_centre_id: Mapped[int | None] = mapped_column(ForeignKey("cost_centres.id"), nullable=True)
    cost_centre: Mapped[CostCentre | None] = relationship()
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    priority: Mapped[str] = mapped_column(String(10), default="medium")  # low | medium | high | critical
    # Lifecycle: created -> planned -> approved -> in_progress -> review -> closed (plus rejected, cancelled)
    status: Mapped[str] = mapped_column(String(20), default="created")

    estimated_cost: Mapped[float] = mapped_column(Float, default=0.0)
    estimated_hours: Mapped[float] = mapped_column(Float, default=2.0)
    labour_hours: Mapped[float] = mapped_column(Float, default=0.0)
    labour_rate: Mapped[float] = mapped_column(Float, default=0.0)
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    scheduled_start: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    scheduled_end: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    # ISO 14224 failure data (mandatory for completed repairs)
    breakdown_reason: Mapped[str] = mapped_column(String(160), default="")
    failure_mode: Mapped[str] = mapped_column(String(120), default="")
    failure_cause: Mapped[str] = mapped_column(String(160), default="")
    failure_effect: Mapped[str] = mapped_column(String(160), default="")
    failure_code_id: Mapped[int | None] = mapped_column(ForeignKey("failure_codes.id"), nullable=True)
    action_taken: Mapped[str] = mapped_column(Text, default="")
    rejection_reason: Mapped[str] = mapped_column(Text, default="")

    # Step 4: Enhanced Breakdown & Downtime Precision + Root Cause Analysis (SCR-026 to SCR-028)
    breakdown_start_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    breakdown_end_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    downtime_minutes: Mapped[float] = mapped_column(Float, default=0.0)
    downtime_type: Mapped[str] = mapped_column(String(30), default="unplanned")  # unplanned | planned | minor_stop | none
    root_cause_analysis: Mapped[str] = mapped_column(Text, default="")
    corrective_action: Mapped[str] = mapped_column(Text, default="")
    preventive_action: Mapped[str] = mapped_column(Text, default="")
    production_confirmed_by: Mapped[str] = mapped_column(String(100), default="")
    production_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    # Safety LOTO permit
    loto_required: Mapped[bool] = mapped_column(Boolean, default=False)
    loto_signed: Mapped[bool] = mapped_column(Boolean, default=False)
    loto_signed_by: Mapped[str] = mapped_column(String(100), default="")
    loto_signed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    # Contractor assignment
    contractor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    contractor_invoice_ref: Mapped[str] = mapped_column(String(80), default="")
    contractor_invoice_amount: Mapped[float] = mapped_column(Float, default=0.0)
    contractor_notes: Mapped[str] = mapped_column(Text, default="")

    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    assigned_to: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    assigned_by_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    warranty_at_creation: Mapped[bool] = mapped_column(Boolean, default=False)
    sla_breached: Mapped[bool] = mapped_column(Boolean, default=False)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    sent_for_approval_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    start_time: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    end_time: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    parts: Mapped[list["JobPart"]] = relationship(cascade="all, delete-orphan")
    photos: Mapped[list["JobPhoto"]] = relationship(cascade="all, delete-orphan")
    checklists: Mapped[list["WorkOrderChecklist"]] = relationship(cascade="all, delete-orphan")
    loto_steps: Mapped[list["WorkOrderLOTO"]] = relationship(cascade="all, delete-orphan")


class WorkOrderChecklist(Base):
    """Digital step-by-step checklist task for work orders."""
    __tablename__ = "work_order_checklists"
    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"))
    step_number: Mapped[int] = mapped_column(Integer, default=1)
    task_description: Mapped[str] = mapped_column(String(250))
    is_mandatory: Mapped[bool] = mapped_column(Boolean, default=True)
    is_completed: Mapped[bool] = mapped_column(Boolean, default=False)
    completed_by: Mapped[str] = mapped_column(String(100), default="")
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    notes: Mapped[str] = mapped_column(String(200), default="")


class WorkOrderLOTO(Base):
    """Mandatory safety Permit to Work / Lockout-Tagout sign-off."""
    __tablename__ = "work_order_loto"
    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"))
    step_number: Mapped[int] = mapped_column(Integer, default=1)
    hazard_description: Mapped[str] = mapped_column(String(250))
    # Hazard types: electrical | hydraulic | pneumatic | thermal | chemical | mechanical | ppe
    loto_type: Mapped[str] = mapped_column(String(30), default="electrical")
    verified: Mapped[bool] = mapped_column(Boolean, default=False)
    verified_by: Mapped[str] = mapped_column(String(100), default="")
    verified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class WorkOrderAssignment(Base):
    """Multi-technician & shift assignment per Work Order (SCR-035)."""
    __tablename__ = "work_order_assignments"
    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    user: Mapped[User] = relationship(foreign_keys=[user_id])
    shift_id: Mapped[int | None] = mapped_column(ForeignKey("shifts.id"), nullable=True)
    role_in_job: Mapped[str] = mapped_column(String(30), default="lead")  # lead | helper | inspector
    assigned_by: Mapped[str] = mapped_column(String(100), default="Manager")
    assigned_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    notes: Mapped[str] = mapped_column(String(240), default="")


class Shift(Base):
    """Factory shift schedule definition (SCR-036)."""
    __tablename__ = "shifts"
    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    code: Mapped[str] = mapped_column(String(20), unique=True)
    name: Mapped[str] = mapped_column(String(100))
    start_time: Mapped[str] = mapped_column(String(10))
    end_time: Mapped[str] = mapped_column(String(10))
    site_id: Mapped[int | None] = mapped_column(ForeignKey("sites.id"), nullable=True)
    supervisor_name: Mapped[str] = mapped_column(String(100), default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class TechnicianProfile(Base):
    """Technician skills, certifications, shift & availability master (SCR-034)."""
    __tablename__ = "technician_profiles"
    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    site_id: Mapped[int | None] = mapped_column(ForeignKey("sites.id"), nullable=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), unique=True)
    user: Mapped[User] = relationship()
    employee_code: Mapped[str] = mapped_column(String(30), default="")
    primary_trade: Mapped[str] = mapped_column(String(60), default="Multi-Skill")
    skills: Mapped[list] = mapped_column(JSON, default=list)
    certifications: Mapped[list] = mapped_column(JSON, default=list)
    shift_id: Mapped[int | None] = mapped_column(ForeignKey("shifts.id"), nullable=True)
    shift: Mapped[Shift | None] = relationship()
    availability: Mapped[str] = mapped_column(String(20), default="available")  # available | busy | off_shift | on_leave
    hourly_rate: Mapped[float] = mapped_column(Float, default=450.0)
    phone: Mapped[str] = mapped_column(String(40), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class JobPart(Base):
    __tablename__ = "job_parts"
    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"))
    part_id: Mapped[int] = mapped_column(ForeignKey("spare_parts.id"))
    part: Mapped[SparePart] = relationship()
    warehouse_id: Mapped[int | None] = mapped_column(ForeignKey("warehouses.id"), nullable=True)
    warehouse: Mapped[Warehouse | None] = relationship()
    reserved_stock_id: Mapped[int | None] = mapped_column(ForeignKey("inventory_stock.id"), nullable=True)
    reserved_qty: Mapped[int] = mapped_column(Integer, default=0)
    is_stock_reserved: Mapped[bool] = mapped_column(Boolean, default=False)
    reservation_source: Mapped[str] = mapped_column(String(30), default="bom_recommended")  # bom_recommended | warehouse_reservation | legacy_ambiguous | legacy_settled
    qty: Mapped[int] = mapped_column(Integer)
    unit_cost: Mapped[float] = mapped_column(Float, default=0.0)
    status: Mapped[str] = mapped_column(String(20), default="recommended")  # recommended | reserved | issued | returned
    budget_charged_amount: Mapped[float | None] = mapped_column(Float, nullable=True, default=None)
    budget_credited_on_return: Mapped[bool] = mapped_column(Boolean, default=False)


class JobPhoto(Base):
    __tablename__ = "job_photos"
    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"))
    filename: Mapped[str] = mapped_column(String(200))
    note: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AuditLog(Base):
    """Immutable audit trail compliant with ISO 55001 (stores before & after JSON states)."""
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    user_name: Mapped[str] = mapped_column(String(100))
    action: Mapped[str] = mapped_column(String(60))
    entity: Mapped[str] = mapped_column(String(60))
    entity_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    before_state: Mapped[str] = mapped_column(Text, default="")
    after_state: Mapped[str] = mapped_column(Text, default="")
    detail: Mapped[str] = mapped_column(Text, default="")


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (
        Index("ix_notifications_org_created_at", "organization_id", "created_at"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    message: Mapped[str] = mapped_column(String(300))
    link: Mapped[str] = mapped_column(String(100), default="")
    read: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

class Calibration(Base):
    """
    Calibration management module.
    Tracks instrument/asset calibration, certificates, standards, pass/fail/conditional results, and due dates.
    """
    __tablename__ = "calibrations"
    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    site_id: Mapped[int | None] = mapped_column(ForeignKey("sites.id"), nullable=True)
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id", ondelete="CASCADE"))
    asset: Mapped[Asset] = relationship(back_populates="calibrations")
    last_calibrated_date: Mapped[date] = mapped_column(Date)
    next_due_date: Mapped[date] = mapped_column(Date)
    calibrated_by: Mapped[str] = mapped_column(String(120))
    certificate_number: Mapped[str] = mapped_column(String(80))
    standard_used: Mapped[str | None] = mapped_column(String(120), nullable=True, default=None)
    result: Mapped[str] = mapped_column(String(30))  # pass | fail | conditional
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class CustomRole(Base):
    __tablename__ = "custom_roles"
    id = Column(Integer, primary_key=True)
    organization_id = Column(Integer, ForeignKey("organizations.id"), nullable=True, index=True)
    name = Column(String(60), unique=True, nullable=False)
    display_name = Column(String(100), nullable=False)
    privileges = Column(JSON, nullable=False, default=list)
    revoked_defaults = Column(JSON, nullable=True, default=list)
    is_global = Column(Boolean, nullable=False, default=False)
    review_required = Column(Boolean, nullable=False, default=False)
    review_notes = Column(String(300), nullable=False, default="")
    created_by = Column(String(120), nullable=True)
    created_at = Column(DateTime, default=utcnow)


class SecuritySettings(Base):
    __tablename__ = "security_settings"
    id = Column(Integer, primary_key=True, default=1)
    password_expiry_days = Column(Integer, default=90)
    session_timeout_minutes = Column(Integer, default=30)
    max_login_attempts = Column(Integer, default=5)
    lockout_minutes = Column(Integer, default=30)
    require_part11_esig = Column(Boolean, default=True)
    updated_by = Column(String(120), nullable=True)
    updated_at = Column(DateTime, default=utcnow)


class MaintenanceRequest(Base):
    """
    Dedicated Operator Maintenance Request Portal (Module 3: SCR-013 to SCR-015, URS-024 to URS-027).
    Lifecycle: submitted -> converted | rejected
    """
    __tablename__ = "maintenance_requests"
    __table_args__ = (
        Index("ix_maintenance_requests_org_status", "organization_id", "status"),
        Index("ix_maintenance_requests_org_created_at", "organization_id", "created_at"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    req_number: Mapped[str] = mapped_column(String(30), unique=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    site_id: Mapped[int | None] = mapped_column(ForeignKey("sites.id"), nullable=True)
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id"))
    asset: Mapped[Asset] = relationship()
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    category: Mapped[str] = mapped_column(String(40), default="breakdown")  # breakdown | abnormal_noise | leakage | overheating | electrical | safety | other
    severity: Mapped[str] = mapped_column(String(20), default="high")  # low | medium | high | critical
    machine_stopped: Mapped[bool] = mapped_column(Boolean, default=True)
    reported_down_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    photo_filename: Mapped[str] = mapped_column(String(200), default="")
    status: Mapped[str] = mapped_column(String(20), default="submitted")  # submitted | converted | rejected
    requested_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    reviewed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    rejection_reason: Mapped[str] = mapped_column(Text, default="")
    converted_job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class IdempotencyKey(Base):
    """Per-user persisted offline sync / mutation idempotency cache (24h TTL)."""
    __tablename__ = "idempotency_keys"
    __table_args__ = (
        UniqueConstraint("user_id", "key_hash", name="uq_idempotency_user_key"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    key_hash: Mapped[str] = mapped_column(String(64), index=True)
    request_hash: Mapped[str] = mapped_column(String(64))
    status_code: Mapped[int] = mapped_column(Integer)
    response_body: Mapped[bytes] = mapped_column(LargeBinary)
    content_type: Mapped[str] = mapped_column(String(120), default="application/json")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class PasswordHistory(Base):
    """Stores previous password hashes per user (last 3 kept) to block password reuse."""
    __tablename__ = "password_history"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    password_hash: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class WorkOrderSequence(Base):
    """Atomic per-organization, per-year work order numbering sequence."""
    __tablename__ = "work_order_sequences"
    __table_args__ = (
        UniqueConstraint("organization_id", "year", name="uq_wo_seq_org_year"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    year: Mapped[int] = mapped_column(Integer)
    last_number: Mapped[int] = mapped_column(Integer, default=0)


class ElectronicSignature(Base):
    """21 CFR Part 11 compliant non-repudiable electronic signature log."""
    __tablename__ = "electronic_signatures"
    __table_args__ = (
        Index("ix_esig_org_entity", "organization_id", "entity_type", "entity_id"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    entity_type: Mapped[str] = mapped_column(String(40))  # job | sop_document
    entity_id: Mapped[int] = mapped_column(Integer)
    action: Mapped[str] = mapped_column(String(40))  # loto_sign | job_close | sop_approve
    meaning: Mapped[str] = mapped_column(String(160))
    signer_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    signer_name: Mapped[str] = mapped_column(String(120))
    signer_email: Mapped[str] = mapped_column(String(120))
    signer_role: Mapped[str] = mapped_column(String(50))
    auth_method: Mapped[str] = mapped_column(String(30), default="password")
    signature_hash: Mapped[str] = mapped_column(String(64))
    notes: Mapped[str] = mapped_column(String(240), default="")
    signed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class ReportSchedule(Base):
    """Automated recurring report email delivery schedules."""
    __tablename__ = "report_schedules"
    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=1, index=True)
    recipient_email: Mapped[str] = mapped_column(String(160))
    frequency: Mapped[str] = mapped_column(String(20), default="weekly")  # daily | weekly | monthly
    report_type: Mapped[str] = mapped_column(String(40), default="breakdown")  # breakdown | summary | kpis | oee
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

