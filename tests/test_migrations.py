"""Alembic migration smoke test.

Runs the full migration chain against a throwaway SQLite database and checks the
schema is built (and torn down) correctly, so the baseline migration stays in
sync with the models the app ships.
"""

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

_REPO_ROOT = Path(__file__).resolve().parent.parent
_EXPECTED_TABLES = {"clinics", "conversations", "messages", "bookings", "slot_reservations"}


def _alembic_config(db_url: str) -> Config:
    cfg = Config(str(_REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(_REPO_ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


def test_migration_round_trip(tmp_path) -> None:
    db_url = f"sqlite:///{tmp_path / 'migrated.db'}"
    cfg = _alembic_config(db_url)

    command.upgrade(cfg, "head")
    inspector = inspect(create_engine(db_url))
    assert _EXPECTED_TABLES <= set(inspector.get_table_names())

    # The bookings table must carry the GDPR/consent columns the app relies on.
    booking_cols = {c["name"] for c in inspector.get_columns("bookings")}
    assert {"patient_name", "phone", "consent_given", "status", "start_time"} <= booking_cols

    # The double-booking guard's unique (clinic_id, start_time) must exist.
    uniques = inspector.get_unique_constraints("slot_reservations")
    assert any(set(u["column_names"]) == {"clinic_id", "start_time"} for u in uniques), uniques

    command.downgrade(cfg, "base")
    tables_after = set(inspect(create_engine(db_url)).get_table_names())
    assert not (_EXPECTED_TABLES & tables_after)
