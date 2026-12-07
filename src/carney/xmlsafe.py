"""Hardened XML parsing for untrusted documents (NF-S4).

No DTD loading, no entity resolution, no network access, no huge-tree mode, and documents that
declare a DOCTYPE or entities are rejected outright: EDGAR XML never needs them.
"""

from __future__ import annotations

import io
import re
from collections.abc import Iterator

from lxml import etree

#: Larger documents are refused before parsing.
MAX_XML_BYTES = 100 * 1024 * 1024
_DECLARATION = re.compile(rb"<!(DOCTYPE|ENTITY)", re.IGNORECASE)


class UnsafeXmlError(ValueError):
    pass


def _parser() -> etree.XMLParser:
    return etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        dtd_validation=False,
        huge_tree=False,
        remove_comments=True,
        remove_pis=True,
        recover=False,
    )


def _checked(data: bytes | str) -> bytes:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    if len(raw) > MAX_XML_BYTES:
        raise UnsafeXmlError(f"XML document is {len(raw)} bytes (limit {MAX_XML_BYTES})")
    if _DECLARATION.search(raw):
        raise UnsafeXmlError("XML documents with DOCTYPE or ENTITY declarations are refused")
    return raw.strip()


def parse_xml(data: bytes | str) -> etree._Element:
    return etree.fromstring(_checked(data), parser=_parser())


def local_name(tag: object) -> str:
    """An element's tag without its namespace (``{uri}name`` -> ``name``)."""
    return tag.split("}", 1)[1] if isinstance(tag, str) and "}" in tag else str(tag)


def iter_elements(data: bytes | str, name: str) -> Iterator[etree._Element]:
    """Stream the elements called ``name`` (in any namespace) of a large document.

    Each element is complete, with namespaces stripped from its subtree, when yielded, and is
    freed afterwards, so memory stays flat however many there are. Same protections as
    ``parse_xml``.
    """
    events = etree.iterparse(
        io.BytesIO(_checked(data)),
        events=("end",),
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        dtd_validation=False,
        huge_tree=False,
        remove_comments=True,
        remove_pis=True,
        recover=False,
    )
    for _, el in events:
        if local_name(el.tag) != name:
            continue
        yield strip_namespaces(el)
        el.clear(keep_tail=True)
        parent = el.getparent()
        if parent is not None:
            while el.getprevious() is not None:
                del parent[0]


def strip_namespaces(root: etree._Element) -> etree._Element:
    """Drop namespace prefixes in place so lookups can use plain tag names."""
    for el in root.iter():
        if isinstance(el.tag, str) and "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
    return root
