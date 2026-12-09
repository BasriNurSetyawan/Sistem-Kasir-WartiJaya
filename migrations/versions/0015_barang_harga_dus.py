"""Store optional case price for packaged sales."""

from alembic import op
import sqlalchemy as sa


revision = '0015_barang_harga_dus'
down_revision = '0014_returns'
branch_labels = None
depends_on = None


def upgrade():
    columns = {column['name'] for column in sa.inspect(op.get_bind()).get_columns('barang')}
    if 'harga_dus' not in columns:
        op.add_column('barang', sa.Column('harga_dus', sa.Numeric(14, 2), nullable=True, server_default='0'))


def downgrade():
    columns = {column['name'] for column in sa.inspect(op.get_bind()).get_columns('barang')}
    if 'harga_dus' in columns:
        op.drop_column('barang', 'harga_dus')
