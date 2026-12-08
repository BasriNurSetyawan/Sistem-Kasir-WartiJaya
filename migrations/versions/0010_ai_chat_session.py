"""Add session identifiers to AI Copilot chat messages.

Revision ID: 0010_ai_chat_session
Revises: 0009_reliability_controls
"""
from alembic import op
import sqlalchemy as sa


revision = '0010_ai_chat_session'
down_revision = '0009_reliability_controls'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        'ai_chat_message',
        sa.Column('session_id', sa.String(length=64), nullable=True),
    )
    op.create_index(
        'ix_ai_chat_message_session_id',
        'ai_chat_message',
        ['session_id'],
    )


def downgrade():
    op.drop_index('ix_ai_chat_message_session_id', table_name='ai_chat_message')
    op.drop_column('ai_chat_message', 'session_id')
