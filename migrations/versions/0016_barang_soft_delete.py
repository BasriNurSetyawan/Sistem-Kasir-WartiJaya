"""Add archive flag for products with transaction history."""

from alembic import op
import sqlalchemy as sa

revision = '0016_barang_soft_delete'
down_revision = '0015_barang_harga_dus'
branch_labels = None
depends_on = None


def upgrade():
    columns = {column['name'] for column in sa.inspect(op.get_bind()).get_columns('barang')}
    if 'is_active' not in columns:
        op.add_column('barang', sa.Column('is_active', sa.Boolean(), nullable=False, server_default=sa.true()))


def downgrade():
    columns = {column['name'] for column in sa.inspect(op.get_bind()).get_columns('barang')}
    if 'is_active' in columns:
        op.drop_column('barang', 'is_active')
