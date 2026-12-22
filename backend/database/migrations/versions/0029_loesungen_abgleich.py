"""Jahresabgleich: Lösungen für unklare Artikel (inaktiv, anfragen, Preis von Hand) und Aktiv-Kennzeichen

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-22 10:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0029'
down_revision: Union[str, Sequence[str], None] = '0028'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('articles', schema=None) as b:
        b.add_column(sa.Column('active', sa.Boolean(), nullable=False, server_default='1'))
    with op.batch_alter_table('price_update_items', schema=None) as b:
        b.add_column(sa.Column('active', sa.Boolean(), nullable=False, server_default='1'))
        b.add_column(sa.Column('resolution', sa.String(12), nullable=True))
        b.add_column(sa.Column('resolution_note', sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('price_update_items', schema=None) as b:
        b.drop_column('resolution_note')
        b.drop_column('resolution')
        b.drop_column('active')
    with op.batch_alter_table('articles', schema=None) as b:
        b.drop_column('active')
