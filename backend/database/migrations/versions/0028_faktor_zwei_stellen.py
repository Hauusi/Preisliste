"""Faktor VK/EK im Jahresabgleich mit zwei Nachkommastellen (vorher eine): vorhandene Positionen neu bestimmen

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-15 10:00:00

"""
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0028'
down_revision: Union[str, Sequence[str], None] = '0027'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _refactor(places: str) -> None:
    bind = op.get_bind()
    rows = bind.execute(sa.text("SELECT id, final_ek, final_vk FROM price_update_items "
                                "WHERE factor IS NOT NULL AND final_ek IS NOT NULL AND final_vk IS NOT NULL")).all()
    for item_id, ek, vk in rows:
        try:
            ek, vk = Decimal(ek), Decimal(vk)
        except (InvalidOperation, TypeError):
            continue
        if ek <= Decimal("0.01"):
            continue
        factor = (vk / ek).quantize(Decimal(places), rounding=ROUND_HALF_UP)
        bind.execute(sa.text("UPDATE price_update_items SET factor = :f WHERE id = :id"),
                     {"f": format(factor, "f"), "id": item_id})


def upgrade() -> None:
    _refactor("0.01")


def downgrade() -> None:
    _refactor("0.1")
