"""Cover chat history, per-user usage and event cursor reads."""
from alembic import op


revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None

INDEXES = (
    ('messages', 'ix_messages_history', ['owner', 'companion', 'created', 'id']),
    ('calls', 'ix_calls_owner_created', ['owner', 'created']),
    ('operations', 'ix_operations_owner_created', ['owner', 'created']),
    ('events', 'ix_events_owner_id', ['owner', 'id']),
)


def upgrade():
    for table, name, columns in INDEXES:
        op.create_index(name, table, columns)
        op.drop_index(f'ix_{table}_owner', table_name=table)


def downgrade():
    for table, name, _ in reversed(INDEXES):
        op.create_index(f'ix_{table}_owner', table, ['owner'])
        op.drop_index(name, table_name=table)
