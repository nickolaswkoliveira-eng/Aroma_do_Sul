from alembic import op
import sqlalchemy as sa


revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

COLUMNS = (
    ("expected_cash", sa.Numeric(12, 2), None),
    ("counted_cash", sa.Numeric(12, 2), None),
    ("difference", sa.Numeric(12, 2), None),
    ("close_notes", sa.String(200), ""),
)


def upgrade() -> None:
    existing = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("caixa")}
    for name, type_, default in COLUMNS:
        if name not in existing:
            op.add_column("caixa", sa.Column(name, type_, nullable=True if default is None else False,
                                             server_default=default))


def downgrade() -> None:
    existing = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("caixa")}
    for name, _, _ in COLUMNS:
        if name in existing:
            op.drop_column("caixa", name)
