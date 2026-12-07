from __future__ import annotations

import pytest

from carney import xmlsafe


def test_parses_plain_documents_and_drops_comments() -> None:
    root = xmlsafe.parse_xml(b"<?xml version='1.0'?>\n<a><!-- note --><b>1</b><?pi x?></a>")
    assert [el.tag for el in root] == ["b"]
    assert xmlsafe.parse_xml("<a>text</a>").text == "text"


@pytest.mark.parametrize(
    "doc",
    [
        # External entity (XXE): would read a local file.
        b'<?xml version="1.0"?><!DOCTYPE a [<!ENTITY x SYSTEM "file:///etc/passwd">]><a>&x;</a>',
        # Entity expansion ("billion laughs").
        b'<!DOCTYPE a [<!ENTITY l "lol"><!ENTITY l2 "&l;&l;&l;&l;">]><a>&l2;</a>',
        # External DTD.
        b'<!doctype a SYSTEM "http://example.invalid/a.dtd"><a/>',
    ],
)
def test_refuses_dtds_and_entities(doc: bytes) -> None:
    with pytest.raises(xmlsafe.UnsafeXmlError):
        xmlsafe.parse_xml(doc)


def test_refuses_oversized_documents(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(xmlsafe, "MAX_XML_BYTES", 10)
    with pytest.raises(xmlsafe.UnsafeXmlError, match="limit"):
        xmlsafe.parse_xml(b"<a>0123456789</a>")


def test_strip_namespaces() -> None:
    root = xmlsafe.parse_xml(b'<x:a xmlns:x="urn:x"><x:b/><c xmlns="urn:y"/></x:a>')
    xmlsafe.strip_namespaces(root)
    assert root.tag == "a"
    assert [el.tag for el in root] == ["b", "c"]
