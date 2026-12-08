"""LGPD/segurança: RLS em todas as tabelas e nenhum acesso para anon/authenticated (Data API do Supabase).

Não altera nem apaga dados. Ver database/postgres_security.py.
"""
from alembic import op

from database.postgres_security import harden_public_schema


revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    harden_public_schema(op.get_bind())


def downgrade() -> None:
    # Reabrir o banco à API pública seria um retrocesso de segurança; o downgrade é intencionalmente vazio.
    pass
