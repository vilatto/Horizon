import asyncio
import json
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from unittest.mock import AsyncMock

import httpx
import pytest

from src.models import (
    Comment,
    RedditConfig,
    RedditSubredditConfig,
    RedditUserConfig,
    SourceType,
)
from src.scrapers import reddit
from src.scrapers.reddit import MAX_REQUESTS_PER_RUN, REDDIT_HEADERS, RedditScraper, RedditStoppedError

REAL_PAUSE = reddit._pause  # conftest replaces it while a test runs


def _make_config(fetch_comments: int = 1, profile: str | None = None, min_score: int = 1) -> RedditConfig:
    return RedditConfig(
        enabled=True,
        subreddits=[
            RedditSubredditConfig(
                subreddit="LocalLLaMA",
                enabled=True,
                sort="hot",
                fetch_limit=1,
                min_score=min_score,
                profile=profile,
            )
        ],
        users=[],
        fetch_comments=fetch_comments,
    )


def _make_two_subreddit_config(fetch_comments: int = 0) -> RedditConfig:
    return RedditConfig(
        enabled=True,
        subreddits=[
            RedditSubredditConfig(
                subreddit="LocalLLaMA",
                enabled=True,
                sort="hot",
                fetch_limit=1,
                min_score=1,
            ),
            RedditSubredditConfig(
                subreddit="MachineLearning",
                enabled=True,
                sort="hot",
                fetch_limit=1,
                min_score=1,
            ),
        ],
        users=[],
        fetch_comments=fetch_comments,
    )


def _listing_payload() -> dict:
    now = datetime.now(timezone.utc)
    return {
        "data": {
            "children": [
                {
                    "kind": "t3",
                    "data": {
                        "id": "abc123",
                        "title": "Test post",
                        "is_self": True,
                        "subreddit": "LocalLLaMA",
                        "permalink": "/r/LocalLLaMA/comments/abc123/test_post/",
                        "author": "tester",
                        "created_utc": now.timestamp(),
                        "score": 42,
                        "upvote_ratio": 0.97,
                        "num_comments": 5,
                        "selftext": "post body",
                    },
                }
            ]
        }
    }


@pytest.mark.parametrize("delay, status, attempts", [(5, 200, 2), (3600, 429, 1)])
def test_reddit_429_http_date_respects_wait_budget(monkeypatch, delay, status, attempts):
    requests = []
    now = datetime.now(timezone.utc)
    retry_at = now + timedelta(seconds=delay)

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(
                429,
                headers={"Retry-After": format_datetime(retry_at, usegmt=True)},
            )
        return httpx.Response(200, json={"ok": True})

    sleep = AsyncMock()
    monkeypatch.setattr("src.scrapers.reddit.asyncio.sleep", sleep)
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    scraper = RedditScraper(_make_config(fetch_comments=0), client)

    request = scraper._get_with_retry("https://www.reddit.com/test", {}, REDDIT_HEADERS)
    if status == 429:
        with pytest.raises(RedditStoppedError):
            asyncio.run(request)
    else:
        assert asyncio.run(request).status_code == status
    asyncio.run(client.aclose())
    assert len(requests) == attempts
    assert sleep.await_count == attempts - 1
    if sleep.await_count:
        assert sleep.await_args.args[0] in {4, 5}


def _old_listing_html() -> str:
    timestamp_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    return f"""
    <!doctype html>
    <div class="thing link self" data-fullname="t3_old123"
         data-subreddit="LocalLLaMA" data-author="old_author"
         data-score="42" data-timestamp="{timestamp_ms}"
         data-permalink="/r/LocalLLaMA/comments/old123/test_post/">
      <a class="title" href="/r/LocalLLaMA/comments/old123/test_post/">Old HTML post</a>
      <a class="comments">7 comments</a>
      <div class="expando"><div class="usertext-body"><div class="md">old body</div></div></div>
    </div>
    """


def _old_listing_html_for(subreddit: str, post_id: str) -> str:
    timestamp_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    return f"""
    <!doctype html>
    <div class="thing link self" data-fullname="t3_{post_id}"
         data-subreddit="{subreddit}" data-author="old_author"
         data-score="42" data-timestamp="{timestamp_ms}"
         data-permalink="/r/{subreddit}/comments/{post_id}/test_post/">
      <a class="title" href="/r/{subreddit}/comments/{post_id}/test_post/">{subreddit} post</a>
      <a class="comments">7 comments</a>
      <div class="expando"><div class="usertext-body"><div class="md">old body</div></div></div>
    </div>
    """


def _old_comments_html() -> str:
    return """
    <!doctype html>
    <div class="comment" data-fullname="t1_c1" data-author="alice" data-score="10">
      <div class="usertext-body"><div class="md">first old comment</div></div>
    </div>
    <div class="comment" data-fullname="t1_c2" data-author="bob" data-score="2">
      <div class="usertext-body"><div class="md">second old comment</div></div>
    </div>
    """


def test_old_reddit_comments_skip_moderator_comments_but_not_their_neighbours():
    def comment(author, score, tagline, replies=""):
        return f"""
        <div class="thing comment" data-fullname="t1_{author}" data-author="{author}" data-score="{score}">
          <div class="entry"><p class="tagline">{tagline}</p>
            <div class="usertext-body"><div class="md">comment by {author}</div></div></div>
          <div class="child">{replies}</div>
        </div>"""

    moderator = (
        '<a class="author moderator">AutoModerator</a>'
        '<span class="userattrs">[<a class="moderator">M</a>]</span>'
    )
    page = comment("AutoModerator", 100, moderator) + comment(
        "alice", 20, '<a class="author">alice</a>', replies=comment("mod", 5, moderator)
    )
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text=page))
    client = httpx.AsyncClient(transport=transport)
    scraper = RedditScraper(_make_config(fetch_comments=3), client)

    comments = asyncio.run(scraper._fetch_comments_html("LocalLLaMA", "p1", 3))
    asyncio.run(client.aclose())

    assert [c["author"] for c in comments] == ["alice"]


def test_reddit_fetch_uses_browser_like_headers():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, text=_old_listing_html())

    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(transport=transport)
    scraper = RedditScraper(_make_config(fetch_comments=0), client)

    asyncio.run(scraper.fetch(datetime.now(timezone.utc) - timedelta(hours=1)))
    asyncio.run(client.aclose())

    assert len(requests) == 1
    assert requests[0].url.host == "old.reddit.com"
    assert requests[0].headers["user-agent"] == REDDIT_HEADERS["User-Agent"]
    assert requests[0].headers["accept-language"] == REDDIT_HEADERS["Accept-Language"]
    assert requests[0].headers["referer"] == REDDIT_HEADERS["Referer"]


def test_reddit_comment_403_degrades_to_post_without_comments():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "old.reddit.com":
            return httpx.Response(500, text="old reddit unavailable")
        if request.url.path.endswith("/hot.json"):
            return httpx.Response(200, json=_listing_payload())
        if "/comments/" in request.url.path:
            return httpx.Response(403, text="blocked")
        raise AssertionError(f"unexpected url: {request.url}")

    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(transport=transport)
    scraper = RedditScraper(_make_config(fetch_comments=3), client)

    items = asyncio.run(scraper.fetch(datetime.now(timezone.utc) - timedelta(hours=1))).items
    asyncio.run(client.aclose())

    assert len(items) == 1
    assert items[0].title == "Test post"
    assert items[0].content == "post body"
    assert items[0].comments == []


def test_reddit_listing_uses_old_reddit_first():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.host == "old.reddit.com" and request.url.path.endswith("/hot/"):
            return httpx.Response(200, text=_old_listing_html())
        raise AssertionError(f"unexpected url: {request.url}")

    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(transport=transport)
    scraper = RedditScraper(
        _make_config(fetch_comments=0, profile="subreddit-profile"), client
    )

    items = asyncio.run(scraper.fetch(datetime.now(timezone.utc) - timedelta(hours=1))).items
    asyncio.run(client.aclose())

    assert [str(request.url.host) for request in requests] == ["old.reddit.com"]
    assert len(items) == 1
    assert items[0].title == "Old HTML post"
    assert items[0].content == "old body"
    assert items[0].author == "old_author"
    assert items[0].metadata["score"] == 42
    assert items[0].metadata["num_comments"] == 7
    assert items[0].profile == "subreddit-profile"


def test_reddit_listing_filtered_by_min_score_does_not_fall_back():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.host == "old.reddit.com":
            return httpx.Response(200, text=_old_listing_html())
        raise AssertionError(f"unexpected url: {request.url}")

    config = _make_config(fetch_comments=0)
    config.subreddits[0].min_score = 100  # the listed post has 42 points
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    scraper = RedditScraper(config, client)

    result = asyncio.run(scraper.fetch(datetime.now(timezone.utc) - timedelta(hours=1)))
    asyncio.run(client.aclose())

    assert [request.url.host for request in requests] == ["old.reddit.com"]
    assert result.items == []
    assert result.failures == {}


def test_login_redirect_is_not_an_empty_listing():
    def handler(request):
        if request.url.path == "/login/":
            return httpx.Response(200, text="Sign in")
        if request.url.host == "old.reddit.com":
            return httpx.Response(302, headers={"Location": "/login/?reason=lor2"})
        return httpx.Response(403 if request.url.path.endswith(".json") else 404)

    async def run():
        config = _make_config(fetch_comments=0)
        config.users = [RedditUserConfig(username="tester")]
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await RedditScraper(config, client).fetch(datetime.now(timezone.utc))

    result = asyncio.run(run())
    assert result.status == "failure"
    assert "HTML: redirected to login; JSON: HTTP 403; RSS: HTTP 404" in result.failures["r/LocalLLaMA"]
    assert "JSON: HTTP 403; HTML: redirected to login" in result.failures["u/tester"]


def test_target_network_blocks_report_platform_restriction_not_empty_success():
    def handler(request):
        if request.url.path == "/login/":
            return httpx.Response(200, text="Log in")
        if request.url.host == "old.reddit.com":
            return httpx.Response(302, headers={"Location": "/login/?reason=lor2"})
        if request.url.path.endswith(".json"):
            return httpx.Response(403, text="<html>You've been blocked by network security.</html>")
        return httpx.Response(404, headers={"Content-Type": "application/atom+xml"})

    async def run():
        config = RedditConfig(
            subreddits=[RedditSubredditConfig(
                subreddit="MachineLearning", sort="hot", fetch_limit=15, min_score=50,
            )],
            users=[RedditUserConfig(username="iamthatis", sort="new", fetch_limit=10)],
            fetch_comments=0,
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await RedditScraper(config, client).fetch(datetime.now(timezone.utc))

    result = asyncio.run(run())
    assert result.status == "failure"
    assert result.successful == 0
    assert result.items == []
    assert set(result.failures) == {"r/MachineLearning", "u/iamthatis"}
    for failure in result.failures.values():
        assert "JSON: HTTP 403 (blocked by Reddit network security)" in failure
        assert "Check whether" not in failure


def test_reddit_listing_old_failure_falls_back_to_json_then_rss():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.host == "old.reddit.com":
            return httpx.Response(500, text="old reddit unavailable")
        if request.url.path.endswith("/hot.json"):
            return httpx.Response(403, text="blocked")
        if request.url.path.endswith("/hot/.rss"):
            return httpx.Response(
                200,
                text="""
                <?xml version="1.0" encoding="UTF-8"?>
                <feed xmlns="http://www.w3.org/2005/Atom">
                  <entry>
                    <id>t3_rss123</id>
                    <title>RSS fallback post</title>
                    <author><name>rss_author</name></author>
                    <link href="https://www.reddit.com/r/LocalLLaMA/comments/rss123/test/" />
                    <updated>2030-01-01T00:00:00+00:00</updated>
                    <summary type="html">&lt;p&gt;RSS body&lt;/p&gt;</summary>
                  </entry>
                </feed>
                """,
            )
        if "/comments/" in request.url.path:
            return httpx.Response(403, text="blocked")
        raise AssertionError(f"unexpected url: {request.url}")

    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(transport=transport)
    scraper = RedditScraper(
        _make_config(fetch_comments=3, profile="rss-profile", min_score=0), client
    )

    items = asyncio.run(scraper.fetch(datetime(2029, 12, 31, tzinfo=timezone.utc))).items
    asyncio.run(client.aclose())

    assert [request.url.path for request in requests] == [
        "/r/LocalLLaMA/hot/",
        "/r/LocalLLaMA/hot.json",
        "/r/LocalLLaMA/hot/.rss",
        "/r/LocalLLaMA/comments/rss123/",
        "/r/LocalLLaMA/comments/rss123.json",
    ]
    assert len(items) == 1
    assert items[0].title == "RSS fallback post"
    assert items[0].content == "RSS body"
    assert items[0].author == "rss_author"
    assert items[0].metadata["subreddit"] == "LocalLLaMA"
    assert items[0].metadata["fallback"] == "rss"
    assert items[0].profile == "rss-profile"


def test_reddit_user_profile_propagates() -> None:
    config = RedditConfig(
        enabled=True,
        subreddits=[],
        users=[RedditUserConfig(username="tester", profile="user-profile")],
        fetch_comments=0,
    )
    scraper = RedditScraper(config, AsyncMock())
    payload = _listing_payload()
    del payload["data"]["children"][0]["data"]["score"]
    scraper._reddit_get = AsyncMock(return_value=payload)

    items = asyncio.run(
        scraper.fetch(datetime.now(timezone.utc) - timedelta(hours=1))
    ).items

    assert len(items) == 1
    assert items[0].profile == "user-profile"
    assert items[0].metadata["score"] is None


def test_reddit_comments_use_old_reddit_first():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.host == "old.reddit.com" and request.url.path.endswith("/hot/"):
            return httpx.Response(200, text=_old_listing_html())
        if request.url.host == "old.reddit.com" and "/comments/old123/" in request.url.path:
            return httpx.Response(200, text=_old_comments_html())
        raise AssertionError(f"unexpected url: {request.url}")

    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(transport=transport)
    scraper = RedditScraper(_make_config(fetch_comments=2), client)

    items = asyncio.run(scraper.fetch(datetime.now(timezone.utc) - timedelta(hours=1))).items
    asyncio.run(client.aclose())

    assert [str(request.url.host) for request in requests] == [
        "old.reddit.com",
        "old.reddit.com",
    ]
    assert len(items) == 1
    assert items[0].content == "old body"
    assert "Top Comments" not in (items[0].content or "")
    assert items[0].comments == [
        Comment(
            text="first old comment",
            author="alice",
            score=10,
            source_type=SourceType.REDDIT,
        ),
        Comment(
            text="second old comment",
            author="bob",
            score=2,
            source_type=SourceType.REDDIT,
        ),
    ]


def test_reddit_post_truncates_body_and_comments_without_mixing_them():
    scraper = RedditScraper(_make_config(fetch_comments=0), AsyncMock())
    post = {
        "id": "long1",
        "title": "Long post",
        "is_self": True,
        "subreddit": "LocalLLaMA",
        "permalink": "/r/LocalLLaMA/comments/long1/long_post/",
        "author": "op",
        "created_utc": datetime.now(timezone.utc).timestamp(),
        "score": 42,
        "selftext": "a" * 1600,
    }

    item = scraper._parse_post(
        post,
        [{"author": "alice", "body": "b" * 510, "score": 7}],
        "subreddit",
        profile="tech-news",
    )

    assert item is not None
    assert len(item.content or "") == 1500
    assert (item.content or "").endswith("...")
    assert item.comments == [
        Comment(
            text="b" * 497 + "...",
            author="alice",
            score=7,
            source_type=SourceType.REDDIT,
        )
    ]
    assert "b" * 10 not in (item.content or "")


def test_reddit_post_without_selftext_or_comments_uses_none_and_empty_list():
    scraper = RedditScraper(_make_config(fetch_comments=0), AsyncMock())
    post = {
        "id": "link1",
        "title": "A link post",
        "is_self": False,
        "subreddit": "LocalLLaMA",
        "permalink": "/r/LocalLLaMA/comments/link1/a_link_post/",
        "author": "op",
        "created_utc": datetime.now(timezone.utc).timestamp(),
        "score": 42,
        "url": "https://example.com/article",
        "selftext": "",
    }

    item = scraper._parse_post(post, [], "subreddit", profile="tech-news")

    assert item is not None
    assert item.content is None
    assert item.comments == []


def test_reddit_subreddits_are_fetched_sequentially():
    requests = []
    local_done = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        if "/r/LocalLLaMA/" in request.url.path:
            await asyncio.sleep(0)
            local_done.set()
            return httpx.Response(200, text=_old_listing_html_for("LocalLLaMA", "local123"))
        if "/r/MachineLearning/" in request.url.path:
            assert local_done.is_set()
            return httpx.Response(
                200, text=_old_listing_html_for("MachineLearning", "ml123")
            )
        raise AssertionError(f"unexpected url: {request.url}")

    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(transport=transport)
    scraper = RedditScraper(_make_two_subreddit_config(fetch_comments=0), client)

    items = asyncio.run(scraper.fetch(datetime.now(timezone.utc) - timedelta(hours=1))).items
    asyncio.run(client.aclose())

    assert requests == ["/r/LocalLLaMA/hot/", "/r/MachineLearning/hot/"]
    assert [item.metadata["subreddit"] for item in items] == [
        "LocalLLaMA",
        "MachineLearning",
    ]


_RSS_FEED = """<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <id>t3_rss123</id><title>RSS post</title>
    <link href="https://www.reddit.com/r/LocalLLaMA/comments/rss123/test/" />
    <updated>2030-01-01T00:00:00+00:00</updated>
    <summary type="html">RSS body</summary>
  </entry>
</feed>"""


def test_target_min_score_cannot_be_satisfied_by_scoreless_rss():
    requests = []

    def handler(request):
        requests.append(request.url.path)
        if request.url.path == "/login/":
            return httpx.Response(200, text="Log in")
        if request.url.host == "old.reddit.com":
            return httpx.Response(302, headers={"Location": "/login/?reason=lor2"})
        if request.url.path.endswith(".json"):
            return httpx.Response(403, text="blocked")
        return httpx.Response(200, text=_RSS_FEED)

    async def run():
        config = RedditConfig(subreddits=[RedditSubredditConfig(
            subreddit="MachineLearning", sort="hot", fetch_limit=15, min_score=50,
        )], fetch_comments=0)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await RedditScraper(config, client).fetch(datetime(2029, 12, 31, tzinfo=timezone.utc))

    result = asyncio.run(run())
    assert result.status == "failure"
    assert result.successful == 0
    assert result.items == []
    assert "RSS: cannot enforce min_score=50 because Reddit RSS omits scores" in result.failures["r/MachineLearning"]
    assert requests[-1] == "/r/MachineLearning/hot/.rss"


@pytest.mark.parametrize("mode", ["html", "json", "blocked", "timeout", "disabled", "cancelled"])
def test_rss_fallback_fetches_comments_best_effort(mode):
    requests = []

    def handler(request):
        requests.append(request)
        if "/comments/" in request.url.path:
            assert request.url.params["limit"] == "1"
            assert request.url.params["sort"] == "top"
            if mode == "cancelled":
                raise asyncio.CancelledError()
            if mode == "timeout":
                raise httpx.ReadTimeout("comments unavailable", request=request)
            if mode == "html":
                return httpx.Response(200, text=_old_comments_html())
            if mode == "json" and request.url.host == "www.reddit.com":
                return httpx.Response(200, json=[{}, {"data": {"children": [
                    {"kind": "t1", "data": {"author": "bob", "body": "lower comment", "score": 2}},
                    {"kind": "t1", "data": {"author": "alice", "body": "top comment", "score": 10}},
                ]}}])
            return httpx.Response(403)
        if request.url.path.endswith("/.rss"):
            return httpx.Response(200, text=_RSS_FEED)
        return httpx.Response(403)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            scraper = RedditScraper(_make_config(fetch_comments=0 if mode == "disabled" else 1, min_score=0), client)
            return await scraper.fetch(datetime(2029, 12, 31, tzinfo=timezone.utc))

    if mode == "cancelled":
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(run())
        return
    result = asyncio.run(run())
    assert result.status == "success"
    assert len(result.items) == 1
    item = result.items[0]
    assert item.content == "RSS body"
    assert item.metadata["score"] is None
    assert item.metadata["num_comments"] is None
    assert item.metadata["fallback"] == "rss"
    if mode in {"html", "json"}:
        expected_text = "first old comment" if mode == "html" else "top comment"
        assert item.comments == [
            Comment(
                text=expected_text,
                author="alice",
                score=10,
                source_type=SourceType.REDDIT,
            )
        ]
    else:
        assert item.comments == []
    comment_requests = [r for r in requests if "/comments/" in r.url.path]
    assert len(comment_requests) == (0 if mode == "disabled" else 1 if mode == "html" else 2)


@pytest.mark.parametrize("entry_id,link,date,expected", [
    ("t3_rss123", "https://example.com/article", "2030-01-01", "rss123"),
    ("opaque-id", "https://www.reddit.com/r/LocalLLaMA/comments/url123/title/", "2030-01-01", "url123"),
    ("opaque-id", "https://www.reddit.com/r/LocalLLaMA/", "2030-01-01", None),
    ("opaque-id", "https://example.com/r/LocalLLaMA/comments/url123/", "2030-01-01", None),
    ("t3_rss123", "https://www.reddit.com/r/LocalLLaMA/comments/rss123/", "2029-01-01", None),
])
def test_rss_only_fetches_comments_for_recent_identifiable_posts(entry_id, link, date, expected):
    feed = _RSS_FEED.replace("t3_rss123", entry_id).replace(
        "https://www.reddit.com/r/LocalLLaMA/comments/rss123/test/", link,
    ).replace("2030-01-01", date)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, text=feed))) as client:
            config = _make_config(min_score=0)
            scraper = RedditScraper(config, client)
            scraper._fetch_comments = AsyncMock(return_value=[])
            items = await scraper._fetch_subreddit_rss(config.subreddits[0], datetime(2029, 12, 31, tzinfo=timezone.utc))
            if expected:
                scraper._fetch_comments.assert_awaited_once_with("LocalLLaMA", expected)
            else:
                scraper._fetch_comments.assert_not_awaited()
            assert len(items) == (0 if date == "2029-01-01" else 1)

    asyncio.run(run())


def test_rss_fallback_retries_once_after_429(monkeypatch):
    rss_requests = []

    def handler(request):
        if request.url.path.endswith("/.rss"):
            rss_requests.append(request)
            if len(rss_requests) == 1:
                return httpx.Response(429, headers={"Retry-After": "7"})
            return httpx.Response(200, text=_RSS_FEED)
        return httpx.Response(403)

    sleep = AsyncMock()
    monkeypatch.setattr("src.scrapers.reddit.asyncio.sleep", sleep)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            scraper = RedditScraper(_make_config(fetch_comments=0, min_score=0), client)
            return await scraper.fetch(datetime(2029, 12, 31, tzinfo=timezone.utc))

    result = asyncio.run(run())

    assert result.status == "success"
    assert [item.title for item in result.items] == ["RSS post"]
    assert len(rss_requests) == 2
    sleep.assert_awaited_once_with(7)


@pytest.mark.parametrize(
    ("sort", "expected"),
    [("top", "week"), ("controversial", "week"), ("hot", None), ("new", None)],
)
def test_rss_fallback_passes_time_filter(sort, expected):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, text=_RSS_FEED)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            cfg = RedditSubredditConfig(
                subreddit="LocalLLaMA", sort=sort, time_filter="week", min_score=0
            )
            scraper = RedditScraper(_make_config(fetch_comments=0), client)
            await scraper._fetch_subreddit_rss(
                cfg, datetime(2029, 12, 31, tzinfo=timezone.utc)
            )

    asyncio.run(run())

    assert requests[0].url.params.get("t") == expected


@pytest.mark.parametrize("kind, body, expected", [
    (
        "html",
        "&lt;div&gt;I&amp;#39;m on R&amp;amp;D: &amp;quot;a &amp;lt;b&amp;gt; c&amp;quot;"
        "&lt;/div&gt; &amp;#32; submitted by &amp;#32; /u/alice",
        'I\'m on R&D: "a <b> c" submitted by /u/alice',
    ),
    ("text", "Literal &lt;b&gt; &amp;amp;", "Literal <b> &amp;"),
])
def test_rss_fallback_decodes_only_html(kind, body, expected):
    feed = _RSS_FEED.replace('type="html"', f'type="{kind}"').replace("RSS body", body)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, text=feed))) as client:
            config = _make_config(fetch_comments=0, min_score=0)
            scraper = RedditScraper(config, client)
            return await scraper._fetch_subreddit_rss(
                config.subreddits[0], datetime(2029, 12, 31, tzinfo=timezone.utc)
            )

    items = asyncio.run(run())

    assert items[0].content == expected


def test_old_reddit_crosspost_relative_url_keeps_the_listing():
    timestamp_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    html = _old_listing_html() + f"""
    <div class="thing link" data-fullname="t3_cross1"
         data-subreddit="LocalLLaMA" data-author="crossposter"
         data-score="42" data-timestamp="{timestamp_ms}"
         data-url="/r/MachineLearning/comments/orig99/original_post/"
         data-permalink="/r/LocalLLaMA/comments/cross1/original_post/">
      <a class="title" href="/r/MachineLearning/comments/orig99/original_post/">Crosspost</a>
    </div>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=html)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            config = _make_config(fetch_comments=0)
            config.subreddits[0].fetch_limit = 2
            scraper = RedditScraper(config, client)
            return await scraper.fetch(datetime.now(timezone.utc) - timedelta(hours=1))

    result = asyncio.run(run())

    assert result.failures == {}
    assert [(item.title, str(item.url)) for item in result.items] == [
        (
            "Old HTML post",
            "https://www.reddit.com/r/LocalLLaMA/comments/old123/test_post/",
        ),
        (
            "Crosspost",
            "https://www.reddit.com/r/MachineLearning/comments/orig99/original_post/",
        ),
    ]


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "/r/MachineLearning/comments/orig99/original_post/",
            "https://www.reddit.com/r/MachineLearning/comments/orig99/original_post/",
        ),
        ("https://example.com/article?x=1", "https://example.com/article?x=1"),
        ("https://example.com/" + "a" * 2100, "https://www.reddit.com/r/tester/comments/post1/title/"),
        ("https://example.com:bad/", "https://www.reddit.com/r/tester/comments/post1/title/"),
        ("http://[invalid", "https://www.reddit.com/r/tester/comments/post1/title/"),
    ],
)
def test_reddit_json_link_post_url_is_absolute(url, expected):
    payload = _listing_payload()
    payload["data"]["children"][0]["data"].update(
        is_self=False, url=url, permalink="/r/tester/comments/post1/title/"
    )
    config = RedditConfig(
        enabled=True,
        subreddits=[],
        users=[RedditUserConfig(username="tester")],
        fetch_comments=0,
    )
    scraper = RedditScraper(config, AsyncMock())
    scraper._reddit_get = AsyncMock(return_value=payload)

    result = asyncio.run(scraper.fetch(datetime.now(timezone.utc) - timedelta(hours=1)))

    assert result.failures == {}
    assert [str(item.url) for item in result.items] == [expected]


@pytest.mark.parametrize("attribute, expected", [('data-score="0"', 0), ("", None)])
def test_reddit_user_json_blocked_falls_back_to_old_html(attribute, expected):
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/submitted.json"):
            return httpx.Response(403, text="blocked")
        if request.url.host == "old.reddit.com" and request.url.path == "/user/spez/submitted/":
            return httpx.Response(200, text=_old_listing_html().replace('data-score="42"', attribute))
        raise AssertionError(f"unexpected url: {request.url}")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    config = RedditConfig(
        enabled=True,
        subreddits=[],
        users=[RedditUserConfig(username="spez", fetch_limit=5, profile="user-profile")],
        fetch_comments=0,
    )
    scraper = RedditScraper(config, client)

    result = asyncio.run(scraper.fetch(datetime.now(timezone.utc) - timedelta(hours=1)))
    asyncio.run(client.aclose())

    assert [r.url.path for r in requests] == ["/user/spez/submitted.json", "/user/spez/submitted/"]
    assert requests[1].url.params["sort"] == "new"
    assert requests[1].url.params["limit"] == "5"
    assert len(result.items) == 1
    assert result.items[0].title == "Old HTML post"
    assert result.items[0].profile == "user-profile"
    assert result.items[0].metadata["score"] == expected


def test_comments_are_requested_one_at_a_time():
    running, most = 0, 0

    async def handler(request):
        nonlocal running, most
        running += 1
        most = max(most, running)
        await asyncio.sleep(0.01)
        running -= 1
        return httpx.Response(200, text=_old_comments_html())

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            scraper = RedditScraper(_make_config(fetch_comments=2), client)
            return await asyncio.gather(*(scraper._fetch_comments("LocalLLaMA", f"p{i}") for i in range(6)))

    comments = asyncio.run(run())

    assert [len(found) for found in comments] == [2] * 6
    assert most == 1


def _export_session(tmp_path, *cookies):
    path = tmp_path / "reddit_cookies.json"
    path.write_text(json.dumps(list(cookies)), encoding="utf-8")
    return str(path)


def _fetch_with_session(cookie_file, handler, **config):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            settings = _make_config(fetch_comments=0).model_copy(update={"cookie_file": cookie_file, **config})
            return await RedditScraper(settings, client).fetch(datetime(2020, 1, 1, tzinfo=timezone.utc))

    return asyncio.run(run())


def test_saved_session_is_sent_only_with_unexpired_reddit_cookies(tmp_path):
    seen = []

    def handler(request):
        seen.append(request.headers.get("Cookie"))
        return httpx.Response(200, text=_old_listing_html())

    cookie_file = _export_session(
        tmp_path,
        {"name": "reddit_session", "value": "own", "domain": ".reddit.com"},
        {"name": "loid", "value": "id", "domain": "www.reddit.com", "expirationDate": 4102444800},
        {"name": "old", "value": "stale", "domain": ".reddit.com", "expirationDate": 1},
        {"name": "other", "value": "leak", "domain": ".notreddit.com"},
    )
    result = _fetch_with_session(cookie_file, handler)

    assert result.successful == 1
    assert seen == ["reddit_session=own; loid=id"]


def test_saved_session_does_not_follow_a_redirect_to_another_site(tmp_path):
    seen = {}

    def handler(request):
        seen.setdefault(request.url.host, request.headers.get("Cookie"))
        if request.url.host == "old.reddit.com":
            return httpx.Response(302, headers={"Location": "https://elsewhere.example/"})
        return httpx.Response(404)

    cookie_file = _export_session(tmp_path, {"name": "reddit_session", "value": "own", "domain": ".reddit.com"})
    _fetch_with_session(cookie_file, handler)

    assert seen["old.reddit.com"] == "reddit_session=own"
    assert seen["elsewhere.example"] is None


def test_rejected_session_is_reported_as_such(tmp_path):
    def handler(request):
        if request.url.path.startswith("/login"):
            return httpx.Response(200, text="log in")
        return httpx.Response(302, headers={"Location": "https://old.reddit.com/login/"})

    cookie_file = _export_session(tmp_path, {"name": "reddit_session", "value": "own", "domain": ".reddit.com"})
    failure = _fetch_with_session(cookie_file, handler).failures["r/LocalLLaMA"]

    assert "saved Reddit session" in failure
    assert "own" not in failure


@pytest.mark.parametrize("content", ["not json", '{"cookies": []}', "[]", '[{"name": "x"}]'])
def test_unusable_session_file_is_reported_and_access_stays_anonymous(tmp_path, content):
    path = tmp_path / "reddit_cookies.json"
    path.write_text(content, encoding="utf-8")
    seen = []

    def handler(request):
        seen.append(request.headers.get("Cookie"))
        return httpx.Response(200, text=_old_listing_html())

    result = _fetch_with_session(str(path), handler)

    assert "cookie_file" in result.failures
    assert result.successful == 1
    assert seen == [None]


def test_missing_session_file_means_anonymous_access(tmp_path):
    result = _fetch_with_session(
        str(tmp_path / "absent.json"), lambda _: httpx.Response(200, text=_old_listing_html())
    )
    assert result.failures == {}


def _reddit_listing(count):
    stamp = int(datetime.now(timezone.utc).timestamp() * 1000)
    return "".join(
        f'<div class="thing link self" data-fullname="t3_p{n}" data-subreddit="LocalLLaMA" data-author="a"'
        f' data-score="42" data-timestamp="{stamp}" data-permalink="/r/LocalLLaMA/comments/p{n}/x/">'
        f'<a class="title" href="#">Post {n}</a></div>'
        for n in range(count)
    )


def _fetch_recorded(config, handler):
    """Run a fetch, recording each request path and each random pause in order."""
    events = []

    def record(request):
        events.append(request.url.path)
        return handler(request)

    async def pause():
        events.append("pause")

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(record)) as client:
            return await RedditScraper(config, client).fetch(datetime(2020, 1, 1, tzinfo=timezone.utc))

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(reddit, "_pause", pause)
        return asyncio.run(run()), events


def _listing_config(posts, fetch_comments=1):
    config = _make_config(fetch_comments=fetch_comments)
    config.subreddits[0].fetch_limit = posts
    return config


def _posts_with_comments(request):
    html = _old_comments_html() if "/comments/" in request.url.path else _reddit_listing(3)
    return httpx.Response(200, text=html)


def test_every_request_after_the_first_waits_for_a_random_pause():
    result, events = _fetch_recorded(_listing_config(3), _posts_with_comments)

    assert len(result.items) == 3
    assert [event == "pause" for event in events] == [False, True, False, True, False, True, False]


def test_pause_is_random_within_three_to_eight_seconds(monkeypatch):
    sleep = AsyncMock()
    monkeypatch.setattr("src.scrapers.reddit.asyncio.sleep", sleep)

    async def run():
        for _ in range(50):
            await REAL_PAUSE()

    asyncio.run(run())
    delays = [call.args[0] for call in sleep.await_args_list]
    assert all(3 <= delay <= 8 for delay in delays)
    assert len(set(delays)) > 1


def test_request_limit_keeps_posts_and_is_reported():
    def handler(request):
        if "/comments/" in request.url.path:
            return httpx.Response(200, text="<html></html>")
        return httpx.Response(200, text=_reddit_listing(40))

    result, events = _fetch_recorded(_listing_config(40), handler)

    assert len([event for event in events if event != "pause"]) == MAX_REQUESTS_PER_RUN == 30
    assert len(result.items) == 40
    assert "30 requests" in result.failures["requests"]


@pytest.mark.parametrize("blocked_path", ["/r/LocalLLaMA/hot/", "/r/LocalLLaMA/comments/p0/"])
def test_429_on_html_pages_waits_and_retries_the_same_page(monkeypatch, blocked_path):
    sleep = AsyncMock()
    monkeypatch.setattr("src.scrapers.reddit.asyncio.sleep", sleep)
    limited = []

    def handler(request):
        if request.url.path == blocked_path and not limited:
            limited.append(request)
            return httpx.Response(429, headers={"Retry-After": "7"})
        return _posts_with_comments(request)

    result, events = _fetch_recorded(_listing_config(1), handler)

    sleep.assert_awaited_once_with(7)
    assert events.count(blocked_path) == 2
    assert not any(event.endswith(".json") for event in events)
    assert result.status == "success"


@pytest.mark.parametrize("retry_after, attempts", [("3600", 1), ("1", 2)])
def test_persistent_429_ends_the_reddit_run(monkeypatch, retry_after, attempts):
    monkeypatch.setattr("src.scrapers.reddit.asyncio.sleep", AsyncMock())
    result, events = _fetch_recorded(
        _make_two_subreddit_config(), lambda _: httpx.Response(429, headers={"Retry-After": retry_after})
    )

    assert [event for event in events if event != "pause"] == ["/r/LocalLLaMA/hot/"] * attempts
    assert {"r/LocalLLaMA", "r/MachineLearning"} <= set(result.failures)


@pytest.mark.parametrize("redirect", [False, True])
def test_rejected_session_stops_without_trying_other_routes(tmp_path, redirect):
    def handler(request):
        if request.url.path.startswith("/login"):
            return httpx.Response(200, text="log in")
        if redirect:
            return httpx.Response(302, headers={"Location": "https://old.reddit.com/login/"})
        return httpx.Response(403)

    config = _make_two_subreddit_config()
    config.cookie_file = _export_session(tmp_path, {"name": "s", "value": "v", "domain": ".reddit.com"})
    result, events = _fetch_recorded(config, handler)

    assert events == ["/r/LocalLLaMA/hot/"] + ["/login/"] * redirect
    assert {"r/LocalLLaMA", "r/MachineLearning"} <= set(result.failures)


def test_session_rejected_while_reading_comments_keeps_the_posts(tmp_path):
    def handler(request):
        if "/comments/" in request.url.path:
            return httpx.Response(403)
        return httpx.Response(200, text=_reddit_listing(3))

    config = _listing_config(3)
    config.cookie_file = _export_session(tmp_path, {"name": "s", "value": "v", "domain": ".reddit.com"})
    result, events = _fetch_recorded(config, handler)

    assert len(result.items) == 3
    assert len([event for event in events if event != "pause"]) == 2
    assert "saved Reddit session" in result.failures["requests"]


def test_cookies_set_by_reddit_do_not_replace_the_saved_session(tmp_path):
    seen = []

    def handler(request):
        seen.append(request.headers.get("Cookie"))
        response = _posts_with_comments(request)
        response.headers["Set-Cookie"] = "s=anonymous; Domain=.reddit.com; Path=/"
        return response

    config = _listing_config(3)
    config.cookie_file = _export_session(tmp_path, {"name": "s", "value": "v", "domain": ".reddit.com"})
    _fetch_recorded(config, handler)

    assert seen == ["s=v"] * 4
