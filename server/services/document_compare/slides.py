"""Reads a PowerPoint presentation (.pptx) into slides of formatted text.

Each slide is its title and the text of its shapes (text boxes, placeholders,
tables, and shapes inside groups), in the order PowerPoint keeps them. Uses
python-pptx.
"""

import io
from typing import Any

from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE

from server.services.document_compare.diff import plain_format
from server.services.document_compare.limits import MAX_BLOCKS, MAX_SLIDES


def _run(run: Any) -> dict:
    font = run.font
    fmt = plain_format()
    fmt["b"] = bool(font.bold)
    fmt["i"] = bool(font.italic)
    fmt["u"] = bool(font.underline)
    fmt["font"] = font.name
    fmt["size"] = float(font.size.pt) if font.size is not None else None
    try:
        rgb = font.color.rgb if font.color is not None and font.color.type is not None else None
    except (AttributeError, ValueError):  # theme colours have no fixed RGB
        rgb = None
    fmt["color"] = f"#{rgb}" if rgb is not None else None
    return {"text": run.text, "fmt": fmt}


def _paragraph(paragraph: Any, heading: int) -> dict:
    alignment = paragraph.alignment
    return {
        "type": "p",
        "style": "Title" if heading else "Text",
        "heading": heading,
        "align": alignment.name.lower() if alignment is not None else None,
        "list": paragraph.level > 0,
        "runs": [_run(run) for run in paragraph.runs],
    }


def _shapes(shapes: Any, title_id: int | None, blocks: list[dict]) -> None:
    for shape in shapes:
        if len(blocks) >= MAX_BLOCKS:
            return
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            _shapes(shape.shapes, title_id, blocks)
        elif shape.has_text_frame:
            heading = 1 if shape.shape_id == title_id else 0
            blocks += [_paragraph(p, heading) for p in shape.text_frame.paragraphs]
        elif getattr(shape, "has_table", False) and shape.has_table:
            rows = [
                [[_paragraph(p, 0) for p in cell.text_frame.paragraphs] for cell in row.cells]
                for row in shape.table.rows
            ]
            blocks.append({"type": "table", "rows": rows})


def read_pptx(data: bytes) -> dict:
    """The slides, each with its title and blocks of text."""
    presentation = Presentation(io.BytesIO(data))
    slides = []
    all_slides = list(presentation.slides)
    for slide in all_slides[:MAX_SLIDES]:
        title_shape = slide.shapes.title
        title = title_shape.text_frame.text if title_shape is not None else ""
        blocks: list[dict] = []
        _shapes(slide.shapes, title_shape.shape_id if title_shape is not None else None, blocks)
        slides.append({"title": title, "blocks": blocks})
    return {"slides": slides, "truncated": len(all_slides) > MAX_SLIDES}
