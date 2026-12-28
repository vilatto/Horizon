from src.models import WebhookConfig
from src.services.slack import MAX_MARKDOWN_CHARS, split_digest
from src.services.webhook import WebhookNotifier


def _messages(monkeypatch, summary, platform="slack"):
    monkeypatch.setenv("HOOK_URL", "https://slack.com/api/chat.postMessage")
    config = WebhookConfig(
        enabled=True, url_env="HOOK_URL", platform=platform, request_body={"markdown_text": "#{summary}"}
    )
    return WebhookNotifier(config).build_daily_summary_messages(summary, [], 9, "2026-12-28", "zh", None)


def test_short_digest_stays_one_message():
    assert split_digest("intro\n\n---\n\nitem") == ["intro\n\n---\n\nitem"]


def test_long_digest_splits_between_items_without_losing_any():
    items = [f"item {n} " + "字" * 900 for n in range(30)]
    parts = split_digest("\n\n---\n\n".join(items))

    assert len(parts) > 1
    assert all(len(part) <= MAX_MARKDOWN_CHARS for part in parts)
    assert "\n\n---\n\n".join(parts).split("\n\n---\n\n") == items


def test_single_oversized_item_is_split_rather_than_dropped():
    text = "字" * (MAX_MARKDOWN_CHARS * 2 + 5)
    parts = split_digest(text)

    assert "".join(parts) == text
    assert all(len(part) <= MAX_MARKDOWN_CHARS for part in parts)


def test_slack_delivers_a_long_digest_as_numbered_messages(monkeypatch):
    summary = "\n\n---\n\n".join("字" * 900 for _ in range(30))
    messages = _messages(monkeypatch, summary)

    assert len(messages) > 1
    assert messages[0]["message_title"].endswith(f"(1/{len(messages)})")
    assert len(_messages(monkeypatch, summary, platform="generic")) == 1


def test_short_slack_digest_keeps_its_title(monkeypatch):
    (message,) = _messages(monkeypatch, "# Daily\n\nshort")
    assert "(1/1)" not in message["message_title"]
    assert message["summary"] == "short"
