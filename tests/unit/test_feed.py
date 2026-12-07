from __future__ import annotations

from datetime import UTC, date, datetime

from carney.sources.sec.feed import current_feed_url, parse_current_feed
from tests.support import SEC_FIXTURES


def test_parse_current_feed() -> None:
    entries = parse_current_feed((SEC_FIXTURES / "current_feed_form4.xml").read_bytes())
    assert len(entries) == 6
    first, second = entries[:2]
    assert (first.accession, first.form_type, first.cik, first.name, first.role) == (
        "0001193125-26-488725",
        "4",
        "0001134100",
        "KAO MIN H",
        "Reporting",
    )
    assert first.filed_date == date(2026, 12, 4)
    assert first.accepted_at is not None
    assert first.accepted_at.astimezone(UTC) == datetime(2026, 12, 5, 2, 55, 4, tzinfo=UTC)
    # The same filing again, listed under its issuer.
    assert (second.accession, second.cik, second.role) == (first.accession, "0001121788", "Issuer")
    assert len({e.accession for e in entries}) == 3


def test_feed_url() -> None:
    url = current_feed_url("4", start=200)
    assert url.startswith("https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=4&")
    assert "&start=200&count=100&output=atom" in url
    assert "type=4%2FA" in current_feed_url("4/A")


def test_odd_titles_and_broken_entries() -> None:
    feed = b"""<?xml version="1.0" encoding="ISO-8859-1" ?>
<feed xmlns="http://www.w3.org/2005/Atom">
<entry><title>4/A - SMITH JOHN (JR) (0000000123) (Reporting)</title>
<summary type="html"> &lt;b&gt;Filed:&lt;/b&gt; 2026-12-04 &lt;b&gt;AccNo:&lt;/b&gt; x</summary>
<updated>not a time</updated>
<category scheme="https://www.sec.gov/" label="form type" term="4/A"/>
<id>urn:tag:sec.gov,2008:accession-number=0000000123-26-000001</id></entry>
<entry><title>no parenthesized cik</title>
<id>urn:tag:sec.gov,2008:accession-number=0000000123-26-000002</id></entry>
<entry><title>4 - NO ID (0000000123) (Issuer)</title></entry>
</feed>"""
    [entry] = parse_current_feed(feed)
    assert (entry.form_type, entry.name, entry.cik, entry.accepted_at) == (
        "4/A",
        "SMITH JOHN (JR)",
        "0000000123",
        None,
    )
    assert entry.filed_date == date(2026, 12, 4)
