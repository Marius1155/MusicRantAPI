"""fix coverstatus / mediakind enum label casing to match the model

Same issue 0032 fixed for the subscription/role enums: SQLAlchemy stores str-enums by
member NAME (uppercase), but these types were created with the lowercase .value labels, so
the model's values (e.g. CoverStatus.APPROVED) are rejected. Rename the labels to the
uppercase names. Guarded so it's a no-op if a label is already uppercase (the rename
cascades to stored rows, e.g. the existing covers).

Revision ID: 0033
Revises: 0032
Create Date: 2026-06-14
"""

from alembic import op

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None

_RENAMES = {
    "coverstatus": {"approved": "APPROVED", "disapproved": "DISAPPROVED", "pending": "PENDING"},
    "mediakind": {"gif": "GIF", "image": "IMAGE", "video": "VIDEO"},
}


def _rename(type_name: str, mapping: dict[str, str]) -> None:
    for old, new in mapping.items():
        # rename only if the old label is present (idempotent across starting casings)
        op.execute(
            f"""
            DO $$
            BEGIN
                IF EXISTS (
                    SELECT 1 FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid
                    WHERE t.typname = '{type_name}' AND e.enumlabel = '{old}'
                ) THEN
                    ALTER TYPE {type_name} RENAME VALUE '{old}' TO '{new}';
                END IF;
            END $$;
            """
        )


def upgrade() -> None:
    for type_name, mapping in _RENAMES.items():
        _rename(type_name, mapping)


def downgrade() -> None:
    for type_name, mapping in _RENAMES.items():
        _rename(type_name, {new: old for old, new in mapping.items()})
