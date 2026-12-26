"""Every /admin route must be behind require_staff.

Client-side hiding is not access control: the endpoints are plain HTTP and anyone with a token
can call them. This walks the real FastAPI dependency tree rather than grepping, so a new admin
route that forgets its gate fails here instead of shipping.
"""
import pytest
from fastapi.routing import APIRoute

import main

# group-chat admin (promoting a member inside one conversation), not site staff; it is gated by
# a conversation-admin check in the handler, which require_staff would wrongly override.
_NOT_SITE_ADMIN = {"/conversations/{conv_id}/members/{user_id}/admin"}


def _dependency_names(route: APIRoute) -> set[str]:
    """Every dependency callable in the route's flattened tree."""
    names, stack = set(), list(route.dependant.dependencies)
    while stack:
        dep = stack.pop()
        if dep.call is not None:
            names.add(getattr(dep.call, "__name__", str(dep.call)))
        stack.extend(dep.dependencies)
    return names


def _admin_routes() -> list[APIRoute]:
    return [
        r for r in main.app.routes
        if isinstance(r, APIRoute) and "/admin" in r.path and r.path not in _NOT_SITE_ADMIN
    ]


def test_there_are_admin_routes_to_check():
    """Guards against the path filter silently matching nothing."""
    assert len(_admin_routes()) > 20


@pytest.mark.parametrize("route", _admin_routes(), ids=lambda r: r.path)
def test_admin_route_requires_staff(route: APIRoute):
    assert "require_staff" in _dependency_names(route)


def test_account_state_endpoints_are_staff_only():
    """The ones that suspend, close or hand out premium, named explicitly so a rename or a
    move to another router can't quietly drop them from the sweep above."""
    critical = {
        "/admin/users/{user_id}/suspend",
        "/admin/users/{user_id}/unsuspend",
        "/admin/users/{user_id}/close",
        "/admin/users/{user_id}/reopen",
        "/admin/users/{user_id}/role",
        "/admin/users/{user_id}/comp",
        "/admin/users/{user_id}/password",
    }
    found = {r.path for r in _admin_routes()} & critical
    assert found == critical, f"missing admin routes: {critical - found}"
    for route in _admin_routes():
        if route.path in critical:
            assert "require_staff" in _dependency_names(route)


def test_self_tier_switch_is_off_by_default():
    """The one non-/admin endpoint that can change a tier is a testing tool; it must stay shut
    unless a deployment explicitly opts in."""
    from app.core.config import Settings

    assert Settings.model_fields["ALLOW_SELF_TIER_SWITCH"].default is False
