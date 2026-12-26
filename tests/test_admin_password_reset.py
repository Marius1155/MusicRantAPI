"""Staff password reset: generated passwords pass the strength rule; chosen ones must too;
only a superuser may do it, never on a superuser or on themselves."""
import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.api import admin as admin_api
from app.core.security import validate_password_strength
from app.models.user import UserRole
from app.schemas.admin import AdminPasswordResetRequest


def test_generated_password_is_strong_and_varied():
    seen = {admin_api._generated_password() for _ in range(50)}
    assert len(seen) == 50
    for pw in seen:
        assert len(pw) == 16
        validate_password_strength(pw)


def test_chosen_password_must_be_strong():
    AdminPasswordResetRequest(password="LongEnough123")
    AdminPasswordResetRequest(password=None)
    with pytest.raises(ValidationError):
        AdminPasswordResetRequest(password="short1")


class _Db:
    def __init__(self, user):
        self.user = user

    async def get(self, _model, _id):
        return self.user


def _call(admin, target):
    return asyncio.run(admin_api.reset_user_password(
        target.id, AdminPasswordResetRequest(password=None), admin=admin, db=_Db(target),
    ))


def _user(uid, role):
    return SimpleNamespace(id=uid, role=role, deleted_at=None, email="x@example.com")


@pytest.mark.parametrize("admin_role,target_role,target_id,code", [
    (UserRole.ADMIN, UserRole.USER, 2, 403),       # moderators can't
    (UserRole.SUPERUSER, UserRole.SUPERUSER, 2, 403),
    (UserRole.SUPERUSER, UserRole.USER, 1, 400),   # yourself
])
def test_refusals(admin_role, target_role, target_id, code):
    with pytest.raises(HTTPException) as e:
        _call(_user(1, admin_role), _user(target_id, target_role))
    assert e.value.status_code == code
