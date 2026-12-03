"""Printable copies of published patient policy documents."""

from html import escape
from io import BytesIO

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import ListFlowable, ListItem, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


def _policy_styles():
    styles = getSampleStyleSheet()
    styles.add(
        ParagraphStyle(
            name="PolicyCopyBrand",
            parent=styles["Normal"],
            alignment=TA_CENTER,
            textColor=colors.HexColor("#0f5e63"),
            fontName="Helvetica-Bold",
            fontSize=9,
            leading=12,
            spaceAfter=6,
        )
    )
    styles.add(
        ParagraphStyle(
            name="PolicyCopyTitle",
            parent=styles["Title"],
            alignment=TA_CENTER,
            textColor=colors.HexColor("#13324a"),
            fontSize=20,
            leading=25,
            spaceAfter=10,
        )
    )
    styles.add(
        ParagraphStyle(
            name="PolicyCopySummary",
            parent=styles["BodyText"],
            alignment=TA_CENTER,
            textColor=colors.HexColor("#52636f"),
            fontSize=10,
            leading=15,
            spaceAfter=16,
        )
    )
    styles.add(
        ParagraphStyle(
            name="PolicyCopyMeta",
            parent=styles["BodyText"],
            fontSize=8,
            leading=12,
        )
    )
    styles.add(
        ParagraphStyle(
            name="PolicyCopyBody",
            parent=styles["BodyText"],
            fontSize=9.5,
            leading=14,
            spaceAfter=7,
        )
    )
    styles.add(
        ParagraphStyle(
            name="PolicyCopyHeading",
            parent=styles["Heading2"],
            textColor=colors.HexColor("#13324a"),
            fontSize=12,
            leading=16,
            spaceBefore=11,
            spaceAfter=5,
            keepWithNext=True,
        )
    )
    return styles


def _policy_body_flowables(body, styles):
    flowables = []
    paragraph_lines = []
    bullet_items = []

    def flush_paragraph():
        if paragraph_lines:
            flowables.append(Paragraph(" ".join(paragraph_lines), styles["PolicyCopyBody"]))
            paragraph_lines.clear()

    def flush_bullets():
        if bullet_items:
            items = [ListItem(Paragraph(item, styles["PolicyCopyBody"])) for item in bullet_items]
            flowables.append(
                ListFlowable(
                    items,
                    bulletType="bullet",
                    bulletFontName="Helvetica",
                    bulletFontSize=8,
                    leftIndent=18,
                    spaceAfter=7,
                )
            )
            bullet_items.clear()

    for raw_line in (body or "").splitlines():
        line = raw_line.strip()
        if not line:
            flush_paragraph()
            flush_bullets()
        elif line.startswith("## "):
            flush_paragraph()
            flush_bullets()
            flowables.append(Paragraph(escape(line[3:]), styles["PolicyCopyHeading"]))
        elif line.startswith("- "):
            flush_paragraph()
            bullet_items.append(escape(line[2:]))
        else:
            flush_bullets()
            paragraph_lines.append(escape(line))

    flush_paragraph()
    flush_bullets()
    return flowables


def _draw_footer(canvas, document):
    canvas.saveState()
    canvas.setStrokeColor(colors.HexColor("#dbe3e6"))
    canvas.line(0.75 * inch, 0.58 * inch, letter[0] - 0.75 * inch, 0.58 * inch)
    canvas.setFillColor(colors.HexColor("#5b6b76"))
    canvas.setFont("Helvetica", 8)
    canvas.drawString(0.75 * inch, 0.38 * inch, "Alderwick Family Health | Patient resource")
    canvas.drawRightString(letter[0] - 0.75 * inch, 0.38 * inch, f"Page {document.page}")
    canvas.restoreState()


def build_patient_policy_pdf(document):
    buffer = BytesIO()
    pdf = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        rightMargin=0.75 * inch,
        leftMargin=0.75 * inch,
        topMargin=0.65 * inch,
        bottomMargin=0.8 * inch,
        title=document.title,
        author="Alderwick Family Health",
    )
    styles = _policy_styles()
    metadata = Table(
        [[
            Paragraph(f"<b>Category</b><br/>{escape(document.get_category_display())}", styles["PolicyCopyMeta"]),
            Paragraph(
                f"<b>Effective date</b><br/>{document.effective_date.strftime('%B')} "
                f"{document.effective_date.day}, {document.effective_date.year}",
                styles["PolicyCopyMeta"],
            ),
        ]],
        colWidths=[3.5 * inch, 3.5 * inch],
        hAlign="LEFT",
    )
    metadata.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f2f7f7")),
                ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#dbe3e6")),
                ("INNERGRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#dbe3e6")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 10),
                ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                ("TOPPADDING", (0, 0), (-1, -1), 8),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
            ]
        )
    )
    story = [
        Paragraph("ALDERWICK FAMILY HEALTH", styles["PolicyCopyBrand"]),
        Paragraph(escape(document.title), styles["PolicyCopyTitle"]),
        Paragraph(escape(document.summary), styles["PolicyCopySummary"]),
        metadata,
        Spacer(1, 0.18 * inch),
        *_policy_body_flowables(document.body, styles),
    ]
    pdf.build(story, onFirstPage=_draw_footer, onLaterPages=_draw_footer)
    return buffer.getvalue()
