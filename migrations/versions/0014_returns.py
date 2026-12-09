"""Add auditable return and exchange transactions."""

from alembic import op
import sqlalchemy as sa


revision = '0014_returns'
down_revision = '0013_payment_amounts'
branch_labels = None
depends_on = None


def upgrade():
    if 'retur_transaksi' in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        'retur_transaksi',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('kode_retur', sa.String(64), nullable=False, unique=True),
        sa.Column('transaksi_asal_id', sa.Integer(), nullable=False),
        sa.Column('tanggal', sa.Date(), nullable=False),
        sa.Column('jenis_retur', sa.String(30), nullable=False),
        sa.Column('kondisi_barang', sa.String(20), nullable=False),
        sa.Column('barang_asal_id', sa.Integer(), nullable=False),
        sa.Column('qty_retur', sa.Integer(), nullable=False),
        sa.Column('barang_pengganti_id', sa.Integer(), nullable=True),
        sa.Column('qty_pengganti', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('selisih_uang', sa.Numeric(14, 2), nullable=False, server_default='0'),
        sa.Column('piutang_dipotong', sa.Numeric(14, 2), nullable=False, server_default='0'),
        sa.Column('alasan', sa.String(500), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=True),
        sa.Column('dibuat_pada', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['transaksi_asal_id'], ['transaksi_header.id']),
        sa.ForeignKeyConstraint(['barang_asal_id'], ['barang.id']),
        sa.ForeignKeyConstraint(['barang_pengganti_id'], ['barang.id']),
        sa.ForeignKeyConstraint(['user_id'], ['pengguna.id']),
        sa.CheckConstraint("jenis_retur IN ('refund', 'tukar_barang_lain', 'tukar_barang_sama')", name='ck_retur_jenis_valid'),
        sa.CheckConstraint("kondisi_barang IN ('layak_jual', 'rusak')", name='ck_retur_kondisi_valid'),
        sa.CheckConstraint('qty_retur > 0 AND qty_pengganti >= 0', name='ck_retur_qty_valid'),
    )
    op.create_index('ix_retur_transaksi_asal_id', 'retur_transaksi', ['transaksi_asal_id'])
    op.create_index('ix_retur_transaksi_tanggal', 'retur_transaksi', ['tanggal'])


def downgrade():
    if 'retur_transaksi' in sa.inspect(op.get_bind()).get_table_names():
        op.drop_table('retur_transaksi')
