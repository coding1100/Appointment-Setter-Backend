"""backfill opening hours and time zone on existing voice agents

Agents created before opening hours were required get Monday to Friday,
09:00 to 17:00, in America/New_York. Values already set are left alone.

Revision ID: 20261102_0005
Revises: 20260630_0004
Create Date: 2026-11-02 00:00:00.000000
"""

from __future__ import annotations

import json

from alembic import op
import sqlalchemy as sa


revision = "20261102_0005"
down_revision = "20260630_0004"
branch_labels = None
depends_on = None

WEEKDAY_HOURS = {
    day: {"start": "09:00", "end": "17:00"} for day in ("monday", "tuesday", "wednesday", "thursday", "friday")
}
TIMEZONE = "America/New_York"


def upgrade() -> None:
    op.execute(
        sa.text(
            "UPDATE agents SET data = data || jsonb_build_object('working_hours', CAST(:hours AS jsonb)) "
            "WHERE COALESCE(data->'working_hours', '{}'::jsonb) = '{}'::jsonb"
        ).bindparams(hours=json.dumps(WEEKDAY_HOURS))
    )
    op.execute(
        sa.text(
            "UPDATE agents SET data = data || jsonb_build_object('timezone', CAST(:tz AS text)) "
            "WHERE COALESCE(data->>'timezone', '') = ''"
        ).bindparams(tz=TIMEZONE)
    )


def downgrade() -> None:
    # Data-only backfill: the values are indistinguishable from ones users saved
    # afterwards, so they are kept.
    pass
