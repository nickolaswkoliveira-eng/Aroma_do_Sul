"""Remove clientes.notes (LGPD, plano B4: campo livre sem uso, que convidava a guardar dado desnecessário).

O app também apaga a coluna sozinho na inicialização (database/connection.py), então a ordem em relação ao
deploy não importa. O downgrade recria a coluna vazia: o conteúdo antigo não é recuperável.
"""
from alembic import op
import sqlalchemy as sa


revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    existing = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("clientes")}
    if "notes" in existing:
        with op.batch_alter_table("clientes") as batch:
            batch.drop_column("notes")


def downgrade() -> None:
    existing = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("clientes")}
    if "notes" not in existing:
        op.add_column("clientes", sa.Column("notes", sa.Text(), nullable=False, server_default=""))
