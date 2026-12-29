from app.ingestion.document_processor import DocumentProcessor
from app.ingestion.sec_fetcher import html_to_text

TABLE = """<html><body>
<div style="display:none">hidden xbrl 999999</div>
<div><span>Net </span><span>sales by product:</span></div>
<table>
  <tr><td></td><td><div>2023</div></td><td>Change</td><td>2022</td></tr>
  <tr><td>Widgets</td><td>$</td><td>1,200</td><td>(4)</td><td>%</td><td>$</td><td>1,250</td></tr>
</table>
</body></html>"""


def test_table_rows_stay_on_one_line():
    lines = html_to_text(TABLE).split("\n")
    assert "2023 | Change | 2022" in lines
    assert "Widgets | $1,200 | (4)% | $1,250" in lines


def test_inline_tags_do_not_split_sentences_and_hidden_text_is_removed():
    text = html_to_text(TABLE)
    assert "Net sales by product:" in text
    assert "999999" not in text


def chunk(text):
    return DocumentProcessor(chunk_size=120, chunk_overlap=20).chunk_document(text, "test", "10-K", "2023-01-01")


DOCUMENT = "\n".join([
    "Item 1A. | Risk Factors | 5",  # table-of-contents row
    "Item 1A. Risk Factors",
    *[f"Supply could be disrupted in region number {i}." for i in range(8)],
    "Item 7. Management’s Discussion and Analysis of Financial Condition",
    *[f"Sales in segment number {i} rose during the year." for i in range(8)],
])


def test_section_label_covers_the_whole_section():
    chunks = chunk(DOCUMENT)
    risk = [c for c in chunks if "Supply could" in c.text]
    mdna = [c for c in chunks if "Sales in segment" in c.text]
    assert len(risk) > 1 and {c.metadata.section for c in risk} == {"Risk Factors"}
    assert len(mdna) > 1 and {c.metadata.section for c in mdna} == {"MD&A"}
    assert chunks[0].metadata.section == "General"


def test_chunk_ids_are_the_same_on_a_second_run():
    assert [c.chunk_id for c in chunk(DOCUMENT)] == [c.chunk_id for c in chunk(DOCUMENT)]
    assert len({c.chunk_id for c in chunk(DOCUMENT)}) == len(chunk(DOCUMENT))


def test_boilerplate_line_is_dropped_but_not_the_lines_after_it():
    text = "Table of Contents\nRevenue was 10.\nExpenses were 4.\nPursuant to the agreement described above, the company paid the full amount owed to the supplier in cash."
    cleaned = DocumentProcessor()._filter_boilerplate(text)
    assert "Table of Contents" not in cleaned
    assert "Revenue was 10." in cleaned and "Expenses were 4." in cleaned
    assert "paid the full amount" in cleaned
