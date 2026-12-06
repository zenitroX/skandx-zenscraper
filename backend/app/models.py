from datetime import UTC, datetime

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


class User(Base):
    """An operator or superadmin with access to the Zenscrape control panel."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(100), unique=True, index=True)
    email: Mapped[str] = mapped_column(String(200), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    # superadmin | admin | viewer
    role: Mapped[str] = mapped_column(String(50), default="superadmin")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Proxy(Base):
    """A proxy server the browser can route traffic through."""

    __tablename__ = "proxies"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    # http://host:port, https://host:port or socks5://host:port
    server: Mapped[str] = mapped_column(Text)
    username: Mapped[str | None] = mapped_column(Text, nullable=True)
    password_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Browser time zone / locale to use with this proxy, so they match its country
    timezone: Mapped[str | None] = mapped_column(String(64), nullable=True)
    locale: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Result of the last "Test proxy": {ok, ip, country, city, org, datacenter, error, checked_at}
    last_check: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    @property
    def has_password(self) -> bool:
        return bool(self.password_encrypted)


class LoginProfile(Base):
    """A saved, logged-in browser session for one website account."""

    __tablename__ = "login_profiles"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    # Page where the user starts logging in
    start_url: Mapped[str] = mapped_column(Text)
    # Encrypted Playwright storage state (cookies + localStorage); None = never logged in
    state_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    # never | ok | expired
    status: Mapped[str] = mapped_column(String(20), default="never")
    cookie_count: Mapped[int] = mapped_column(default=0)
    # Log in and scrape through the same proxy: sites distrust sessions that hop IPs
    proxy_id: Mapped[int | None] = mapped_column(ForeignKey("proxies.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Template(Base):
    __tablename__ = "templates"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    url: Mapped[str] = mapped_column(Text)
    list_selector: Mapped[str | None] = mapped_column(Text, nullable=True)
    fields: Mapped[list] = mapped_column(JSON, default=list)
    login_profile_id: Mapped[int | None] = mapped_column(
        ForeignKey("login_profiles.id", ondelete="SET NULL"), nullable=True
    )
    proxy_id: Mapped[int | None] = mapped_column(ForeignKey("proxies.id", ondelete="SET NULL"), nullable=True)
    pagination: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    detail: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    wait_for: Mapped[str | None] = mapped_column(Text, nullable=True)
    webhook_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    schedule: Mapped[str | None] = mapped_column(String(100), nullable=True)
    schedule_enabled: Mapped[bool | None] = mapped_column(default=False, nullable=True)
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Encrypted cookies kept from the last run (when no login is used), so the
    # site sees a returning visitor instead of a brand-new one every time
    state_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    runs: Mapped[list["Run"]] = relationship(
        back_populates="template", cascade="all, delete-orphan"
    )


class Run(Base):
    __tablename__ = "runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    template_id: Mapped[int] = mapped_column(
        ForeignKey("templates.id", ondelete="CASCADE"), index=True
    )
    # pending -> running -> done | failed
    status: Mapped[str] = mapped_column(String(20), default="pending")
    # Copy of the template spec at the time of the run, so old runs stay reproducible
    spec: Mapped[dict] = mapped_column(JSON)
    rows: Mapped[list | None] = mapped_column(JSON, nullable=True)
    warnings: Mapped[list] = mapped_column(JSON, default=list)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Site analysis from this run (status, protection, blocking, ...)
    site: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    attempts: Mapped[int | None] = mapped_column(nullable=True)
    # What a running run is doing right now, e.g. "Page 3 of 10"
    progress: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    template: Mapped[Template] = relationship(back_populates="runs")

    @property
    def row_count(self) -> int | None:
        return len(self.rows) if self.rows is not None else None
