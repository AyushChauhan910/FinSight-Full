import hashlib
import logging
import re
from typing import Any

from langchain_text_splitters import RecursiveCharacterTextSplitter
from pydantic import BaseModel

logger = logging.getLogger(__name__)

# A heading such as "Item 1A. Risk Factors". Sections are decided by the title, not the
# number, because 10-K and 10-Q filings number their items differently.
ITEM_HEADING = re.compile(r"^item\s*\d+[a-c]?\s*[.:\-\u2014|]", re.IGNORECASE)
MAX_HEADING_CHARS = 160

BOILERPLATE_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"^table\s+of\s+contents?$", re.IGNORECASE),
    re.compile(r"^signatures?\s*$", re.IGNORECASE),
    re.compile(r"^exhibit\s+index$", re.IGNORECASE),
    re.compile(r"^exhibit\s+\d+", re.IGNORECASE),
    re.compile(r"^pursuant\s+to\s+(?:section|the)", re.IGNORECASE),
    re.compile(r"^date:\s*\w+", re.IGNORECASE),
    re.compile(r"^signature\s+page$", re.IGNORECASE),
]

# only short standalone lines are dropped, never a paragraph that happens to start this way
MAX_BOILERPLATE_CHARS = 80


class ChunkMetadata(BaseModel):
    ticker: str
    form_type: str
    filing_date: str
    section: str
    token_count: int


class DocumentChunk(BaseModel):
    chunk_id: str
    text: str
    metadata: ChunkMetadata


class DocumentProcessor:
    def __init__(
        self,
        chunk_size: int = 1000,
        chunk_overlap: int = 200,
    ):
        self._splitter = RecursiveCharacterTextSplitter(
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
            length_function=len,
            separators=["\n\n", "\n", ". ", " ", ""],
        )

    def _heading_section(self, line: str) -> str | None:
        """Return the section a heading line starts, or None if the line is not a heading."""
        match = ITEM_HEADING.match(line)
        # table-of-contents rows end in a page number
        if not match or len(line) > MAX_HEADING_CHARS or line[-1].isdigit():
            return None
        title = line[match.end():].replace("|", " ").strip().lower()
        if "risk factors" in title:
            return "Risk Factors"
        if "management" in title and "discussion" in title:
            return "MD&A"
        if "financial statements" in title:
            return "Financial Statements"
        if title.startswith("business"):
            return "Business Overview"
        return "General"

    def _split_sections(self, text: str) -> list[tuple[str, str]]:
        sections: list[tuple[str, str]] = []
        name = "General"
        lines: list[str] = []
        for line in text.split("\n"):
            heading = self._heading_section(line)
            if heading and heading != name:
                sections.append((name, "\n".join(lines)))
                name, lines = heading, []
            lines.append(line)
        sections.append((name, "\n".join(lines)))
        return [(n, body) for n, body in sections if body.strip()]

    def _estimate_tokens(self, text: str) -> int:
        return max(1, len(text) // 4)

    def _filter_boilerplate(self, text: str) -> str:
        kept = []
        for line in text.split("\n"):
            stripped = line.strip()
            if len(stripped) <= MAX_BOILERPLATE_CHARS and any(
                pattern.search(stripped) for pattern in BOILERPLATE_PATTERNS
            ):
                continue
            kept.append(stripped)  # blank lines are kept: they mark paragraphs and tables
        return "\n".join(kept)

    def chunk_document(
        self,
        text: str,
        ticker: str,
        form_type: str,
        filing_date: str,
    ) -> list[DocumentChunk]:
        logger.info(
            "Processing document for %s %s (%s), %d chars",
            ticker,
            form_type,
            filing_date,
            len(text),
        )

        cleaned = self._filter_boilerplate(text)

        raw_chunks = [
            (section, chunk_text.strip())
            for section, body in self._split_sections(cleaned)
            for chunk_text in self._splitter.split_text(body)
            if chunk_text.strip()
        ]
        logger.info("Split into %d raw chunks", len(raw_chunks))

        chunks: list[DocumentChunk] = []
        for index, (section, chunk_text) in enumerate(raw_chunks):
            token_count = self._estimate_tokens(chunk_text)
            # same filing and text give the same ID, so ingesting twice adds no duplicates
            key = f"{ticker.upper()}|{form_type}|{filing_date}|{index}|{chunk_text}"

            chunk = DocumentChunk(
                chunk_id=hashlib.sha256(key.encode("utf-8")).hexdigest()[:32],
                text=chunk_text,
                metadata=ChunkMetadata(
                    ticker=ticker.upper(),
                    form_type=form_type,
                    filing_date=filing_date,
                    section=section,
                    token_count=token_count,
                ),
            )
            chunks.append(chunk)

        logger.info(
            "Created %d document chunks for %s %s",
            len(chunks),
            ticker,
            form_type,
        )
        return chunks
