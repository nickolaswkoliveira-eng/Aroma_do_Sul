from datetime import date, timedelta

from plotly.graph_objects import Figure

from utils.palette import chart_colors
from utils.theme import is_dark

WEEKDAYS = ["Seg", "Ter", "Qua", "Qui", "Sex", "Sab", "Dom"]
MONTHS = ["Jan", "Fev", "Mar", "Abr", "Mai", "Jun", "Jul", "Ago", "Set", "Out", "Nov", "Dez"]


def format_sales_series(orders: list, period: str, start: date | None = None,
                        end: date | None = None) -> tuple[list[str], list[float]]:
    if not orders:
        return [], []
    totals: dict[str, float] = {}
    for order in orders:
        created = order.created_at
        if period == "Dia":
            label = created.strftime("%H:00")
        elif period == "Semana":
            label = WEEKDAYS[created.weekday()]
        elif period == "Ano":
            label = f"{MONTHS[created.month - 1]}/{created.year}"
        elif period == "Personalizado":
            label = created.strftime("%d/%m/%Y")
        else:
            label = created.strftime("%d/%m")
        totals[label] = totals.get(label, 0.0) + order.total

    if start is not None and end is not None and period == "Dia":
        labels = [f"{hour:02d}:00" for hour in range(24)]
    elif start is not None and end is not None and period == "Semana":
        labels = [WEEKDAYS[index] for index in range(start.weekday(), end.weekday() + 1)]
    elif start is not None and end is not None and period == "Ano":
        labels = [f"{MONTHS[month - 1]}/{start.year}" for month in range(1, end.month + 1)]
    elif start is not None and end is not None and period in ("Mês", "Personalizado"):
        date_format = "%d/%m/%Y" if period == "Personalizado" else "%d/%m"
        labels = [
            (start + timedelta(days=offset)).strftime(date_format)
            for offset in range((end - start).days + 1)
        ]
    elif period == "Dia":
        labels = sorted(totals, key=lambda value: int(value[:2]))
    elif period == "Semana":
        labels = WEEKDAYS
    elif period == "Ano":
        labels = sorted(totals, key=lambda label: (int(label.split("/")[1]), MONTHS.index(label.split("/")[0])))
    else:
        date_format = "%d/%m/%Y" if period == "Personalizado" else "%d/%m"
        date_by_label = {order.created_at.strftime(date_format): order.created_at.date() for order in orders}
        labels = sorted(totals, key=lambda label: date_by_label[label])
    return labels, [totals.get(label, 0.0) for label in labels]


def apply_chart_theme(figure: Figure, single_point: bool = False) -> Figure:
    dark = is_dark()
    ink, muted, surface = ("#F4E9D8", "#BBA993", "#2A2019") if dark else ("#30251D", "#75685B", "#FFFFFF")
    line = "244,233,216" if dark else "74,53,39"
    figure.update_layout(
        template="plotly_dark" if dark else "plotly_white",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font={"color": ink, "family": "Inter, system-ui, sans-serif"},
        colorway=chart_colors(),
        separators=",.",  # decimal "," e milhar "." (padrão brasileiro) nos rótulos e no hover
        hoverlabel={"bgcolor": surface, "font": {"color": ink}, "bordercolor": "#C2A06C"},
        margin={"l": 12, "r": 12, "t": 28, "b": 12},
        xaxis={"gridcolor": f"rgba({line},0.12)", "linecolor": f"rgba({line},0.30)",
               "tickfont": {"color": muted}, "title": {"font": {"color": muted}}},
        yaxis={"gridcolor": f"rgba({line},0.12)", "linecolor": f"rgba({line},0.30)",
               "tickfont": {"color": muted}, "title": {"font": {"color": muted}}},
    )
    if single_point:
        figure.update_traces(mode="lines+markers+text", marker={"size": 16}, textposition="top center",
                             selector={"type": "scatter"})
        figure.update_layout(yaxis={"visible": False, "showgrid": False, "zeroline": False},
                             xaxis={"type": "category", "showgrid": False, "showline": False})
    else:
        figure.update_traces(marker={"size": 8}, selector={"type": "scatter"})
    return figure


def sparkline_svg(values: list[float], uid: str, label: str = "") -> str:
    """Mini-gráfico de linha em SVG (área em degradê + ponto pulsante no último valor), sem dependências."""
    if len(values) < 2 or not any(values):
        return ""
    width, height, pad = 120.0, 36.0, 4.0
    low, high = min(values), max(values)
    span = (high - low) or 1.0
    step = width / (len(values) - 1)
    points = [(index * step, height - pad - (value - low) / span * (height - 2 * pad)) for index, value in enumerate(values)]
    line = " ".join(f"{x:.1f},{y:.1f}" for x, y in points)
    area = f"0,{height:.0f} {line} {width:.0f},{height:.0f}"
    last_y = points[-1][1] / height * 100
    caption = f'<span class="kpi-spark-label">{label}</span>' if label else ""
    return (
        '<div class="kpi-spark">'
        f'<svg viewBox="0 0 {width:.0f} {height:.0f}" preserveAspectRatio="none" aria-hidden="true">'
        f'<defs><linearGradient id="sp-{uid}" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0" stop-color="#C2A06C" stop-opacity=".55"/><stop offset="1" stop-color="#C2A06C" stop-opacity="0"/>'
        f'</linearGradient></defs><polygon points="{area}" fill="url(#sp-{uid})"/>'
        f'<polyline class="kpi-spark-line" points="{line}" pathLength="1" fill="none" stroke="#C2A06C" stroke-width="2" '
        'stroke-linejoin="round" stroke-linecap="round" vector-effect="non-scaling-stroke"/></svg>'
        f'<span class="kpi-spark-dot" style="top:{last_y:.1f}%"></span>{caption}</div>'
    )


def meter_html(fraction: float, tone: str = "warn") -> str:
    """Barra de progresso fina e animada (fração de 0 a 1)."""
    percent = max(0.0, min(1.0, fraction)) * 100
    return f'<div class="kpi-meter kpi-meter--{tone}"><span style="--p:{percent:.0f}%"></span></div>'