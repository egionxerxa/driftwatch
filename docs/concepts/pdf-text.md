# PDF text

`read_pdf()` in `driftwatch/extract/pdf.py` turns the bytes of a PDF into a list with the text of each page. The list keeps the page order, so a sentence can later be traced back to its page.

A PDF describes where to draw letters, not what the text is. Reading it can go wrong in ways that still return *some* text, and that's the case to guard against.

## What is refused

| Check | Why |
|---|---|
| No `%PDF-` near the start | A block page or error page saved under a `.pdf` address |
| Encrypted | Even with an empty password, the owner chose to restrict the file |
| Damaged | See below |
| A page that shows something but has no text | Usually a scan: a picture of text |
| No text at all | Nothing to extract |
| More than 1% unreadable characters | The fonts don't say which letters their shapes stand for |
| More than 2000 pages | A limit on how long one file can keep us busy |

Each one raises an `ExtractionError` with the reason. There is no partial result.

### Scanned pages

EDPB Statement 3/2026 has three pages, and page 2 is a picture. A plain text extraction returns pages 1 and 3 and an empty string for page 2, which contains a table of which clauses cover which transfer. Nobody would notice that it's missing.

So a page without text is only accepted if it's really blank, meaning its content draws nothing. Looking at the list of images isn't enough, because a PDF can list images that a page never draws.

One scanned page rejects the whole document. That's strict, but a document with a hole in it is worse than a clear error. Reading scans needs OCR, which Driftwatch doesn't have.

### Damaged files

`pypdf` can repair broken files, which may silently lose pages. `strict=True` turns that off. It raises many different exception types for bad files, so `read_pdf()` catches all of them and reports them as one kind of failure.

## Known limits

- A scanned page with a little real text on it, such as a page number, counts as readable.
- Bytes that change in the middle of a file can go unnoticed. In a test with 1,261 damaged copies of real files, every shortened file was rejected, but 15 with changed bytes gave different text without an error. HTTPS protects against this during the download.
- A font can map its shapes to wrong but valid letters. The text then looks fine and is wrong.
- Tables come out as lines of text, without their columns.

## Interview questions

**Why not return the pages that worked?**
Because the caller can't tell a complete document from one with a hole. A missing page is exactly the kind of silent error this project exists to avoid.

**How do you tell a scan from a blank page?**
By what the page draws. A blank page draws nothing. A page that paints an image or shapes but has no text has content we can't read.

**Why pypdf?**
It's pure Python with a permissive license, so it installs anywhere. It read the text of nine real EDPB documents cleanly, apart from one scanned page, and its strict mode refuses damaged files instead of guessing.
