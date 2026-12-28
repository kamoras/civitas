"""Release the 0-100 score columns

Members and presidents are no longer scored, so no model maps these
columns. The members' and `score_snapshots.score_3` to `score_5` become
nullable, so this image's inserts can leave them out, and get the value the
previous image's models gave a new row, so that image can still read a row
inserted before a rollback. The presidents' and justices' columns are
already nullable. A later release drops them all (migrations/README.md).

Revision ID: 0078
Revises: 0077 (0077_race_result_projection)
Create Date: 2026-12-28
"""
from alembic import op
import sqlalchemy as sa


revision = '0078'
down_revision = '0077'
branch_labels = None
depends_on = None

_MEMBER_SCORES = (
    'score_funding_independence', 'score_promise_persistence', 'score_independent_voting',
    'score_funding_diversity', 'score_legislative_effectiveness',
)
_RELEASED = {
    'senators': (_MEMBER_SCORES, '50'),
    'representatives': (_MEMBER_SCORES, '50'),
    'score_snapshots': (('score_3', 'score_4', 'score_5'), '0'),
}


def upgrade() -> None:
    for table, (columns, default) in _RELEASED.items():
        with op.batch_alter_table(table) as batch:
            for column in columns:
                batch.alter_column(
                    column, existing_type=sa.Float(), nullable=True, server_default=sa.text(default),
                )


def downgrade() -> None:
    for table, (columns, default) in _RELEASED.items():
        for column in columns:
            op.execute(f'UPDATE {table} SET {column} = {default} WHERE {column} IS NULL')
        with op.batch_alter_table(table) as batch:
            for column in columns:
                batch.alter_column(column, existing_type=sa.Float(), nullable=False, server_default=None)
