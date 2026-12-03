from alembic import op
import sqlalchemy as sa


revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if "adicionais" not in tables:
        op.create_table(
            "adicionais",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("name", sa.String(80), nullable=False, unique=True),
            sa.Column("price", sa.Numeric(12, 2), nullable=False, server_default="0"),
            sa.Column("ingredient_id", sa.Integer(), sa.ForeignKey("produtos.id"), nullable=True),
            sa.Column("ingredient_quantity", sa.Float(), nullable=False, server_default="0"),
            sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        )
    if "itens_pedido_adicionais" not in tables:
        op.create_table(
            "itens_pedido_adicionais",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("order_item_id", sa.Integer(), sa.ForeignKey("itens_pedido.id"), nullable=False),
            sa.Column("addon_id", sa.Integer(), sa.ForeignKey("adicionais.id"), nullable=True),
            sa.Column("name", sa.String(80), nullable=False),
            sa.Column("price", sa.Numeric(12, 2), nullable=False, server_default="0"),
        )
        op.create_index("ix_itens_pedido_adicionais_order_item_id", "itens_pedido_adicionais", ["order_item_id"])


def downgrade() -> None:
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if "itens_pedido_adicionais" in tables:
        op.drop_table("itens_pedido_adicionais")
    if "adicionais" in tables:
        op.drop_table("adicionais")
