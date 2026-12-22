"""add notification tracking to approval_requests

Revision ID: a7c2e9b4d1f0
Revises: fab551fff4d9
Create Date: 2026-12-22 12:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a7c2e9b4d1f0'
down_revision: Union[str, Sequence[str], None] = 'fab551fff4d9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Agrega columnas para reintentar notificaciones al solicitante."""
    with op.batch_alter_table("approval_requests") as batch_op:
        batch_op.add_column(
            sa.Column(
                "notified_at",
                sa.DateTime(),
                nullable=True,
            )
        )
        batch_op.add_column(
            sa.Column(
                "notification_attempts",
                sa.Integer(),
                nullable=False,
                server_default="0",
            )
        )

    # Las filas históricas ya resueltas no deben reenviarse tras el
    # despliegue. Las APPROVED no se marcan: el worker aún debe
    # ejecutarlas y notificarles el resultado final.
    op.execute(
        """
        UPDATE approval_requests
        SET notified_at = COALESCE(
            completed_at,
            rejected_at,
            updated_at,
            created_at
        )
        WHERE status IN ('COMPLETED', 'FAILED', 'REJECTED')
        """
    )


def downgrade() -> None:
    """Elimina el control de notificaciones."""
    with op.batch_alter_table("approval_requests") as batch_op:
        batch_op.drop_column("notification_attempts")
        batch_op.drop_column("notified_at")
