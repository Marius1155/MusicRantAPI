"""URL extraction for the conversation's shared-links list."""
from app.utils.links import extract_urls


def test_finds_each_url_in_order():
    text = "see https://musicrant.app/posts/1 then http://example.org/a"
    assert extract_urls(text) == ["https://musicrant.app/posts/1", "http://example.org/a"]


def test_a_url_at_the_end_of_a_sentence_keeps_its_path_not_the_full_stop():
    assert extract_urls("look at https://a.com/x.") == ["https://a.com/x"]
    assert extract_urls("(https://b.com/y)") == ["https://b.com/y"]


def test_the_same_link_twice_is_listed_once():
    assert extract_urls("https://a.com and https://a.com") == ["https://a.com"]


def test_bare_domains_are_not_links():
    """Otherwise ordinary prose mentioning musicrant.app fills the list with noise."""
    assert extract_urls("musicrant.app is good, so is www.example.com") == []


def test_no_text_no_links():
    assert extract_urls("") == []
    assert extract_urls("just a normal message") == []
