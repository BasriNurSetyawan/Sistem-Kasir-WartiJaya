"""Add purchase cost and barcode to products.

Revision ID: 0008_barang_cost_barcode
Revises: 0007_ai_insights_and_chat
"""
from alembic import op
import sqlalchemy as sa

revision = '0008_barang_cost_barcode'
down_revision = '0007_ai_insights_and_chat'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('barang') as batch_op:
        batch_op.add_column(sa.Column('harga_beli', sa.Numeric(14, 2), nullable=False, server_default='0'))
        batch_op.add_column(sa.Column('kode_barcode', sa.String(length=100), nullable=True))
        batch_op.create_unique_constraint('uq_barang_kode_barcode', ['kode_barcode'])
    with op.batch_alter_table('transaksi_header') as batch_op:
        batch_op.add_column(sa.Column('client_key', sa.String(length=64), nullable=True))
        batch_op.create_unique_constraint('uq_transaksi_header_client_key', ['client_key'])


def downgrade():
    bind = op.get_bind()
    if 'client_key' in {column['name'] for column in sa.inspect(bind).get_columns('transaksi_header')}:
        constraints = {row.get('name') for row in sa.inspect(bind).get_unique_constraints('transaksi_header')}
        with op.batch_alter_table('transaksi_header') as batch_op:
            if 'uq_transaksi_header_client_key' in constraints:
                batch_op.drop_constraint('uq_transaksi_header_client_key', type_='unique')
            batch_op.drop_column('client_key')
    if 'kode_barcode' in {column['name'] for column in sa.inspect(bind).get_columns('barang')}:
        constraints = {row.get('name') for row in sa.inspect(bind).get_unique_constraints('barang')}
        with op.batch_alter_table('barang') as batch_op:
            if 'uq_barang_kode_barcode' in constraints:
                batch_op.drop_constraint('uq_barang_kode_barcode', type_='unique')
            batch_op.drop_column('kode_barcode')
            batch_op.drop_column('harga_beli')
