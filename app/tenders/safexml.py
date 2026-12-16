"""One guarded entry point for every third-party XML document.

Measured, not assumed (2026-08-24): Python's ElementTree already
refuses EXTERNAL entities — the classic XXE file-disclosure payload
dies with "undefined entity", so there is no read-local-files hole
here. Internal entity expansion is a different story: a four-level
nest of ten-fold entities inflated a ~200-byte document into 10 KB in
our own probe, and each further level multiplies by ten. The feeds we
parse are public infrastructure (TED, DÖE, Kerndaten, AT eForms) plus
LV files that arrive from buyer portals, so a corrupt or hostile
publication could exhaust a worker on nothing but memory.

A DTD is the vehicle for that expansion and NOTHING we parse needs
one: eForms, GAEB DA XML and ÖNORM A 2063 are all XSD-schema formats.
Checked across all 5,313 XML files in the repo and the local archive:
zero carry a DOCTYPE.

Pre-flight prolog gate: feeds the document to stdlib Expat in 8 KiB
chunks and stops immediately at the root opening tag. Because Expat
handles XML encoding detection natively (UTF-8, UTF-8-BOM, UTF-16-LE/BE
with or without BOM, ISO-8859-1) and parses comments/PIs properly, this
blocks DTDs even when UTF-16-encoded or padded past 8 KiB of comments,
never false-positives on CDATA sections, allocates no tree, and remains
O(prolog) on multi-megabyte LV files.
"""

import xml.etree.ElementTree as ET
from typing import NoReturn
from xml.parsers import expat

_CHUNK_SIZE = 8192


class UnsafeXml(ET.ParseError):
    """A document declaring a DTD or entity. Subclasses ParseError on
    purpose: every call site already contains its own ParseError
    handling, so refusing one of these follows the path the caller
    already has for unparseable input."""


class _PrologDone(Exception):
    """Sentinel raised once the root opening tag is reached cleanly."""


def _forbid_dtd(*_args, **_kwargs) -> NoReturn:
    raise UnsafeXml(
        "DTD/DOCTYPE declaration refused — entity expansion risk; "
        "no format this system parses uses a DTD"
    )


def _stop_at_root(*_args) -> NoReturn:
    raise _PrologDone


def _check_prolog(payload: bytes | bytearray | str) -> None:
    total = len(payload)
    if total == 0:
        return
    parser = expat.ParserCreate()
    parser.StartDoctypeDeclHandler = _forbid_dtd
    parser.EntityDeclHandler = _forbid_dtd
    parser.UnparsedEntityDeclHandler = _forbid_dtd
    parser.ExternalEntityRefHandler = _forbid_dtd
    parser.StartElementHandler = _stop_at_root

    try:
        for offset in range(0, total, _CHUNK_SIZE):
            end = offset + _CHUNK_SIZE
            parser.Parse(payload[offset:end], end >= total)
    except _PrologDone:
        return
    except expat.ExpatError:
        # Malformed XML (e.g. lowercase <!doctype or truncated prolog):
        # fall through so ET.fromstring raises its standard ET.ParseError.
        return


def fromstring(payload: bytes | bytearray | str) -> ET.Element:
    """ET.fromstring with the chunked Expat prolog DTD gate. Accepts str
    or bytes; bytes are preferred (the XML declaration's own encoding
    then wins, which is how the UTF-16 Kerndaten quellen are read
    correctly)."""
    _check_prolog(payload)
    return ET.fromstring(payload)


def local_name(tag: str) -> str:
    """Strip an ElementTree Clark-notation namespace prefix (`{ns}Tag` -> `Tag`)."""
    return tag.rsplit("}", 1)[-1]


def subtree_text(node: ET.Element) -> str:
    """Join all non-empty stripped text fragments inside an XML subtree."""
    return " ".join(t.strip() for t in node.itertext() if t and t.strip())
