import pytest
from pydantic import ValidationError

from app.schemas.review import CreatePostRequest, EditPostRequest, PostMediaIn


def test_a_media_item_is_exactly_one_thing():
    with pytest.raises(ValidationError):
        PostMediaIn(photo="t", video_job=1)
    with pytest.raises(ValidationError):
        PostMediaIn()
    assert PostMediaIn(keep=3).keep == 3


def test_a_post_can_mix_photos_and_videos_up_to_four():
    body = CreatePostRequest(media=[{"photo": "a"}, {"video_job": 7}, {"photo": "b"}])
    assert [m.video_job for m in body.media] == [None, 7, None]
    with pytest.raises(ValidationError):
        CreatePostRequest(media=[{"photo": str(i)} for i in range(5)])


def test_new_posts_cannot_keep_media_or_mix_media_with_a_gif():
    with pytest.raises(ValidationError):
        CreatePostRequest(media=[{"keep": 1}])
    with pytest.raises(ValidationError):
        CreatePostRequest(media=[{"photo": "a"}], gif={"url": "https://g/x.gif", "width": 1, "height": 1})


def test_an_edit_replaces_media_with_a_gif_or_items_never_both():
    assert EditPostRequest(text="hi").media is None
    assert EditPostRequest(text="hi", media=[]).media == []
    EditPostRequest(text="", media=[{"keep": 2}, {"photo": "new"}])
    with pytest.raises(ValidationError):
        EditPostRequest(text="", media=[{"keep": 2}, {"keep": 2}])
    with pytest.raises(ValidationError):
        EditPostRequest(text="", media=[{"keep": 2}], gif={"url": "https://g/x.gif", "width": 1, "height": 1})
