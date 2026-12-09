from datetime import UTC, datetime, timedelta
import pytest
from app.models import Run
from app.routers.runs import _to_csv
from app.schemas import _check_url
from app.scheduler import compute_next_run


def test_csv_export_includes_detail_fields():
    run = Run(
        spec={
            "fields": [
                {"name": "title"},
                {"name": "price"},
            ],
            "detail": {
                "link_field": "link",
                "fields": [
                    {"name": "description"},
                    {"name": "sku"},
                ],
            },
        },
        rows=[
            {
                "title": "Widget",
                "price": "$10",
                "description": "A very useful widget",
                "sku": "WDG-001",
            },
            {
                "title": "Gadget",
                "price": "$20",
                "description": None,
                "sku": "GDG-002",
            },
        ],
    )
    csv_text = _to_csv(run)
    lines = csv_text.strip().splitlines()
    assert lines[0] == "title,price,description,sku"
    assert lines[1] == "Widget,$10,A very useful widget,WDG-001"
    assert lines[2] == "Gadget,$20,,GDG-002"


def test_ssrf_protection_blocks_local_addresses(monkeypatch):
    import app.schemas
    monkeypatch.setattr(app.schemas, "ALLOW_LOCAL_URLS", False)

    # Local and private addresses must raise ValueError
    with pytest.raises(ValueError, match="Access to local or private network"):
        _check_url("http://127.0.0.1/admin")

    with pytest.raises(ValueError, match="Access to local or private network"):
        _check_url("http://localhost:8000/api")

    with pytest.raises(ValueError, match="Access to local or private network"):
        _check_url("http://169.254.169.254/latest/meta-data")

    with pytest.raises(ValueError, match="Access to local or private network"):
        _check_url("http://192.168.1.1/secret")

    with pytest.raises(ValueError, match="Access to local or private network"):
        _check_url("http://10.0.0.1/internal")


def test_compute_next_run_intervals():
    base_time = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)

    # 15m
    next_15m = compute_next_run("15m", from_time=base_time)
    assert next_15m == base_time + timedelta(minutes=15)

    # 2h / hourly
    next_hourly = compute_next_run("hourly", from_time=base_time)
    assert next_hourly == base_time + timedelta(hours=1)

    next_6h = compute_next_run("6h", from_time=base_time)
    assert next_6h == base_time + timedelta(hours=6)

    # 1d / daily
    next_daily = compute_next_run("daily", from_time=base_time)
    assert next_daily == base_time + timedelta(days=1)

    # 7d / weekly
    next_weekly = compute_next_run("weekly", from_time=base_time)
    assert next_weekly == base_time + timedelta(days=7)


def test_compute_next_run_cron():
    base_time = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)  # 2026-01-01 is Thursday
    # Cron: at 14:30 every day -> "30 14 * * *"
    next_run = compute_next_run("30 14 * * *", from_time=base_time)
    assert next_run == datetime(2026, 1, 1, 14, 30, 0, tzinfo=UTC)

    # Next hour: "0 * * * *"
    next_hour = compute_next_run("0 * * * *", from_time=base_time)
    assert next_hour == datetime(2026, 1, 1, 13, 0, 0, tzinfo=UTC)
