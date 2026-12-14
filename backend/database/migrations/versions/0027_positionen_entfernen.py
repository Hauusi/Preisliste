"""Jahresabgleich: Positionen aus unserer Liste entfernen (wer, wann)

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-14 10:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0027'
down_revision: Union[str, Sequence[str], None] = '0026'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('price_update_items', schema=None) as b:
        b.add_column(sa.Column('removed_by', sa.Integer(), nullable=True))
        b.add_column(sa.Column('removed_at', sa.DateTime(), nullable=True))
        b.create_foreign_key('fk_price_update_items_removed_by', 'users', ['removed_by'], ['id'])


def downgrade() -> None:
    with op.batch_alter_table('price_update_items', schema=None) as b:
        b.drop_constraint('fk_price_update_items_removed_by', type_='foreignkey')
        b.drop_column('removed_at')
        b.drop_column('removed_by')
