"""Reads a plain text file (.txt, .md) into one paragraph per line."""

from server.services.document_compare.diff import plain_format
from server.services.document_compare.limits import MAX_BLOCKS


def read_text(data: bytes) -> dict:
    """Each line as an unformatted paragraph."""
    lines = data.decode("utf-8-sig", errors="replace").splitlines()
    blocks = [
        {
            "type": "p",
            "style": "Text",
            "heading": 0,
            "align": None,
            "list": False,
            "runs": [{"text": line, "fmt": plain_format()}],
        }
        for line in lines[:MAX_BLOCKS]
    ]
    return {"blocks": blocks, "truncated": len(lines) > MAX_BLOCKS}
