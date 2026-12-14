"""Server-side rendering of dashboards for exports and scheduled reports:
PNG (matplotlib), PDF (reportlab), PPTX (python-pptx with native, editable charts), CSV
(with spreadsheet formula-injection neutralization)."""

from __future__ import annotations

import csv
import io
import math
from datetime import UTC, datetime
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.ticker import FuncFormatter  # noqa: E402

# Validated categorical palette (fixed order, colorblind-checked) - same as the web client.
PALETTE = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
TEXT = "#191919"
TEXT2 = "#666666"
GRID = "#e6e6e6"
FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r", "\n")


# ---------------------------------------------------------------- formatting


def fmt_value(v: Any, fmt: dict[str, Any] | None = None, compact: bool | None = None) -> str:
    if v is None:
        return "—"
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return str(v)
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return "—"
    fmt = fmt or {}
    style = fmt.get("style", "number")
    decimals = int(fmt.get("decimals", 0 if style != "percent" else 1))
    use_compact = fmt.get("compact", False) if compact is None else compact
    if style == "percent":
        return f"{v * 100:,.{decimals}f}%"
    symbol = {"USD": "$", "EUR": "€", "GBP": "£", "INR": "₹", "JPY": "¥"}.get(fmt.get("currency", "USD"), "") if style == "currency" else ""
    neg = v < 0
    a = abs(v)
    if use_compact and a >= 1000:
        for div, suf in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")):
            if a >= div:
                s = f"{a / div:.1f}{suf}"
                break
    else:
        s = f"{a:,.{decimals}f}"
    return f"{'-' if neg else ''}{symbol}{s}"


def safe_csv_cell(v: Any) -> Any:
    """Neutralize CSV/formula injection (OWASP): text cells beginning with = + - @ TAB CR are
    prefixed with a single quote so spreadsheet apps treat them as text. Numbers are untouched."""
    if isinstance(v, str) and v.startswith(FORMULA_PREFIXES):
        return "'" + v
    return v


def to_csv(columns: list[str], rows: list[list[Any]]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, quoting=csv.QUOTE_MINIMAL, lineterminator="\r\n")
    w.writerow([safe_csv_cell(c) for c in columns])
    for r in rows:
        w.writerow([safe_csv_cell("" if v is None else v) for v in r])
    return ("﻿" + buf.getvalue()).encode("utf-8")


# ---------------------------------------------------------------- widget data shaping


def labels_for(widget: dict[str, Any], res: dict[str, Any], calc_names: dict[str, str] | None = None) -> tuple[list[str], list[str]]:
    """Human labels for dimension and measure columns of an aggregate result."""
    q = widget.get("query") or {}
    dims = [d.get("field", "") + (f" ({d['granularity']})" if d.get("granularity") else "") for d in q.get("dimensions") or []]
    meas = []
    for m in q.get("measures") or [{"agg": "count"}]:
        if m.get("calc"):
            meas.append(m["calc"])
        elif not m.get("field"):
            meas.append("Records")
        else:
            agg = (m.get("agg") or "sum").replace("_", " ")
            meas.append(f"{agg.title()} of {m['field']}")
    return dims, meas


def pivot(res: dict[str, Any]) -> tuple[list[Any], list[str], dict[str, list[Any]]]:
    """For results with a breakdown column (d0, b0, m0) -> categories, series names, values."""
    cats: list[Any] = []
    series: list[str] = []
    data: dict[tuple[Any, str], Any] = {}
    for row in res["rows"]:
        c, b, v = row[0], row[1], row[2]
        if c not in cats:
            cats.append(c)
        b = "(blank)" if b is None else str(b)
        if b not in series:
            series.append(b)
        data[(c, b)] = v
    return cats, series, {s: [data.get((c, s)) for c in cats] for s in series}


def _has_breakdown(widget: dict[str, Any]) -> bool:
    return bool((widget.get("query") or {}).get("breakdown"))


def _cat_label(v: Any) -> str:
    if v is None:
        return "(blank)"
    s = str(v)
    return s[:10] if len(s) >= 10 and s[4:5] == "-" and s[7:8] == "-" else s[:40]


# ---------------------------------------------------------------- PNG (matplotlib)


def _style_axes(ax) -> None:
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(GRID)
    ax.tick_params(colors=TEXT2, labelsize=8, length=0)
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)


def render_widget_png(widget: dict[str, Any], res: dict[str, Any] | None, width: float = 8, height: float = 4.2,
                      dpi: int = 160) -> bytes:
    t = widget["type"]
    fmt = (widget.get("options") or {}).get("format") or {}
    colors = (widget.get("options") or {}).get("colors") or PALETTE
    fig, ax = plt.subplots(figsize=(width, height), dpi=dpi)
    fig.patch.set_facecolor("white")
    title = widget.get("title") or ""
    res, target_series = split_target(res) if t != "kpi" else (res, None)
    try:
        if res is None or (t != "kpi" and not res.get("rows")):
            ax.axis("off")
            ax.text(0.5, 0.5, "No data for the current filters", ha="center", va="center", color=TEXT2, fontsize=11)
        elif t == "kpi":
            ax.axis("off")
            ax.text(0.02, 0.62, fmt_value(res.get("value"), fmt, compact=True), fontsize=34, fontweight="bold", color=TEXT,
                    transform=ax.transAxes)
            ch = res.get("change")
            if isinstance(ch, (int, float)):
                arrow = "▲" if ch >= 0 else "▼"
                ax.text(0.02, 0.32, f"{arrow} {abs(ch) * 100:.1f}% vs previous {res.get('granularity', 'period')}",
                        fontsize=11, color="#006c10" if ch >= 0 else "#c03030", transform=ax.transAxes)
            kt = kpi_target(widget, res)
            if kt is not None:
                tv, tl = kt
                val = res.get("value")
                status = "" if not isinstance(val, (int, float)) else (" · on track" if val >= tv else " · below")
                ax.text(0.02, 0.12, f"{tl}: {fmt_value(tv, fmt, compact=True)}{status}", fontsize=10, color=TEXT2,
                        transform=ax.transAxes)
        elif t in ("donut", "pie"):
            labels = [_cat_label(r[0]) for r in res["rows"]][:8]
            vals = [max(float(r[-1] or 0), 0) for r in res["rows"]][:8]
            wedges, _ = ax.pie(vals, colors=colors[: len(vals)], startangle=90, counterclock=False,
                               wedgeprops={"width": 0.38 if t == "donut" else 1, "edgecolor": "white", "linewidth": 2})
            ax.legend(wedges, [f"{lab}  {fmt_value(v, fmt, True)}" for lab, v in zip(labels, vals, strict=True)],
                      loc="center left", bbox_to_anchor=(1, 0.5), frameon=False, fontsize=8, labelcolor=TEXT)
            ax.set_aspect("equal")
        elif t == "scatter":
            xs = [r[-2] for r in res["rows"]]
            ys = [r[-1] for r in res["rows"]]
            ax.scatter(xs, ys, s=28, color=colors[0], alpha=0.8, edgecolors="white", linewidths=1)
            _style_axes(ax)
            dims, meas = labels_for(widget, res)
            ax.set_xlabel(meas[0] if meas else "", color=TEXT2, fontsize=9)
            ax.set_ylabel(meas[1] if len(meas) > 1 else "", color=TEXT2, fontsize=9)
        elif t in ("table", "records"):
            ax.axis("off")
            dims, meas = labels_for(widget, res)
            header = (dims + meas)[: len(res["columns"])] if t == "table" else res["columns"]
            rows = [[fmt_value(v, fmt if i >= len(dims) else None, True) if isinstance(v, (int, float)) else _cat_label(v)
                     for i, v in enumerate(r)] for r in res["rows"][:15]]
            tbl = ax.table(cellText=rows, colLabels=header, loc="upper center", cellLoc="left", colLoc="left")
            tbl.auto_set_font_size(False)
            tbl.set_fontsize(7.5)
            for (r, _c), cell in tbl.get_celld().items():
                cell.set_edgecolor(GRID)
                if r == 0:
                    cell.set_text_props(fontweight="bold", color=TEXT)
                    cell.set_facecolor("#f5f5f5")
        elif t == "insights" or t == "text":
            ax.axis("off")
            lines = res.get("lines") if isinstance(res, dict) else []
            ax.text(0, 1, "\n".join("• " + x for x in (lines or [])[:8]), va="top", fontsize=9, color=TEXT, wrap=True)
        else:
            _render_cartesian(ax, widget, res, fmt, colors, target_series)
    finally:
        fig.suptitle(title, x=0.01, ha="left", fontsize=12, fontweight="bold", color=TEXT)
        fig.tight_layout(rect=(0, 0, 1, 0.95))
        buf = io.BytesIO()
        fig.savefig(buf, format="png", facecolor="white")
        plt.close(fig)
    return buf.getvalue()


def split_target(res: dict[str, Any] | None) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Remove the data-driven target column (fields[kind=target]) from an aggregate result so chart code only
    sees dimensions/breakdown/measures. Returns (result_without_target, {"label", "values"} | None)."""
    if not res or not res.get("fields") or not res.get("rows"):
        return res, None
    idx = [i for i, f in enumerate(res["fields"]) if f.get("kind") == "target"]
    if not idx:
        return res, None
    i = idx[0]
    keep = [j for j in range(len(res["fields"])) if j != i]
    out = {**res, "fields": [res["fields"][j] for j in keep],
           "columns": [res["columns"][j] for j in keep] if res.get("columns") else res.get("columns"),
           "rows": [[r[j] for j in keep] for r in res["rows"]]}
    return out, {"label": res["fields"][i].get("label") or "Target", "values": [r[i] for r in res["rows"]]}


def kpi_target(widget: dict[str, Any], res: dict[str, Any]) -> tuple[float, str] | None:
    """KPI target: data-driven (res.target.value) wins over a fixed options.target."""
    t = res.get("target") if isinstance(res, dict) else None
    if isinstance(t, dict) and isinstance(t.get("value"), (int, float)):
        return float(t["value"]), str(t.get("label") or "Target")
    tv, tl = target_of(widget.get("options") or {})
    return (tv, tl) if tv is not None else None


def _render_cartesian(ax, widget: dict[str, Any], res: dict[str, Any], fmt: dict[str, Any], colors: list[str],
                      target_series: dict[str, Any] | None = None) -> None:
    t = widget["type"]
    opts = widget.get("options") or {}
    horizontal = t in ("bar", "stacked_bar") and not opts.get("swap_axes") or (t in ("column", "stacked_column") and opts.get("swap_axes"))
    if t == "map":
        horizontal = True  # static exports render geographic widgets as ranked bars
    _style_axes(ax)
    yfmt = FuncFormatter(lambda v, _p: fmt_value(v, fmt, compact=True))
    dims, meas = labels_for(widget, res)
    if _has_breakdown(widget):
        cats, series, data = pivot(res)
        labels = [_cat_label(c) for c in cats]
        x = list(range(len(cats)))
        bottom = [0.0] * len(cats)
        stacked = t.startswith("stacked") or t in ("column", "bar")
        for i, s in enumerate(series[:8]):
            vals = [float(v or 0) for v in data[s]]
            c = colors[i % len(colors)]
            if t in ("line", "area"):
                ax.plot(x, vals, color=c, linewidth=2, label=s)
                if t == "area":
                    ax.fill_between(x, vals, alpha=0.15, color=c)
            elif horizontal:
                ax.barh(x, vals, left=bottom if stacked else None, color=c, label=s, edgecolor="white", linewidth=1)
            else:
                ax.bar(x, vals, bottom=bottom if stacked else None, color=c, label=s, edgecolor="white", linewidth=1)
            bottom = [b + v for b, v in zip(bottom, vals, strict=True)]
        _ticks(ax, labels, bool(horizontal))
        ax.legend(frameon=False, fontsize=8, loc="upper left", ncol=min(len(series), 4), labelcolor=TEXT)
    else:
        rows = res["rows"]
        labels = [_cat_label(r[0]) for r in rows]
        x = list(range(len(rows)))
        nmeas = len(rows[0]) - len(dims) if rows else 0
        for mi in range(max(nmeas, 1)):
            vals = [float(r[len(dims) + mi] or 0) for r in rows]
            c = colors[mi % len(colors)]
            name = meas[mi] if mi < len(meas) else ""
            as_line = t in ("line", "area") or (t == "combo" and mi in (opts.get("line_measures") or [1]))
            if as_line:
                ax.plot(x, vals, color=c, linewidth=2, marker="o" if len(x) < 30 else None, markersize=4, label=name)
                if t == "area":
                    ax.fill_between(x, vals, alpha=0.15, color=c)
            elif horizontal:
                ax.barh(x, vals, color=c, label=name, height=0.7)
            else:
                width = 0.8 / max(nmeas if t != "combo" else 1, 1)
                off = (mi - (nmeas - 1) / 2) * width if t != "combo" else 0
                ax.bar([i + off for i in x], vals, width=width, color=c, label=name)
        if target_series:
            tvals = [float(v) if isinstance(v, (int, float)) else float("nan") for v in target_series["values"]]
            if horizontal:
                ax.scatter(tvals, x, marker="|", s=220, color=TEXT, linewidths=2, label=target_series["label"], zorder=3)
            else:
                ax.plot(x, tvals, color=TEXT, linestyle="--", linewidth=1.5, marker="_", markersize=14,
                        label=target_series["label"], zorder=3)
        _ticks(ax, labels, bool(horizontal))
        if nmeas > 1 or target_series:
            ax.legend(frameon=False, fontsize=8, loc="upper left", labelcolor=TEXT)
    tv, tl = target_of(opts)
    if tv is not None:
        (ax.axvline if horizontal else ax.axhline)(tv, color=TEXT, linestyle="--", linewidth=1)
        ax.text(*((tv, 0) if horizontal else (0, tv)), f" {tl} {fmt_value(tv, fmt, True)}", va="bottom", fontsize=8,
                color=TEXT)
    (ax.xaxis if horizontal else ax.yaxis).set_major_formatter(yfmt)
    if horizontal:
        ax.invert_yaxis()
        ax.grid(axis="x", color=GRID, linewidth=0.8)
        ax.grid(axis="y", visible=False)


def target_of(opts: dict[str, Any]) -> tuple[float | None, str]:
    """Widget target line. The editor stores ``target: number`` + ``target_label``; older configs used
    ``target: {value, label}``. Anything else (blank, text) means no target."""
    t = opts.get("target")
    label = str(opts.get("target_label") or "Target")
    if isinstance(t, dict):
        label = str(t.get("label") or label)
        t = t.get("value")
    if isinstance(t, bool) or not isinstance(t, (int, float, str)):
        return None, label
    try:
        v = float(t)
    except ValueError:
        return None, label
    return (v, label) if v == v and abs(v) != float("inf") else (None, label)


def _ticks(ax, labels: list[str], horizontal: bool) -> None:
    n = len(labels)
    step = max(1, math.ceil(n / (20 if horizontal else 12)))
    idx = list(range(0, n, step))
    if horizontal:
        ax.set_yticks(idx)
        ax.set_yticklabels([labels[i] for i in idx])
    else:
        ax.set_xticks(idx)
        ax.set_xticklabels([labels[i] for i in idx], rotation=30 if n > 6 else 0, ha="right" if n > 6 else "center")


# ---------------------------------------------------------------- PDF (reportlab)


def build_pdf(title: str, subtitle: str, items: list[dict[str, Any]]) -> bytes:
    """items: {"widget": w, "result": r, "png": bytes|None, "insights": [...]}"""
    from reportlab.lib import colors as rl_colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import cm
    from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    buf = io.BytesIO()
    page = landscape(A4)
    doc = SimpleDocTemplate(buf, pagesize=page, leftMargin=1.5 * cm, rightMargin=1.5 * cm, topMargin=1.2 * cm,
                            bottomMargin=1.2 * cm, title=title, author="AIDash")
    ss = getSampleStyleSheet()
    h1 = ParagraphStyle("h1", parent=ss["Heading1"], fontSize=18, textColor=rl_colors.HexColor(TEXT), spaceAfter=2)
    small = ParagraphStyle("s", parent=ss["Normal"], fontSize=8.5, textColor=rl_colors.HexColor(TEXT2))
    body = ParagraphStyle("b", parent=ss["Normal"], fontSize=9.5, leading=13, textColor=rl_colors.HexColor(TEXT))
    kpi_v = ParagraphStyle("kv", parent=ss["Normal"], fontSize=17, leading=20, textColor=rl_colors.HexColor(TEXT), fontName="Helvetica-Bold")
    story: list[Any] = [Paragraph(_esc(title), h1), Paragraph(_esc(subtitle), small), Spacer(1, 10)]
    kpis = [it for it in items if it["widget"]["type"] == "kpi"]
    if kpis:
        cells = []
        for it in kpis[:6]:
            r = it.get("result") or {}
            fmt = (it["widget"].get("options") or {}).get("format") or {}
            ch = r.get("change")
            delta = f"{'▲' if ch >= 0 else '▼'} {abs(ch) * 100:.1f}% vs prev. {r.get('granularity', '')}" if isinstance(ch, (int, float)) else ""
            kt = kpi_target(it["widget"], r)
            if kt is not None:
                delta = (delta + " · " if delta else "") + f"{kt[1]}: {fmt_value(kt[0], fmt, compact=True)}"
            cells.append([Paragraph(_esc(it["widget"].get("title", "")), small),
                          Paragraph(_esc(fmt_value(r.get("value"), fmt, compact=True)), kpi_v),
                          Paragraph(_esc(delta), small)])
        width = (page[0] - 3 * cm) / len(cells)
        t = Table([cells], colWidths=[width] * len(cells))
        t.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.5, rl_colors.HexColor(GRID)),
                               ("INNERGRID", (0, 0), (-1, -1), 0.5, rl_colors.HexColor(GRID)),
                               ("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 8),
                               ("BOTTOMPADDING", (0, 0), (-1, -1), 8)]))
        story += [t, Spacer(1, 12)]
    charts = [it for it in items if it.get("png")]
    usable = page[0] - 3 * cm
    row: list[Any] = []
    grid: list[list[Any]] = []
    for it in charts:
        img = Image(io.BytesIO(it["png"]), width=usable / 2 - 6, height=(usable / 2 - 6) * 4.2 / 8)
        row.append(img)
        if len(row) == 2:
            grid.append(row)
            row = []
    if row:
        grid.append(row + [""])
    if grid:
        t = Table(grid, colWidths=[usable / 2] * 2)
        t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("BOTTOMPADDING", (0, 0), (-1, -1), 10)]))
        story.append(t)
    for it in items:
        if it.get("insights"):
            story += [Spacer(1, 8), Paragraph("Key insights", ParagraphStyle("h2", parent=ss["Heading2"], fontSize=13))]
            for ins in it["insights"]:
                story.append(Paragraph("• " + _esc(ins.get("text", "")), body))
            break
    story += [Spacer(1, 12), Paragraph(_esc(f"Generated by AIDash on {datetime.now(UTC).strftime('%Y-%m-%d %H:%M UTC')}. "
                                            "Figures reflect the filters listed above."), small)]
    doc.build(story)
    return buf.getvalue()


def _esc(s: str) -> str:
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# ---------------------------------------------------------------- PPTX (python-pptx)


def build_pptx(title: str, subtitle: str, items: list[dict[str, Any]]) -> bytes:
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData, XyChartData
    from pptx.dml.color import RGBColor
    from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION
    from pptx.util import Emu, Inches, Pt

    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    blank = prs.slide_layouts[6]

    def text(slide, s, left, top, width, height, size=14, bold=False, color=TEXT):
        tb = slide.shapes.add_textbox(left, top, width, height)
        tf = tb.text_frame
        tf.word_wrap = True
        p = tf.paragraphs[0]
        p.text = s
        p.font.size = Pt(size)
        p.font.bold = bold
        p.font.color.rgb = RGBColor.from_string(color.lstrip("#"))
        return tf

    s = prs.slides.add_slide(blank)
    text(s, title, Inches(0.8), Inches(2.6), Inches(11.5), Inches(1.2), 36, True)
    text(s, subtitle, Inches(0.8), Inches(3.8), Inches(11.5), Inches(1), 14, False, TEXT2)

    kpis = [it for it in items if it["widget"]["type"] == "kpi"]
    if kpis:
        s = prs.slides.add_slide(blank)
        text(s, "Key metrics", Inches(0.6), Inches(0.4), Inches(12), Inches(0.8), 24, True)
        n = min(len(kpis), 4)
        w = (13.333 - 1.2) / n
        for i, it in enumerate(kpis[:4]):
            r = it.get("result") or {}
            fmt = (it["widget"].get("options") or {}).get("format") or {}
            left = Inches(0.6 + i * w)
            text(s, it["widget"].get("title", ""), left, Inches(2.2), Inches(w - 0.2), Inches(0.5), 13, False, TEXT2)
            text(s, fmt_value(r.get("value"), fmt, True), left, Inches(2.7), Inches(w - 0.2), Inches(1), 32, True)
            ch = r.get("change")
            if isinstance(ch, (int, float)):
                text(s, f"{'▲' if ch >= 0 else '▼'} {abs(ch) * 100:.1f}% vs previous {r.get('granularity', '')}",
                     left, Inches(3.7), Inches(w - 0.2), Inches(0.5), 12, False, "#006c10" if ch >= 0 else "#c03030")
            kt = kpi_target(it["widget"], r)
            if kt is not None:
                text(s, f"{kt[1]}: {fmt_value(kt[0], fmt, True)}", left, Inches(4.2), Inches(w - 0.2), Inches(0.5), 12,
                     False, TEXT2)

    chart_types = {"line": XL_CHART_TYPE.LINE_MARKERS, "area": XL_CHART_TYPE.AREA, "bar": XL_CHART_TYPE.BAR_CLUSTERED,
                   "column": XL_CHART_TYPE.COLUMN_CLUSTERED, "stacked_bar": XL_CHART_TYPE.BAR_STACKED,
                   "stacked_column": XL_CHART_TYPE.COLUMN_STACKED, "donut": XL_CHART_TYPE.DOUGHNUT,
                   "pie": XL_CHART_TYPE.PIE, "combo": XL_CHART_TYPE.COLUMN_CLUSTERED, "map": XL_CHART_TYPE.BAR_CLUSTERED}
    for it in items:
        w = it["widget"]
        r = it.get("result")
        t = w["type"]
        if t in ("kpi", "insights", "text") or not r or not r.get("rows"):
            continue
        r, tser = split_target(r)
        assert r is not None
        s = prs.slides.add_slide(blank)
        text(s, w.get("title", ""), Inches(0.6), Inches(0.35), Inches(12), Inches(0.8), 22, True)
        dims, meas = labels_for(w, r)
        x, y, cx, cy = Inches(0.6), Inches(1.2), Inches(12.1), Inches(5.9)
        if t == "scatter":
            xy = XyChartData()
            ser = xy.add_series(f"{meas[0]} vs {meas[1]}" if len(meas) > 1 else "Values")
            for row in r["rows"][:500]:
                if isinstance(row[-2], (int, float)) and isinstance(row[-1], (int, float)):
                    ser.add_data_point(row[-2], row[-1])
            ch = s.shapes.add_chart(XL_CHART_TYPE.XY_SCATTER, x, y, cx, cy, xy).chart
        elif t in chart_types:
            cd = CategoryChartData()
            if _has_breakdown(w):
                cats, series, data = pivot(r)
                cd.categories = [_cat_label(c) for c in cats]
                for name in series[:8]:
                    cd.add_series(name, [float(v) if v is not None else None for v in data[name]])
            else:
                rows = r["rows"][:200]
                cd.categories = [_cat_label(row[0]) for row in rows]
                nm = len(rows[0]) - len(dims) if rows else 0
                for mi in range(nm if t not in ("donut", "pie") else 1):
                    cd.add_series(meas[mi] if mi < len(meas) else f"Series {mi + 1}",
                                  [float(row[len(dims) + mi]) if isinstance(row[len(dims) + mi], (int, float)) else None for row in rows])
                if tser and t not in ("donut", "pie"):
                    cd.add_series(tser["label"], [float(v) if isinstance(v, (int, float)) else None
                                                  for v in tser["values"][: len(rows)]])
            ch = s.shapes.add_chart(chart_types[t], x, y, cx, cy, cd).chart
        else:  # tables
            rows = r["rows"][:18]
            header = (dims + meas) if t == "table" else r["columns"]
            ncols = min(len(rows[0]) if rows else len(header), 10)
            tbl = s.shapes.add_table(len(rows) + 1, ncols, x, y, cx, Emu(int(cy * min(1, (len(rows) + 1) / 18)))).table
            for c in range(ncols):
                tbl.cell(0, c).text = str(header[c] if c < len(header) else "")
            fmt = (w.get("options") or {}).get("format") or {}
            for ri, row in enumerate(rows, start=1):
                for c in range(ncols):
                    v = row[c]
                    tbl.cell(ri, c).text = fmt_value(v, fmt, True) if isinstance(v, (int, float)) and c >= len(dims) else _cat_label(v)
                    tbl.cell(ri, c).text_frame.paragraphs[0].font.size = Pt(10)
            continue
        ch.has_legend = len(ch.plots[0].series) > 1 or t in ("donut", "pie")
        if ch.has_legend:
            ch.legend.position = XL_LEGEND_POSITION.BOTTOM
            ch.legend.include_in_layout = False
            ch.legend.font.size = Pt(10)
        for i, ser in enumerate(ch.plots[0].series):
            if t in ("donut", "pie"):
                for pi, point in enumerate(ser.points):
                    point.format.fill.solid()
                    point.format.fill.fore_color.rgb = RGBColor.from_string(PALETTE[pi % len(PALETTE)].lstrip("#"))
            else:
                fill = ser.format.fill if t not in ("line",) else None
                if fill is not None:
                    fill.solid()
                    fill.fore_color.rgb = RGBColor.from_string(PALETTE[i % len(PALETTE)].lstrip("#"))
                ser.format.line.color.rgb = RGBColor.from_string(PALETTE[i % len(PALETTE)].lstrip("#"))
        if hasattr(ch, "font"):
            ch.font.size = Pt(10)

    for it in items:
        if it.get("insights"):
            s = prs.slides.add_slide(blank)
            text(s, "Key insights", Inches(0.6), Inches(0.4), Inches(12), Inches(0.8), 24, True)
            tf = text(s, "", Inches(0.6), Inches(1.3), Inches(12), Inches(5.6), 14)
            for i, ins in enumerate(it["insights"][:8]):
                p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
                p.text = "• " + ins.get("text", "")
                p.font.size = Pt(14)
                p.space_after = Pt(8)
            break
    out = io.BytesIO()
    prs.save(out)
    return out.getvalue()
