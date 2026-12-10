"""Herstellerartikelnummer: Schalter beim Hersteller, Wert je Artikel und je Abgleich-Position

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-10 15:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0026'
down_revision: Union[str, Sequence[str], None] = '0025'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('manufacturers', schema=None) as b:
        b.add_column(sa.Column('has_extra_number', sa.Boolean(), server_default='0', nullable=False))
    with op.batch_alter_table('articles', schema=None) as b:
        b.add_column(sa.Column('extra_number', sa.String(length=50), nullable=True))
    with op.batch_alter_table('price_update_items', schema=None) as b:
        b.add_column(sa.Column('extra_number', sa.String(length=50), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('price_update_items', schema=None) as b:
        b.drop_column('extra_number')
    with op.batch_alter_table('articles', schema=None) as b:
        b.drop_column('extra_number')
    with op.batch_alter_table('manufacturers', schema=None) as b:
        b.drop_column('has_extra_number')
