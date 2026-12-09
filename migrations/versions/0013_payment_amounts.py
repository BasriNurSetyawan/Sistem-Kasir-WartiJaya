"""Store payment amount and outstanding receivable on sales headers."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect


revision = '0013_payment_amounts'
down_revision = '0012_constraints_and_role_expansion'
branch_labels = None
depends_on = None


def upgrade():
    inspector = inspect(op.get_bind())
    for table in ('transaksi_header', 'transaksi'):
        columns = {column['name'] for column in inspector.get_columns(table)}
        if 'nominal_bayar' not in columns:
            op.add_column(table, sa.Column(
                'nominal_bayar', sa.Numeric(14, 2), nullable=False, server_default='0',
            ))
        if 'sisa_piutang' not in columns:
            op.add_column(table, sa.Column(
                'sisa_piutang', sa.Numeric(14, 2), nullable=False, server_default='0',
            ))


def downgrade():
    inspector = inspect(op.get_bind())
    for table in ('transaksi', 'transaksi_header'):
        columns = {column['name'] for column in inspector.get_columns(table)}
        if 'sisa_piutang' in columns:
            op.drop_column(table, 'sisa_piutang')
        if 'nominal_bayar' in columns:
            op.drop_column(table, 'nominal_bayar')
