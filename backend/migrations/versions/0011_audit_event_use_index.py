"""an index for reading the uses of a grant back from the audit chain (OPS-10)

One index on `audit_event (tenant, kind, actor)`. Nothing existing is changed, so the previous release keeps working against this
schema (expand step); it simply does not use the index. The access review report reads every use of each grant from the chain;
with only the `tenant` index that read touches every record of the tenant, and the chain grows with every audited request.

On PostgreSQL the index is built with CREATE INDEX CONCURRENTLY so audit appends (every request writes one) are not blocked while
it builds. That cannot run inside a transaction, so it runs in an autocommit block. A build that fails or is cancelled leaves an
INVALID index with the same name: this migration drops any such leftover first, so running `alembic upgrade head` again is safe.

Revision ID: 0011
Revises: 0010
"""
from alembic import op

revision = '0011'
down_revision = '0010'
branch_labels = None
depends_on = None

INDEX = 'ix_audit_event_tenant_kind_actor'


def upgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        with op.get_context().autocommit_block():
            op.execute(f'DROP INDEX CONCURRENTLY IF EXISTS "{INDEX}"')
            op.execute(f'CREATE INDEX CONCURRENTLY "{INDEX}" ON audit_event (tenant, kind, actor)')
    else:
        op.create_index(INDEX, 'audit_event', ['tenant', 'kind', 'actor'], unique=False)


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        with op.get_context().autocommit_block():
            op.execute(f'DROP INDEX CONCURRENTLY IF EXISTS "{INDEX}"')
    else:
        op.drop_index(INDEX, table_name='audit_event')
