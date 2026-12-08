"""Add payment, expiry, operating cost, AI ownership, and observability fields.

Revision ID: 0011_operational_and_production_foundations
Revises: 0010_ai_chat_session

All additions are nullable or have safe server defaults so existing production
rows remain readable during a rolling deployment.
"""
from alembic import op
import sqlalchemy as sa


revision = '0011_operational_and_production_foundations'
down_revision = '0010_ai_chat_session'
branch_labels = None
depends_on = None


def _columns(table):
    return {column['name'] for column in sa.inspect(op.get_bind()).get_columns(table)}


def _add_columns(table, columns):
    existing = _columns(table)
    for column in columns:
        if column.name not in existing:
            op.add_column(table, column)


def upgrade():
    _add_columns('barang', [
        sa.Column('tanggal_kedaluwarsa', sa.Date(), nullable=True),
        sa.Column('isi_per_dus', sa.Integer(), nullable=False, server_default='1'),
    ])
    _add_columns('transaksi', [
        sa.Column('status_bayar', sa.String(20), nullable=False, server_default='lunas'),
        sa.Column('nama_pelanggan', sa.String(100), nullable=True),
    ])
    _add_columns('transaksi_header', [
        sa.Column('status_bayar', sa.String(20), nullable=False, server_default='lunas'),
        sa.Column('nama_pelanggan', sa.String(100), nullable=True),
    ])
    _add_columns('detail_transaksi', [
        sa.Column('harga_modal', sa.Numeric(14, 2), nullable=False, server_default='0'),
    ])
    _add_columns('audit_log', [
        sa.Column('request_id', sa.String(64), nullable=True),
        sa.Column('ip_address', sa.String(64), nullable=True),
        sa.Column('user_agent', sa.String(512), nullable=True),
        sa.Column('endpoint', sa.String(160), nullable=True),
        sa.Column('detail_json', sa.JSON(), nullable=True),
        sa.Column('timestamp_utc', sa.DateTime(timezone=True), nullable=True),
    ])

    op.create_index('ix_audit_log_request_id', 'audit_log', ['request_id'], if_not_exists=True)
    op.create_index('ix_audit_log_timestamp_utc', 'audit_log', ['timestamp_utc'], if_not_exists=True)

    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if 'biaya_operasional' not in inspector.get_table_names():
        op.create_table(
            'biaya_operasional',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('tanggal', sa.Date(), nullable=False),
            sa.Column('kategori', sa.String(30), nullable=False),
            sa.Column('keterangan', sa.String(255), nullable=True),
            sa.Column('nominal', sa.Numeric(14, 2), nullable=False),
            sa.Column('user_id', sa.Integer(), nullable=True),
            sa.Column('dibuat_pada', sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(['user_id'], ['pengguna.id']),
            sa.CheckConstraint("kategori IN ('Listrik', 'Plastik', 'Transportasi', 'Lainnya')", name='ck_biaya_operasional_kategori'),
            sa.CheckConstraint('nominal >= 0', name='ck_biaya_operasional_nominal_nonnegative'),
        )
        op.create_index('ix_biaya_operasional_tanggal', 'biaya_operasional', ['tanggal'])

    if 'api_token' not in inspector.get_table_names():
        op.create_table(
            'api_token',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('token_hash', sa.String(64), nullable=False, unique=True),
            sa.Column('user_id', sa.Integer(), nullable=False),
            sa.Column('role', sa.String(20), nullable=False, server_default='service'),
            sa.Column('scopes', sa.String(255), nullable=False, server_default='read,write'),
            sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True),
            sa.Column('is_active', sa.Boolean(), nullable=False, server_default='1'),
            sa.Column('dibuat_pada', sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(['user_id'], ['pengguna.id']),
        )
        op.create_index('ix_api_token_user_id', 'api_token', ['user_id'])

    if 'ai_chat_session' not in inspector.get_table_names():
        op.create_table(
            'ai_chat_session',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('session_id', sa.String(64), nullable=False, unique=True),
            sa.Column('user_id', sa.Integer(), nullable=False),
            sa.Column('judul', sa.String(160), nullable=False, server_default='Chat Baru'),
            sa.Column('dibuat_pada', sa.DateTime(timezone=True), nullable=False),
            sa.Column('diperbarui_pada', sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(['user_id'], ['pengguna.id']),
        )
        op.create_index('ix_ai_chat_session_session_id', 'ai_chat_session', ['session_id'])
        op.create_index('ix_ai_chat_session_user_id', 'ai_chat_session', ['user_id'])

    if 'forecast_model_registry' not in inspector.get_table_names():
        op.create_table(
            'forecast_model_registry',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('model_version', sa.String(80), nullable=False),
            sa.Column('trained_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('training_rows', sa.Integer(), nullable=False, server_default='0'),
            sa.Column('validation_metrics', sa.JSON(), nullable=False),
            sa.Column('selected_model', sa.String(80), nullable=False),
        )

    if 'stock_opname' not in inspector.get_table_names():
        op.create_table(
            'stock_opname',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('barang_id', sa.Integer(), nullable=False),
            sa.Column('stok_sistem', sa.Integer(), nullable=False),
            sa.Column('stok_fisik', sa.Integer(), nullable=False),
            sa.Column('alasan', sa.String(500), nullable=False),
            sa.Column('status', sa.String(20), nullable=False, server_default='pending'),
            sa.Column('user_id', sa.Integer(), nullable=False),
            sa.Column('disetujui_oleh', sa.Integer(), nullable=True),
            sa.Column('dibuat_pada', sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(['barang_id'], ['barang.id']),
            sa.ForeignKeyConstraint(['user_id'], ['pengguna.id']),
            sa.ForeignKeyConstraint(['disetujui_oleh'], ['pengguna.id']),
        )
        op.create_index('ix_stock_opname_barang_id', 'stock_opname', ['barang_id'])


def downgrade():
    # Keep downgrade safe for deployments that may have added data after upgrade.
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    for table in ('stock_opname', 'forecast_model_registry', 'ai_chat_session', 'api_token', 'biaya_operasional'):
        if table in tables:
            op.drop_table(table)
    for table, names in {
        'audit_log': ('timestamp_utc', 'detail_json', 'endpoint', 'user_agent', 'ip_address', 'request_id'),
        'detail_transaksi': ('harga_modal',),
        'transaksi_header': ('nama_pelanggan', 'status_bayar'),
        'transaksi': ('nama_pelanggan', 'status_bayar'),
        'barang': ('isi_per_dus', 'tanggal_kedaluwarsa'),
    }.items():
        existing = _columns(table)
        for name in names:
            if name in existing:
                op.drop_column(table, name)
