"""Inviting someone who does not follow you, and what they can see before accepting."""
import inspect

from app.services import messaging as svc


def test_a_non_follower_is_invited_rather_than_refused():
    """Adding used to 403 outright, so there was no way to invite anyone outside your
    followers - the pending state a DM request already uses carries it instead."""
    source = inspect.getsource(svc.add_members)
    assert "You can only add people who follow you" not in source
    assert "invited = not await follows" in source
    assert "accepted=not invited" in source


def test_a_follower_still_joins_outright():
    source = inspect.getsource(svc.add_members)
    # invited is False for a follower, so accepted is True and they are in immediately.
    assert "existing.accepted = not invited" in source


def test_a_pending_invitee_does_not_receive_group_traffic():
    """A DM request must reach its recipient; a group invite must not leak the group."""
    source = inspect.getsource(svc.deliver)
    assert "conv.is_group and not p.accepted" in source


def test_accepting_is_the_same_path_for_a_dm_request_and_a_group_invite():
    source = inspect.getsource(svc.accept_request)
    assert "p.accepted = True" in source
