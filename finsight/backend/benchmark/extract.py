"""Turn the filing PDF into benchmark/filing.txt (needs poppler's pdftotext).

    python -m benchmark.extract path/to/aapl-20230930.pdf

The PDF is a browser print of the SEC page, so each page carries a date line and a
URL line that are not part of the filing. Both are removed: the URL contains the
CIK number, which would otherwise hand a model one of the answers.
"""
import re
import subprocess
import sys
from pathlib import Path

PRINT_HEADER = re.compile(r"^\s*\d{2}/\d{2}/\d{4}, \d{2}:\d{2}\s+aapl-20230930\s*$")
PRINT_FOOTER = re.compile(r"^\s*https://www\.sec\.gov/\S+\s+\d+/\d+\s*$")


def clean(layout_text: str) -> str:
    """One line per table row with cells separated by " | ", as html_to_text does."""
    lines = []
    for line in layout_text.replace("\f", "\n").split("\n"):
        if PRINT_HEADER.match(line) or PRINT_FOOTER.match(line):
            continue
        cells = []
        prefix = ""
        # two or more spaces mark a column gap
        for value in re.split(r"\s{2,}", line.strip()):
            # a "$" one space after a figure belongs to the next column
            trailing_dollar = re.search(r"(?<=[\d%)\u2014]) \$$", value)
            if trailing_dollar:
                value = value[: trailing_dollar.start()]
            if value in ("$", "("):
                prefix += value
            elif value in ("%", ")", ")%") and cells:
                cells[-1] += value
            elif value:
                cells.append(prefix + re.sub(r"^\$ ", "$", value))
                prefix = ""
            if trailing_dollar:
                prefix += "$"
        lines.append(" | ".join(cells))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip() + "\n"


def main(pdf: str):
    layout = subprocess.run(
        ["pdftotext", "-layout", "-enc", "UTF-8", pdf, "-"], check=True, capture_output=True, text=True
    ).stdout
    out = Path(__file__).parent / "filing.txt"
    out.write_text(clean(layout), encoding="utf-8")
    print(f"wrote {out}")


if __name__ == "__main__":
    main(sys.argv[1])
