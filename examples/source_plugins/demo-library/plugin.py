"""An example site-specific HTML parser; its default mode never uses the network."""
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from scutnotice.plugin_sdk import SourceError, notice

_DEMO = b"""<ul data-library-notices>
<li><a href="/notices/a1" data-notice-id="a1" data-date="2026-12-03" data-category="1">
December opening hours</a></li>
<li><a href="/notices/b2" data-notice-id="b2" data-date="2026-12-02" data-category="2">
New student library tour</a></li>
</ul>"""


def validate_options(options):
    maximum = options.get("limit", 15)
    if int(maximum) != maximum:
        raise ValueError("通知数必须为整数")


def fetch(source, client):
    options = source["options"]
    document = _DEMO if options.get("demo", True) else client.get()
    listing = BeautifulSoup(document, "html.parser").select_one("ul[data-library-notices]")
    if listing is None:
        raise SourceError("图书馆通知列表结构已改变")
    output = []
    for link in listing.select("li a[data-notice-id]"):
        tag = link["data-category"]
        if options.get("sections", "all") not in {"all", tag}:
            continue
        output.append(notice(link["data-notice-id"], link.get_text(" ", strip=True),
                             urljoin(source["url"], link["href"]), link.get("data-date"), tag))
    return output[:int(options.get("limit", 15))]
