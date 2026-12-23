"""Zero-dependency pure-Python PDF 1.4 generator for clinical & LLM-friendly diet reports."""

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import zlib

from app.database import _build_daily_summary
from app.models import MealResponse, UserProfile

PAGE_WIDTH = 595.28  # A4 portrait width in points
PAGE_HEIGHT = 841.89  # A4 portrait height in points
MARGIN_X = 42.0
MARGIN_TOP = 44.0
MARGIN_BOTTOM = 52.0
CONTENT_WIDTH = PAGE_WIDTH - (2 * MARGIN_X)

PROFILE_LABELS = {
    "diabetes": "Diabetes (control glucémico estricto)",
    "prediabetes": "Prediabetes (control glucémico)",
    "weight_loss": "Pérdida de peso",
    "general": "Nutrición general y macros",
}

SOURCE_LABELS = {
    "ai_text": "IA texto",
    "ai_photo": "IA foto",
    "barcode": "Código de barras",
    "manual": "Manual",
}

GLYCEMIC_LABELS = {
    "green": "Glucemia OK",
    "yellow": "Glucemia cerca del límite",
    "red": "Glucemia superada",
}

CALORIE_LABELS = {
    "green": "Calorías OK",
    "yellow": "Calorías cerca del límite",
    "red": "Calorías superadas",
}

MEAL_LIGHT_LABELS = {
    "green": "Bajo impacto",
    "yellow": "Impacto medio",
    "red": "Riesgo pico",
}

# Editorial palette (RGB 0..1)
COLOR_INK = (0.094, 0.094, 0.106)       # #18181B
COLOR_MUTED = (0.322, 0.322, 0.357)     # #52525B
COLOR_LIGHT_BG = (0.961, 0.961, 0.965)  # #F5F5F6
COLOR_BORDER = (0.894, 0.894, 0.906)    # #E4E4E7
COLOR_ACCENT = (0.114, 0.306, 0.847)    # #1D4ED8
COLOR_ACCENT_BG = (0.937, 0.965, 1.0)   # #EFF6FF
COLOR_WHITE = (1.0, 1.0, 1.0)
TRAFFIC_COLORS = {
    "green": (0.086, 0.639, 0.290),   # #16A34A
    "yellow": (0.706, 0.325, 0.035),  # #B45309
    "red": (0.863, 0.149, 0.149),     # #DC2626
}

_UNICODE_REPLACEMENTS = {
    "\u2014": "-",
    "\u2013": "-",
    "\u2018": "'",
    "\u2019": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u2022": "-",
    "\u2026": "...",
    "\u2192": "->",
    "\u2264": "<=",
    "\u2265": ">=",
    "\u00a0": " ",
}


def _sanitize_text(text: str) -> str:
    """Normalize punctuation and strip unsupported glyphs for WinAnsiEncoding (cp1252)."""
    cleaned = str(text)
    for src, dst in _UNICODE_REPLACEMENTS.items():
        cleaned = cleaned.replace(src, dst)
    return cleaned.encode("cp1252", errors="ignore").decode("cp1252")


def _pdf_escape(text: str) -> bytes:
    """Encode cp1252 text as a PDF literal string byte sequence."""
    raw = _sanitize_text(text).encode("cp1252", errors="ignore")
    out = bytearray()
    for byte in raw:
        if byte in (0x28, 0x29, 0x5C):  # '(', ')', '\'
            out.append(0x5C)
        out.append(byte)
    return bytes(out)


def _estimate_text_width(text: str, font_size: float, bold: bool = False) -> float:
    """Approximate Helvetica string width in points for clean word wrapping."""
    scale = 1.05 if bold else 1.0
    width = 0.0
    for ch in text:
        if ch in "iljtfI.,:;!|' ":
            width += 0.29
        elif ch in "mwMW@":
            width += 0.84
        elif ch.isupper():
            width += 0.68
        elif ch.isdigit():
            width += 0.56
        else:
            width += 0.53
    return width * font_size * scale


def _wrap_text(text: str, max_width: float, font_size: float, bold: bool = False) -> list[str]:
    """Wrap sanitized text into lines that fit within max_width points."""
    cleaned = _sanitize_text(text)
    lines: list[str] = []
    for paragraph in cleaned.splitlines() or [""]:
        words = paragraph.split()
        if not words:
            lines.append("")
            continue
        current = words[0]
        for word in words[1:]:
            candidate = f"{current} {word}"
            if _estimate_text_width(candidate, font_size, bold=bold) <= max_width:
                current = candidate
            else:
                lines.append(current)
                current = word
        lines.append(current)
    return lines


class _PdfCanvas:
    """Minimal multi-page PDF 1.4 builder with Helvetica & Helvetica-Bold (WinAnsiEncoding)."""

    def __init__(self) -> None:
        self._pages: list[list[bytes]] = []
        self._y: float = PAGE_HEIGHT - MARGIN_TOP
        self.new_page()

    def new_page(self) -> None:
        self._pages.append([])
        self._y = PAGE_HEIGHT - MARGIN_TOP

    @property
    def current_ops(self) -> list[bytes]:
        return self._pages[-1]

    @property
    def y(self) -> float:
        return self._y

    def set_y(self, new_y: float) -> None:
        self._y = new_y

    def advance(self, dy: float) -> None:
        self._y -= dy

    def ensure_space(self, needed_height: float) -> None:
        if self._y - needed_height < MARGIN_BOTTOM:
            self.new_page()

    def draw_rect(
        self,
        x: float,
        y_bottom: float,
        width: float,
        height: float,
        fill_rgb: tuple[float, float, float] | None = None,
        stroke_rgb: tuple[float, float, float] | None = None,
        line_width: float = 0.6,
    ) -> None:
        ops: list[bytes] = [b"q"]
        if fill_rgb is not None:
            ops.append(f"{fill_rgb[0]:.3f} {fill_rgb[1]:.3f} {fill_rgb[2]:.3f} rg".encode("ascii"))
        if stroke_rgb is not None:
            ops.append(f"{line_width:.2f} w".encode("ascii"))
            ops.append(f"{stroke_rgb[0]:.3f} {stroke_rgb[1]:.3f} {stroke_rgb[2]:.3f} RG".encode("ascii"))
        ops.append(f"{x:.2f} {y_bottom:.2f} {width:.2f} {height:.2f} re".encode("ascii"))
        if fill_rgb is not None and stroke_rgb is not None:
            ops.append(b"B")
        elif fill_rgb is not None:
            ops.append(b"f")
        else:
            ops.append(b"S")
        ops.append(b"Q")
        self.current_ops.append(b" ".join(ops))

    def draw_line(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        rgb: tuple[float, float, float] = COLOR_BORDER,
        line_width: float = 0.6,
    ) -> None:
        cmd = (
            f"q {line_width:.2f} w {rgb[0]:.3f} {rgb[1]:.3f} {rgb[2]:.3f} RG "
            f"{x1:.2f} {y1:.2f} m {x2:.2f} {y2:.2f} l S Q"
        )
        self.current_ops.append(cmd.encode("ascii"))

    def draw_text(
        self,
        x: float,
        y: float,
        text: str,
        size: float = 9.5,
        bold: bool = False,
        rgb: tuple[float, float, float] = COLOR_INK,
    ) -> None:
        font_ref = b"/F2" if bold else b"/F1"
        escaped = _pdf_escape(text)
        cmd = (
            b"q "
            + f"{rgb[0]:.3f} {rgb[1]:.3f} {rgb[2]:.3f} rg ".encode("ascii")
            + b"BT "
            + font_ref
            + f" {size:.2f} Tf 1 0 0 1 {x:.2f} {y:.2f} Tm (".encode("ascii")
            + escaped
            + b") Tj ET Q"
        )
        self.current_ops.append(cmd)

    def draw_wrapped(
        self,
        text: str,
        x: float = MARGIN_X,
        max_width: float = CONTENT_WIDTH,
        size: float = 9.0,
        bold: bool = False,
        rgb: tuple[float, float, float] = COLOR_INK,
        line_height: float | None = None,
    ) -> None:
        lh = line_height if line_height is not None else size * 1.4
        for line in _wrap_text(text, max_width, size, bold=bold):
            self.ensure_space(lh)
            self.draw_text(x, self._y, line, size=size, bold=bold, rgb=rgb)
            self._y -= lh

    def render_bytes(self) -> bytes:
        total_pages = len(self._pages)
        footer_note = (
            "Valores estimados mediante IA (Gemini), Open Food Facts o registro manual. "
            "Documento orientativo para revisión médica o nutricional."
        )
        for idx, page_ops in enumerate(self._pages, start=1):
            y_line = MARGIN_BOTTOM - 14.0
            line_cmd = (
                f"q 0.50 w {COLOR_BORDER[0]:.3f} {COLOR_BORDER[1]:.3f} {COLOR_BORDER[2]:.3f} RG "
                f"{MARGIN_X:.2f} {y_line:.2f} m {PAGE_WIDTH - MARGIN_X:.2f} {y_line:.2f} l S Q"
            ).encode("ascii")
            page_ops.append(line_cmd)

            note_cmd = (
                b"q "
                + f"{COLOR_MUTED[0]:.3f} {COLOR_MUTED[1]:.3f} {COLOR_MUTED[2]:.3f} rg ".encode("ascii")
                + f"BT /F1 7.20 Tf 1 0 0 1 {MARGIN_X:.2f} {y_line - 12.0:.2f} Tm (".encode("ascii")
                + _pdf_escape(footer_note)
                + b") Tj ET Q"
            )
            page_ops.append(note_cmd)

            page_label = f"Página {idx} de {total_pages}"
            page_x = PAGE_WIDTH - MARGIN_X - _estimate_text_width(page_label, 7.5)
            num_cmd = (
                b"q "
                + f"{COLOR_MUTED[0]:.3f} {COLOR_MUTED[1]:.3f} {COLOR_MUTED[2]:.3f} rg ".encode("ascii")
                + f"BT /F1 7.50 Tf 1 0 0 1 {page_x:.2f} {y_line - 12.0:.2f} Tm (".encode("ascii")
                + _pdf_escape(page_label)
                + b") Tj ET Q"
            )
            page_ops.append(num_cmd)

        # Build PDF objects:
        # 1: Catalog, 2: Pages, 3: Font F1 (Helvetica), 4: Font F2 (Helvetica-Bold)
        # Then for each page: content stream obj, page obj
        objects: list[bytes] = []
        page_obj_ids: list[int] = []

        # Reserve placeholders for 1..4
        objects.append(b"")  # 1: Catalog
        objects.append(b"")  # 2: Pages
        objects.append(
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
        )  # 3: F1
        objects.append(
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>"
        )  # 4: F2

        for page_ops in self._pages:
            stream_data = zlib.compress(b"\n".join(page_ops))
            content_obj_id = len(objects) + 1
            objects.append(
                f"<< /Length {len(stream_data)} /Filter /FlateDecode >>\nstream\n".encode("ascii")
                + stream_data
                + b"\nendstream"
            )
            page_obj_id = len(objects) + 1
            page_obj_ids.append(page_obj_id)
            objects.append(
                (
                    f"<< /Type /Page /Parent 2 0 R "
                    f"/MediaBox [0 0 {PAGE_WIDTH:.2f} {PAGE_HEIGHT:.2f}] "
                    f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> "
                    f"/Contents {content_obj_id} 0 R >>"
                ).encode("ascii")
            )

        kids_str = " ".join(f"{pid} 0 R" for pid in page_obj_ids)
        objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
        objects[1] = f"<< /Type /Pages /Kids [{kids_str}] /Count {len(page_obj_ids)} >>".encode("ascii")

        out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets: list[int] = [0]  # object 0 is free
        for obj_id, obj_body in enumerate(objects, start=1):
            offsets.append(len(out))
            out.extend(f"{obj_id} 0 obj\n".encode("ascii"))
            out.extend(obj_body)
            out.extend(b"\nendobj\n")

        xref_offset = len(out)
        out.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
        out.extend(b"0000000000 65535 f \n")
        for offset in offsets[1:]:
            out.extend(f"{offset:010d} 00000 n \n".encode("ascii"))

        out.extend(
            (
                f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
                f"startxref\n{xref_offset}\n%%EOF\n"
            ).encode("ascii")
        )
        return bytes(out)


def _fmt_num(val: float) -> str:
    """Format floats cleanly (drop .0 when integer)."""
    rounded = round(val, 1)
    if rounded.is_integer():
        return str(int(rounded))
    return f"{rounded:.1f}"


def _last_sunday(year: int, month: int) -> date:
    """Return the last Sunday of the given month (EU DST rule)."""
    next_month = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    last_day = next_month - timedelta(days=1)
    offset = (last_day.weekday() + 1) % 7  # Sunday -> 0
    return last_day - timedelta(days=offset)


def _to_madrid_time(dt: datetime) -> datetime:
    """Convert a datetime to Europe/Madrid local time, with stdlib CET/CEST fallback."""
    utc_dt = dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    try:
        return utc_dt.astimezone(ZoneInfo("Europe/Madrid"))
    except ZoneInfoNotFoundError:
        dst_start = datetime.combine(_last_sunday(utc_dt.year, 3), datetime.min.time(), tzinfo=timezone.utc) + timedelta(hours=1)
        dst_end = datetime.combine(_last_sunday(utc_dt.year, 10), datetime.min.time(), tzinfo=timezone.utc) + timedelta(hours=1)
        offset_hours = 2 if dst_start <= utc_dt < dst_end else 1
        return utc_dt.astimezone(timezone(timedelta(hours=offset_hours)))


def generate_diet_report_pdf(
    user: UserProfile,
    meals: list[MealResponse],
    start_date: date,
    end_date: date,
) -> bytes:
    """Generate a structured, clinical & LLM-readable PDF diet report for a date range."""
    canvas = _PdfCanvas()
    goals = user.goals
    profile_label = PROFILE_LABELS.get(goals.health_profile, goals.health_profile)
    now_local = _to_madrid_time(datetime.now(timezone.utc))
    generated_str = now_local.strftime("%Y-%m-%d %H:%M")
    today_local = now_local.date()
    period_str = (
        start_date.isoformat()
        if start_date == end_date
        else f"{start_date.isoformat()} a {end_date.isoformat()}"
    )

    # Top dark editorial header banner
    header_h = 62.0
    header_bottom = canvas.y - header_h + 12.0
    canvas.draw_rect(MARGIN_X, header_bottom, CONTENT_WIDTH, header_h, fill_rgb=COLOR_INK)
    canvas.draw_text(
        MARGIN_X + 14.0,
        header_bottom + header_h - 22.0,
        "Informe Nutricional y de Glucemia",
        size=15.0,
        bold=True,
        rgb=COLOR_WHITE,
    )
    user_display = f"@{user.username}" if user.username and user.username != "local" else "Usuario local"
    canvas.draw_text(
        MARGIN_X + 14.0,
        header_bottom + 22.0,
        f"Paciente: {user_display}  |  Perfil: {profile_label}",
        size=8.8,
        rgb=(0.86, 0.86, 0.90),
    )
    canvas.draw_text(
        MARGIN_X + 14.0,
        header_bottom + 9.0,
        f"Periodo: {period_str}  |  Generado: {generated_str}",
        size=8.3,
        rgb=(0.70, 0.70, 0.76),
    )
    canvas.set_y(header_bottom - 14.0)

    # Patient daily goals card
    goals_box_h = 52.0
    goals_bottom = canvas.y - goals_box_h
    canvas.draw_rect(
        MARGIN_X,
        goals_bottom,
        CONTENT_WIDTH,
        goals_box_h,
        fill_rgb=COLOR_LIGHT_BG,
        stroke_rgb=COLOR_BORDER,
    )
    canvas.draw_text(
        MARGIN_X + 10.0,
        goals_bottom + goals_box_h - 14.0,
        "OBJETIVOS DIARIOS CONFIGURADOS",
        size=8.0,
        bold=True,
        rgb=COLOR_MUTED,
    )
    canvas.draw_text(
        MARGIN_X + 10.0,
        goals_bottom + 22.0,
        (
            f"Calorías: {_fmt_num(goals.daily_calorie_limit)} kcal  |  "
            f"Carbs netos: {_fmt_num(goals.daily_carb_limit_g)} g  |  "
            f"Carga glucémica: {_fmt_num(goals.daily_glycemic_load_limit)}  |  "
            f"Límite por comida: {_fmt_num(goals.meal_carb_limit_g)} g carbs netos"
        ),
        size=8.6,
        rgb=COLOR_INK,
    )
    canvas.draw_text(
        MARGIN_X + 10.0,
        goals_bottom + 9.0,
        (
            f"Proteína objetivo: {_fmt_num(goals.daily_protein_goal_g)} g  |  "
            f"Grasas límite: {_fmt_num(goals.daily_fat_limit_g)} g  |  "
            f"Fibra objetivo: {_fmt_num(goals.daily_fiber_goal_g)} g"
        ),
        size=8.6,
        rgb=COLOR_INK,
    )
    canvas.set_y(goals_bottom - 14.0)

    # Group meals by date (already ordered oldest first)
    by_day: dict[date, list[MealResponse]] = defaultdict(list)
    for meal in meals:
        by_day[meal.eaten_date].append(meal)
    sorted_days = sorted(by_day.keys())

    if not sorted_days:
        canvas.draw_wrapped(
            "No hay comidas registradas en el periodo seleccionado.",
            size=10.0,
            rgb=COLOR_MUTED,
        )
        return canvas.render_bytes()

    # Period summary box (exclude partial current day from multi-day averages)
    day_summaries = [_build_daily_summary(day, by_day[day], goals) for day in sorted_days]
    closed_summaries = [s for s in day_summaries if s.target_date < today_local]
    excluded_today = len(closed_summaries) > 0 and len(closed_summaries) < len(day_summaries)
    avg_source = closed_summaries if excluded_today else day_summaries
    num_days = len(day_summaries)
    avg_days = len(avg_source)

    avg_cal = sum(s.total_calories for s in avg_source) / avg_days
    avg_carbs = sum(s.total_carbs_g for s in avg_source) / avg_days
    avg_net_carbs = sum(s.total_net_carbs_g for s in avg_source) / avg_days
    avg_fiber = sum(s.total_fiber_g for s in avg_source) / avg_days
    avg_prot = sum(s.total_protein_g for s in avg_source) / avg_days
    avg_fat = sum(s.total_fat_g for s in avg_source) / avg_days
    avg_gl = sum(s.total_glycemic_load for s in avg_source) / avg_days
    days_over_gluc = sum(1 for s in avg_source if s.traffic_light == "red")
    days_over_cal = sum(1 for s in avg_source if s.calorie_traffic_light == "red")

    summary_h = 54.0
    summary_bottom = canvas.y - summary_h
    canvas.draw_rect(
        MARGIN_X,
        summary_bottom,
        CONTENT_WIDTH,
        summary_h,
        fill_rgb=COLOR_ACCENT_BG,
        stroke_rgb=COLOR_BORDER,
    )
    summary_header = (
        f"RESUMEN DEL PERIODO ({num_days} {'día' if num_days == 1 else 'días'} con registros · {len(meals)} comidas"
        + (f" · media sobre {avg_days} días cerrados, excl. hoy)" if excluded_today else ")")
    )
    canvas.draw_text(
        MARGIN_X + 10.0,
        summary_bottom + summary_h - 14.0,
        summary_header,
        size=8.0,
        bold=True,
        rgb=COLOR_ACCENT,
    )
    avg_prefix = "Media días cerrados" if excluded_today else ("Total del día" if avg_days == 1 else "Media diaria")
    canvas.draw_text(
        MARGIN_X + 10.0,
        summary_bottom + 24.0,
        (
            f"{avg_prefix}: {_fmt_num(avg_cal)} kcal  |  "
            f"Carbs totales {_fmt_num(avg_carbs)} g (netos {_fmt_num(avg_net_carbs)} g)  |  "
            f"Fibra {_fmt_num(avg_fiber)} g  |  CG {_fmt_num(avg_gl)}"
        ),
        size=8.6,
        rgb=COLOR_INK,
    )
    canvas.draw_text(
        MARGIN_X + 10.0,
        summary_bottom + 10.0,
        (
            f"Proteína {_fmt_num(avg_prot)} g  |  Grasas {_fmt_num(avg_fat)} g  |  "
            f"Días sobre límite glucemia: {days_over_gluc}/{avg_days}  |  "
            f"Días sobre límite calorías: {days_over_cal}/{avg_days}"
        ),
        size=8.6,
        rgb=COLOR_INK,
    )
    canvas.set_y(summary_bottom - 18.0)

    # Day-by-day breakdown
    for day, summary in zip(sorted_days, day_summaries):
        day_meals = by_day[day]
        canvas.ensure_space(80.0)

        bar_h = 36.0
        bar_bottom = canvas.y - bar_h
        canvas.draw_rect(MARGIN_X, bar_bottom, CONTENT_WIDTH, bar_h, fill_rgb=COLOR_LIGHT_BG)
        canvas.draw_rect(MARGIN_X, bar_bottom, 3.5, bar_h, fill_rgb=COLOR_ACCENT)

        day_title = f"Fecha: {day.isoformat()}  ({summary.meal_count} {'comida' if summary.meal_count == 1 else 'comidas'})"
        canvas.draw_text(MARGIN_X + 10.0, bar_bottom + 22.0, day_title, size=10.0, bold=True, rgb=COLOR_INK)

        gluc_status = GLYCEMIC_LABELS.get(summary.traffic_light, summary.traffic_light)
        cal_status = CALORIE_LABELS.get(summary.calorie_traffic_light, summary.calorie_traffic_light)
        status_text = f"{gluc_status}  ·  {cal_status}"
        status_x = PAGE_WIDTH - MARGIN_X - _estimate_text_width(status_text, 8.2, bold=True) - 8.0
        status_color = (
            TRAFFIC_COLORS["red"]
            if "red" in (summary.traffic_light, summary.calorie_traffic_light)
            else TRAFFIC_COLORS["yellow"]
            if "yellow" in (summary.traffic_light, summary.calorie_traffic_light)
            else TRAFFIC_COLORS["green"]
        )
        canvas.draw_text(status_x, bar_bottom + 22.0, status_text, size=8.2, bold=True, rgb=status_color)

        totals_line = (
            f"Totales: {_fmt_num(summary.total_calories)}/{_fmt_num(summary.daily_calorie_limit)} kcal  |  "
            f"Carbs netos {_fmt_num(summary.total_net_carbs_g)}/{_fmt_num(summary.daily_carb_limit_g)} g  |  "
            f"CG {_fmt_num(summary.total_glycemic_load)}/{_fmt_num(summary.daily_glycemic_load_limit)}  |  "
            f"Prot {_fmt_num(summary.total_protein_g)} g  |  "
            f"Grasas {_fmt_num(summary.total_fat_g)} g  |  "
            f"Fibra {_fmt_num(summary.total_fiber_g)} g"
        )
        canvas.draw_text(MARGIN_X + 10.0, bar_bottom + 8.0, totals_line, size=8.0, rgb=COLOR_MUTED)
        canvas.set_y(bar_bottom - 12.0)

        for meal in day_meals:
            canvas.ensure_space(56.0)
            src_label = SOURCE_LABELS.get(meal.source, meal.source)
            light_label = MEAL_LIGHT_LABELS.get(meal.traffic_light, meal.traffic_light)
            light_color = TRAFFIC_COLORS.get(meal.traffic_light, COLOR_INK)
            time_str = _to_madrid_time(meal.created_at).strftime("%H:%M")

            # Meal title + badge
            badge_text = f"[{light_label}]"
            badge_w = _estimate_text_width(badge_text, 8.2, bold=True)
            title_max_w = CONTENT_WIDTH - badge_w - 16.0
            title_lines = _wrap_text(f"{meal.name}  ({src_label}, {time_str})", title_max_w, 9.5, bold=True)
            for idx_line, tline in enumerate(title_lines):
                canvas.ensure_space(13.0)
                canvas.draw_text(MARGIN_X + 4.0, canvas.y, tline, size=9.5, bold=True, rgb=COLOR_INK)
                if idx_line == 0:
                    canvas.draw_text(
                        PAGE_WIDTH - MARGIN_X - badge_w - 2.0,
                        canvas.y,
                        badge_text,
                        size=8.2,
                        bold=True,
                        rgb=light_color,
                    )
                canvas.advance(12.5)

            # Full nutrition breakdown
            macros_text = (
                f"Peso: {_fmt_num(meal.grams)} g  |  "
                f"Calorías: {_fmt_num(meal.calories)} kcal  |  "
                f"Carbs totales: {_fmt_num(meal.carbs_g)} g  |  "
                f"Fibra: {_fmt_num(meal.fiber_g)} g  |  "
                f"Carbs netos: {_fmt_num(meal.net_carbs_g)} g  |  "
                f"Prot: {_fmt_num(meal.protein_g)} g  |  "
                f"Grasas: {_fmt_num(meal.fat_g)} g  |  "
                f"IG: {_fmt_num(meal.glycemic_index)}  |  "
                f"CG: {_fmt_num(meal.glycemic_load)}"
            )
            canvas.draw_wrapped(
                macros_text,
                x=MARGIN_X + 8.0,
                max_width=CONTENT_WIDTH - 12.0,
                size=8.2,
                rgb=COLOR_MUTED,
                line_height=11.5,
            )

            # Ingredient quantities estimated by Gemini
            if meal.ingredients:
                canvas.ensure_space(14.0)
                canvas.draw_text(
                    MARGIN_X + 8.0,
                    canvas.y,
                    "Desglose de ingredientes y cantidades estimadas:",
                    size=8.0,
                    bold=True,
                    rgb=COLOR_INK,
                )
                canvas.advance(11.0)
                for ing in meal.ingredients:
                    extra_macros = ""
                    if ing.calories > 0 or ing.protein_g > 0 or ing.fat_g > 0:
                        extra_macros = (
                            f"{_fmt_num(ing.calories)} kcal, "
                            f"Prot {_fmt_num(ing.protein_g)} g, Grasas {_fmt_num(ing.fat_g)} g, "
                        )
                    ing_line = (
                        f"- {ing.name}: {_fmt_num(ing.grams)} g  "
                        f"({extra_macros}Carbs {_fmt_num(ing.carbs_g)} g, Fibra {_fmt_num(ing.fiber_g)} g, IG {_fmt_num(ing.glycemic_index)})"
                    )
                    canvas.draw_wrapped(
                        ing_line,
                        x=MARGIN_X + 16.0,
                        max_width=CONTENT_WIDTH - 20.0,
                        size=8.0,
                        rgb=COLOR_INK,
                        line_height=10.8,
                    )

            # Alert & Gemini advice
            if meal.alert_message:
                canvas.draw_wrapped(
                    f"Impacto: {meal.alert_message}",
                    x=MARGIN_X + 8.0,
                    max_width=CONTENT_WIDTH - 12.0,
                    size=8.0,
                    rgb=light_color,
                    line_height=11.0,
                )
            if meal.advice:
                canvas.draw_wrapped(
                    f"Consejo: {meal.advice}",
                    x=MARGIN_X + 8.0,
                    max_width=CONTENT_WIDTH - 12.0,
                    size=8.0,
                    rgb=COLOR_MUTED,
                    line_height=11.0,
                )

            canvas.advance(4.0)
            canvas.draw_line(MARGIN_X + 4.0, canvas.y, PAGE_WIDTH - MARGIN_X - 4.0, canvas.y, rgb=COLOR_BORDER, line_width=0.4)
            canvas.advance(9.0)

        canvas.advance(6.0)

    return canvas.render_bytes()
