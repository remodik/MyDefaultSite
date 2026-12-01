"""SQLAlchemy models for the licensing subsystem.

All tables use the ``lic_`` prefix so they never collide with the site's
pre-existing ``projects`` / ``files`` / ``licenses`` / ``license_logs``
tables (which belong to unrelated features).

Hierarchy: a **project** is a package folder; it contains **project files**
(``economy/core.py`` etc.). A **license** grants a **client** access to one
project; individual files can be toggled per-license via **module overrides**.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import uuid4

from core.time import UTCDateTime, utc_now
from database import Base
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

LICENSE_STATUSES = ("active", "suspended", "revoked", "unlocked")
LICENSE_PLANS = ("month", "year", "lifetime")
LicenseMode = Literal["local", "remote"]

# Payment lifecycle, tracked separately from ``status`` because money and
# access are different things: a license can be ``active`` (bot works) while
# still ``unpaid`` (trial), and ``paid`` is what justifies going ``unlocked``.
#
#   none    — no price set; nothing to pay (internal / gift / trial)
#   unpaid  — the owner set a price; waiting for the client to pay
#   pending — the client pressed "I paid"; the owner must verify the money
#   paid    — the owner confirmed receipt (terminal)
PAYMENT_STATUSES = ("none", "unpaid", "pending", "paid")


class LicProject(Base):
    __tablename__ = "lic_projects"
    __table_args__ = (Index("ix_lic_projects_slug", "slug", unique=True),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    slug: Mapped[str] = mapped_column(String(120), nullable=False, unique=True)
    description: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)

    files: Mapped[list["LicProjectFile"]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )


class LicProjectFile(Base):
    __tablename__ = "lic_project_files"
    __table_args__ = (
        UniqueConstraint("project_id", "relative_path", name="uq_lic_file_path"),
        Index("ix_lic_project_files_project_id", "project_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("lic_projects.id", ondelete="CASCADE"), nullable=False
    )
    relative_path: Mapped[str] = mapped_column(String(512), nullable=False)
    content_enc: Mapped[str] = mapped_column(Text, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utc_now, onupdate=utc_now, nullable=False
    )

    project: Mapped["LicProject"] = relationship(back_populates="files")


class LicClient(Base):
    __tablename__ = "lic_clients"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    contact: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    token_version: Mapped[str] = mapped_column(String(32), default=lambda: uuid4().hex)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)


class LicLicense(Base):
    __tablename__ = "lic_licenses"
    __table_args__ = (
        CheckConstraint("mode IN ('local', 'remote')", name="ck_lic_licenses_mode"),
        Index("ix_lic_licenses_key_hash", "key_hash", unique=True),
        Index("ix_lic_licenses_client_id", "client_id"),
        Index("ix_lic_licenses_project_id", "project_id"),
        Index("ix_lic_licenses_payment_status", "payment_status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    client_id: Mapped[int] = mapped_column(
        ForeignKey("lic_clients.id", ondelete="CASCADE"), nullable=False
    )
    project_id: Mapped[int] = mapped_column(
        ForeignKey("lic_projects.id", ondelete="CASCADE"), nullable=False
    )
    key_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    key_last4: Mapped[str] = mapped_column(String(4), nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="active", nullable=False)
    mode: Mapped[LicenseMode | None] = mapped_column(String(8))
    plan: Mapped[str] = mapped_column(String(8), default="lifetime", nullable=False)
    hardware_fingerprint: Mapped[str | None] = mapped_column(String(256), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    note: Mapped[str | None] = mapped_column(String(512), nullable=True)

    price_amount: Mapped[int | None] = mapped_column(Integer, nullable=True)
    price_currency: Mapped[str] = mapped_column(String(3), default="RUB", nullable=False)
    payment_status: Mapped[str] = mapped_column(String(16), default="none", nullable=False)
    payment_instructions: Mapped[str | None] = mapped_column(Text, nullable=True)
    payment_claimed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    paid_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)

    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), default=utc_now, onupdate=utc_now, nullable=False
    )


class LicModuleOverride(Base):
    """Per-license enable/disable of a single project file."""

    __tablename__ = "lic_license_module_overrides"
    __table_args__ = (
        UniqueConstraint("license_id", "project_file_id", name="uq_lic_override"),
        Index("ix_lic_override_license_id", "license_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    license_id: Mapped[int] = mapped_column(
        ForeignKey("lic_licenses.id", ondelete="CASCADE"), nullable=False
    )
    project_file_id: Mapped[int] = mapped_column(
        ForeignKey("lic_project_files.id", ondelete="CASCADE"), nullable=False
    )
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)


class LicAccessLog(Base):
    __tablename__ = "lic_access_logs"
    __table_args__ = (
        Index("ix_lic_access_logs_license_id", "license_id"),
        Index("ix_lic_access_logs_requested_at", "requested_at"),
        Index("ix_lic_access_logs_success", "success"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    license_id: Mapped[int | None] = mapped_column(
        ForeignKey("lic_licenses.id", ondelete="SET NULL"), nullable=True
    )
    project_file_id: Mapped[int | None] = mapped_column(
        ForeignKey("lic_project_files.id", ondelete="SET NULL"), nullable=True
    )
    attempted_key_last4: Mapped[str | None] = mapped_column(String(4), nullable=True)
    mode: Mapped[str | None] = mapped_column(String(8), nullable=True)  # local / remote
    entrypoint: Mapped[str | None] = mapped_column(String(256), nullable=True)
    requested_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)
    ip_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(256), nullable=True)
    hardware_fingerprint: Mapped[str | None] = mapped_column(String(256), nullable=True)
    success: Mapped[bool] = mapped_column(Boolean, nullable=False)
    reason: Mapped[str | None] = mapped_column(String(64), nullable=True)


class LicSecurityFlag(Base):
    """Automatic security detections, kept separate from ordinary access logs."""

    __tablename__ = "lic_security_flags"
    __table_args__ = (
        Index("ix_lic_security_flags_license_id", "license_id"),
        Index("ix_lic_security_flags_detected_at", "detected_at"),
        Index("ix_lic_security_flags_resolved", "resolved"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    license_id: Mapped[int] = mapped_column(
        ForeignKey("lic_licenses.id", ondelete="CASCADE"), nullable=False
    )
    flag_type: Mapped[str] = mapped_column(String(32), nullable=False)
    detected_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, nullable=False)
    details: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON
    auto_action: Mapped[str | None] = mapped_column(String(32), nullable=True)  # e.g. "suspended"
    resolved: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    resolution: Mapped[str | None] = mapped_column(String(32), nullable=True)  # revoked / dismissed
    resolved_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
