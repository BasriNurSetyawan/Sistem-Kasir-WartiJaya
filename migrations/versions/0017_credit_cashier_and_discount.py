"""Add customer credit limits, receipt discounts, and daily cashier closing."""

from alembic import op
import sqlalchemy as sa

revision = '0017_credit_cashier_discount'
down_revision = '0016_barang_soft_delete'
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if not sa.inspect(bind).has_table('pelanggan'):
        op.create_table(
            'pelanggan',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('nama', sa.String(100), nullable=False),
            sa.Column('telepon', sa.String(40)),
            sa.Column('alamat', sa.String(255)),
            sa.Column('limit_kasbon', sa.Numeric(14, 2), nullable=False, server_default='0'),
            sa.CheckConstraint('limit_kasbon >= 0', name='ck_pelanggan_limit_nonnegative'),
        )
        op.create_index('ix_pelanggan_nama', 'pelanggan', ['nama'])
    header_columns = {c['name'] for c in sa.inspect(bind).get_columns('transaksi_header')}
    foreign_keys = {fk.get('name') for fk in sa.inspect(bind).get_foreign_keys('transaksi_header')}
    with op.batch_alter_table('transaksi_header') as batch:
        if 'diskon' not in header_columns:
            batch.add_column(sa.Column('diskon', sa.Numeric(14, 2), nullable=False, server_default='0'))
        if 'pelanggan_id' not in header_columns:
            batch.add_column(sa.Column('pelanggan_id', sa.Integer(), nullable=True))
        if 'void_alasan' not in header_columns:
            batch.add_column(sa.Column('void_alasan', sa.String(500), nullable=True))
        if 'fk_transaksi_header_pelanggan' not in foreign_keys:
            batch.create_foreign_key('fk_transaksi_header_pelanggan', 'pelanggan', ['pelanggan_id'], ['id'])
    if not sa.inspect(bind).has_table('tutup_kasir'):
        op.create_table(
            'tutup_kasir',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('tanggal', sa.Date(), nullable=False),
            sa.Column('modal_awal', sa.Numeric(14, 2), nullable=False, server_default='0'),
            sa.Column('uang_tunai_sistem', sa.Numeric(14, 2), nullable=False),
            sa.Column('uang_fisik_laci', sa.Numeric(14, 2), nullable=False),
            sa.Column('selisih', sa.Numeric(14, 2), nullable=False),
            sa.Column('catatan', sa.String(500)),
            sa.Column('user_id', sa.Integer(), sa.ForeignKey('pengguna.id'), nullable=False),
            sa.Column('dibuat_pada', sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint('tanggal', name='uq_tutup_kasir_tanggal'),
        )
        op.create_index('ix_tutup_kasir_tanggal', 'tutup_kasir', ['tanggal'])

    rekap_columns = {c['name'] for c in sa.inspect(bind).get_columns('rekap_belanja')}
    if 'kategori_arus_kas' not in rekap_columns:
        op.add_column('rekap_belanja', sa.Column(
            'kategori_arus_kas', sa.String(50), nullable=False, server_default='Kulakan Barang',
        ))

    inspector = sa.inspect(bind)
    checks = {c.get('name') for c in inspector.get_check_constraints('biaya_operasional')}
    if 'ck_biaya_operasional_kategori' in checks:
        with op.batch_alter_table('biaya_operasional') as batch:
            batch.drop_constraint('ck_biaya_operasional_kategori', type_='check')
            batch.create_check_constraint(
                'ck_biaya_operasional_kategori',
                "kategori IN ('Listrik', 'Plastik', 'Transportasi', 'Lainnya', 'Kulakan Barang', 'Biaya Operasional', 'Penarikan Pemilik (Prive)')",
            )


def downgrade():
    bind = op.get_bind()
    if sa.inspect(bind).has_table('tutup_kasir'):
        op.drop_table('tutup_kasir')
    if sa.inspect(bind).has_table('pelanggan'):
        op.drop_table('pelanggan')
    rekap_columns = {c['name'] for c in sa.inspect(bind).get_columns('rekap_belanja')}
    if 'kategori_arus_kas' in rekap_columns:
        op.drop_column('rekap_belanja', 'kategori_arus_kas')
    columns = {c['name'] for c in sa.inspect(bind).get_columns('transaksi_header')}
    with op.batch_alter_table('transaksi_header') as batch:
        for name in ('void_alasan', 'pelanggan_id', 'diskon'):
            if name in columns:
                batch.drop_column(name)
