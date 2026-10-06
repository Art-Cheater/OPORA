"""Журнал посещений сайта Кировсвет и счётчик отправок заявки.

Revision ID: 071_kirovsvet_visits
Revises: 070_kirovsvet_site_content
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "071_kirovsvet_visits"
down_revision = "070_kirovsvet_site_content"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    names = set(sa.inspect(bind).get_table_names())
    if "kirovsvet_visits" not in names:
        op.create_table(
            "kirovsvet_visits",
            sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("ip", sa.String(64), nullable=False),
            sa.Column("path", sa.String(200), nullable=False),
            sa.Column("action", sa.String(24), nullable=False),
        )
        op.create_index("ix_kirovsvet_visits_created", "kirovsvet_visits", ["created_at"])
        op.create_index("ix_kirovsvet_visits_ip", "kirovsvet_visits", ["ip", "created_at"])
    if "kirovsvet_ticket_hits" not in names:
        op.create_table(
            "kirovsvet_ticket_hits",
            sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("ip", sa.String(64), nullable=False),
            sa.Column("kind", sa.String(16), nullable=False),
        )
        op.create_index("ix_kirovsvet_ticket_hits_created", "kirovsvet_ticket_hits", ["created_at"])
        op.create_index("ix_kirovsvet_ticket_hits_ip", "kirovsvet_ticket_hits", ["ip", "created_at"])


def downgrade():
    bind = op.get_bind()
    names = set(sa.inspect(bind).get_table_names())
    if "kirovsvet_ticket_hits" in names:
        op.drop_index("ix_kirovsvet_ticket_hits_ip", table_name="kirovsvet_ticket_hits")
        op.drop_index("ix_kirovsvet_ticket_hits_created", table_name="kirovsvet_ticket_hits")
        op.drop_table("kirovsvet_ticket_hits")
    if "kirovsvet_visits" in names:
        op.drop_index("ix_kirovsvet_visits_ip", table_name="kirovsvet_visits")
        op.drop_index("ix_kirovsvet_visits_created", table_name="kirovsvet_visits")
        op.drop_table("kirovsvet_visits")
