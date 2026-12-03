from alembic import op
import sqlalchemy as sa


revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "estacoes" not in inspector.get_table_names():
        op.create_table(
            "estacoes",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("name", sa.String(60), nullable=False, unique=True),
            sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        )
    if "station_id" not in {column["name"] for column in inspector.get_columns("produtos")}:
        op.add_column("produtos", sa.Column("station_id", sa.Integer(), sa.ForeignKey("estacoes.id"), nullable=True))


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "station_id" in {column["name"] for column in inspector.get_columns("produtos")}:
        op.drop_column("produtos", "station_id")
    if "estacoes" in inspector.get_table_names():
        op.drop_table("estacoes")
