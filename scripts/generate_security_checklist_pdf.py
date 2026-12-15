#!/usr/bin/env python3
"""
Generate the Security Assessment Checklist PDF for Horizon Services.
Lead magnet document for horizonsvc.com exit-intent popup.
"""

import os
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY
from reportlab.platypus import (
    Paragraph, Spacer, Table, TableStyle,
    PageBreak, HRFlowable,
)
from reportlab.platypus.doctemplate import PageTemplate, BaseDocTemplate, Frame, NextPageTemplate
from reportlab.lib.colors import HexColor

# ── Brand Colors ──────────────────────────────────────────────────────────────
NAVY = HexColor("#1B2A4A")
DARK_BLUE = HexColor("#223A5E")
MID_BLUE = HexColor("#2E5090")
LIGHT_BLUE = HexColor("#E8EEF6")
AMBER = HexColor("#D4913A")
DARK_AMBER = HexColor("#B8792E")
LIGHT_AMBER = HexColor("#FFF5E6")
DARK_GRAY = HexColor("#333333")
MID_GRAY = HexColor("#666666")
LIGHT_GRAY = HexColor("#F5F5F5")
BORDER_GRAY = HexColor("#CCCCCC")
WHITE = colors.white
BLACK = colors.black
SCORE_GREEN = HexColor("#2D7D46")
SCORE_YELLOW = HexColor("#C4960C")
SCORE_RED = HexColor("#C0392B")

OUTPUT_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "web", "public", "security-assessment-checklist.pdf",
)

CHECKBOX = "\u2610"  # ☐
CHECK = "\u2611"     # ☑


# ── Styles ────────────────────────────────────────────────────────────────────
def build_styles():
    styles = getSampleStyleSheet()

    styles.add(ParagraphStyle(
        "CoverTitle",
        parent=styles["Title"],
        fontName="Helvetica-Bold",
        fontSize=36,
        leading=42,
        textColor=NAVY,
        alignment=TA_CENTER,
        spaceAfter=6,
    ))
    styles.add(ParagraphStyle(
        "CoverSubtitle",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=16,
        leading=22,
        textColor=MID_BLUE,
        alignment=TA_CENTER,
        spaceAfter=4,
    ))
    styles.add(ParagraphStyle(
        "CoverTagline",
        parent=styles["Normal"],
        fontName="Helvetica-Oblique",
        fontSize=12,
        leading=16,
        textColor=MID_GRAY,
        alignment=TA_CENTER,
        spaceAfter=12,
    ))
    styles.add(ParagraphStyle(
        "SectionTitle",
        parent=styles["Heading1"],
        fontName="Helvetica-Bold",
        fontSize=20,
        leading=26,
        textColor=NAVY,
        spaceBefore=16,
        spaceAfter=10,
        borderPadding=(0, 0, 4, 0),
    ))
    styles.add(ParagraphStyle(
        "SubsectionTitle",
        parent=styles["Heading2"],
        fontName="Helvetica-Bold",
        fontSize=14,
        leading=18,
        textColor=DARK_BLUE,
        spaceBefore=14,
        spaceAfter=6,
    ))
    styles.add(ParagraphStyle(
        "BodyText2",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=10,
        leading=14,
        textColor=DARK_GRAY,
        alignment=TA_JUSTIFY,
        spaceAfter=6,
    ))
    styles.add(ParagraphStyle(
        "BodyBold",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=10,
        leading=14,
        textColor=DARK_GRAY,
        spaceAfter=4,
    ))
    styles.add(ParagraphStyle(
        "CheckItem",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=10,
        leading=15,
        textColor=DARK_GRAY,
        leftIndent=6,
        spaceAfter=2,
    ))
    styles.add(ParagraphStyle(
        "CheckItemBold",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=10,
        leading=15,
        textColor=DARK_GRAY,
        leftIndent=6,
        spaceAfter=2,
    ))
    styles.add(ParagraphStyle(
        "SmallGray",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=8,
        leading=10,
        textColor=MID_GRAY,
    ))
    styles.add(ParagraphStyle(
        "TipText",
        parent=styles["Normal"],
        fontName="Helvetica-Oblique",
        fontSize=9,
        leading=13,
        textColor=DARK_BLUE,
        leftIndent=12,
        spaceAfter=6,
    ))
    styles.add(ParagraphStyle(
        "FooterStyle",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=7,
        leading=9,
        textColor=MID_GRAY,
        alignment=TA_CENTER,
    ))
    styles.add(ParagraphStyle(
        "TableHeader",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=9,
        leading=12,
        textColor=WHITE,
        alignment=TA_CENTER,
    ))
    styles.add(ParagraphStyle(
        "TableCell",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9,
        leading=12,
        textColor=DARK_GRAY,
    ))
    styles.add(ParagraphStyle(
        "TableCellCenter",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9,
        leading=12,
        textColor=DARK_GRAY,
        alignment=TA_CENTER,
    ))
    styles.add(ParagraphStyle(
        "ScoreLabel",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=10,
        leading=13,
        textColor=NAVY,
        alignment=TA_CENTER,
    ))
    styles.add(ParagraphStyle(
        "CTAText",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=11,
        leading=15,
        textColor=DARK_GRAY,
        alignment=TA_CENTER,
        spaceAfter=4,
    ))
    styles.add(ParagraphStyle(
        "CTABold",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=12,
        leading=16,
        textColor=NAVY,
        alignment=TA_CENTER,
        spaceAfter=4,
    ))

    return styles


# ── Header / Footer ──────────────────────────────────────────────────────────
class ChecklistDocTemplate(BaseDocTemplate):
    def __init__(self, filename, **kwargs):
        super().__init__(filename, **kwargs)
        frame = Frame(
            0.75 * inch, 0.75 * inch,
            self.pagesize[0] - 1.5 * inch,
            self.pagesize[1] - 1.5 * inch,
            id="main",
        )
        self.addPageTemplates([
            PageTemplate(id="cover", frames=[frame], onPage=self._cover_page),
            PageTemplate(id="content", frames=[frame], onPage=self._content_page),
        ])
        self._current_section = ""

    def _cover_page(self, canvas_obj, doc):
        canvas_obj.saveState()
        w, h = doc.pagesize
        # Top accent bar
        canvas_obj.setFillColor(NAVY)
        canvas_obj.rect(0, h - 8, w, 8, fill=1, stroke=0)
        # Bottom accent bar
        canvas_obj.setFillColor(AMBER)
        canvas_obj.rect(0, 0, w, 5, fill=1, stroke=0)

        # ── Draw Sentinel logo (shield + eye) ──
        # Centered at top of page
        cx = w / 2
        cy = h - 2.0 * inch
        scale = 1.6  # scale factor for the logo

        # Shield outline
        canvas_obj.setStrokeColor(AMBER)
        canvas_obj.setLineWidth(1.5 * scale)
        canvas_obj.setFillColor(NAVY)
        p = canvas_obj.beginPath()
        # Shield shape: top point, curves down to bottom point
        sw = 22 * scale  # shield half-width
        sh = 30 * scale  # shield height
        p.moveTo(cx, cy + sh * 0.45)  # top center
        p.lineTo(cx - sw, cy + sh * 0.2)  # top-left
        p.lineTo(cx - sw, cy - sh * 0.05)  # mid-left
        # Curve to bottom
        p.curveTo(cx - sw, cy - sh * 0.35, cx - sw * 0.4, cy - sh * 0.48, cx, cy - sh * 0.55)
        p.curveTo(cx + sw * 0.4, cy - sh * 0.48, cx + sw, cy - sh * 0.35, cx + sw, cy - sh * 0.05)
        p.lineTo(cx + sw, cy + sh * 0.2)  # mid-right
        p.close()
        canvas_obj.drawPath(p, fill=1, stroke=1)

        # Horizontal line across shield
        canvas_obj.setStrokeColor(AMBER)
        canvas_obj.setLineWidth(0.8 * scale)
        canvas_obj.setLineCap(1)  # round cap
        line_y = cy - sh * 0.05
        canvas_obj.line(cx - sw * 0.65, line_y, cx + sw * 0.65, line_y)

        # Eye - outer ellipse
        canvas_obj.setStrokeColor(AMBER)
        canvas_obj.setLineWidth(1.2 * scale)
        canvas_obj.setFillColor(NAVY)
        eye_y = cy + sh * 0.05
        canvas_obj.ellipse(
            cx - 10 * scale, eye_y - 6 * scale,
            cx + 10 * scale, eye_y + 6 * scale,
            fill=0, stroke=1
        )

        # Eye - iris (filled circle)
        canvas_obj.setFillColor(AMBER)
        canvas_obj.circle(cx, eye_y, 3.2 * scale, fill=1, stroke=0)

        # Eye - pupil highlight
        canvas_obj.setFillColor(HexColor("#FFE0A0"))
        canvas_obj.circle(cx - 0.8 * scale, eye_y + 0.8 * scale, 0.9 * scale, fill=1, stroke=0)

        # Small dot above shield (beacon)
        canvas_obj.setFillColor(AMBER)
        canvas_obj.circle(cx, cy + sh * 0.55, 1.5 * scale, fill=1, stroke=0)

        canvas_obj.restoreState()

    def _content_page(self, canvas_obj, doc):
        canvas_obj.saveState()
        w, h = doc.pagesize
        # Header line
        canvas_obj.setStrokeColor(NAVY)
        canvas_obj.setLineWidth(1.5)
        canvas_obj.line(0.75 * inch, h - 0.55 * inch, w - 0.75 * inch, h - 0.55 * inch)
        # Header text
        canvas_obj.setFont("Helvetica", 7)
        canvas_obj.setFillColor(MID_GRAY)
        canvas_obj.drawString(0.75 * inch, h - 0.48 * inch, "Security Assessment Checklist")
        canvas_obj.drawRightString(w - 0.75 * inch, h - 0.48 * inch, "Horizon Services  |  horizonsvc.com")
        # Footer line
        canvas_obj.setStrokeColor(BORDER_GRAY)
        canvas_obj.setLineWidth(0.5)
        canvas_obj.line(0.75 * inch, 0.6 * inch, w - 0.75 * inch, 0.6 * inch)
        # Footer
        canvas_obj.setFont("Helvetica", 7)
        canvas_obj.setFillColor(MID_GRAY)
        canvas_obj.drawString(
            0.75 * inch, 0.42 * inch,
            "\u00a9 2026 Horizon Services. All rights reserved."
        )
        canvas_obj.drawRightString(
            w - 0.75 * inch, 0.42 * inch,
            f"Page {doc.page}"
        )
        # Bottom accent
        canvas_obj.setFillColor(AMBER)
        canvas_obj.rect(0, 0, w, 3, fill=1, stroke=0)
        canvas_obj.restoreState()


# ── Helpers ───────────────────────────────────────────────────────────────────
def section_heading(title, styles):
    """Section heading with amber left accent bar."""
    return [
        HRFlowable(width="100%", thickness=1, color=BORDER_GRAY, spaceAfter=4),
        Paragraph(f'<font color="{AMBER.hexval()}">\u2759</font>  {title}', styles["SectionTitle"]),
    ]


def subsection(title, styles):
    return Paragraph(title, styles["SubsectionTitle"])


def body(text, styles):
    return Paragraph(text, styles["BodyText2"])


def bold_body(text, styles):
    return Paragraph(text, styles["BodyBold"])


def tip(text, styles):
    return Paragraph(f'\u25b8 <i>{text}</i>', styles["TipText"])


def spacer(h=6):
    return Spacer(1, h)


def checkbox_item(text, styles, bold=False):
    style = styles["CheckItemBold"] if bold else styles["CheckItem"]
    return Paragraph(f"{CHECKBOX}  {text}", style)


def checklist_block(items, styles, bold_first=False):
    """A list of checkbox items."""
    elements = []
    for i, item in enumerate(items):
        elements.append(checkbox_item(item, styles, bold=(bold_first and i == 0)))
    return elements


def scoring_rubric_table(styles):
    """1-5 scoring rubric explanation."""
    data = [
        [Paragraph("<b>Score</b>", styles["TableHeader"]),
         Paragraph("<b>Rating</b>", styles["TableHeader"]),
         Paragraph("<b>Description</b>", styles["TableHeader"])],
        ["1", "Critical", "No measures in place; immediate action required"],
        ["2", "Poor", "Minimal measures; significant gaps exist"],
        ["3", "Adequate", "Basic measures in place; room for improvement"],
        ["4", "Good", "Strong measures; minor improvements possible"],
        ["5", "Excellent", "Best-in-class; meets or exceeds industry standards"],
    ]
    t = Table(data, colWidths=[0.6 * inch, 1.0 * inch, 4.9 * inch])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), NAVY),
        ("TEXTCOLOR", (0, 0), (-1, 0), WHITE),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, 0), 9),
        ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
        ("FONTSIZE", (0, 1), (-1, -1), 9),
        ("TEXTCOLOR", (0, 1), (-1, -1), DARK_GRAY),
        ("ALIGN", (0, 0), (1, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("GRID", (0, 0), (-1, -1), 0.5, BORDER_GRAY),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [WHITE, LIGHT_GRAY]),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]))
    return t


def score_row_table(items, styles):
    """Table with item name and 1-5 score boxes."""
    header = [
        Paragraph("<b>Item</b>", styles["TableHeader"]),
        Paragraph("<b>1</b>", styles["TableHeader"]),
        Paragraph("<b>2</b>", styles["TableHeader"]),
        Paragraph("<b>3</b>", styles["TableHeader"]),
        Paragraph("<b>4</b>", styles["TableHeader"]),
        Paragraph("<b>5</b>", styles["TableHeader"]),
        Paragraph("<b>Notes</b>", styles["TableHeader"]),
    ]
    data = [header]
    for item in items:
        data.append([
            Paragraph(item, styles["TableCell"]),
            Paragraph(CHECKBOX, styles["TableCellCenter"]),
            Paragraph(CHECKBOX, styles["TableCellCenter"]),
            Paragraph(CHECKBOX, styles["TableCellCenter"]),
            Paragraph(CHECKBOX, styles["TableCellCenter"]),
            Paragraph(CHECKBOX, styles["TableCellCenter"]),
            "",
        ])
    t = Table(data, colWidths=[2.6 * inch, 0.4 * inch, 0.4 * inch, 0.4 * inch, 0.4 * inch, 0.4 * inch, 2.0 * inch])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), NAVY),
        ("TEXTCOLOR", (0, 0), (-1, 0), WHITE),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, 0), 9),
        ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
        ("FONTSIZE", (0, 1), (-1, -1), 9),
        ("ALIGN", (1, 0), (5, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("GRID", (0, 0), (-1, -1), 0.5, BORDER_GRAY),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [WHITE, LIGHT_GRAY]),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
    ]))
    return t


def amber_divider():
    return HRFlowable(width="30%", thickness=2, color=AMBER, spaceAfter=8, spaceBefore=8)


def info_box(text, styles):
    """Lightly shaded info/tip box."""
    data = [[Paragraph(f'\u2139  {text}', styles["TipText"])]]
    t = Table(data, colWidths=[6.5 * inch])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), LIGHT_BLUE),
        ("BORDER", (0, 0), (-1, -1), 1, MID_BLUE),
        ("TOPPADDING", (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
        ("LEFTPADDING", (0, 0), (-1, -1), 10),
        ("RIGHTPADDING", (0, 0), (-1, -1), 10),
        ("ROUNDEDCORNERS", [4, 4, 4, 4]),
    ]))
    return t


# ── Document Content ──────────────────────────────────────────────────────────
def build_cover(styles):
    elements = []
    # Space for the logo drawn by _cover_page canvas
    elements.append(Spacer(1, 2.5 * inch))

    elements.append(Paragraph("S E N T I N E L", ParagraphStyle(
        "CoverBrand", parent=styles["Normal"],
        fontName="Helvetica-Bold", fontSize=22, leading=26,
        textColor=NAVY, alignment=TA_CENTER, spaceAfter=2,
    )))
    elements.append(Paragraph("B Y   H O R I Z O N", ParagraphStyle(
        "CoverCompany", parent=styles["Normal"],
        fontName="Helvetica", fontSize=10, leading=14,
        textColor=AMBER, alignment=TA_CENTER, spaceAfter=16,
    )))

    # Top rule
    elements.append(HRFlowable(width="40%", thickness=2, color=AMBER, spaceAfter=16))

    elements.append(Paragraph("Security Assessment", styles["CoverTitle"]))
    elements.append(Paragraph("Checklist", styles["CoverTitle"]))
    elements.append(Spacer(1, 8))
    elements.append(Paragraph(
        "A Comprehensive Guide for Evaluating Your Business Security",
        styles["CoverSubtitle"]
    ))
    elements.append(Spacer(1, 18))
    elements.append(HRFlowable(width="40%", thickness=2, color=AMBER, spaceAfter=18))
    elements.append(Spacer(1, 6))
    elements.append(Paragraph(
        "Identify vulnerabilities. Prioritize improvements. Protect what matters.",
        styles["CoverTagline"]
    ))
    elements.append(Spacer(1, 0.85 * inch))

    # Bottom info block (white header text on NAVY background)
    contact_data = [
        [Paragraph("<b>Prepared by</b>", styles["TableHeader"]),
         Paragraph("<b>Contact</b>", styles["TableHeader"]),
         Paragraph("<b>Online</b>", styles["TableHeader"])],
        [Paragraph("Horizon Services\nGreenville / Spartanburg, SC", styles["TableCellCenter"]),
         Paragraph("1-866-218-1218\nsupport@horizonsvc.com", styles["TableCellCenter"]),
         Paragraph("horizonsvc.com", styles["TableCellCenter"])],
    ]
    ct = Table(contact_data, colWidths=[2.2 * inch, 2.2 * inch, 2.2 * inch])
    ct.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), NAVY),
        ("TEXTCOLOR", (0, 0), (-1, 0), WHITE),
        ("TEXTCOLOR", (0, 1), (-1, 1), DARK_GRAY),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("GRID", (0, 0), (-1, -1), 0.5, BORDER_GRAY),
        ("TOPPADDING", (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]))
    elements.append(ct)

    elements.append(Spacer(1, 0.25 * inch))
    elements.append(Paragraph(
        "Version 3.0  |  2026 Edition",
        ParagraphStyle("CoverVersion", parent=styles["Normal"],
                       fontName="Helvetica", fontSize=8, textColor=MID_GRAY,
                       alignment=TA_CENTER)
    ))

    return elements


def build_toc(styles):
    elements = []
    elements.append(Paragraph("Table of Contents", styles["SectionTitle"]))
    elements.append(HRFlowable(width="100%", thickness=1, color=NAVY, spaceAfter=12))

    toc_items = [
        ("Introduction", "Why Every Business Needs a Security Assessment"),
        ("Section 1", "Physical Security Audit"),
        ("Section 2", "Camera Placement & Coverage Analysis"),
        ("Section 3", "Current System Evaluation"),
        ("Section 4", "Operational Security Procedures"),
        ("Section 5", "Compliance & Privacy Review"),
        ("Section 6", "Risk Assessment Matrix"),
        ("Section 7", "Technology Readiness Evaluation"),
        ("Summary", "Scoring, Next Steps & Action Plan"),
    ]
    for label, desc in toc_items:
        elements.append(Paragraph(
            f'<b>{label}</b>  <font color="{AMBER.hexval()}">\u2014</font>  {desc}',
            ParagraphStyle("TOCItem", parent=styles["Normal"],
                           fontName="Helvetica", fontSize=11, leading=20,
                           textColor=DARK_GRAY, leftIndent=20)
        ))

    elements.append(Spacer(1, 24))
    elements.append(info_box(
        "<b>How to use this checklist:</b> Work through each section methodically. "
        "Check off items as you evaluate them, assign scores where prompted, and note "
        "any areas needing immediate attention. The final section will help you "
        "calculate an overall security score and prioritize next steps.",
        styles
    ))

    elements.append(PageBreak())
    return elements


def build_introduction(styles):
    elements = []
    elements.extend(section_heading("Introduction", styles))

    elements.append(body(
        "Security threats to businesses are evolving faster than ever. From sophisticated "
        "break-ins and organized retail theft to internal shrinkage and liability incidents, "
        "the landscape of risks facing small and medium-sized businesses demands a proactive, "
        "structured approach to security planning.",
        styles
    ))
    elements.append(spacer(4))
    elements.append(body(
        "Yet most businesses have never conducted a formal security assessment. They rely "
        "on outdated equipment, ad-hoc camera placement, and reactive responses to incidents "
        "that have already occurred. This checklist changes that.",
        styles
    ))
    elements.append(spacer(8))

    elements.append(subsection("What This Checklist Helps You Do", styles))
    for item in [
        "Systematically evaluate every layer of your physical security",
        "Identify blind spots and vulnerabilities before they are exploited",
        "Assess whether your current surveillance system meets modern standards",
        "Evaluate operational procedures that protect people and assets",
        "Understand compliance requirements for video surveillance",
        "Build a prioritized action plan based on actual risk",
        "Determine whether your technology infrastructure supports modern security tools",
    ]:
        elements.append(checkbox_item(item, styles))

    elements.append(spacer(8))
    elements.append(subsection("Who Should Use This Checklist", styles))
    elements.append(body(
        "This assessment is designed for business owners, facility managers, operations "
        "directors, and anyone responsible for the safety and security of a commercial "
        "property. It is particularly relevant for:",
        styles
    ))
    for item in [
        "Retail stores and shopping centers",
        "Office buildings and corporate campuses",
        "Warehouses and distribution centers",
        "Restaurants, bars, and hospitality venues",
        "Parking lots and garages",
        "Medical offices and clinics",
        "Multi-tenant commercial properties",
        "Construction sites and equipment yards",
    ]:
        elements.append(checkbox_item(item, styles))

    elements.append(spacer(12))
    elements.append(info_box(
        "<b>Estimated completion time:</b> 60\u201390 minutes for a thorough assessment. "
        "We recommend walking your property with this checklist in hand and taking notes "
        "as you go. Bring a flashlight for low-light areas and a measuring tape for camera "
        "placement evaluation.",
        styles
    ))

    elements.append(PageBreak())
    return elements


def build_section_1(styles):
    elements = []
    elements.extend(section_heading("Section 1: Physical Security Audit", styles))
    elements.append(body(
        "Physical security is the foundation of any protection strategy. Before evaluating "
        "cameras and technology, you need to understand the physical environment you are "
        "securing. Walk your entire property \u2014 inside and out \u2014 and evaluate each "
        "area below.",
        styles
    ))

    # 1A
    elements.append(subsection("1A. Entry & Exit Points Inventory", styles))
    elements.append(body("Document every point of entry and exit. Include doors, windows, loading docks, "
                         "roof access, and emergency exits.", styles))
    for item in [
        "All exterior doors identified and cataloged (front, back, side, loading)",
        "Emergency exits clearly marked and alarmed",
        "Windows at ground level assessed for vulnerability",
        "Loading dock / receiving area access controlled",
        "Roof access points secured",
        "Utility access points (electrical rooms, server closets) locked",
        "Number of entry points: ____    Number secured: ____    Number unsecured: ____",
    ]:
        elements.append(checkbox_item(item, styles))

    # 1B
    elements.append(subsection("1B. Lighting Assessment", styles))
    elements.append(body("Poor lighting is the single most common enabler of criminal activity at "
                         "commercial properties. Evaluate both interior and exterior lighting.", styles))
    elements.append(bold_body("Exterior:", styles))
    for item in [
        "Parking lot fully illuminated with no dark zones",
        "Building perimeter lit on all sides",
        "Entry/exit points have dedicated lighting",
        "Dumpster and storage areas illuminated",
        "Lighting on timers or photocell sensors (automatic dusk-to-dawn)",
        "Backup lighting in case of power failure",
    ]:
        elements.append(checkbox_item(item, styles))

    elements.append(bold_body("Interior:", styles))
    for item in [
        "Hallways and stairwells adequately lit",
        "Emergency lighting operational and tested",
        "Storage areas and back-of-house illuminated",
        "Lighting supports camera image quality (no extreme backlight)",
    ]:
        elements.append(checkbox_item(item, styles))

    # 1C
    elements.append(subsection("1C. Access Control", styles))
    for item in [
        "Key management system in place (who has keys, tracking issuance/return)",
        "Electronic access control on sensitive areas (keycards, fobs, PIN pads)",
        "Access logs maintained and reviewed regularly",
        "Former employee credentials deactivated promptly",
        "Visitor access restricted and logged",
        "Master key / override protocol documented and secured",
    ]:
        elements.append(checkbox_item(item, styles))

    # 1D
    elements.append(subsection("1D. Perimeter Security", styles))
    for item in [
        "Fencing in good condition with no gaps or damage",
        "Gates secured with locks or electronic access",
        "Landscaping trimmed to eliminate hiding spots near building",
        "Clear sight lines from the street to entry points",
        "No items stored near perimeter that could aid climbing",
    ]:
        elements.append(checkbox_item(item, styles))

    # 1E
    elements.append(subsection("1E. Signage & Deterrents", styles))
    for item in [
        "\"Video surveillance in use\" signage posted visibly at entries",
        "Alarm system signage displayed",
        "No trespassing / authorized personnel signs where appropriate",
        "Emergency contact information posted for employees",
        "Security system decals on windows and doors",
    ]:
        elements.append(checkbox_item(item, styles))

    # Score
    elements.append(spacer(10))
    elements.append(subsection("Section 1 Scoring", styles))
    elements.append(body("Rate each area from 1 (Critical) to 5 (Excellent):", styles))
    elements.append(score_row_table([
        "Entry/exit point security",
        "Exterior lighting",
        "Interior lighting",
        "Access control measures",
        "Perimeter security",
        "Signage & deterrents",
    ], styles))
    elements.append(spacer(4))
    elements.append(Paragraph(
        "<b>Section 1 Total:  ____ / 30</b>",
        ParagraphStyle("ScoreTotal", parent=styles["BodyBold"],
                       fontSize=11, textColor=NAVY)
    ))

    elements.append(PageBreak())
    return elements


def build_section_2(styles):
    elements = []
    elements.extend(section_heading("Section 2: Camera Placement & Coverage", styles))
    elements.append(body(
        "Camera placement is both an art and a science. Poorly placed cameras create a false "
        "sense of security \u2014 they exist, but they fail to capture useful footage when it "
        "matters most. This section helps you evaluate whether your current or planned camera "
        "layout provides meaningful coverage.",
        styles
    ))

    elements.append(subsection("2A. Critical Coverage Areas", styles))
    elements.append(body("Every business should have camera coverage on these high-priority areas at minimum:", styles))
    for item in [
        "All entry and exit points (capturing faces of people entering)",
        "Cash register / point-of-sale areas",
        "Cash handling and safe areas",
        "Parking lot \u2014 wide coverage with ability to read license plates",
        "Loading dock and receiving areas",
        "Inventory / high-value storage areas",
        "Hallways and corridors",
        "Stairwells and elevators",
        "Dumpster / back-of-building areas",
        "Employee break rooms and locker areas (where legally permitted)",
    ]:
        elements.append(checkbox_item(item, styles))

    elements.append(subsection("2B. Camera Angle & Height Guidelines", styles))
    camera_data = [
        [Paragraph("<b>Location</b>", styles["TableHeader"]),
         Paragraph("<b>Recommended Height</b>", styles["TableHeader"]),
         Paragraph("<b>Angle</b>", styles["TableHeader"]),
         Paragraph("<b>Key Goal</b>", styles["TableHeader"])],
        ["Entry doors", "7\u20138 ft", "15\u201330\u00b0 down", "Face capture"],
        ["Parking lot", "12\u201315 ft (pole mount)", "30\u201345\u00b0 down", "Vehicle + plate ID"],
        ["POS / Register", "8\u201310 ft", "Looking down", "Transaction detail"],
        ["Hallways", "8\u20139 ft", "Straight / slight down", "Full-body, direction"],
        ["Warehouse", "12\u201316 ft", "Wide angle", "Activity overview"],
        ["Loading dock", "10\u201312 ft", "30\u00b0 down", "Delivery verification"],
    ]
    ct = Table(camera_data, colWidths=[1.5 * inch, 1.4 * inch, 1.3 * inch, 2.4 * inch])
    ct.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), NAVY),
        ("TEXTCOLOR", (0, 0), (-1, 0), WHITE),
        ("FONTNAME", (0, 0), (-1, -1), "Helvetica"),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("ALIGN", (1, 0), (2, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("GRID", (0, 0), (-1, -1), 0.5, BORDER_GRAY),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [WHITE, LIGHT_GRAY]),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
    ]))
    elements.append(ct)

    elements.append(subsection("2C. Blind Spot Identification", styles))
    elements.append(body("Walk each camera's field of view and identify:", styles))
    for item in [
        "Areas between cameras with no overlapping coverage",
        "Corners and recesses not covered by any camera",
        "Areas where cameras are blocked by signage, displays, or equipment",
        "Zones where lighting makes footage unusable (glare, backlight, deep shadow)",
        "Locations where camera tampering would be easy and undetected",
    ]:
        elements.append(checkbox_item(item, styles))
    elements.append(tip("Pro tip: Walk the property at different times of day. Shadows and lighting "
                        "change dramatically and may reveal blind spots only visible at certain hours.", styles))

    elements.append(subsection("2D. Indoor vs. Outdoor Considerations", styles))
    outdoor_items = [
        "Weatherproof housings (IP66/IP67 rated) for all outdoor cameras",
        "Vandal-resistant housings in accessible locations",
        "IR illumination or supplemental lighting for night coverage",
        "Cables and connections protected from weather and tampering",
        "Mounting hardware rated for wind and environmental stress",
    ]
    for item in outdoor_items:
        elements.append(checkbox_item(item, styles))

    elements.append(subsection("2E. Resolution Requirements", styles))
    res_data = [
        [Paragraph("<b>Use Case</b>", styles["TableHeader"]),
         Paragraph("<b>Minimum Resolution</b>", styles["TableHeader"]),
         Paragraph("<b>Why</b>", styles["TableHeader"])],
        ["General surveillance", "1080p (2 MP)", "Activity monitoring, incident overview"],
        ["Facial identification", "4 MP or higher", "Clear face capture at distance"],
        ["License plate reading", "4 MP + with IR", "Plate legibility day and night"],
        ["Cash register / detail", "2 MP minimum", "Transaction-level detail"],
        ["Wide area (parking)", "4\u20138 MP", "Zoom capability across large area"],
    ]
    rt = Table(res_data, colWidths=[1.8 * inch, 1.6 * inch, 3.2 * inch])
    rt.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), NAVY),
        ("TEXTCOLOR", (0, 0), (-1, 0), WHITE),
        ("FONTNAME", (0, 0), (-1, -1), "Helvetica"),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("ALIGN", (1, 0), (1, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("GRID", (0, 0), (-1, -1), 0.5, BORDER_GRAY),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [WHITE, LIGHT_GRAY]),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
    ]))
    elements.append(rt)

    # Score
    elements.append(spacer(10))
    elements.append(subsection("Section 2 Scoring", styles))
    elements.append(score_row_table([
        "Coverage of critical areas",
        "Camera angles and positioning",
        "Blind spot mitigation",
        "Outdoor camera protection",
        "Image resolution quality",
        "Night / low-light capability",
    ], styles))
    elements.append(spacer(4))
    elements.append(Paragraph(
        "<b>Section 2 Total:  ____ / 30</b>",
        ParagraphStyle("S2Total", parent=styles["BodyBold"], fontSize=11, textColor=NAVY)
    ))

    elements.append(PageBreak())
    return elements


def build_section_3(styles):
    elements = []
    elements.extend(section_heading("Section 3: Current System Evaluation", styles))
    elements.append(body(
        "If you already have a security camera system installed, this section helps you "
        "evaluate whether it is still meeting your needs or whether it has become a "
        "liability \u2014 giving you a false sense of security while failing to deliver "
        "when it matters.",
        styles
    ))

    elements.append(subsection("3A. Equipment Age & Condition", styles))
    for item in [
        "System age: ____ years",
        "All cameras operational (no dead/offline cameras)",
        "Image quality still acceptable on all cameras",
        "No visible damage, corrosion, or spider webs on lenses",
        "Cables and connectors in good condition",
        "Recording equipment (NVR/DVR) functioning reliably",
        "Hard drives healthy (no clicking, no read/write errors)",
    ]:
        elements.append(checkbox_item(item, styles))

    elements.append(info_box(
        "Industry benchmark: Security cameras should be evaluated for replacement every "
        "5\u20137 years. Technology advances rapidly \u2014 a 5-year-old system likely "
        "captures at a fraction of the resolution and capability of current systems.",
        styles
    ))

    elements.append(subsection("3B. Recording Reliability", styles))
    for item in [
        "System records continuously (24/7) or on a reliable schedule",
        "Recording uptime exceeds 99% (no unexplained gaps)",
        "Storage capacity sufficient for required retention period",
        "Footage is searchable by date, time, and camera",
        "Backup recording in case of primary failure",
        "System automatically alerts on recording failures",
    ]:
        elements.append(checkbox_item(item, styles))

    elements.append(subsection("3C. Remote Access & Monitoring", styles))
    for item in [
        "Live view accessible from smartphone or tablet",
        "Remote playback and download available",
        "Multi-user access with role-based permissions",
        "Secure connection (encrypted, not exposed to open internet)",
        "Push notifications for alerts and events",
        "Remote access works reliably (not laggy or frequently disconnected)",
    ]:
        elements.append(checkbox_item(item, styles))

    elements.append(subsection("3D. Alert & Notification System", styles))
    for item in [
        "Motion detection alerts configured and tuned (minimal false alarms)",
        "Alerts delivered via preferred channel (email, SMS, app notification)",
        "Alert response time: notifications received within seconds of event",
        "Alert schedule configured (different rules for business hours vs. after hours)",
        "Alert history logged and reviewable",
        "Critical alerts escalated to multiple contacts",
    ]:
        elements.append(checkbox_item(item, styles))

    elements.append(subsection("3E. Storage & Data Retention", styles))
    storage_data = [
        [Paragraph("<b>Consideration</b>", styles["TableHeader"]),
         Paragraph("<b>Your Status</b>", styles["TableHeader"]),
         Paragraph("<b>Notes</b>", styles["TableHeader"])],
        [Paragraph("Local storage capacity", styles["TableCell"]),
         Paragraph(CHECKBOX + " Adequate  " + CHECKBOX + " Insufficient", styles["TableCell"]), ""],
        [Paragraph("Cloud backup available", styles["TableCell"]),
         Paragraph(CHECKBOX + " Yes  " + CHECKBOX + " No", styles["TableCell"]), ""],
        [Paragraph("Retention period meets needs", styles["TableCell"]),
         Paragraph(CHECKBOX + " Yes  " + CHECKBOX + " No", styles["TableCell"]), ""],
        [Paragraph("Current retention: ____ days", styles["TableCell"]),
         Paragraph("Required: ____ days", styles["TableCell"]), ""],
        [Paragraph("Data encrypted at rest", styles["TableCell"]),
         Paragraph(CHECKBOX + " Yes  " + CHECKBOX + " No", styles["TableCell"]), ""],
    ]
    st = Table(storage_data, colWidths=[2.5 * inch, 2.2 * inch, 1.9 * inch])
    st.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), NAVY),
        ("TEXTCOLOR", (0, 0), (-1, 0), WHITE),
        ("FONTNAME", (0, 0), (-1, -1), "Helvetica"),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("GRID", (0, 0), (-1, -1), 0.5, BORDER_GRAY),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [WHITE, LIGHT_GRAY]),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
    ]))
    elements.append(st)

    elements.append(spacer(10))
    elements.append(subsection("Section 3 Scoring", styles))
    elements.append(score_row_table([
        "Equipment condition",
        "Recording reliability",
        "Remote access quality",
        "Alert system effectiveness",
        "Storage & retention",
    ], styles))
    elements.append(spacer(4))
    elements.append(Paragraph(
        "<b>Section 3 Total:  ____ / 25</b>",
        ParagraphStyle("S3Total", parent=styles["BodyBold"], fontSize=11, textColor=NAVY)
    ))

    elements.append(PageBreak())
    return elements


def build_section_4(styles):
    elements = []
    elements.extend(section_heading("Section 4: Operational Security", styles))
    elements.append(body(
        "Technology alone does not secure a business. The procedures, training, and human "
        "factors around your security system are equally critical. A state-of-the-art camera "
        "system is worthless if no one reviews the footage or responds to alerts.",
        styles
    ))

    elements.append(subsection("4A. Employee Security Awareness", styles))
    for item in [
        "Employees trained on security procedures during onboarding",
        "Regular security awareness refreshers conducted (at least annually)",
        "Staff knows how to respond to theft, break-in, or threatening behavior",
        "Employees understand camera locations and their purpose",
        "Clear policy on reporting suspicious activity",
        "Designated security point-of-contact known to all staff",
    ]:
        elements.append(checkbox_item(item, styles))

    elements.append(subsection("4B. Incident Response Procedures", styles))
    for item in [
        "Written incident response plan exists and is accessible",
        "Staff trained on when to call law enforcement vs. handle internally",
        "Incident documentation process (who, what, when, evidence)",
        "Process for preserving and exporting video evidence",
        "Post-incident review conducted after every security event",
        "Incident log maintained and reviewed monthly",
    ]:
        elements.append(checkbox_item(item, styles))

    elements.append(subsection("4C. Key & Credential Management", styles))
    for item in [
        "Complete inventory of all keys, keycards, fobs, and codes",
        "Keys issued and returned with signature log",
        "Access codes changed when employees depart",
        "Master keys stored securely with limited access",
        "Spare keys accounted for and secured",
        "Lost/stolen key protocol documented and followed",
    ]:
        elements.append(checkbox_item(item, styles))

    elements.append(subsection("4D. Visitor Management", styles))
    for item in [
        "Visitors sign in and out with name, time, and purpose",
        "Visitor badges or identification provided",
        "Visitors escorted in sensitive areas",
        "Contractor and vendor access controlled and logged",
        "Deliveries received in designated area with verification",
    ]:
        elements.append(checkbox_item(item, styles))

    elements.append(subsection("4E. After-Hours Monitoring", styles))
    for item in [
        "After-hours alarm system armed consistently",
        "Monitoring service or on-call security contact in place",
        "Motion-activated alerts configured for after-hours",
        "Regular review of after-hours footage or events",
        "Emergency response plan for after-hours incidents",
    ]:
        elements.append(checkbox_item(item, styles))

    elements.append(subsection("4F. Emergency Contact List", styles))
    contact_table_data = [
        [Paragraph("<b>Role</b>", styles["TableHeader"]),
         Paragraph("<b>Name</b>", styles["TableHeader"]),
         Paragraph("<b>Phone</b>", styles["TableHeader"]),
         Paragraph("<b>Alternate</b>", styles["TableHeader"])],
    ]
    for role in ["Owner / Manager", "Security Contact", "Alarm Company", "Local Police (non-emergency)",
                 "Fire Department", "Insurance Agent", "IT / Network Support", "Surveillance Vendor"]:
        contact_table_data.append([
            Paragraph(role, styles["TableCell"]), "", "", ""
        ])
    ct = Table(contact_table_data, colWidths=[1.8 * inch, 1.7 * inch, 1.5 * inch, 1.6 * inch])
    ct.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), NAVY),
        ("TEXTCOLOR", (0, 0), (-1, 0), WHITE),
        ("FONTNAME", (0, 0), (-1, -1), "Helvetica"),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("GRID", (0, 0), (-1, -1), 0.5, BORDER_GRAY),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [WHITE, LIGHT_GRAY]),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
    ]))
    elements.append(ct)

    elements.append(spacer(10))
    elements.append(subsection("Section 4 Scoring", styles))
    elements.append(score_row_table([
        "Employee awareness & training",
        "Incident response readiness",
        "Key/credential management",
        "Visitor management",
        "After-hours monitoring",
    ], styles))
    elements.append(spacer(4))
    elements.append(Paragraph(
        "<b>Section 4 Total:  ____ / 25</b>",
        ParagraphStyle("S4Total", parent=styles["BodyBold"], fontSize=11, textColor=NAVY)
    ))

    elements.append(PageBreak())
    return elements


def build_section_5(styles):
    elements = []
    elements.extend(section_heading("Section 5: Compliance & Privacy", styles))
    elements.append(body(
        "Video surveillance comes with legal and ethical obligations. Failing to comply with "
        "regulations can result in fines, lawsuits, and reputational damage \u2014 sometimes "
        "more costly than the incidents you are trying to prevent. Review each area below "
        "and consult legal counsel if you have questions about your specific obligations.",
        styles
    ))

    elements.append(subsection("5A. Surveillance Signage Requirements", styles))
    for item in [
        "\"Video surveillance in use\" signs posted at all public entrances",
        "Signage visible and legible (not faded, obstructed, or too small)",
        "Signs meet state and local requirements for size and language",
        "Audio recording disclosure posted if applicable (stricter laws apply)",
        "Signage reviewed and updated annually",
    ]:
        elements.append(checkbox_item(item, styles))

    elements.append(info_box(
        "<b>Important:</b> South Carolina is a one-party consent state for audio recording, "
        "but many businesses operate across state lines or serve customers from other states. "
        "When in doubt, post clear signage and consult an attorney for your specific situation.",
        styles
    ))

    elements.append(subsection("5B. Data Retention Regulations", styles))
    for item in [
        "Retention period complies with industry regulations (if applicable)",
        "Footage automatically overwritten after retention period expires",
        "Incident footage preserved separately with extended retention",
        "Data retention policy documented in writing",
        "Retention schedule reviewed against insurance and legal requirements",
    ]:
        elements.append(checkbox_item(item, styles))

    elements.append(subsection("5C. Employee Privacy", styles))
    for item in [
        "Employees informed about camera locations during onboarding",
        "No cameras in restrooms, changing areas, or other private spaces",
        "Camera use policy included in employee handbook",
        "Union agreements reviewed for surveillance restrictions (if applicable)",
        "Covert cameras used only when legally justified and documented",
    ]:
        elements.append(checkbox_item(item, styles))

    elements.append(subsection("5D. Customer Data Protection", styles))
    for item in [
        "Video footage treated as sensitive data with access controls",
        "Footage shared with law enforcement only per legal requirements",
        "Customer-facing signage clearly communicates surveillance use",
        "No facial recognition used without proper legal framework",
        "Data breach response plan includes video data",
    ]:
        elements.append(checkbox_item(item, styles))

    elements.append(subsection("5E. Insurance Considerations", styles))
    for item in [
        "Insurance company notified of surveillance system installation",
        "System meets insurer requirements for premium discounts",
        "Footage retention aligns with insurance claim timelines",
        "Liability coverage reviewed for surveillance-related claims",
        "Documentation of security measures maintained for claims support",
    ]:
        elements.append(checkbox_item(item, styles))

    elements.append(spacer(10))
    elements.append(subsection("Section 5 Scoring", styles))
    elements.append(score_row_table([
        "Signage compliance",
        "Data retention compliance",
        "Employee privacy protections",
        "Customer data protection",
        "Insurance alignment",
    ], styles))
    elements.append(spacer(4))
    elements.append(Paragraph(
        "<b>Section 5 Total:  ____ / 25</b>",
        ParagraphStyle("S5Total", parent=styles["BodyBold"], fontSize=11, textColor=NAVY)
    ))

    elements.append(PageBreak())
    return elements


def build_section_6(styles):
    elements = []
    elements.extend(section_heading("Section 6: Risk Assessment Matrix", styles))
    elements.append(body(
        "Not all threats carry equal weight, and not all businesses face the same risks. "
        "This section helps you map your specific threats against their likelihood and "
        "potential impact so you can prioritize your security investments where they will "
        "have the greatest effect.",
        styles
    ))

    elements.append(subsection("6A. Threat Likelihood vs. Impact Grid", styles))
    elements.append(body("For each threat, rate its likelihood (1\u20135) and its potential impact (1\u20135). "
                         "Multiply to get a priority score. Higher scores demand more urgent attention.", styles))

    risk_data = [
        [Paragraph("<b>Threat</b>", styles["TableHeader"]),
         Paragraph("<b>Likelihood<br/>(1\u20135)</b>", styles["TableHeader"]),
         Paragraph("<b>Impact<br/>(1\u20135)</b>", styles["TableHeader"]),
         Paragraph("<b>Score<br/>(L x I)</b>", styles["TableHeader"]),
         Paragraph("<b>Priority</b>", styles["TableHeader"])],
    ]
    threats = [
        "Break-in / Burglary",
        "Shoplifting / Retail theft",
        "Employee theft / Internal shrinkage",
        "Vandalism / Property damage",
        "Slip-and-fall / Liability incident",
        "Vehicle theft or break-in (parking)",
        "Unauthorized after-hours access",
        "Package / delivery theft",
        "Workplace violence or threat",
        "Cyber attack on security system",
        "Natural disaster / Weather damage",
        "Fire or arson",
    ]
    for threat in threats:
        risk_data.append([
            Paragraph(threat, styles["TableCell"]),
            "", "", "",
            Paragraph(CHECKBOX + " H  " + CHECKBOX + " M  " + CHECKBOX + " L", styles["TableCellCenter"]),
        ])
    rt = Table(risk_data, colWidths=[2.4 * inch, 0.8 * inch, 0.7 * inch, 0.7 * inch, 2.0 * inch])
    rt.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), NAVY),
        ("TEXTCOLOR", (0, 0), (-1, 0), WHITE),
        ("FONTNAME", (0, 0), (-1, -1), "Helvetica"),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("ALIGN", (1, 0), (4, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("GRID", (0, 0), (-1, -1), 0.5, BORDER_GRAY),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [WHITE, LIGHT_GRAY]),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
    ]))
    elements.append(rt)

    elements.append(spacer(8))
    elements.append(subsection("6B. Priority Scoring Guide", styles))
    priority_data = [
        [Paragraph("<b>Score Range</b>", styles["TableHeader"]),
         Paragraph("<b>Priority Level</b>", styles["TableHeader"]),
         Paragraph("<b>Recommended Action</b>", styles["TableHeader"])],
        [Paragraph("20\u201325", styles["TableCellCenter"]),
         Paragraph("<b><font color='#C0392B'>CRITICAL</font></b>", styles["TableCellCenter"]),
         Paragraph("Immediate action required. Address within 1 week.", styles["TableCell"])],
        [Paragraph("15\u201319", styles["TableCellCenter"]),
         Paragraph("<b><font color='#D4913A'>HIGH</font></b>", styles["TableCellCenter"]),
         Paragraph("Plan and implement within 30 days.", styles["TableCell"])],
        [Paragraph("10\u201314", styles["TableCellCenter"]),
         Paragraph("<b><font color='#C4960C'>MEDIUM</font></b>", styles["TableCellCenter"]),
         Paragraph("Schedule for next quarter. Monitor in the interim.", styles["TableCell"])],
        [Paragraph("5\u20139", styles["TableCellCenter"]),
         Paragraph("<b><font color='#2D7D46'>LOW</font></b>", styles["TableCellCenter"]),
         Paragraph("Address when resources allow. Review periodically.", styles["TableCell"])],
        [Paragraph("1\u20134", styles["TableCellCenter"]),
         Paragraph("<b><font color='#666666'>MINIMAL</font></b>", styles["TableCellCenter"]),
         Paragraph("Monitor only. No immediate action needed.", styles["TableCell"])],
    ]
    pt = Table(priority_data, colWidths=[1.2 * inch, 1.3 * inch, 4.1 * inch])
    pt.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), NAVY),
        ("TEXTCOLOR", (0, 0), (-1, 0), WHITE),
        ("FONTNAME", (0, 0), (-1, -1), "Helvetica"),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("GRID", (0, 0), (-1, -1), 0.5, BORDER_GRAY),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [WHITE, LIGHT_GRAY]),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
    ]))
    elements.append(pt)

    elements.append(spacer(10))
    elements.append(subsection("6C. Top 5 Action Items", styles))
    elements.append(body("Based on your risk assessment, list your five highest-priority action items:", styles))
    action_data = [
        [Paragraph("<b>#</b>", styles["TableHeader"]),
         Paragraph("<b>Action Item</b>", styles["TableHeader"]),
         Paragraph("<b>Priority</b>", styles["TableHeader"]),
         Paragraph("<b>Target Date</b>", styles["TableHeader"]),
         Paragraph("<b>Owner</b>", styles["TableHeader"])],
    ]
    for i in range(1, 6):
        action_data.append([str(i), "", "", "", ""])
    at = Table(action_data, colWidths=[0.4 * inch, 3.0 * inch, 1.0 * inch, 1.1 * inch, 1.1 * inch])
    at.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), NAVY),
        ("TEXTCOLOR", (0, 0), (-1, 0), WHITE),
        ("FONTNAME", (0, 0), (-1, -1), "Helvetica"),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("ALIGN", (0, 0), (0, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("GRID", (0, 0), (-1, -1), 0.5, BORDER_GRAY),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [WHITE, LIGHT_GRAY]),
        ("TOPPADDING", (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
    ]))
    elements.append(at)

    elements.append(PageBreak())
    return elements


def build_section_7(styles):
    elements = []
    elements.extend(section_heading("Section 7: Technology Readiness", styles))
    elements.append(body(
        "Modern security systems rely on network infrastructure, power reliability, and "
        "software capabilities that go far beyond the cameras themselves. This section helps "
        "you evaluate whether your facility is ready for a modern, intelligent security "
        "platform \u2014 or whether infrastructure upgrades are needed first.",
        styles
    ))

    elements.append(subsection("7A. Network Infrastructure", styles))
    for item in [
        "Dedicated network or VLAN available for security cameras",
        "Network bandwidth sufficient for camera count and resolution",
        "PoE (Power over Ethernet) switch installed or planned for camera power",
        "Network cabling (Cat5e or Cat6) run to camera locations",
        "Maximum cable run under 100 meters (328 feet) per camera",
        "Network switch and router in a secure, climate-controlled location",
        "Wi-Fi available only as backup (wired preferred for reliability)",
        "Network firewall configured to isolate camera traffic",
    ]:
        elements.append(checkbox_item(item, styles))

    elements.append(subsection("7B. Power & Backup", styles))
    for item in [
        "Uninterruptible power supply (UPS) for recording equipment",
        "UPS runtime sufficient to bridge typical power outages (30+ minutes)",
        "Generator backup available for extended outages",
        "PoE switch on dedicated UPS or backup circuit",
        "Power surge protection on all security equipment",
        "Power status monitored with alerts on failure",
    ]:
        elements.append(checkbox_item(item, styles))

    elements.append(subsection("7C. Mobile Monitoring", styles))
    for item in [
        "Mobile app available for live viewing and playback",
        "Push notifications delivered reliably to mobile devices",
        "App supports multiple authorized users",
        "Video streams optimized for mobile bandwidth",
        "Two-factor authentication available on mobile access",
    ]:
        elements.append(checkbox_item(item, styles))

    elements.append(subsection("7D. AI & Analytics Readiness", styles))
    elements.append(body(
        "Modern AI-powered surveillance can dramatically improve security effectiveness. "
        "Evaluate your readiness for intelligent analytics:", styles))
    for item in [
        "Supported NVIDIA GPU hardware (ARM64 Jetson Orin or x86 CUDA workstation)",
        "Camera resolution sufficient for AI-based detection (2 MP minimum)",
        "Interest in people counting and occupancy analytics",
        "Interest in license plate recognition (optional provisioned capability)",
        "Interest in structured event search (filter by camera, time, object, and zone)",
        "Interest in zone dwell and early-warning activity alerts",
        "Preference for local core processing (no mandatory cloud video-processing plan)",
    ]:
        elements.append(checkbox_item(item, styles))

    elements.append(subsection("7E. Scalability", styles))
    for item in [
        "Current system can accommodate additional cameras without major upgrade",
        "Network infrastructure supports growth (available switch ports, bandwidth)",
        "Storage can be expanded as camera count increases",
        "System supports multi-site management (if applicable)",
        "Budget allocated for ongoing maintenance and upgrades",
    ]:
        elements.append(checkbox_item(item, styles))

    elements.append(spacer(10))
    elements.append(subsection("Section 7 Scoring", styles))
    elements.append(score_row_table([
        "Network infrastructure",
        "Power reliability & backup",
        "Mobile monitoring capability",
        "AI/analytics readiness",
        "Scalability & growth capacity",
    ], styles))
    elements.append(spacer(4))
    elements.append(Paragraph(
        "<b>Section 7 Total:  ____ / 25</b>",
        ParagraphStyle("S7Total", parent=styles["BodyBold"], fontSize=11, textColor=NAVY)
    ))

    elements.append(PageBreak())
    return elements


def build_summary(styles):
    elements = []
    elements.extend(section_heading("Summary: Your Security Score & Next Steps", styles))

    elements.append(subsection("Overall Security Score", styles))
    elements.append(body(
        "Transfer your section totals below to calculate your overall security score.",
        styles
    ))

    score_summary = [
        [Paragraph("<b>Section</b>", styles["TableHeader"]),
         Paragraph("<b>Your Score</b>", styles["TableHeader"]),
         Paragraph("<b>Maximum</b>", styles["TableHeader"])],
        [Paragraph("1. Physical Security Audit", styles["TableCell"]), "", "30"],
        [Paragraph("2. Camera Placement & Coverage", styles["TableCell"]), "", "30"],
        [Paragraph("3. Current System Evaluation", styles["TableCell"]), "", "25"],
        [Paragraph("4. Operational Security", styles["TableCell"]), "", "25"],
        [Paragraph("5. Compliance & Privacy", styles["TableCell"]), "", "25"],
        [Paragraph("6. Risk Assessment", styles["TableCell"]),
         Paragraph("<i>See matrix</i>", styles["TableCellCenter"]), "\u2014"],
        [Paragraph("7. Technology Readiness", styles["TableCell"]), "", "25"],
        [Paragraph("<b>TOTAL</b>", styles["TableCell"]), "", Paragraph("<b>160</b>", styles["TableCellCenter"])],
    ]
    st = Table(score_summary, colWidths=[3.2 * inch, 1.5 * inch, 1.5 * inch])
    st.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), NAVY),
        ("TEXTCOLOR", (0, 0), (-1, 0), WHITE),
        ("FONTNAME", (0, 0), (-1, -1), "Helvetica"),
        ("FONTSIZE", (0, 0), (-1, -1), 10),
        ("ALIGN", (1, 0), (-1, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("GRID", (0, 0), (-1, -1), 0.5, BORDER_GRAY),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [WHITE, LIGHT_GRAY]),
        ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("BACKGROUND", (0, -1), (-1, -1), LIGHT_BLUE),
        ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
    ]))
    elements.append(st)

    elements.append(spacer(12))
    elements.append(subsection("Score Interpretation", styles))

    interp_data = [
        [Paragraph("<b>Score Range</b>", styles["TableHeader"]),
         Paragraph("<b>Rating</b>", styles["TableHeader"]),
         Paragraph("<b>What It Means</b>", styles["TableHeader"])],
        [Paragraph("130\u2013160", styles["TableCellCenter"]),
         Paragraph("<b><font color='#2D7D46'>Excellent</font></b>", styles["TableCellCenter"]),
         Paragraph("Your security posture is strong. Focus on maintaining and refining your existing measures. Consider advanced analytics to gain additional value from your system.", styles["TableCell"])],
        [Paragraph("100\u2013129", styles["TableCellCenter"]),
         Paragraph("<b><font color='#2E5090'>Good</font></b>", styles["TableCellCenter"]),
         Paragraph("You have a solid foundation. Target the sections where you scored lowest for meaningful improvements with reasonable investment.", styles["TableCell"])],
        [Paragraph("65\u201399", styles["TableCellCenter"]),
         Paragraph("<b><font color='#C4960C'>Needs Work</font></b>", styles["TableCellCenter"]),
         Paragraph("Significant gaps exist in your security coverage. Prioritize the highest-risk areas identified in Section 6 and address them systematically.", styles["TableCell"])],
        [Paragraph("Below 65", styles["TableCellCenter"]),
         Paragraph("<b><font color='#C0392B'>At Risk</font></b>", styles["TableCellCenter"]),
         Paragraph("Your business has critical security vulnerabilities. A professional assessment is strongly recommended to create a remediation plan before a serious incident occurs.", styles["TableCell"])],
    ]
    it = Table(interp_data, colWidths=[1.1 * inch, 1.0 * inch, 4.5 * inch])
    it.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), NAVY),
        ("TEXTCOLOR", (0, 0), (-1, 0), WHITE),
        ("FONTNAME", (0, 0), (-1, -1), "Helvetica"),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("GRID", (0, 0), (-1, -1), 0.5, BORDER_GRAY),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [WHITE, LIGHT_GRAY]),
        ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
    ]))
    elements.append(it)

    elements.append(spacer(12))
    elements.append(subsection("When to Call a Professional", styles))
    elements.append(body("Consider engaging a professional security integrator if:", styles))
    for item in [
        "Your overall score is below 100",
        "Any single section scores below 50% of its maximum",
        "You identified more than 3 high-priority items in the Risk Assessment",
        "Your current system is more than 5 years old",
        "You are planning a facility expansion or renovation",
        "You have experienced a security incident in the past 12 months",
        "You want to add AI-powered analytics or smart search capabilities",
        "Your insurance company requires a formal security assessment",
    ]:
        elements.append(checkbox_item(item, styles))

    # CTA
    elements.append(spacer(20))
    elements.append(HRFlowable(width="60%", thickness=1.5, color=AMBER, spaceAfter=16))

    cta_data = [[
        Paragraph(
            "<b>Need Help Implementing Your Security Plan?</b>",
            ParagraphStyle("CTAHead", parent=styles["CTABold"], fontSize=14, textColor=NAVY)
        )
    ], [
        Paragraph(
            "Sentinel AI by Horizon Services runs local object and zone alerts, people counting, "
            "activity heat maps, incident cases, and structured event search on supported ARM64 "
            "Jetson and x86 CUDA hardware, with optional license plate recognition when provisioned "
            "for your installation. Plans start at $149/month plus hardware and on-site installation "
            "setup ($999\u2013$2,499 by tier), with a 7-day on-site trial and no mandatory cloud "
            "video-processing plan.",
            styles["CTAText"]
        )
    ], [
        Paragraph(
            "We offer complimentary on-site security consultations for businesses "
            "in the Greenville and Spartanburg, SC area.",
            ParagraphStyle("CTAOffer", parent=styles["CTAText"],
                           fontName="Helvetica-Oblique", textColor=MID_BLUE)
        )
    ], [
        Paragraph(
            "<b>1-866-218-1218  |  support@horizonsvc.com  |  horizonsvc.com</b>",
            ParagraphStyle("CTAContact", parent=styles["CTABold"], fontSize=11, textColor=NAVY)
        )
    ]]
    cta_table = Table(cta_data, colWidths=[5.5 * inch])
    cta_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), LIGHT_AMBER),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("TOPPADDING", (0, 0), (-1, -1), 10),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
        ("LEFTPADDING", (0, 0), (-1, -1), 20),
        ("RIGHTPADDING", (0, 0), (-1, -1), 20),
        ("ROUNDEDCORNERS", [6, 6, 6, 6]),
        ("BOX", (0, 0), (-1, -1), 1.5, AMBER),
    ]))
    elements.append(cta_table)

    elements.append(spacer(16))
    elements.append(HRFlowable(width="60%", thickness=1.5, color=AMBER, spaceAfter=12))

    # Disclaimer
    elements.append(spacer(16))
    elements.append(Paragraph(
        "<b>Disclaimer:</b> This checklist is provided as a general guide for evaluating "
        "business security. It does not constitute professional security consulting, legal "
        "advice, or an insurance assessment. Regulations vary by jurisdiction. Consult "
        "qualified professionals for advice specific to your situation. Horizon Services "
        "provides this document as an educational resource and assumes no liability for "
        "actions taken based on its contents.",
        ParagraphStyle("Disclaimer", parent=styles["SmallGray"], fontSize=7,
                       leading=9, alignment=TA_JUSTIFY)
    ))

    return elements


# ── Main ──────────────────────────────────────────────────────────────────────
def generate_pdf():
    styles = build_styles()
    doc = ChecklistDocTemplate(
        OUTPUT_PATH,
        pagesize=letter,
        title="Security Assessment Checklist - Horizon Services",
        author="Horizon Services",
        subject="Comprehensive Business Security Assessment Guide",
        creator="Horizon Services - horizonsvc.com",
    )

    story = []

    # Cover (uses cover template)
    story.extend(build_cover(styles))

    # Switch to content template for remaining pages
    story.append(NextPageTemplate("content"))
    story.append(PageBreak())

    # TOC
    story.extend(build_toc(styles))

    # Introduction
    story.extend(build_introduction(styles))

    # Scoring rubric page
    story.extend(section_heading("Scoring Guide", styles))
    story.append(body(
        "Throughout this checklist, you will be asked to rate various aspects of your "
        "security on a scale of 1 to 5. Use the following rubric for consistent scoring:",
        styles
    ))
    story.append(spacer(8))
    story.append(scoring_rubric_table(styles))
    story.append(spacer(12))
    story.append(info_box(
        "<b>Be honest in your assessments.</b> The value of this checklist depends on "
        "accurate self-evaluation. A score of 2 that leads to meaningful improvement is "
        "far more valuable than an inflated 4 that leaves vulnerabilities unaddressed.",
        styles
    ))
    story.append(PageBreak())

    # Sections
    story.extend(build_section_1(styles))
    story.extend(build_section_2(styles))
    story.extend(build_section_3(styles))
    story.extend(build_section_4(styles))
    story.extend(build_section_5(styles))
    story.extend(build_section_6(styles))
    story.extend(build_section_7(styles))
    story.extend(build_summary(styles))

    # Build the document
    doc.build(story)
    print(f"PDF generated: {OUTPUT_PATH}")
    print(f"File size: {os.path.getsize(OUTPUT_PATH) / 1024:.1f} KB")


if __name__ == "__main__":
    generate_pdf()
