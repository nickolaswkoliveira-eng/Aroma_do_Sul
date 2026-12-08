from alembic import op
import sqlalchemy as sa


revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "compras" in set(sa.inspect(op.get_bind()).get_table_names()):
        return
    op.create_table(
        "compras",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("product_id", sa.Integer(), sa.ForeignKey("produtos.id"), nullable=False),
        sa.Column("quantity", sa.Float(), nullable=False),
        sa.Column("unit_cost", sa.Numeric(12, 2), nullable=False),
        sa.Column("total", sa.Numeric(12, 2), nullable=False),
        sa.Column("previous_cost", sa.Numeric(12, 2), nullable=False, server_default="0"),
        sa.Column("new_cost", sa.Numeric(12, 2), nullable=False, server_default="0"),
        sa.Column("supplier", sa.String(120), nullable=False, server_default=""),
        sa.Column("payable_id", sa.Integer(), sa.ForeignKey("contas_pagar.id"), nullable=True),
        sa.Column("responsible", sa.String(80), nullable=False, server_default="SISTEMA_HOMOLOGACAO"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_compras_product_id", "compras", ["product_id"])
    op.create_index("ix_compras_created_at", "compras", ["created_at"])


def downgrade() -> None:
    if "compras" in set(sa.inspect(op.get_bind()).get_table_names()):
        op.drop_table("compras")
