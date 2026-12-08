"""Add idempotency, stock adjustment, and audit records.

Revision ID: 0009_reliability_controls
Revises: 0008_barang_cost_barcode
"""
from alembic import op
import sqlalchemy as sa

revision = '0009_reliability_controls'
down_revision = '0008_barang_cost_barcode'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'idempotency_record',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('idempotency_key', sa.String(128), nullable=False, unique=True),
        sa.Column('endpoint', sa.String(100), nullable=False),
        sa.Column('request_hash', sa.String(64), nullable=False),
        sa.Column('status', sa.String(20), nullable=False),
        sa.Column('transaksi_id', sa.Integer(), nullable=True),
        sa.Column('response_payload', sa.JSON(), nullable=True),
        sa.Column('dibuat_pada', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('in_progress', 'completed', 'failed')", name='ck_idempotency_status'),
    )
    op.create_table(
        'stock_adjustment',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('barang_id', sa.Integer(), nullable=False),
        sa.Column('referensi_tipe', sa.String(20), nullable=False),
        sa.Column('referensi_id', sa.String(128), nullable=False),
        sa.Column('delta_qty', sa.Integer(), nullable=False),
        sa.Column('stok_sebelum', sa.Integer(), nullable=False),
        sa.Column('stok_sesudah', sa.Integer(), nullable=False),
        sa.Column('catatan', sa.String(500), nullable=True),
        sa.Column('user_id', sa.Integer(), nullable=True),
        sa.Column('dibuat_pada', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['barang_id'], ['barang.id']),
        sa.ForeignKeyConstraint(['user_id'], ['pengguna.id']),
        sa.UniqueConstraint('referensi_tipe', 'referensi_id', name='uq_stock_adjustment_reference'),
        sa.CheckConstraint("referensi_tipe IN ('penerimaan', 'pembatalan', 'koreksi')", name='ck_stock_adjustment_type'),
        sa.CheckConstraint('delta_qty != 0', name='ck_stock_adjustment_delta_nonzero'),
        sa.CheckConstraint('stok_sebelum >= 0 AND stok_sesudah >= 0', name='ck_stock_adjustment_nonnegative_stock'),
    )
    op.create_index('ix_stock_adjustment_barang_id', 'stock_adjustment', ['barang_id'])
    op.create_table(
        'audit_log',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('user_id', sa.Integer(), nullable=True),
        sa.Column('operasi', sa.String(80), nullable=False),
        sa.Column('entitas', sa.String(80), nullable=False),
        sa.Column('entitas_id', sa.String(128), nullable=True),
        sa.Column('detail', sa.JSON(), nullable=False),
        sa.Column('dibuat_pada', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['pengguna.id']),
    )
    op.create_index('ix_audit_log_dibuat_pada', 'audit_log', ['dibuat_pada'])


def downgrade():
    op.drop_index('ix_audit_log_dibuat_pada', table_name='audit_log')
    op.drop_table('audit_log')
    op.drop_index('ix_stock_adjustment_barang_id', table_name='stock_adjustment')
    op.drop_table('stock_adjustment')
    op.drop_table('idempotency_record')
