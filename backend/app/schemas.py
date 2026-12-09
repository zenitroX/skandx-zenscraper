import ipaddress
import re
import socket
from datetime import datetime
from typing import Literal
from urllib.parse import urlparse, urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .config import ALLOW_LOCAL_URLS


def _is_private_host(hostname: str) -> bool:
    if not hostname:
        return True
    hostname = hostname.lower()
    if hostname in ("localhost", "0.0.0.0"):
        return True
    try:
        ip = ipaddress.ip_address(hostname)
        return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
    except ValueError:
        pass
    try:
        ip_str = socket.gethostbyname(hostname)
        ip = ipaddress.ip_address(ip_str)
        return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
    except Exception:
        return False


def _check_url(value: str) -> str:
    value = value.strip()
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("URL must start with http:// or https://")
    if not ALLOW_LOCAL_URLS and _is_private_host(parsed.hostname or ""):
        raise ValueError("Access to local or private network addresses is forbidden")
    return value


class FieldSpec(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    selector: str = Field(min_length=1)
    # "text", "html", or the name of any HTML attribute (href, src, alt, ...)
    attr: str = Field(default="text", min_length=1, max_length=100)
    # Return every match as an array instead of only the first
    multiple: bool = False
    # In list mode: "item" reads inside each list item, "page" reads from the whole page
    scope: Literal["item", "page"] = "item"
    # Clean-up applied to the extracted value
    #   number:  "£1,234.50" -> 1234.5     integer: "1,234 reviews" -> 1234
    #   regex:   first match of `pattern` (its first group, if it has one)
    transform: Literal["none", "number", "integer", "regex", "india_datetime"] = "none"
    pattern: str | None = None

    @model_validator(mode="after")
    def _check_pattern(self):
        if self.transform == "regex":
            if not self.pattern:
                raise ValueError(f"Field '{self.name}': enter a pattern")
            try:
                re.compile(self.pattern)
            except re.error as exc:
                raise ValueError(f"Field '{self.name}': invalid pattern ({exc})")
        return self


class Pagination(BaseModel):
    """How to reach more results than the first page shows."""

    # none: first page only
    # next_button: click/follow the "Next" link until it disappears
    # url_pattern: page 1 is the template URL, page N is `url_pattern` with {page} = N
    # infinite_scroll: scroll down until no more items load
    # load_more: click the "Load more" button until it disappears
    type: Literal["none", "next_button", "url_pattern", "infinite_scroll", "load_more"] = "none"
    next_selector: str | None = None
    url_pattern: str | None = None
    max_pages: int = Field(default=5, ge=1, le=500)

    @model_validator(mode="after")
    def _check(self):
        if self.type in ("next_button", "load_more") and not (self.next_selector or "").strip():
            raise ValueError("Pick the button to click for more pages")
        if self.type == "url_pattern":
            if "{page}" not in (self.url_pattern or ""):
                raise ValueError("The page address must contain {page} where the page number goes")
            _check_url(self.url_pattern.replace("{page}", "2"))
        return self


class BankeauctionsRegion(BaseModel):
    filter_value: str = Field(pattern=r"^[0-9]{1,12}$")
    expected_state: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z][A-Za-z .'-]*$")
    districts: list[str] = Field(min_length=1, max_length=120)
    state_aliases: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("districts", "state_aliases")
    @classmethod
    def _validate_names(cls, names):
        cleaned = [name.strip() for name in names]
        if any(not re.fullmatch(r"[A-Za-z][A-Za-z .'-]{0,79}", name) for name in cleaned):
            raise ValueError("Enter valid district or state names")
        return cleaned


class DetailSpec(BaseModel):
    """Open each row's link and add fields from that page to the row."""

    link_field: str
    strategy: Literal["direct", "bankeauctions", "bank_notice"] = "direct"
    baanknet_catalog: bool = False
    notice_detail_selector: str | None = Field(default=None, min_length=1)
    bankeauctions_state: Literal["tamil_nadu"] | None = None
    bankeauctions_region: BankeauctionsRegion | None = None
    resume_batches: bool = False
    bankeauctions_cities: list[str] = Field(default_factory=list, max_length=50)
    fields: list[FieldSpec] = Field(default_factory=list)
    max_items: int = Field(default=50, ge=1, le=5000)


class TemplateSpec(BaseModel):
    url: str
    list_selector: str | None = None
    fields: list[FieldSpec] = Field(min_length=1)
    # Saved login to use when loading the page
    login_profile_id: int | None = None
    # Proxy to load the page through (default: the login's proxy, if any)
    proxy_id: int | None = None
    pagination: Pagination = Field(default_factory=Pagination)
    detail: DetailSpec | None = None
    # Wait for this element to appear before scraping (slow, script-heavy sites)
    wait_for: str | None = None
    webhook_url: str | None = None
    schedule: str | None = None
    schedule_enabled: bool = False

    _url = field_validator("url")(_check_url)

    @field_validator("list_selector", "wait_for", "webhook_url", "schedule")
    @classmethod
    def _blank_to_none(cls, value: str | None) -> str | None:
        return value.strip() or None if value else None

    @field_validator("pagination", mode="before")
    @classmethod
    def _none_to_default(cls, value):
        return Pagination() if value is None else value

    @model_validator(mode="after")
    def _unique_names(self):
        names = [f.name for f in self.fields]
        if self.detail:
            if self.detail.notice_detail_selector and (
                self.detail.strategy != "bank_notice" or self.detail.baanknet_catalog
                or urlsplit(self.url).scheme != "https"
            ):
                raise ValueError("Notice detail links require a public HTTPS bank notice index")
            if self.detail.baanknet_catalog:
                source = urlsplit(self.url)
                if (self.detail.strategy != "bank_notice" or source.scheme != "https"
                        or source.netloc != "baanknet.com" or source.path != "/property-listing"
                        or self.pagination.type not in ("none", "infinite_scroll")
                        or self.pagination.max_pages > 5 or not self.list_selector):
                    raise ValueError("Use the Baanknet property catalog with at most five scroll rounds")
            if self.detail.strategy == "direct" and self.detail.link_field not in names:
                raise ValueError("Detail pages: choose which field holds the link")
            if self.detail.strategy == "bankeauctions" and self.detail.link_field != "detail_target":
                raise ValueError("The Bankeauctions preset uses its generated detail link")
            if self.detail.strategy == "bank_notice":
                if self.detail.link_field not in names or self.detail.fields:
                    raise ValueError("Bank notices require a document link field")
                if self.detail.max_items > 25:
                    raise ValueError("Bank notice runs can process up to 25 documents")
                if self.login_profile_id or self.proxy_id:
                    raise ValueError("Use a public notice page for the Bank Notice Crawler")
            elif not self.detail.fields:
                raise ValueError("Detail pages require at least one field")
            region = self.detail.bankeauctions_region
            if region and (self.detail.strategy != "bankeauctions" or self.detail.bankeauctions_state):
                raise ValueError("Use the regional configuration with the Bankeauctions strategy")
            if self.detail.resume_batches or self.detail.bankeauctions_cities:
                if (self.detail.strategy != "bankeauctions"
                        or not (region or self.detail.bankeauctions_state)
                        or self.pagination.type != "next_button"):
                    raise ValueError("City selection and resumable batches require a Bankeauctions region and next-page pagination")
            names += [f.name for f in self.detail.fields]
        if len(names) != len(set(names)):
            raise ValueError("Field names must be unique (including detail page fields)")
        return self


class TemplateIn(TemplateSpec):
    name: str = Field(min_length=1, max_length=200)


class TemplateOut(TemplateIn):
    model_config = ConfigDict(from_attributes=True)

    id: int
    next_run_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class RunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    template_id: int
    status: str
    warnings: list[str]
    error: str | None
    row_count: int | None
    created_at: datetime
    finished_at: datetime | None
    attempts: int | None = None
    progress: str | None = None


class RunDetail(RunOut):
    spec: TemplateSpec
    rows: list[dict] | None
    site: dict | None


class PreviewIn(BaseModel):
    url: str
    login_profile_id: int | None = None
    proxy_id: int | None = None

    _url = field_validator("url")(_check_url)


class PreviewOut(BaseModel):
    id: str
    url: str
    title: str
    site: dict


class TestResult(BaseModel):
    rows: list[dict]
    warnings: list[str]
    site: dict | None
    error: str | None = None


class LoginProfileIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    start_url: str
    proxy_id: int | None = None

    _url = field_validator("start_url")(_check_url)


class LoginProfileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    start_url: str
    status: str
    cookie_count: int
    proxy_id: int | None
    created_at: datetime
    updated_at: datetime
    last_used_at: datetime | None


class LiveSessionOut(BaseModel):
    id: str
    profile_id: int


_PROXY_SCHEMES = ("http", "https", "socks4", "socks5")


class ProxyIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    server: str
    username: str | None = None
    # None on update = keep the saved password; "" = remove it
    password: str | None = None
    timezone: str | None = None
    locale: str | None = None

    @field_validator("server")
    @classmethod
    def _check_server(cls, value: str) -> str:
        value = value.strip()
        if "://" not in value:
            value = f"http://{value}"
        parsed = urlparse(value)
        if parsed.scheme not in _PROXY_SCHEMES or not parsed.hostname or not parsed.port:
            raise ValueError("Use the form http://host:port (or https://, socks5://)")
        if parsed.username or parsed.password:
            raise ValueError("Put the username and password in their own fields, not in the address")
        return value

    @field_validator("username", "timezone", "locale")
    @classmethod
    def _blank_to_none(cls, value: str | None) -> str | None:
        return value.strip() or None if value else None


class ProxyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    server: str
    username: str | None
    has_password: bool
    timezone: str | None
    locale: str | None
    last_check: dict | None
    created_at: datetime


class UserCreate(BaseModel):
    username: str = Field(min_length=3, max_length=50)
    email: str = Field(min_length=5, max_length=100)
    password: str = Field(min_length=6, max_length=100)
    role: Literal["superadmin", "admin", "viewer"] = "admin"


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    email: str
    role: str
    is_active: bool
    created_at: datetime
    last_login_at: datetime | None


class LoginIn(BaseModel):
    username: str
    password: str


class LoginOut(BaseModel):
    token: str
    user: UserOut


class ChangePasswordIn(BaseModel):
    old_password: str
    new_password: str = Field(min_length=6, max_length=100)


class SystemMetrics(BaseModel):
    cpu_load_1m: float
    cpu_load_5m: float
    cpu_load_15m: float
    memory_total_mb: int
    memory_used_mb: int
    memory_free_mb: int
    memory_percent: float
    swap_total_mb: int
    swap_used_mb: int
    disk_total_gb: float
    disk_used_gb: float
    disk_free_gb: float
    disk_percent: float
    uptime_seconds: int


class BrowserMetrics(BaseModel):
    channel: str | None
    version: str | None
    user_agent: str | None
    interactive_slots_total: int
    interactive_slots_in_use: int
    batch_slots_total: int
    batch_slots_in_use: int
    active_live_sessions: int


class ScraperMetrics(BaseModel):
    total_templates: int
    scheduled_templates: int
    total_runs: int
    runs_done: int
    runs_failed: int
    runs_running: int
    success_rate_percent: float
    total_rows_extracted: int


class ProxyMetrics(BaseModel):
    total_proxies: int
    healthy_proxies: int
    failing_proxies: int


class AdminMetrics(BaseModel):
    system: SystemMetrics
    browser: BrowserMetrics
    scraper: ScraperMetrics
    proxy: ProxyMetrics
    active_runs: list[dict]
