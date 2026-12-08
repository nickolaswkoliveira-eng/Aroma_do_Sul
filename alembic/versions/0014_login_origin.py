"""Origem das tentativas de login: auditoria_login.origin (LGPD/AppSec, plano B2).

Guarda só uma impressão com sal do IP (16 caracteres), nunca o IP. Linhas antigas ficam com origem vazia.
"""
from alembic import op
import sqlalchemy as sa


revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    existing = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("auditoria_login")}
    if "origin" not in existing:
        op.add_column("auditoria_login", sa.Column("origin", sa.String(16), nullable=False, server_default=""))


def downgrade() -> None:
    existing = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("auditoria_login")}
    if "origin" in existing:
        op.drop_column("auditoria_login", "origin")
