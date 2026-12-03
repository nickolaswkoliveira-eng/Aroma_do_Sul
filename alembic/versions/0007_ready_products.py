from alembic import op
import sqlalchemy as sa


revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def _columns(table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    # Produto: NULL = automático (deduz pela ficha técnica), como era antes desta versão.
    if "requires_preparation" not in _columns("produtos"):
        op.add_column("produtos", sa.Column("requires_preparation", sa.Boolean(), nullable=True))
    # Itens de pedido existentes continuam passando pela cozinha (comportamento anterior).
    if "requires_preparation" not in _columns("itens_pedido"):
        op.add_column("itens_pedido", sa.Column(
            "requires_preparation", sa.Boolean(), nullable=False, server_default=sa.true()))


def downgrade() -> None:
    if "requires_preparation" in _columns("itens_pedido"):
        op.drop_column("itens_pedido", "requires_preparation")
    if "requires_preparation" in _columns("produtos"):
        op.drop_column("produtos", "requires_preparation")
