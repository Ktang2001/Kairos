"""How much of a file the comparison reads, so a huge or hostile file can't
tie the server up. Past a limit, the rest is left out and the comparison says
so (``truncated``); the page pictures and "Open" still show everything."""

#: Files bigger than this aren't compared side by side.
MAX_FILE_BYTES = 25 * 1024 * 1024
#: Office files are zip archives: refuse ones that unpack to more than this
#: (a "zip bomb"), or that hold absurdly many parts.
MAX_UNPACKED_BYTES = 300 * 1024 * 1024
MAX_ZIP_ENTRIES = 20_000
#: Paragraphs and tables per document (or per slide).
MAX_BLOCKS = 3_000
#: Spreadsheet area read per sheet, and sheets per workbook.
MAX_ROWS = 2_000
MAX_COLUMNS = 200
MAX_SHEETS = 50
#: Slides per presentation.
MAX_SLIDES = 300
