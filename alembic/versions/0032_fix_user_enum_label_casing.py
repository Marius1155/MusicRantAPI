"""fix user enum label casing to match the model (name-based serialization)

SQLAlchemy stores these str-enums by member NAME (uppercase). subscriptiontier was created
that way (FREE/BASIC/PRO) and works, but subscriptionstatus and userrole were created with
the lowercase .value labels, so inserting a User (status NONE / role USER) is rejected by
the enum. Rename the labels to the uppercase names. users is empty pre-launch, so no rows
need rewriting (and PG cascades the rename to column defaults).

Revision ID: 0032
Revises: 0031
Create Date: 2026-06-14
"""

from alembic import op

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None

# enum type -> {current label: target label}
_RENAMES = {
    "subscriptionstatus": {"none": "NONE", "trialing": "TRIALING", "active": "ACTIVE", "comped": "COMPED"},
    "userrole": {"user": "USER", "admin": "ADMIN", "superuser": "SUPERUSER"},
}


def _rename(type_name: str, mapping: dict[str, str]) -> None:
    for old, new in mapping.items():
        op.execute(f"ALTER TYPE {type_name} RENAME VALUE '{old}' TO '{new}'")


def upgrade() -> None:
    for type_name, mapping in _RENAMES.items():
        _rename(type_name, mapping)


def downgrade() -> None:
    for type_name, mapping in _RENAMES.items():
        _rename(type_name, {new: old for old, new in mapping.items()})
