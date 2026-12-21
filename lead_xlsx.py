"""turn a lead-list CSV into an Excel file that reads without resizing anything.

    python -m lead_xlsx data/exports/leads-....csv [more.csv ...]

Writes the .xlsx next to each CSV: fitted column widths, wrapped long text,
a frozen header row and business name, filters, and short clickable links
instead of long Maps and National Bank URLs. Columns that are empty in every
row are left out, except Status and Notes, which the user fills in while
calling; read_history() carries those over to the next list.
"""
from __future__ import annotations

import argparse
import csv
import math
import re
from pathlib import Path
from urllib.parse import urlparse

from openpyxl import Workbook, load_workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill

# CSV column -> (header, width, wrap). Order here is the order in Excel.
COLUMNS = {
    "score": ("Score", 7, False),
    "tier": ("Priority", 12, False),
    "name": ("Business", 34, True),
    "phone": ("Phone", 15, False),
    "status": ("Status", 16, True),
    "notes": ("Notes", 30, True),
    "pitch": ("Opening line", 45, True),
    "category": ("Type", 22, True),
    "area": ("Town", 16, True),
    "why": ("Why it scored", 50, True),
    "website": ("Website", 26, False),
    "email": ("Email", 28, True),
    "owner": ("Owner", 20, True),
    "btw": ("Company no.", 14, False),
    "legal_form": ("Legal form", 14, True),
    "started": ("Started", 11, False),
    "places_at_address": ("Places at address", 10, False),
    "register": ("Register", 10, False),
    "google_maps": ("Maps", 9, False),
}
LINKS = {"google_maps": "Open", "register": "View"}
ALWAYS = {"status", "notes"}  # empty on a new list: the user types in them while calling
TIER_FILL = {"1": "C6EFCE", "2": "FFF2CC"}  # light green, light yellow
LINE = 15  # points per text line in Calibri 11


def _site_label(url: str) -> str:
    p = urlparse(url if "://" in url else f"https://{url}")
    label = (p.netloc.removeprefix("www.") + p.path.rstrip("/")) or url
    return label if len(label) <= 32 else label[:31] + "…"


def _lines(text: str, width: int) -> int:
    # About 1.1 characters of ordinary text fit per unit of column width.
    return max(1, math.ceil(len(text) / (width * 1.1)))


def to_xlsx(src: Path, out: Path | None = None) -> Path:
    out = out or src.with_suffix(".xlsx")
    with src.open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh, delimiter=";"))
    keys = [k for k in COLUMNS if rows and k in rows[0] and (k in ALWAYS or any(r[k] for r in rows))]

    wb = Workbook()
    ws = wb.active
    ws.title = "Leads"
    ws.append([COLUMNS[k][0] for k in keys])
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="305496")
        cell.alignment = Alignment(wrap_text=True, vertical="center")
    ws.row_dimensions[1].height = 2 * LINE

    for i, row in enumerate(rows, start=2):
        lines = 1
        for j, key in enumerate(keys, start=1):
            value, (_, width, wrap) = ILLEGAL_CHARACTERS_RE.sub("", row[key]), COLUMNS[key]
            link = re.match(r"https?://", value, re.I)  # nothing else gets clickable: file:// runs or leaks
            cell = ws.cell(i, j)
            if key in ("score", "places_at_address") and value.isdigit():
                cell.value = int(value)
            elif link and key in LINKS:
                cell.value, cell.hyperlink, cell.style = LINKS[key], value, "Hyperlink"
            elif link and key == "website":
                cell.value, cell.hyperlink, cell.style = _site_label(value), value, "Hyperlink"
            else:
                # Always text: a phone keeps its leading 0, and a name like "=1+1" is no formula.
                cell.value = value
                cell.data_type = "s"
            cell.alignment = Alignment(wrap_text=wrap, vertical="top")
            if wrap:
                lines = max(lines, _lines(value, width))
        fill = TIER_FILL.get(row.get("tier", "")[:1])
        if fill and "tier" in keys:
            ws.cell(i, keys.index("tier") + 1).fill = PatternFill("solid", fgColor=fill)
        ws.row_dimensions[i].height = lines * LINE

    for j, key in enumerate(keys, start=1):
        ws.column_dimensions[ws.cell(1, j).column_letter].width = COLUMNS[key][1]
    # Header row plus Score, Priority and Business stay in view while scrolling.
    ws.freeze_panes = ws.cell(2, keys.index("name") + 2 if "name" in keys else 1)
    ws.auto_filter.ref = ws.dimensions
    wb.save(out)
    return out


def read_history(folder: Path) -> dict[str, tuple[str, str]]:
    """What the user typed under Status and Notes in the lists in this folder.

    Keyed by phone number and by Maps link, newest file last so it wins.
    """
    from company_info import phone_key

    worked: dict[str, tuple[str, str]] = {}
    for path in sorted(folder.glob("*.xlsx"), key=lambda f: f.stat().st_mtime):
        if path.name.startswith("~$"):  # Excel's own lock file
            continue
        try:
            ws = load_workbook(path).active
        except Exception as e:  # one unreadable file must not stop the build
            print(f"  could not read {path.name} for earlier statuses: {e}")
            continue
        col = {cell.value: i for i, cell in enumerate(ws[1])}
        if "Status" not in col:
            continue
        for row in ws.iter_rows(min_row=2):
            status = str(row[col["Status"]].value or "").strip()
            notes = str(row[col["Notes"]].value or "").strip() if "Notes" in col else ""
            if not (status or notes):
                continue
            link = row[col["Maps"]].hyperlink if "Maps" in col else None
            phone = phone_key(str(row[col["Phone"]].value or "")) if "Phone" in col else ""
            for key in (phone, link.target if link else ""):
                if key:
                    worked[key] = (status, notes)
    return worked


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("csv", type=Path, nargs="+")
    for src in p.parse_args().csv:
        print(f"{src} -> {to_xlsx(src)}")


if __name__ == "__main__":
    main()
