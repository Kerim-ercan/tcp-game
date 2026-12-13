"""Build report/report.pdf from report/report.md (a small Markdown subset).

Supported: # and ## headings, paragraphs, "- " bullets, pipe tables, fenced
code blocks, ![alt](image) and **bold** / `code` inline. The marker
@@SAMPLE_LOG@@ is replaced by report/sample_run/A/game.log.

    python tools/build_report.py
"""

from __future__ import annotations

import html
import os
import re
import sys

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import (Image, ListFlowable, ListItem, Paragraph, Preformatted, SimpleDocTemplate, Spacer,
                                Table, TableStyle)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPORT = os.path.join(ROOT, "report")

def _unicode_font() -> tuple:
    """Register a TrueType font with Turkish characters (s-cedilla, g-breve...);
    the built-in Helvetica cannot draw them. Falls back to Helvetica."""
    from reportlab.lib.fonts import addMapping
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    candidates = [
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf"),
        ("/System/Library/Fonts/Supplemental/Arial.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf"),
        ("/Library/Fonts/Arial.ttf", "/Library/Fonts/Arial Bold.ttf"),
    ]
    for regular, bold in candidates:
        if os.path.exists(regular) and os.path.exists(bold):
            pdfmetrics.registerFont(TTFont("ReportSans", regular))
            pdfmetrics.registerFont(TTFont("ReportSans-Bold", bold))
            for b, i, name in ((0, 0, "ReportSans"), (1, 0, "ReportSans-Bold"), (0, 1, "ReportSans"), (1, 1, "ReportSans-Bold")):
                addMapping("ReportSans", b, i, name)
            return "ReportSans", "ReportSans-Bold"
    print("warning: no TrueType font found, Turkish characters may not render", file=sys.stderr)
    return "Helvetica", "Helvetica-Bold"


FONT, FONT_BOLD = _unicode_font()
styles = getSampleStyleSheet()
for _name in ("BodyText", "Title", "Heading2"):
    styles[_name].fontName = FONT_BOLD if _name != "BodyText" else FONT
BODY = ParagraphStyle("body", parent=styles["BodyText"], fontSize=10, leading=13.5, spaceAfter=6)
CELL = ParagraphStyle("cell", parent=BODY, fontSize=8.5, leading=10.5, spaceAfter=0)
H1 = ParagraphStyle("h1", parent=styles["Title"], fontSize=20, spaceAfter=4)
H2 = ParagraphStyle("h2", parent=styles["Heading2"], fontSize=14, spaceBefore=12, spaceAfter=6,
                    textColor=colors.HexColor("#1f3b5c"))
SUB = ParagraphStyle("sub", parent=BODY, alignment=TA_CENTER, textColor=colors.HexColor("#555555"))
CODE = ParagraphStyle("code", parent=styles["Code"], fontSize=7.2, leading=8.6, backColor=colors.HexColor("#f4f4f4"),
                      borderPadding=4, spaceAfter=8)


def inline(text: str) -> str:
    text = html.escape(text, quote=False)
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"`(.+?)`", r'<font face="Courier" size="8.5">\1</font>', text)
    return text


def table(rows, width):
    cells = [[c.strip() for c in r.strip().strip("|").split("|")] for r in rows]
    cells = [r for r in cells if not all(re.fullmatch(r":?-+:?", c) for c in r)]
    data = [[Paragraph(("<b>%s</b>" if i == 0 else "%s") % inline(c), CELL) for c in r] for i, r in enumerate(cells)]
    ncol = len(cells[0])
    lengths = [max(len(r[j]) for r in cells) for j in range(ncol)]
    total = sum(min(l, 90) for l in lengths)
    widths = [width * max(min(l, 90) / total, 0.13) for l in lengths]
    scale = width / sum(widths)
    t = Table(data, colWidths=[w * scale for w in widths], repeatRows=1)
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#dfe7f0")),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#aaaaaa")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4),
    ]))
    return t


def build(md_path: str, pdf_path: str) -> None:
    with open(md_path, encoding="utf-8") as fh:
        text = fh.read()
    log_path = os.path.join(REPORT, "sample_run", "A", "game.log")
    if "@@SAMPLE_LOG@@" in text:
        with open(log_path, encoding="utf-8") as fh:
            text = text.replace("@@SAMPLE_LOG@@", fh.read().rstrip())

    doc = SimpleDocTemplate(pdf_path, pagesize=A4, leftMargin=2 * cm, rightMargin=2 * cm, topMargin=1.8 * cm,
                            bottomMargin=1.8 * cm, title="TCP Game - Project Report")
    width = doc.width
    story = []
    lines = text.splitlines()
    i = 0
    first_para = True
    while i < len(lines):
        line = lines[i]
        if line.startswith("```"):
            j = i + 1
            while not lines[j].startswith("```"):
                j += 1
            story.append(Preformatted("\n".join(lines[i + 1:j]), CODE, maxLineLength=100, newLineChars="      "))
            i = j + 1
        elif line.startswith("# "):
            story.append(Paragraph(inline(line[2:]), H1))
            i += 1
        elif line.startswith("## "):
            story.append(Paragraph(inline(line[3:]), H2))
            i += 1
        elif line.startswith("|"):
            j = i
            while j < len(lines) and lines[j].startswith("|"):
                j += 1
            story += [table(lines[i:j], width), Spacer(1, 8)]
            i = j
        elif line.startswith("- "):
            items = []
            while i < len(lines) and lines[i].startswith("- "):
                items.append(ListItem(Paragraph(inline(lines[i][2:]), BODY), leftIndent=12))
                i += 1
            story.append(ListFlowable(items, bulletType="bullet", start="•", leftIndent=14))
        elif line.startswith("!["):
            path = os.path.join(REPORT, re.search(r"\((.+?)\)", line).group(1))
            img = Image(path)
            ratio = img.imageHeight / img.imageWidth
            w = width * 0.82
            h = w * ratio
            max_h = doc.height * 0.97
            if h > max_h:
                h, w = max_h, max_h / ratio
            img.drawWidth, img.drawHeight = w, h
            story.append(img)
            i += 1
        elif not line.strip():
            i += 1
        else:
            para = [line]
            i += 1
            while i < len(lines) and lines[i].strip() and not re.match(r"(#|\||- |```|!\[)", lines[i]):
                para.append(lines[i])
                i += 1
            style = SUB if first_para else BODY
            story.append(Paragraph(inline(" ".join(para)), style))
            if para[0].startswith("Group members"):
                first_para = False
    doc.build(story, onLaterPages=_page_number, onFirstPage=_page_number)


def _page_number(canvas, doc):
    canvas.saveState()
    canvas.setFont("Helvetica", 8)
    canvas.drawRightString(A4[0] - 2 * cm, 1 * cm, f"TCP Game - page {doc.page}")
    canvas.restoreState()


if __name__ == "__main__":
    md = sys.argv[1] if len(sys.argv) > 1 else os.path.join(REPORT, "report.md")
    out = sys.argv[2] if len(sys.argv) > 2 else os.path.join(REPORT, "report.pdf")
    build(md, out)
    print(out)
