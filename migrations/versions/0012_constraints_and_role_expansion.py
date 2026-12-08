"""Expand role and stock movement constraints without deleting data.

Revision ID: 0012_constraints_and_role_expansion
Revises: 0011_operational_and_production_foundations
"""
from alembic import op


revision = '0012_constraints_and_role_expansion'
down_revision = '0011_operational_and_production_foundations'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('pengguna', recreate='always') as batch:
        batch.drop_constraint('ck_pengguna_role_valid', type_='check')
        batch.create_check_constraint(
            'ck_pengguna_role_valid',
            "role IN ('admin', 'kasir', 'supervisor', 'service')",
        )
    with op.batch_alter_table('stock_adjustment', recreate='always') as batch:
        batch.drop_constraint('ck_stock_adjustment_type', type_='check')
        batch.create_check_constraint(
            'ck_stock_adjustment_type',
            "referensi_tipe IN ('penerimaan', 'penjualan', 'retur', 'pembatalan', 'koreksi', 'kerusakan', 'stock_opname')",
        )


def downgrade():
    with op.batch_alter_table('stock_adjustment', recreate='always') as batch:
        batch.drop_constraint('ck_stock_adjustment_type', type_='check')
        batch.create_check_constraint(
            'ck_stock_adjustment_type',
            "referensi_tipe IN ('penerimaan', 'pembatalan', 'koreksi')",
        )
    with op.batch_alter_table('pengguna', recreate='always') as batch:
        batch.drop_constraint('ck_pengguna_role_valid', type_='check')
        batch.create_check_constraint('ck_pengguna_role_valid', "role IN ('admin', 'kasir')")
