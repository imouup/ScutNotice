"""Public v1 helpers for locally installed, reviewed website source plugins."""
from .sources import SourceError, feed_rows, normalize

API_VERSION = 1


def notice(id, title, url, published_at=None, tag="0"):
    """Return a safe canonical notice; IDs and public article URLs should remain stable."""
    return normalize(id, title, published_at, tag, url)


def rss_notices(data, base_url):
    """Read RSS 2.0 or Atom into canonical notices when useful for a source."""
    return feed_rows(data, base_url)
