"""One latest review per (user, object) and one repost per (user, post), enforced (audit D16).

Two requests at the same moment could both pass the "already reviewed / already reposted?"
check and both insert, counting a rating twice or a repost twice. Partial unique indexes
make the database refuse the second one; the endpoints turn that into "already done".

Existing duplicates would make the index build fail, so they are counted first and the
migration stops with instructions instead of a bare constraint error. Fix them with
`python -m scripts.fix_duplicate_reviews --execute`, then deploy again. Built CONCURRENTLY,
so nothing is locked; a build that failed earlier leaves an invalid index, which is dropped
and rebuilt.

Revision ID: 0087
Revises: 0086
"""
import sqlalchemy as sa
from alembic import op

revision = "0087"
down_revision = "0086"
branch_labels = None
depends_on = None

INDEXES = {
    "uq_reviews_one_latest": (
        "(user_id, content_type, object_id)",
        "is_latest AND NOT is_deleted AND content_type IS NOT NULL",
    ),
    "uq_reviews_one_repost": (
        "(user_id, repost_of_id)",
        "repost_of_id IS NOT NULL AND NOT is_deleted",
    ),
}


def upgrade() -> None:
    bind = op.get_bind()
    found = {}
    for name, (cols, where) in INDEXES.items():
        found[name] = bind.execute(sa.text(
            f"SELECT count(*) FROM (SELECT 1 FROM reviews WHERE {where} "
            f"GROUP BY {cols.strip('()')} HAVING count(*) > 1) d"
        )).scalar()
    if any(found.values()):
        raise RuntimeError(
            "Duplicate reviews/reposts must be fixed before migration 0087 can add its unique "
            f"indexes: {found}. Run `python -m scripts.fix_duplicate_reviews` to see them and "
            "`--execute` to fix them, then deploy again."
        )
    with op.get_context().autocommit_block():
        for name, (cols, where) in INDEXES.items():
            invalid = bind.execute(sa.text(
                "SELECT 1 FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
                "WHERE c.relname = :n AND NOT i.indisvalid"), {"n": name}).scalar()
            if invalid:
                op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
            op.execute(f"CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS {name} ON reviews {cols} WHERE {where}")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for name in INDEXES:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
