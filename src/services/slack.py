"""Slack-specific digest formatting."""

# chat.postMessage accepts 12,000 characters of markdown_text; leave room for the title.
MAX_MARKDOWN_CHARS = 11_000
_ITEM_SEPARATOR = "\n\n---\n\n"


def split_digest(text: str) -> list[str]:
    """Split a digest between items so that each part fits in one Slack message."""
    parts: list[str] = []
    for block in text.split(_ITEM_SEPARATOR):
        if parts and len(parts[-1]) + len(_ITEM_SEPARATOR) + len(block) <= MAX_MARKDOWN_CHARS:
            parts[-1] += _ITEM_SEPARATOR + block
            continue
        parts.extend(
            block[start:start + MAX_MARKDOWN_CHARS] for start in range(0, len(block) or 1, MAX_MARKDOWN_CHARS)
        )
    return parts
