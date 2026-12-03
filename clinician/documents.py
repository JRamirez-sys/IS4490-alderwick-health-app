"""Clinician-reviewed document drafts and printable templates."""

from html import escape
from io import BytesIO

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from aiops.models import AIOperation
from clinic import gemini

MAX_ABSENCE_DRAFT_LENGTH = 1_600


def generate_absence_note_draft(actor_role):
    draft = gemini.generate_text(
        "Write a brief, reusable work-or-school absence note paragraph for a clinician to review. "
        "Refer generically to the patient and the dates entered separately on the form.",
        system_instruction=(
            "Draft only neutral administrative wording for a work-or-school absence note. Do not include "
            "or invent a patient name, date, diagnosis, symptom, treatment, examination, appointment, care "
            "relationship, reason for absence, return date, or legal certification. Do not claim that a "
            "patient was seen, evaluated, or treated. Do not give medical advice. Return one or two short "
            "sentences of plain text, with no title, signature, placeholders, or markdown."
        ),
        max_output_tokens=180,
        temperature=0,
        operation=AIOperation.Operation.CLINICIAN_DOCUMENT_DRAFT,
        actor_role=actor_role,
        input_count=1,
    ).strip()
    if not draft or len(draft) > MAX_ABSENCE_DRAFT_LENGTH:
        raise gemini.GeminiError("Gemini returned an incomplete absence note draft.")
    return draft


def _document_styles():
    styles = getSampleStyleSheet()
    styles.add(
        ParagraphStyle(
            name="AlderwickDocumentTitle",
            parent=styles["Title"],
            alignment=TA_CENTER,
            textColor=colors.HexColor("#13324a"),
            fontSize=20,
            leading=25,
            spaceAfter=8,
        )
    )
    styles.add(
        ParagraphStyle(
            name="AlderwickDocumentBrand",
            parent=styles["Normal"],
            alignment=TA_CENTER,
            textColor=colors.HexColor("#0f5e63"),
            fontSize=10,
            fontName="Helvetica-Bold",
            spaceAfter=18,
        )
    )
    styles.add(
        ParagraphStyle(
            name="AlderwickDocumentLabel",
            parent=styles["BodyText"],
            textColor=colors.HexColor("#5b6b76"),
            fontName="Helvetica-Bold",
            fontSize=9,
            leading=13,
        )
    )
    styles.add(
        ParagraphStyle(
            name="AlderwickDocumentDisclaimer",
            parent=styles["BodyText"],
            textColor=colors.HexColor("#5b6b76"),
            fontSize=8,
            leading=11,
            spaceBefore=18,
        )
    )
    styles.add(
        ParagraphStyle(
            name="AlderwickDocumentWarning",
            parent=styles["BodyText"],
            textColor=colors.HexColor("#9a6200"),
            fontName="Helvetica-Bold",
            fontSize=9,
            leading=13,
            spaceAfter=12,
        )
    )
    return styles


def _paragraph(value, style):
    return Paragraph(escape(str(value)).replace("\n", "<br/>"), style)


def _details_table(rows, styles):
    table = Table(
        [
            [_paragraph(label, styles["AlderwickDocumentLabel"]), _paragraph(value, styles["BodyText"])]
            for label, value in rows
        ],
        colWidths=[1.65 * inch, 4.9 * inch],
        hAlign="LEFT",
    )
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f5f8f8")),
                ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#dbe3e6")),
                ("INNERGRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#dbe3e6")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 10),
                ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                ("TOPPADDING", (0, 0), (-1, -1), 9),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
            ]
        )
    )
    return table


def _date_label(value):
    return f"{value.strftime('%B')} {value.day}, {value.year}"


def _build_pdf(title, provider_name, story):
    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        rightMargin=0.75 * inch,
        leftMargin=0.75 * inch,
        topMargin=0.7 * inch,
        bottomMargin=0.7 * inch,
        title=title,
        author="Alderwick Family Health",
    )
    styles = _document_styles()
    document.build(
        [
            _paragraph("ALDERWICK FAMILY HEALTH", styles["AlderwickDocumentBrand"]),
            _paragraph(title, styles["AlderwickDocumentTitle"]),
            *story(styles),
            Spacer(1, 0.24 * inch),
            _paragraph(f"Clinician: {provider_name}", styles["BodyText"]),
        ]
    )
    return buffer.getvalue()


def build_absence_note_pdf(*, patient_name, absence_start, absence_end, return_date, draft_text, provider_name):
    def story(styles):
        rows = [
            ("Patient", patient_name),
            ("Dates to excuse", f"{_date_label(absence_start)} through {_date_label(absence_end)}"),
        ]
        if return_date:
            rows.append(("Expected return date", _date_label(return_date)))
        return [
            _paragraph("DRAFT - CLINICIAN REVIEW REQUIRED", styles["AlderwickDocumentWarning"]),
            _details_table(rows, styles),
            Spacer(1, 0.28 * inch),
            _paragraph(draft_text, styles["BodyText"]),
            Spacer(1, 0.45 * inch),
            _paragraph("Clinician signature: ____________________________________", styles["BodyText"]),
            _paragraph(
                "AI-assisted administrative draft. Verify all details and approve before issuing to a patient.",
                styles["AlderwickDocumentDisclaimer"],
            ),
        ]

    return _build_pdf("Work or School Absence Note", provider_name, story)


def build_medication_template_pdf(*, form_data, provider_name):
    def story(styles):
        rows = [
            ("Patient", form_data["patient_name"]),
            ("Date", _date_label(form_data["date"])),
            ("Medication", form_data["medication"]),
            ("Strength", form_data["strength"]),
            ("Directions", form_data["directions"]),
            ("Quantity", form_data["quantity"]),
            ("Refills", form_data["refills"]),
            ("Pharmacy", form_data["pharmacy"] or "Not specified"),
        ]
        return [
            _paragraph("SAMPLE TEMPLATE - NOT VALID FOR DISPENSING", styles["AlderwickDocumentWarning"]),
            _details_table(rows, styles),
            Spacer(1, 0.45 * inch),
            _paragraph("Prescriber signature: ____________________________________", styles["BodyText"]),
            _paragraph(
                "Fictional practice template. The prescriber must independently verify every order detail, "
                "complete applicable requirements, and sign before use. Not for controlled substances.",
                styles["AlderwickDocumentDisclaimer"],
            ),
        ]

    return _build_pdf("Medication Order Template", provider_name, story)
