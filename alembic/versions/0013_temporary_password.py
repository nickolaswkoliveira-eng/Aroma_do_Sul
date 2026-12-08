"""Senha temporária: usuarios.must_change_password (LGPD/AppSec, plano M10).

Usuários existentes recebem false: ninguém é obrigado a trocar a senha por causa desta migração.
"""
from alembic import op
import sqlalchemy as sa


revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    existing = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("usuarios")}
    if "must_change_password" not in existing:
        op.add_column("usuarios", sa.Column("must_change_password", sa.Boolean(), nullable=False,
                                            server_default=sa.false()))


def downgrade() -> None:
    existing = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("usuarios")}
    if "must_change_password" in existing:
        op.drop_column("usuarios", "must_change_password")
