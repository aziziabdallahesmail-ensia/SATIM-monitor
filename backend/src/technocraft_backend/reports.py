"""Filtered network activity report, built from the same backend figures as the dashboard.

``collect`` gathers every figure through the monitoring services (``Analytics`` and the
anomaly listing), so the report always matches the console for the same filters.
``render_pdf`` lays those figures out as an A4 PDF in the console's visual language:
Montserrat, the light theme's colours, rounded cards, KPI tiles and rounded bars. Filters
accept several values each. The report is merchant-level only: it never contains card
identifiers.
"""

import io
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo

from pydantic import Field, StringConstraints
from reportlab.graphics.charts.doughnut import Doughnut
from reportlab.graphics.shapes import Circle, Drawing, Line, Polygon, PolyLine, Rect, String
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    CondPageBreak,
    Flowable,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from .schemas import (
    ActivityFilters,
    AnomalyList,
    Context,
    GroupMetrics,
    Summary,
    TrendPoint,
    filter_values,
)

Section = Literal[
    "summary", "trends", "outcomes", "channels", "categories", "merchants", "anomalies"
]
SECTIONS: tuple[Section, ...] = (
    "summary",
    "trends",
    "outcomes",
    "channels",
    "categories",
    "merchants",
    "anomalies",
)
Value = Annotated[str, StringConstraints(min_length=1, max_length=200)]


class ReportFilters(ActivityFilters):
    """The console filters, each accepting several values (any of them matches)."""

    merchant_id: list[Value] | None = Field(default=None, max_length=500)  # type: ignore[assignment]
    merchant_category: list[Value] | None = Field(default=None, max_length=100)  # type: ignore[assignment]
    payment_channel: list[Value] | None = Field(default=None, max_length=100)  # type: ignore[assignment]
    transaction_status: list[Value] | None = Field(default=None, max_length=100)  # type: ignore[assignment]
    source_split: list[Literal["train", "test", "live"]] | None = Field(  # type: ignore[assignment]
        default=None, max_length=3
    )


class ReportQuery(ReportFilters):
    sections: list[Section] = Field(
        default_factory=lambda: list(SECTIONS), min_length=1, max_length=len(SECTIONS)
    )

    def filters(self) -> ReportFilters:
        return ReportFilters.model_validate(self.model_dump(exclude={"sections"}))


CRITICALITY_ORDER = ("critical", "high", "medium", "low")
ANOMALY_TYPE_LABEL = {
    "DROP_VOLUME": "Sudden activity drop",
    "SPIKE_AMOUNT": "Unusual amount surge",
    "SPIKE_DECLINED": "Rejection rate spike",
    "INTERRUPTION": "Activity interruption",
    "ATYPICAL_SURGE": "Atypical volume surge",
}
SPLIT_LABEL = {"train": "Historical (train)", "test": "Evaluation (test)", "live": "Live"}
WATCHLIST_MIN_TRANSACTIONS = 10
TOP_ANOMALIES = 15
LOCAL = ZoneInfo("Africa/Algiers")

# (filters, anomaly_type, criticality, limit) -> AnomalyList
ListAnomalies = Callable[[ActivityFilters, str | None, str | None, int], AnomalyList]


@dataclass
class ReportData:
    generated_at: datetime
    summary: Summary
    sections: list[Section]
    daily: list[TrendPoint] = field(default_factory=list)
    outcomes: list[GroupMetrics] = field(default_factory=list)
    channels: list[GroupMetrics] = field(default_factory=list)
    categories: list[GroupMetrics] = field(default_factory=list)
    merchants: list[GroupMetrics] = field(default_factory=list)
    anomalies: AnomalyList | None = None
    anomaly_levels: dict[str, int] = field(default_factory=dict)
    anomaly_types: dict[str, int] = field(default_factory=dict)
    evaluated_through: date | None = None

    @property
    def context(self) -> Context:
        return self.summary.context


def collect(
    db, list_anomalies: ListAnomalies, filters: ActivityFilters, sections, now: datetime
) -> ReportData:
    """Gather the report figures. The resolved period (``context.filters``) scopes everything,
    including anomaly episodes, so every section describes the same period."""
    context = db.context(filters)
    wanted = set(sections)
    data = ReportData(
        generated_at=now,
        summary=db.summary(context),
        sections=[s for s in SECTIONS if s in wanted],
    )
    scoped = context.filters
    # Daily points and channels also feed the summary highlights.
    if wanted & {"summary", "trends"}:
        data.daily = db.trends(context, "daily").items
    if wanted & {"summary", "channels"}:
        data.channels = db.group_rows(context, "payment_channel")
    if "outcomes" in wanted:
        data.outcomes = db.group_rows(context, "transaction_status")
    if "categories" in wanted:
        data.categories = db.group_rows(context, "merchant_category")
    if "merchants" in wanted:
        data.merchants = db.group_rows(context, "merchant_id")
    if wanted & {"summary", "anomalies"}:
        data.anomalies = list_anomalies(scoped, None, None, TOP_ANOMALIES)
        if data.anomalies.availability == "available":
            data.anomaly_levels = {
                level: list_anomalies(scoped, None, level, 1).total or 0
                for level in CRITICALITY_ORDER
            }
            data.anomaly_types = {
                kind: list_anomalies(scoped, kind, None, 1).total or 0
                for kind in ANOMALY_TYPE_LABEL
            }
    return data


def filename(data: ReportData) -> str:
    f = data.context.filters
    return f"satim-network-report_{f.start_date}_{f.end_date}.pdf"


# ---------------------------------------------------------------- formatting


def num(value) -> float | None:
    if value is None:
        return None
    return float(value) if isinstance(value, Decimal | int | float) else None


def fmt_int(value) -> str:
    n = num(value)
    return "—" if n is None else f"{n:,.0f}"


def fmt_amount(value) -> str:
    n = num(value)
    return "—" if n is None else f"{n:,.2f}"


def fmt_big(value) -> str:
    """Large amounts as 104.89M (as in the console); smaller ones with 2 decimals."""
    n = num(value)
    if n is None:
        return "—"
    for limit, suffix in ((1e9, "B"), (1e6, "M"), (1e5, "K")):
        if abs(n) >= limit:
            divisor = limit if suffix != "K" else 1e3
            return f"{n / divisor:,.2f}{suffix}"
    return f"{n:,.2f}"


def fmt_pct(rate, digits=1) -> str:
    return "—" if rate is None else f"{rate * 100:.{digits}f}%"


def fmt_change(value) -> str:
    if value is None:
        return "—"
    return f"{'+' if value > 0 else ''}{value:.1f}%"


def fmt_day(value: date | datetime | None) -> str:
    return "—" if value is None else value.strftime("%d %b %Y").lstrip("0")


def label(key: str) -> str:
    return "Not recorded" if key == "__MISSING__" else key


def share(part, whole) -> float | None:
    return part / whole if whole else None


def safe(text) -> str:
    return escape(str(text))


# ---------------------------------------------------------------- theme (console light theme)

FONT_DIR = Path(__file__).with_name("fonts")


@lru_cache(maxsize=1)
def fonts() -> dict[str, str]:
    """Montserrat (the console font) when bundled, otherwise the built-in Helvetica."""
    weights = {"regular": "Regular", "medium": "Medium", "semibold": "SemiBold", "bold": "Bold"}
    try:
        for weight in weights.values():
            name = f"Montserrat-{weight}"
            if name not in pdfmetrics.getRegisteredFontNames():
                pdfmetrics.registerFont(TTFont(name, FONT_DIR / f"{name}.ttf"))
        pdfmetrics.registerFontFamily(
            "Montserrat",
            normal="Montserrat-Regular",
            bold="Montserrat-Bold",
            italic="Montserrat-Regular",
            boldItalic="Montserrat-Bold",
        )
        return {key: f"Montserrat-{weight}" for key, weight in weights.items()}
    except Exception:  # missing or unreadable font files: keep the report available
        return {
            "regular": "Helvetica",
            "medium": "Helvetica",
            "semibold": "Helvetica-Bold",
            "bold": "Helvetica-Bold",
        }


def hex_color(value: str, alpha: float = 1) -> colors.Color:
    c = colors.HexColor(value)
    return colors.Color(c.red, c.green, c.blue, alpha)


BACKGROUND = hex_color("#f4f4f2")
CARD = colors.white
TILE = hex_color("#f4f4f2")
INK = hex_color("#111111")
MUTED = hex_color("#5f5f5f")
BORDER = hex_color("#e6e6e3")
GRID = hex_color("#e3e3e0")
PRIMARY = hex_color("#b3121a")
GOOD = hex_color("#2f9e0f")
CHART = [hex_color(c) for c in ("#4c9a0a", "#f47230", "#00b894", "#f2a600", "#ee7fac")]
LEVEL_COLOR = {
    "critical": hex_color("#d4252c"),
    "high": hex_color("#f18a59"),
    "medium": hex_color("#e09b00"),
    "low": hex_color("#8a8a86"),
}

PAGE_W, PAGE_H = A4
MARGIN = 14 * mm
WIDTH = PAGE_W - 2 * MARGIN
PAD = 14  # card padding, points
GAP = 10  # gap between side-by-side cards, points
RADIUS = 10


def tint(color: colors.Color, alpha: float) -> colors.Color:
    return colors.Color(color.red, color.green, color.blue, alpha)


def hex_of(color) -> str:
    return color.hexval().replace("0x", "#")


def style(name, weight="regular", **kw) -> ParagraphStyle:
    base = {"fontName": fonts()[weight], "fontSize": 8.5, "leading": 11.5, "textColor": INK}
    return ParagraphStyle(name, **(base | kw))


@lru_cache(maxsize=1)
def styles() -> dict[str, ParagraphStyle]:
    return {
        "title": style("title", "bold", fontSize=25, leading=29),
        "lead": style("lead", fontSize=10.5, leading=14, textColor=MUTED),
        "card_title": style("card-title", "semibold", fontSize=12, leading=15),
        "card_desc": style("card-desc", fontSize=8, leading=10.5, textColor=MUTED),
        "sub": style("sub", "semibold", fontSize=7, leading=9, textColor=MUTED),
        "body": style("body", fontSize=8.5, leading=12),
        "note": style("note", fontSize=7.5, leading=10, textColor=MUTED),
        "cell": style("cell", fontSize=8, leading=10),
        "cell_strong": style("cell-strong", "semibold", fontSize=8, leading=10),
        "cell_right": style("cell-right", fontSize=8, leading=10, alignment=2),
        "head": style("head", "semibold", fontSize=6.5, leading=8, textColor=MUTED),
        "head_right": style(
            "head-right", "semibold", fontSize=6.5, leading=8, textColor=MUTED, alignment=2
        ),
    }


def p(text, name="body") -> Paragraph:
    return Paragraph(text, styles()[name])


def width_of(text, font, size) -> float:
    return pdfmetrics.stringWidth(text, font, size)


def clip(text: str, font: str, size: float, room: float) -> str:
    """Shorten text with an ellipsis so it fits ``room`` points."""
    if width_of(text, font, size) <= room:
        return text
    while text and width_of(text + "…", font, size) > room:
        text = text[:-1]
    return text + "…"


# ---------------------------------------------------------------- building blocks


def card(title, description, body, *, width=WIDTH) -> Table:
    """A white rounded card (CardHeader + CardContent). Splits between body rows; the
    header shares its row with the first body item so it is never left alone on a page."""
    header = [p(safe(title), "card_title")]
    if description:
        header.append(p(safe(description), "card_desc"))
    first, *rest = body or [Spacer(1, 0)]
    rows = [[[*header, Spacer(1, 8), first]]] + [[item] for item in rest]
    t = Table(rows, colWidths=[width], splitByRow=1)
    t.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), CARD),
                ("ROUNDEDCORNERS", [RADIUS] * 4),
                ("LEFTPADDING", (0, 0), (-1, -1), PAD),
                ("RIGHTPADDING", (0, 0), (-1, -1), PAD),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("TOPPADDING", (0, 0), (0, 0), PAD),
                ("BOTTOMPADDING", (0, -1), (-1, -1), PAD),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]
        )
    )
    return t


def inner(width=WIDTH) -> float:
    return width - 2 * PAD


def side_by_side(left, right, left_width) -> Table:
    t = Table([[left, "", right]], colWidths=[left_width, GAP, WIDTH - left_width - GAP])
    t.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
            ]
        )
    )
    return t


def data_table(rows, widths, *, numeric_from=1) -> Table:
    """The console's plain table: uppercase muted header, hairline row dividers."""
    body = []
    for index, row in enumerate(rows):
        cells = []
        for column, cell in enumerate(row):
            if isinstance(cell, str | int | float):
                if index == 0:
                    name = "head_right" if column >= numeric_from else "head"
                    cell = p(safe(str(cell).upper()), name)
                else:
                    cell = p(safe(cell), "cell_right" if column >= numeric_from else "cell")
            cells.append(cell)
        body.append(cells)
    t = Table(body, colWidths=widths, repeatRows=1)
    t.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 4.5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4.5),
                ("LEFTPADDING", (0, 0), (-1, -1), 4),
                ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                ("LEFTPADDING", (0, 0), (0, -1), 0),
                ("RIGHTPADDING", (-1, 0), (-1, -1), 0),
                ("LINEBELOW", (0, 0), (-1, 0), 0.7, BORDER),
                ("LINEBELOW", (0, 1), (-1, -2), 0.4, BORDER),
            ]
        )
    )
    return t


class Pill(Flowable):
    """A rounded badge, like the console's criticality and delta badges."""

    def __init__(self, text, fg, bg, size=7.2, weight="semibold"):
        super().__init__()
        self.text, self.fg, self.bg, self.size = text, fg, bg, size
        self.font = fonts()[weight]
        self.width = width_of(text, self.font, size) + 10
        self.height = size + 6

    def wrap(self, *_):
        return self.width, self.height

    def draw(self):
        c = self.canv
        c.setFillColor(self.bg)
        c.roundRect(0, 0, self.width, self.height, self.height / 2, stroke=0, fill=1)
        c.setFillColor(self.fg)
        c.setFont(self.font, self.size)
        c.drawString(5, 3.4, self.text)


class Chips(Flowable):
    """Filter chips that wrap over lines, styled like the console's filter bar."""

    HEIGHT, GAP_X, GAP_Y, SIZE = 19, 5, 5, 7.8

    def __init__(self, items, width):
        super().__init__()
        self.items, self.max_width = items, width  # [(label, value, active)]
        self.layout, self.height = self._layout()
        self.width = width

    def _chip_width(self, label_text, value):
        f = fonts()
        return (
            width_of(label_text + "  ", f["regular"], self.SIZE)
            + width_of(value, f["semibold"], self.SIZE)
            + 18
        )

    def _layout(self):
        x, y, placed = 0.0, 0.0, []
        for label_text, value, active in self.items:
            room = self.max_width - self._chip_width(label_text, "")
            value = clip(value, fonts()["semibold"], self.SIZE, room)
            w = min(self._chip_width(label_text, value), self.max_width)
            if x and x + w > self.max_width:
                x, y = 0.0, y + self.HEIGHT + self.GAP_Y
            placed.append((x, y, w, label_text, value, active))
            x += w + self.GAP_X
        return placed, (y + self.HEIGHT if placed else 0)

    def wrap(self, *_):
        return self.width, self.height

    def draw(self):
        c, f = self.canv, fonts()
        for x, y, w, label_text, value, active in self.layout:
            top = self.height - y - self.HEIGHT
            c.setFillColor(tint(PRIMARY, 0.05) if active else CARD)
            c.setStrokeColor(tint(PRIMARY, 0.55) if active else BORDER)
            c.setLineWidth(0.7)
            c.roundRect(x, top, w, self.HEIGHT, 6, stroke=1, fill=1)
            c.setFont(f["regular"], self.SIZE)
            c.setFillColor(MUTED)
            c.drawString(x + 9, top + 6.4, label_text)
            c.setFont(f["semibold"], self.SIZE)
            c.setFillColor(INK)
            c.drawString(
                x + 9 + width_of(label_text + "  ", f["regular"], self.SIZE), top + 6.4, value
            )


class KpiTile(Flowable):
    """A KPI card: uppercase label, large value, delta badge and comparison caption."""

    def __init__(self, name, value, change, good, caption, width, height=78):
        super().__init__()
        self.name, self.value, self.change, self.good = name, value, change, good
        self.caption, self.width, self.height = caption, width, height

    def wrap(self, *_):
        return self.width, self.height

    def draw(self):
        c, f = self.canv, fonts()
        c.setFillColor(CARD)
        c.roundRect(0, 0, self.width, self.height, RADIUS, stroke=0, fill=1)
        c.setFillColor(MUTED)
        c.setFont(f["semibold"], 6.8)
        c.drawString(PAD - 2, self.height - 18, self.name.upper(), charSpace=0.6)
        c.setFillColor(INK)
        size = 20
        while size > 12 and width_of(self.value, f["bold"], size) > self.width - 2 * PAD:
            size -= 1
        c.setFont(f["bold"], size)
        c.drawString(PAD - 2, self.height - 22 - size, self.value)
        y = 12
        x = PAD - 2
        if self.change is not None:
            improving = (self.change > 0) == (self.good == "up")
            flat = abs(self.change) < 0.05
            fg = MUTED if flat else GOOD if improving else PRIMARY
            pill = Pill(fmt_change(self.change), fg, tint(fg, 0.12), size=7)
            pill.canv = c
            c.saveState()
            c.translate(x, y - 3)
            pill.draw()
            c.restoreState()
            x += pill.width + 5
        c.setFillColor(MUTED)
        c.setFont(f["regular"], 6.8)
        c.drawString(x, y, self.caption if self.change is not None else "no comparison")


class StatTiles(Flowable):
    """A row of small grey tiles (count + label + colour dot), like the console's StatTile."""

    def __init__(self, items, width, height=46):
        super().__init__()
        self.items, self.width, self.height = items, width, height  # [(label, value, color)]

    def wrap(self, *_):
        return self.width, self.height

    def draw(self):
        c, f = self.canv, fonts()
        n = len(self.items)
        w = (self.width - (n - 1) * 6) / n
        for i, (name, value, color) in enumerate(self.items):
            x = i * (w + 6)
            c.setFillColor(TILE)
            c.roundRect(x, 0, w, self.height, 8, stroke=0, fill=1)
            c.setFillColor(color)
            c.circle(x + 12, self.height - 14, 3, stroke=0, fill=1)
            c.setFillColor(MUTED)
            c.setFont(f["semibold"], 6.5)
            c.drawString(x + 19, self.height - 16.3, name.upper(), charSpace=0.5)
            c.setFillColor(INK)
            c.setFont(f["bold"], 15)
            c.drawString(x + 9, 10, value)


def logo(c, x, y, size=17):
    """The console's logo: a red rounded square with a white activity line."""
    c.setFillColor(PRIMARY)
    c.roundRect(x, y, size, size, 4, stroke=0, fill=1)
    c.setStrokeColor(colors.white)
    c.setLineWidth(1.3)
    c.setLineJoin(1)
    c.setLineCap(1)
    s = size / 24
    pts = [(4, 12), (8, 12), (10, 18), (14, 6), (16, 12), (20, 12)]
    path = c.beginPath()
    path.moveTo(x + pts[0][0] * s, y + pts[0][1] * s)
    for px, py in pts[1:]:
        path.lineTo(x + px * s, y + py * s)
    c.drawPath(path, stroke=1, fill=0)


# ---------------------------------------------------------------- charts


def nice_step(top: float, *, whole: bool) -> float:
    """A round tick step giving about four gridlines (1, 2, 2.5 or 5 times a power of ten;
    counts skip 2.5 so every tick is a whole number)."""
    raw = top / 4
    magnitude = 10 ** math.floor(math.log10(raw))
    multiples = (1, 2, 5, 10) if whole else (1, 2, 2.5, 5, 10)
    step = next(m * magnitude for m in multiples if raw <= m * magnitude)
    return max(step, 1) if whole else step


def scale(values, *, whole):
    top = max([v for v in values if v is not None] + [0])
    step = nice_step(top, whole=whole) if top > 0 else 1
    return step, step * max(1, math.ceil(top / step))


def axes(d, left, bottom, width, height, step, top, fmt):
    f = fonts()
    ticks = round(top / step)
    for i in range(ticks + 1):
        y = bottom + height * i / ticks
        d.add(
            Line(
                left,
                y,
                left + width,
                y,
                strokeColor=GRID,
                strokeWidth=0.5,
                strokeDashArray=None if i == 0 else [2, 2],
            )
        )
        d.add(
            String(
                left - 5,
                y - 2.3,
                fmt(i * step),
                fontName=f["medium"],
                fontSize=6.3,
                fillColor=MUTED,
                textAnchor="end",
            )
        )


def x_labels(d, points, left, slot, f):
    step = max(1, round(len(points) / 10))
    for i, pt in enumerate(points):
        if i % step == 0:
            d.add(
                String(
                    left + (i + 0.5) * slot,
                    3,
                    pt.timestamp.strftime("%d %b").lstrip("0"),
                    fontName=f["medium"],
                    fontSize=6.3,
                    fillColor=MUTED,
                    textAnchor="middle",
                )
            )


def column_chart(points, values, color, fmt, width, height=128, whole=True) -> Drawing:
    """Rounded daily bars like the console's activity bars."""
    f = fonts()
    d = Drawing(width, height)
    left, bottom = 36, 15
    pw, ph = width - left, height - bottom - 6
    step, top = scale(values, whole=whole)
    axes(d, left, bottom, pw, ph, step, top, fmt)
    slot = pw / max(1, len(values))
    bar = max(1.2, slot * 0.68)
    for i, v in enumerate(values):
        h = ph * (v or 0) / top
        if h > 0:
            r = min(2.2, bar / 2, h / 2)
            d.add(
                Rect(
                    left + i * slot + (slot - bar) / 2,
                    bottom,
                    bar,
                    h,
                    rx=r,
                    ry=r,
                    fillColor=color,
                    strokeColor=None,
                )
            )
    x_labels(d, points, left, slot, f)
    return d


def line_chart(points, values, color, fmt, width, height=104, whole=False) -> Drawing:
    """Line with a soft area fill; days without activity leave a gap."""
    f = fonts()
    d = Drawing(width, height)
    left, bottom = 36, 15
    pw, ph = width - left, height - bottom - 6
    step, top = scale(values, whole=whole)
    axes(d, left, bottom, pw, ph, step, top, fmt)
    slot = pw / max(1, len(values))
    segments, current = [], []
    for i, v in enumerate(values):
        if v is None:
            if current:
                segments.append(current)
            current = []
            continue
        current.append((left + (i + 0.5) * slot, bottom + ph * v / top))
    if current:
        segments.append(current)
    for seg in segments:
        flat = [c for xy in seg for c in xy]
        if len(seg) > 1:
            area = [seg[0][0], bottom, *flat, seg[-1][0], bottom]
            d.add(Polygon(area, fillColor=tint(color, 0.12), strokeColor=None))
            d.add(PolyLine(flat, strokeColor=color, strokeWidth=1.6, strokeLineJoin=1))
        else:
            d.add(Circle(seg[0][0], seg[0][1], 1.6, fillColor=color, strokeColor=None))
    if segments:
        x, y = segments[-1][-1]
        d.add(Circle(x, y, 2.6, fillColor=CARD, strokeColor=color, strokeWidth=1.4))
    x_labels(d, points, left, slot, f)
    return d


def bar_list(names, values, fmt, width, *, bar_colors=None, label_width=118) -> Drawing:
    """Ranked horizontal bars on rounded tracks with the value at the end (BreakdownBars)."""
    f = fonts()
    row, value_width = 17, 52
    d = Drawing(width, row * len(names))
    track = width - label_width - value_width
    top = max([v or 0 for v in values] + [0]) or 1
    for i, (name, value) in enumerate(zip(names, values, strict=True)):
        y = d.height - (i + 1) * row + 5
        color = bar_colors[i] if bar_colors else CHART[0]
        d.add(
            String(
                0,
                y + 0.5,
                clip(name, f["medium"], 7.5, label_width - 8),
                fontName=f["medium"],
                fontSize=7.5,
                fillColor=INK,
            )
        )
        d.add(Rect(label_width, y, track, 6, rx=3, ry=3, fillColor=TILE, strokeColor=None))
        filled = track * (value or 0) / top
        if filled > 0:
            r = min(3, filled / 2)
            d.add(Rect(label_width, y, filled, 6, rx=r, ry=r, fillColor=color, strokeColor=None))
        d.add(
            String(
                width,
                y + 0.5,
                fmt(value),
                fontName=f["semibold"],
                fontSize=7.5,
                fillColor=INK,
                textAnchor="end",
            )
        )
    return d


def donut(values, palette, total_text, caption, size=118) -> Drawing:
    f = fonts()
    d = Drawing(size, size)
    chart = Doughnut()
    chart.x = chart.y = 4
    chart.width = chart.height = size - 8
    chart.data = [max(v, 0) for v in values] or [1]
    chart.labels = None
    chart.innerRadiusFraction = 0.64
    chart.slices.strokeColor = CARD
    chart.slices.strokeWidth = 1.5
    for i, color in enumerate(palette):
        chart.slices[i].fillColor = color
    d.add(chart)
    d.add(
        String(
            size / 2,
            size / 2 + 1,
            total_text,
            fontName=f["bold"],
            fontSize=13,
            fillColor=INK,
            textAnchor="middle",
        )
    )
    d.add(
        String(
            size / 2,
            size / 2 - 10,
            caption,
            fontName=f["medium"],
            fontSize=6.5,
            fillColor=MUTED,
            textAnchor="middle",
        )
    )
    return d


def swatch(color) -> Drawing:
    d = Drawing(8, 8)
    d.add(Rect(0, 0, 8, 8, rx=2, ry=2, fillColor=color, strokeColor=None))
    return d


def sub(text) -> Paragraph:
    return p(safe(text.upper()), "sub")


def labelled(text, chart) -> list:
    """A small uppercase label kept on the same page as its chart (one card row)."""
    return [sub(text), Spacer(1, 4), chart]


# ---------------------------------------------------------------- sections


def describe(values, all_text, *, fmt=label, many="values") -> tuple[str, bool]:
    chosen = filter_values(values)
    if not chosen:
        return all_text, False
    if len(chosen) <= 3:
        return ", ".join(fmt(v) for v in chosen), True
    return f"{len(chosen)} {many}", True


def scope_chips(data: ReportData) -> Chips:
    f, s = data.context.filters, data.summary
    split_text = lambda v: SPLIT_LABEL.get(v, v)  # noqa: E731
    items = [
        ("Period", f"{fmt_day(f.start_date)} – {fmt_day(f.end_date)}", True),
        (
            "Compared with",
            f"{fmt_day(s.previous_period.start_date)} – {fmt_day(s.previous_period.end_date)}",
            False,
        ),
        ("Merchant", *describe(f.merchant_id, "All merchants", many="merchants")),
        ("Category", *describe(f.merchant_category, "All categories", many="categories")),
        ("Channel", *describe(f.payment_channel, "All channels", many="channels")),
        ("Status", *describe(f.transaction_status, "All statuses", many="statuses")),
        ("Data split", *describe(f.source_split, "All data splits", fmt=split_text)),
    ]
    return Chips(items, WIDTH)


def highlights(data: ReportData) -> list[str]:
    s, cur = data.summary, data.summary.current
    items = []
    tx_change = s.change_percent.get("transaction_count")
    items.append(
        f"<b>{fmt_int(cur.transaction_count)}</b> transactions processed by "
        f"<b>{fmt_int(cur.active_merchants)}</b> active merchants"
        + (f" ({fmt_change(tx_change)} vs the previous period)." if tx_change is not None else ".")
    )
    rej_change = s.change_percent.get("declined_rate")
    items.append(
        f"Rejection rate <b>{fmt_pct(cur.declined_rate)}</b> "
        f"({fmt_int(cur.declined_count)} declined)"
        + (f", {fmt_change(rej_change)} vs the previous period." if rej_change is not None else ".")
    )
    active_days = [pt for pt in data.daily if pt.transaction_count]
    if active_days:
        busiest = max(active_days, key=lambda pt: pt.transaction_count)
        items.append(
            f"Busiest day: <b>{busiest.timestamp:%a %d %b %Y}</b> with "
            f"{fmt_int(busiest.transaction_count)} transactions."
        )
        rated = [pt for pt in active_days if pt.transaction_count >= 20 and pt.declined_rate]
        if rated:
            worst = max(rated, key=lambda pt: pt.declined_rate)
            items.append(
                f"Highest daily rejection rate: <b>{fmt_pct(worst.declined_rate)}</b> on "
                f"{worst.timestamp:%d %b %Y}."
            )
    # Rows without a recorded channel are a data-quality group, not a channel to act on.
    channels = [
        c
        for c in data.channels
        if c.transaction_count >= WATCHLIST_MIN_TRANSACTIONS and c.key != "__MISSING__"
    ]
    if len(channels) > 1:
        worst = max(channels, key=lambda c: c.declined_rate or 0)
        items.append(
            f"Payment channel with the highest rejection rate: <b>{safe(label(worst.key))}</b> "
            f"({fmt_pct(worst.declined_rate)})."
        )
    if data.anomalies and data.anomalies.availability == "available":
        total = data.anomalies.total or 0
        urgent = data.anomaly_levels.get("critical", 0) + data.anomaly_levels.get("high", 0)
        items.append(
            f"<b>{fmt_int(total)}</b> anomaly episode{'s' if total != 1 else ''} detected in the "
            f"period, <b>{fmt_int(urgent)}</b> of them critical or high."
        )
    return items


def summary_section(data: ReportData) -> list:
    s, cur, prev = data.summary, data.summary.current, data.summary.previous
    ch = s.change_percent
    accepted = share(cur.accepted_count, cur.transaction_count)
    tile_w = (WIDTH - 3 * GAP) / 4
    caption = "vs previous period"
    tiles = [
        KpiTile(
            "Transactions",
            fmt_int(cur.transaction_count),
            ch.get("transaction_count"),
            "up",
            caption,
            tile_w,
        ),
        KpiTile(
            "Value processed",
            fmt_big(cur.total_amount),
            ch.get("total_amount"),
            "up",
            caption,
            tile_w,
        ),
        KpiTile(
            "Rejection rate",
            fmt_pct(cur.declined_rate),
            ch.get("declined_rate"),
            "down",
            caption,
            tile_w,
        ),
        KpiTile(
            "Active merchants",
            fmt_int(cur.active_merchants),
            ch.get("active_merchants"),
            "up",
            caption,
            tile_w,
        ),
    ]
    row = Table([[tiles[0], "", tiles[1], "", tiles[2], "", tiles[3]]])
    row._argW = [tile_w, GAP, tile_w, GAP, tile_w, GAP, tile_w]
    row.setStyle(
        TableStyle(
            [
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
            ]
        )
    )
    left_w = WIDTH * 0.58
    lines = [
        ["Indicator", "Current", "Previous", "Change"],
        [
            "Transactions",
            fmt_int(cur.transaction_count),
            fmt_int(prev.transaction_count),
            fmt_change(ch.get("transaction_count")),
        ],
        [
            "Value processed",
            fmt_big(cur.total_amount),
            fmt_big(prev.total_amount),
            fmt_change(ch.get("total_amount")),
        ],
        [
            "Average amount",
            fmt_amount(cur.average_amount),
            fmt_amount(prev.average_amount),
            fmt_change(ch.get("average_amount")),
        ],
        [
            "Active merchants",
            fmt_int(cur.active_merchants),
            fmt_int(prev.active_merchants),
            fmt_change(ch.get("active_merchants")),
        ],
        [
            "Accepted",
            fmt_int(cur.accepted_count),
            fmt_int(prev.accepted_count),
            fmt_change(ch.get("accepted_count")),
        ],
        [
            "Declined",
            fmt_int(cur.declined_count),
            fmt_int(prev.declined_count),
            fmt_change(ch.get("declined_count")),
        ],
        [
            "Acceptance rate",
            fmt_pct(accepted),
            fmt_pct(share(prev.accepted_count, prev.transaction_count)),
            "—",
        ],
        [
            "Rejection rate",
            fmt_pct(cur.declined_rate),
            fmt_pct(prev.declined_rate),
            fmt_change(ch.get("declined_rate")),
        ],
    ]
    w = inner(left_w)
    indicators = card(
        "Indicators",
        "Current period against the previous period of equal length",
        [data_table(lines, [w - 168, 58, 58, 52])],
        width=left_w,
    )
    right_w = WIDTH - left_w - GAP
    notes = highlights(data)
    dot = hex_of(PRIMARY)
    bullets = [p(f'<font color="{dot}">&#8226;</font>&nbsp;&nbsp;{n}', "body") for n in notes] or [
        p("No activity in this period.", "note")
    ]
    insights = card("Highlights", "What stands out in this period", bullets, width=right_w)
    return [row, Spacer(1, GAP), side_by_side(indicators, insights, left_w)]


def trends_section(data: ReportData) -> list:
    points = data.daily
    if not any(pt.transaction_count for pt in points):
        return [card("Activity over time", None, [p("No transactions in this period.", "note")])]
    w = inner()
    body = [
        labelled(
            "Daily transactions",
            column_chart(points, [pt.transaction_count for pt in points], CHART[0], fmt_int, w),
        ),
        labelled(
            "Daily value processed",
            line_chart(points, [num(pt.total_amount) for pt in points], CHART[2], fmt_big, w),
        ),
        labelled(
            "Daily rejection rate",
            line_chart(
                points,
                [pt.declined_rate if pt.transaction_count else None for pt in points],
                PRIMARY,
                lambda v: fmt_pct(v, 0),
                w,
            ),
        ),
    ]
    return [card("Activity over time", "Per day · Algiers time", body)]


def outcomes_section(data: ReportData) -> list:
    rows = [r for r in data.outcomes if r.transaction_count]
    if not rows:
        return [card("Transaction outcomes", None, [p("No transactions in this period.", "note")])]
    total = sum(r.transaction_count for r in rows)
    palette = [CHART[i % len(CHART)] for i in range(len(rows))]
    chart_w = 128
    legend_w = inner() - chart_w
    legend = data_table(
        [["", "Status", "Transactions", "Share", "Value"]]
        + [
            [
                swatch(color),
                label(r.key),
                fmt_int(r.transaction_count),
                fmt_pct(share(r.transaction_count, total)),
                fmt_big(r.total_amount),
            ]
            for r, color in zip(rows, palette, strict=True)
        ],
        [14, legend_w - 14 - 210, 76, 60, 74],
        numeric_from=2,
    )
    layout = Table(
        [
            [
                donut([r.transaction_count for r in rows], palette, fmt_int(total), "transactions"),
                legend,
            ]
        ],
        colWidths=[chart_w, legend_w],
    )
    layout.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ]
        )
    )
    return [card("Transaction outcomes", "How payments ended", [layout])]


def group_section(title, rows: list[GroupMetrics], noun: str, color) -> list:
    rows = [r for r in rows if r.transaction_count]
    if not rows:
        return [card(title, None, [p("No transactions in this period.", "note")])]
    total = sum(r.transaction_count for r in rows)
    top = rows[:10]
    w = inner()
    body = [
        labelled(
            f"Transactions by {noun}" + (" · top 10" if len(rows) > 10 else ""),
            bar_list(
                [label(r.key) for r in top],
                [r.transaction_count for r in top],
                fmt_int,
                w,
                bar_colors=[color] * len(top),
            ),
        ),
        data_table(
            [[noun, "Transactions", "Share", "Value", "Avg amount", "Rejection"]]
            + [
                [
                    label(r.key),
                    fmt_int(r.transaction_count),
                    fmt_pct(share(r.transaction_count, total)),
                    fmt_big(r.total_amount),
                    fmt_amount(r.average_amount),
                    fmt_pct(r.declined_rate),
                ]
                for r in rows[:25]
            ],
            [w - 300, 64, 46, 64, 70, 56],
        ),
    ]
    if len(rows) > 25:
        body.append(p(f"{len(rows) - 25} smaller {noun} groups not listed.", "note"))
    return [card(title, f"Volume, value and rejections by {noun}", body)]


def merchants_section(data: ReportData) -> list:
    rows = [r for r in data.merchants if r.transaction_count]
    if not rows:
        return [card("Merchants", None, [p("No merchant activity in this period.", "note")])]
    w = inner()
    by_value = sorted(rows, key=lambda r: num(r.total_amount) or 0, reverse=True)[:10]
    leaders = card(
        "Top merchants by value",
        f"{fmt_int(len(rows))} merchants recorded at least one transaction in the period",
        [
            bar_list(
                [r.key for r in by_value],
                [num(r.total_amount) for r in by_value],
                fmt_big,
                w,
                bar_colors=[CHART[0]] * len(by_value),
            ),
            data_table(
                [["Merchant", "Transactions", "Value", "Avg amount", "Rejection"]]
                + [
                    [
                        p(safe(r.key), "cell_strong"),
                        fmt_int(r.transaction_count),
                        fmt_big(r.total_amount),
                        fmt_amount(r.average_amount),
                        fmt_pct(r.declined_rate),
                    ]
                    for r in by_value
                ],
                [w - 256, 64, 64, 70, 58],
            ),
        ],
    )
    watch = sorted(
        (r for r in rows if r.transaction_count >= WATCHLIST_MIN_TRANSACTIONS),
        key=lambda r: (r.declined_rate or 0, r.declined_count),
        reverse=True,
    )[:10]
    critical = hex_of(LEVEL_COLOR["critical"])
    watch_rows = [
        [
            [
                p(safe(r.key), "cell_strong"),
                p(f"{fmt_int(r.transaction_count)} tx · {fmt_big(r.total_amount)}", "note"),
            ],
            [
                p(
                    f'<font color="{critical}"><b>{fmt_pct(r.declined_rate)}</b></font>',
                    "cell_right",
                ),
                p(f"{fmt_int(r.declined_count)} declined", "note"),
            ],
        ]
        for r in watch
    ]
    if watch_rows:
        watch_table = Table(watch_rows, colWidths=[w - 90, 90])
        watch_table.setStyle(
            TableStyle(
                [
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 0),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                    ("TOPPADDING", (0, 0), (-1, -1), 5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                    ("LINEBELOW", (0, 0), (-1, -2), 0.4, BORDER),
                ]
            )
        )
        for row in watch_table._cellvalues:
            row[1][1].style = style(
                "note-right", fontSize=7.5, leading=10, textColor=MUTED, alignment=2
            )
        watch_body = [watch_table]
    else:
        watch_body = [p("No merchant reached the activity threshold.", "note")]
    watchlist = card(
        "Merchant watchlist",
        f"Highest rejection rates (merchants with at least {WATCHLIST_MIN_TRANSACTIONS} "
        "transactions)",
        watch_body,
    )
    return [leaders, Spacer(1, GAP), CondPageBreak(150), watchlist]


def anomalies_section(data: ReportData) -> list:
    title = "Anomalies"
    page = data.anomalies
    f = data.context.filters
    notes = []
    if data.evaluated_through and data.evaluated_through < f.end_date:
        notes.append(
            p(
                f"Confirmed results through {fmt_day(data.evaluated_through)} (Algiers). "
                "Activity after that date is awaiting detection.",
                "note",
            )
        )
    if f.payment_channel or f.transaction_status:
        # Episodes are merchant-days: they cannot be split by channel or transaction status.
        notes.append(
            p(
                "Anomaly episodes cover whole merchant-days, so the payment channel and "
                "transaction status filters do not apply to this section.",
                "note",
            )
        )
    if page is None or page.availability != "available":
        return [
            card(
                title,
                None,
                notes
                + [
                    p(
                        "The anomaly detection engine has not published results yet, so this "
                        "section is empty. Activity figures above are unaffected.",
                        "note",
                    )
                ],
            )
        ]
    total = page.total or 0
    if not total:
        return [
            card(
                title,
                None,
                notes + [p("No anomaly episodes were detected for this period and these filters.")],
            )
        ]
    w = inner()
    kinds = sorted(data.anomaly_types, key=lambda k: data.anomaly_types[k], reverse=True)
    overview = card(
        title,
        f"{fmt_int(total)} episodes (consecutive flagged merchant-days) overlap the report period",
        notes
        + [
            StatTiles(
                [
                    (lvl, fmt_int(data.anomaly_levels.get(lvl, 0)), LEVEL_COLOR[lvl])
                    for lvl in CRITICALITY_ORDER
                ],
                w,
            ),
            labelled(
                "By anomaly type",
                bar_list(
                    [ANOMALY_TYPE_LABEL[k] for k in kinds],
                    [data.anomaly_types[k] for k in kinds],
                    fmt_int,
                    w,
                    bar_colors=[CHART[1]] * len(kinds),
                ),
            ),
        ],
    )
    rows = [["Merchant", "Type", "Criticality", "Period", "Days", "Score"]]
    for a in page.items:
        period = fmt_day(a.period.start_date)
        if a.period.end_date and a.period.end_date != a.period.start_date:
            period += f" – {fmt_day(a.period.end_date)}"
        color = LEVEL_COLOR[a.criticality]
        rows.append(
            [
                p(safe(a.merchant_id), "cell_strong"),
                ANOMALY_TYPE_LABEL.get(a.anomaly_type, a.anomaly_type),
                Pill(a.criticality.capitalize(), color, tint(color, 0.12)),
                period,
                fmt_int(a.days) if a.days else "—",
                f"{a.score * 100:.0f}",
            ]
        )
    episodes = card(
        f"Highest-scoring episodes · top {min(TOP_ANOMALIES, total)}",
        "Ranked by engine score (0–100)",
        [data_table(rows, [w - 352, 104, 62, 122, 30, 34], numeric_from=4)],
    )
    return [overview, Spacer(1, GAP), CondPageBreak(160), episodes]


RENDERERS = {
    "summary": summary_section,
    "trends": trends_section,
    "outcomes": outcomes_section,
    "channels": lambda d: group_section("Payment channels", d.channels, "channel", CHART[0]),
    "categories": lambda d: group_section(
        "Merchant categories", d.categories, "category", CHART[2]
    ),
    "merchants": merchants_section,
    "anomalies": anomalies_section,
}


# ---------------------------------------------------------------- document


def render_pdf(data: ReportData) -> bytes:
    f = data.context.filters
    period = f"{fmt_day(f.start_date)} – {fmt_day(f.end_date)}"
    generated = data.generated_at.astimezone(LOCAL).strftime("%d %b %Y, %H:%M").lstrip("0")
    font = fonts()

    def decorate(canvas, doc):
        canvas.saveState()
        canvas.setFillColor(BACKGROUND)
        canvas.rect(0, 0, PAGE_W, PAGE_H, stroke=0, fill=1)
        top = PAGE_H - 11 * mm
        logo(canvas, MARGIN, top - 4)
        canvas.setFillColor(INK)
        canvas.setFont(font["bold"], 9)
        canvas.drawString(MARGIN + 23, top + 4, "SATIM Monitor")
        canvas.setFillColor(MUTED)
        canvas.setFont(font["regular"], 6.8)
        canvas.drawString(MARGIN + 23, top - 4, "Payment anomaly intelligence")
        canvas.setFont(font["medium"], 7.5)
        canvas.drawRightString(PAGE_W - MARGIN, top + 4, "Network overview report")
        canvas.setFont(font["regular"], 7)
        canvas.drawRightString(PAGE_W - MARGIN, top - 4, period)
        canvas.setFont(font["regular"], 6.8)
        canvas.drawString(MARGIN, 8 * mm, f"Internal use · generated {generated} (Algiers time)")
        canvas.drawRightString(PAGE_W - MARGIN, 8 * mm, f"Page {doc.page}")
        canvas.restoreState()

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=MARGIN,
        rightMargin=MARGIN,
        topMargin=22 * mm,
        bottomMargin=15 * mm,
        title=f"SATIM network overview report {period}",
        author="SATIM Monitor",
        subject="Payment network activity and anomaly report",
    )
    freshness = data.context.freshness
    story = [
        p("Network overview", "title"),
        Spacer(1, 2),
        p(f"How SATIM merchants are doing · {safe(period)}", "lead"),
        Spacer(1, 9),
        scope_chips(data),
        Spacer(1, 6),
        p(
            f"Data version {safe(data.context.version)} · latest transaction "
            f"{fmt_day(freshness.latest_transaction_at)} · pipeline "
            f"{safe(freshness.state.replace('_', ' '))}. All figures are computed by the "
            "monitoring backend from the cleaned dataset; amounts are shown as recorded "
            "(the source data has no currency field).",
            "note",
        ),
        Spacer(1, GAP),
    ]
    for section in data.sections:
        story += [*RENDERERS[section](data), Spacer(1, GAP)]
    doc.build(story, onFirstPage=decorate, onLaterPages=decorate)
    return buffer.getvalue()
