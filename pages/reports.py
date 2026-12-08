from datetime import date, timedelta
from io import BytesIO
from itertools import accumulate
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

from components.layout import metric_card, section_heading
from components.charts import apply_chart_theme, format_sales_series
from models.entities import (
    CashMovement, CashSession, Category, Comanda, ComandaOrder, ComandaPayment, Order, OrderItem, Payable,
    Product, Receivable, Stock,
)
from services.domain import cmv_for_period, product_unit_costs, purchase_recommendations, stock_level
from utils.clock import day_range, local_today
from utils.formatting import currency, date_only, date_time
from utils.palette import chart_colors, chart_scale
from utils.revenue_labels import SOLD_LABEL
from utils.session_state import persistent_date_input, persistent_segmented_control

REPORTS = ["Vendas", "Produtos", "Horários", "Caixa", "Estoque", "Financeiro", "DRE"]
REPORT_INFO = {
    "Vendas": (":material/bar_chart:", "Total vendido, ticket médio, formas de pagamento e comandas fechadas."),
    "Produtos": (":material/coffee:", "Ranking, margem, classificação ABC e participação nas vendas."),
    "Horários": (":material/schedule:", "Mapa de calor de pedidos por dia da semana e hora."),
    "Caixa": (":material/receipt_long:", "Turnos, entradas e saídas registrados."),
    "Estoque": (":material/inventory_2:", "Posição, consumo médio, cobertura e sugestão de compra."),
    "Financeiro": (":material/account_balance_wallet:", "Contas a pagar, recebíveis e vencimentos."),
    "DRE": (":material/monitoring:", "Resultado do período com comparação ao período anterior."),
}
PERIODS = ["Dia", "Semana", "Mês", "Ano", "Personalizado"]
STATUS_BADGE = {"Zerado": "⛔ Zerado", "Crítico": "🔴 Crítico", "Atenção": "🟡 Atenção", "Adequado": "🟢 Adequado"}
STATUS_ORDER = {"Zerado": 0, "Crítico": 1, "Atenção": 2, "Adequado": 3}
FIXED_EXPENSES = {"Aluguel", "Água", "Energia", "Internet", "Salários", "Contabilidade"}


def _sold_between(start: date, end: date) -> tuple:
    return (*day_range(Order.created_at, start, end), Order.status != "Cancelado")


def _sales(session: Session, start: date, end: date):
    return session.scalars(select(Order).where(*_sold_between(start, end)).order_by(Order.created_at)).all()


def _sales_totals(session: Session, start: date, end: date) -> tuple[float, int]:
    """Faturamento e quantidade de pedidos somados no banco (sem carregar os pedidos)."""
    revenue, count = session.execute(
        select(func.coalesce(func.sum(Order.total), 0), func.count(Order.id)).where(*_sold_between(start, end))
    ).one()
    return float(revenue or 0), int(count)


def _period_label(target_day: date, end_day: date | None) -> str:
    if end_day is None or end_day == target_day:
        return f"{target_day:%d/%m/%Y}"
    return f"{target_day:%d/%m/%Y} a {end_day:%d/%m/%Y}"


def _daily_closed_comandas(session: Session, target_day: date, end_day: date | None = None) -> list[Comanda]:
    end_day = end_day or target_day
    return session.scalars(
        select(Comanda)
        .where(Comanda.status == "Fechada", *day_range(Comanda.closed_at, target_day, end_day))
        .order_by(Comanda.closed_at)
    ).all()


def _daily_sales_dataframe(
    session: Session, target_day: date, end_day: date | None = None
) -> tuple[pd.DataFrame, dict]:
    end_day = end_day or target_day
    is_range = end_day != target_day
    comandas = _daily_closed_comandas(session, target_day, end_day)
    if not comandas:
        return pd.DataFrame(), {"total": 0.0, "count": 0, "ticket": 0.0, "by_method": {}}
    comanda_ids = [item.id for item in comandas]
    # Pagamentos ligados pela chave da comanda, sem filtro de data: um pagamento parcial feito
    # em outro dia continua pertencendo à comanda (antes ele sumia de todos os relatórios).
    movements_by_comanda: dict[int, list[ComandaPayment | CashMovement]] = {}
    for payment in session.scalars(
        select(ComandaPayment).where(ComandaPayment.comanda_id.in_(comanda_ids))
        .order_by(ComandaPayment.created_at, ComandaPayment.id)
    ):
        movements_by_comanda.setdefault(payment.comanda_id, []).append(payment)
    legacy = {f"Comanda #{comanda_id}": comanda_id for comanda_id in comanda_ids
              if comanda_id not in movements_by_comanda}
    if legacy:  # comandas fechadas antes da tabela comanda_pagamentos (migração 0005)
        for movement in session.scalars(
            select(CashMovement).where(CashMovement.movement_type == "Entrada",
                                       CashMovement.description.in_(legacy))
            .order_by(CashMovement.created_at, CashMovement.id)
        ):
            movements_by_comanda.setdefault(legacy[movement.description], []).append(movement)
    order_count_rows = session.execute(
        select(ComandaOrder.comanda_id, func.count(ComandaOrder.id))
        .where(ComandaOrder.comanda_id.in_(comanda_ids))
        .group_by(ComandaOrder.comanda_id)
    ).all()
    order_count_by_comanda = {comanda_id: count for comanda_id, count in order_count_rows}
    rows = []
    total = 0.0
    total_discount = 0.0
    by_method: dict[str, float] = {}
    for comanda in comandas:
        movements = movements_by_comanda.get(comanda.id, [])
        if movements:
            amount = sum(item.amount for item in movements)
            method = " + ".join(dict.fromkeys(item.method for item in movements))
            for item in movements:
                by_method[item.method] = by_method.get(item.method, 0.0) + item.amount
        else:
            amount = max(comanda.total - (comanda.discount or 0), 0)
            method = "Não informado"
            by_method[method] = by_method.get(method, 0.0) + amount
        total += amount
        discount = float(comanda.discount or 0)
        total_discount += discount
        rows.append({
            "Hora": comanda.closed_at.strftime("%d/%m %H:%M" if is_range else "%H:%M") if comanda.closed_at else "-",
            "Comanda": comanda.id,
            "Mesa": f"{comanda.table_number:02d}" if comanda.table_number is not None else "-",
            "Pedidos": int(order_count_by_comanda.get(comanda.id, 0)),
            "Forma de pagamento": method,
            "Valor": float(amount),
            "Desconto": discount,
        })
    frame = pd.DataFrame(rows)
    summary = {
        "total": float(total),
        "count": len(rows),
        "ticket": float(total / len(rows)) if rows else 0.0,
        "by_method": by_method,
        "discount": float(total_discount),
    }
    return frame, summary


def _daily_sales_excel(frame: pd.DataFrame, summary: dict, target_day: date, end_day: date | None = None) -> bytes:
    output = BytesIO()
    methods = summary.get("by_method", {})
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        header = pd.DataFrame([{
            "Data": _period_label(target_day, end_day),
            "Total vendido": summary["total"],
            "Comandas fechadas": summary["count"],
            "Ticket médio": summary["ticket"],
            "Descontos concedidos": summary.get("discount", 0.0),
        }])
        header.to_excel(writer, index=False, sheet_name="Resumo")
        if methods:
            method_rows = pd.DataFrame([
                {"Forma de pagamento": method, "Valor": value}
                for method, value in sorted(methods.items())
            ])
            method_rows.to_excel(writer, index=False, sheet_name="Pagamento")
        frame.to_excel(writer, index=False, sheet_name="Vendas")
    output.seek(0)
    return output.getvalue()


def _daily_sales_pdf(frame: pd.DataFrame, summary: dict, target_day: date, end_day: date | None = None) -> bytes:
    try:
        from fpdf import FPDF
        from fpdf.enums import XPos, YPos
    except ImportError as error:
        raise RuntimeError("Biblioteca de PDF indisponível. Instale fpdf2 para exportar.") from error

    pdf = FPDF(unit="mm", format="A4")
    pdf.set_auto_page_break(auto=True, margin=12)
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(0, 10, "Relatório de vendas", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_font("Helvetica", "", 11)
    pdf.cell(0, 8, f"Período: {_period_label(target_day, end_day)}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.cell(0, 8, f"Total vendido: {currency(summary['total'])}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.cell(
        0,
        8,
        f"Comandas fechadas: {summary['count']}  |  Ticket médio: {currency(summary['ticket'])}",
        new_x=XPos.LMARGIN,
        new_y=YPos.NEXT,
    )
    pdf.cell(
        0,
        8,
        f"Descontos concedidos: {currency(summary.get('discount', 0.0))}",
        new_x=XPos.LMARGIN,
        new_y=YPos.NEXT,
    )
    pdf.ln(2)
    methods = summary.get("by_method", {})
    if methods:
        pdf.set_font("Helvetica", "B", 12)
        pdf.cell(0, 8, "Recebimentos por forma de pagamento", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_font("Helvetica", "", 11)
        for method, value in sorted(methods.items()):
            pdf.cell(0, 7, f"{method}: {currency(value)}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.ln(2)
    pdf.set_font("Helvetica", "B", 11)
    pdf.cell(30, 8, "Hora", border=1)
    pdf.cell(25, 8, "Comanda", border=1)
    pdf.cell(20, 8, "Mesa", border=1)
    pdf.cell(20, 8, "Pedidos", border=1)
    pdf.cell(45, 8, "Forma", border=1)
    pdf.cell(35, 8, "Valor", border=1)
    pdf.cell(25, 8, "Desconto", border=1, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_font("Helvetica", "", 10)
    for row in frame.itertuples(index=False):
        pdf.cell(30, 7, str(row[0]), border=1)
        pdf.cell(25, 7, str(row[1]), border=1)
        pdf.cell(20, 7, str(row[2]), border=1)
        pdf.cell(20, 7, str(row[3]), border=1)
        pdf.cell(45, 7, str(row[4])[:22], border=1)
        pdf.cell(35, 7, currency(float(row[5])), border=1)
        pdf.cell(25, 7, currency(float(row[6])), border=1, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    return bytes(pdf.output())


# --------------------------------------------------------------------------- utilidades compartilhadas

def _trend(current: float, previous: float) -> str:
    if not previous:
        return ""
    change = (current - previous) / abs(previous)
    return f"{'↑' if change >= 0 else '↓'} {abs(change):.0%} vs período anterior"


def _previous_period(start: date, end: date) -> tuple[date, date]:
    length = (end - start).days + 1
    previous_end = start - timedelta(days=1)
    return previous_end - timedelta(days=length - 1), previous_end


def _kpis(cards: list[tuple[str, str, str, str]]) -> None:
    for column, (label, value, note, trend) in zip(st.columns(len(cards)), cards):
        with column:
            metric_card(label, value, note, trend)


def _with_currency(frame: pd.DataFrame, columns: list[str]) -> pd.DataFrame:
    shown = frame.copy()
    for column in columns:
        shown[column] = shown[column].map(lambda value: currency(float(value)))
    return shown


def _frame_excel(frame: pd.DataFrame, sheet: str) -> bytes:
    output = BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        frame.to_excel(writer, index=False, sheet_name=sheet[:31])
    return output.getvalue()


def _export_buttons(frame: pd.DataFrame, name: str, key: str) -> None:
    """CSV (abre direto no Excel brasileiro) e XLSX com os valores numéricos, para qualquer tabela."""
    if frame.empty:
        return
    csv_data = frame.to_csv(index=False, sep=";", decimal=",").encode("utf-8-sig")
    csv_column, excel_column, _ = st.columns([1, 1, 3])
    csv_column.download_button("Baixar CSV", csv_data, file_name=f"{name}.csv", mime="text/csv",
                               key=f"{key}.csv", width="stretch")
    excel_column.download_button(
        "Baixar Excel", _frame_excel(frame, name), file_name=f"{name}.xlsx", key=f"{key}.xlsx", width="stretch",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


def _money_hover(figure: go.Figure) -> go.Figure:
    return figure.update_traces(hovertemplate="%{x}<br><b>R$ %{y:,.2f}</b><extra></extra>")


def _period() -> tuple[date, date]:
    preset = persistent_segmented_control("Período", PERIODS, key="reports.period", default="Mês")
    today = local_today()
    if preset == "Dia":
        start, end = today, today
    elif preset == "Semana":
        start, end = today - timedelta(days=today.weekday()), today
    elif preset == "Mês":
        start, end = today.replace(day=1), today
    elif preset == "Ano":
        start, end = today.replace(month=1, day=1), today
    else:
        value = persistent_date_input("Intervalo", key="reports.custom_period",
                                      default=(today - timedelta(days=30), today), format="DD/MM/YYYY")
        start, end = value if isinstance(value, tuple) and len(value) == 2 else (today - timedelta(days=30), today)
    st.caption(f"Exibindo {_period_label(start, end)}")
    return start, end


# --------------------------------------------------------------------------- tela principal

def render(session: Session) -> None:
    section_heading("Relatórios", "Consulta de dados operacionais e financeiros")
    basic = st.session_state.get("current_role") == "CAIXA"
    available = ["Vendas"] if basic else list(REPORTS)
    if st.session_state.get("reports_hide_dre"):
        available = [item for item in available if item != "DRE"]
    selected = st.session_state.get("report_section", "Vendas")
    if selected not in available:
        selected = available[0]
    choice = st.segmented_control(
        "Relatório", available, default=selected, key="reports.picker", label_visibility="collapsed",
        format_func=lambda name: f"{REPORT_INFO[name][0]}  {name}",
    )
    selected = choice or selected
    st.session_state.report_section = selected
    st.caption(REPORT_INFO[selected][1])
    if selected == "Vendas":
        _sales_report(session, basic=basic)
    elif selected == "Produtos":
        _product_report(session)
    elif selected == "Horários":
        _peak_report(session)
    elif selected == "Caixa":
        _cash_report(session)
    elif selected == "Estoque":
        _stock_report(session)
    elif selected == "Financeiro":
        _finance_report(session)
    elif selected == "DRE":
        _dre_report(session)


# --------------------------------------------------------------------------- vendas

def _sales_report(session: Session, basic: bool = False) -> None:
    start, end = _period()
    period = st.session_state.get("reports.period") or "Mês"  # chip desmarcado = None; _period() usa o mesmo padrão
    orders = _sales(session, start, end)
    previous_revenue, previous_count = _sales_totals(session, *_previous_period(start, end))
    revenue = float(sum(order.total for order in orders))
    average = revenue / len(orders) if orders else 0.0
    previous_average = previous_revenue / previous_count if previous_count else 0.0
    daily_frame, summary = _daily_sales_dataframe(session, start, None if start == end else end)
    discount = summary.get("discount", 0.0)

    cards = [
        (SOLD_LABEL, currency(revenue), "Pedidos do período · não é o recebido no caixa",
         _trend(revenue, previous_revenue)),
        ("Descontos", currency(discount), "Concedidos nas comandas fechadas", ""),
        ("Ticket médio", currency(average), "Por pedido registrado", _trend(average, previous_average)),
        ("Pedidos", str(len(orders)), "No período", _trend(len(orders), previous_count)),
    ]
    if not basic:
        costs = float(cmv_for_period(session, start, end)["cost"])
        cards.insert(1, ("Lucro bruto estimado", currency(revenue - discount - costs),
                         "Receita − descontos − custo da ficha técnica", ""))
    _kpis(cards)

    view = persistent_segmented_control(
        "Visualização", ["Evolução", "Acumulado", "Por pagamento"], key="reports.sales_view", default="Evolução")
    labels, values = format_sales_series(orders, period, start, end)
    if view == "Por pagamento":
        by_method = summary.get("by_method", {})
        if by_method:
            method_frame = pd.DataFrame([{"Forma": method, "Valor": value} for method, value in sorted(by_method.items())])
            chart = px.bar(method_frame, x="Forma", y="Valor", text=method_frame["Valor"].map(currency),
                           color="Forma", color_discrete_sequence=chart_scale())
            chart.update_layout(height=340, showlegend=False)
            chart.update_traces(textposition="outside")
            apply_chart_theme(chart)
            st.plotly_chart(_money_hover(chart), width="stretch", config={"displayModeBar": False})
        else:
            st.info("Sem recebimentos registrados no período.")
    elif labels:
        series = list(accumulate(values)) if view == "Acumulado" else values
        frame = pd.DataFrame({"Período": labels, SOLD_LABEL: series})
        chart = px.area(frame, x="Período", y=SOLD_LABEL, markers=True, color_discrete_sequence=chart_colors()) \
            if view == "Acumulado" else \
            px.line(frame, x="Período", y=SOLD_LABEL, markers=True, color_discrete_sequence=chart_colors())
        if len(labels) == 1:
            chart.update_traces(text=[currency(series[0])], texttemplate="%{text}", textposition="top center")
        chart.update_layout(height=360, xaxis={"type": "category", "categoryorder": "array", "categoryarray": labels})
        apply_chart_theme(chart, single_point=len(labels) == 1)
        st.plotly_chart(_money_hover(chart), width="stretch")
    else:
        st.info("Sem vendas no período selecionado.")

    st.subheader("Comandas fechadas")
    if daily_frame.empty:
        st.info("Nenhuma comanda fechada no período.")
    else:
        methods = sorted(daily_frame["Forma de pagamento"].unique())
        chosen = st.multiselect("Forma de pagamento", methods, default=methods)
        filtered = daily_frame[daily_frame["Forma de pagamento"].isin(chosen)]
        shown = _with_currency(filtered, ["Valor", "Desconto"])
        shown["Desconto"] = shown["Desconto"].where(filtered["Desconto"] > 0, "-")
        st.dataframe(shown, width="stretch", hide_index=True)
        st.caption(f"{len(filtered)} comanda(s) · {currency(float(filtered['Valor'].sum()))} recebidos")
        suffix = f"{start:%Y-%m-%d}" if start == end else f"{start:%Y-%m-%d}_a_{end:%Y-%m-%d}"
        excel_column, pdf_column, _ = st.columns([1, 1, 3])
        excel_column.download_button(
            "Exportar Excel", data=_daily_sales_excel(daily_frame, summary, start, None if start == end else end),
            file_name=f"vendas_{suffix}.xlsx", key="reports.daily_sales_export_excel", width="stretch",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        try:
            pdf_column.download_button(
                "Exportar PDF", data=_daily_sales_pdf(daily_frame, summary, start, None if start == end else end),
                file_name=f"vendas_{suffix}.pdf", mime="application/pdf",
                key="reports.daily_sales_export_pdf", width="stretch",
            )
        except RuntimeError as error:
            st.warning(str(error))

    production = [(order.ready_at - order.started_at).total_seconds() / 60 for order in orders
                  if order.started_at and order.ready_at]
    delivery = [(order.delivered_at - order.ready_at).total_seconds() / 60 for order in orders
                if order.ready_at and order.delivered_at]
    total_time = [(order.finished_at - order.created_at).total_seconds() / 60 for order in orders
                  if order.finished_at]
    with st.expander("Tempos operacionais"):
        timing = st.columns(3)
        with timing[0]: metric_card("Produção média", f"{sum(production) / len(production):.0f} min" if production else "Sem dados", "Início até pronto")
        with timing[1]: metric_card("Entrega média", f"{sum(delivery) / len(delivery):.0f} min" if delivery else "Sem dados", "Pronto até entregue")
        with timing[2]: metric_card("Tempo total", f"{sum(total_time) / len(total_time):.0f} min" if total_time else "Sem dados", "Pedido até finalizado")


# --------------------------------------------------------------------------- produtos

def _product_report(session: Session) -> None:
    start, end = _period()
    rows = session.execute(
        select(Product.id, Product.name, Category.name.label("category"),
               func.sum(OrderItem.quantity).label("units"),
               func.sum(OrderItem.quantity * OrderItem.unit_price).label("revenue"))
        .select_from(Product)
        .join(OrderItem, OrderItem.product_id == Product.id)
        .join(Order, Order.id == OrderItem.order_id)
        .outerjoin(Category, Category.id == Product.category_id)
        .where(*_sold_between(start, end))
        .group_by(Product.id, Product.name, Category.name)
    ).all()
    if not rows:
        st.info("Sem itens vendidos no período.")
        return
    unit_costs = product_unit_costs(session, {row.id for row in rows})
    records = []
    for row in rows:
        units, revenue = float(row.units or 0), float(row.revenue or 0)
        profit = revenue - units * float(unit_costs.get(row.id, 0))
        records.append({"Produto": row.name, "Categoria": row.category or "Sem categoria", "Unidades": units,
                        "Faturamento": revenue, "Lucro": profit,
                        "Margem": profit / revenue * 100 if revenue else 0.0})
    frame = pd.DataFrame(records)

    filter_column, sort_column = st.columns([2, 3])
    with filter_column:
        categories = sorted(frame["Categoria"].unique())
        chosen = st.multiselect("Categorias", categories, default=categories)
    with sort_column:
        sort_by = persistent_segmented_control(
            "Ordenar por", ["Unidades", "Faturamento", "Lucro", "Margem"], key="reports.products_sort",
            default="Faturamento")
    frame = frame[frame["Categoria"].isin(chosen)]
    if frame.empty:
        st.info("Selecione ao menos uma categoria.")
        return

    total_revenue = float(frame["Faturamento"].sum()) or 1.0
    ranked = frame.sort_values("Faturamento", ascending=False)
    cumulative_before = ranked["Faturamento"].cumsum() / total_revenue * 100 - ranked["Faturamento"] / total_revenue * 100
    frame["Classe"] = cumulative_before.reindex(frame.index).map(lambda share: "A" if share < 80 else "B" if share < 95 else "C")
    frame["Participação"] = frame["Faturamento"] / total_revenue * 100
    frame = frame.sort_values(sort_by, ascending=False).reset_index(drop=True)
    class_a = int((frame["Classe"] == "A").sum())
    top_units = frame.sort_values("Unidades", ascending=False).iloc[0]
    _kpis([
        ("Itens vendidos", f"{frame['Unidades'].sum():.0f}", f"{len(frame)} produtos diferentes", ""),
        ("Faturamento", currency(float(frame["Faturamento"].sum())), "Pedidos não cancelados", ""),
        ("Mais vendido", str(top_units["Produto"]), f"{top_units['Unidades']:.0f} unidades", ""),
        ("Classe A", f"{class_a} produto(s)", "Respondem por ~80% do faturamento", ""),
    ])

    top_n = st.slider("Itens no gráfico", 5, 20, 10, key="reports.products_top")
    first, second = st.columns(2)
    with first:
        st.subheader(f"Ranking por {sort_by.lower()}")
        chart = px.bar(frame.head(top_n), x=sort_by, y="Produto", orientation="h", color=sort_by,
                       color_continuous_scale=chart_scale(), hover_data={"Categoria": True, "Classe": True})
        chart.update_layout(height=420, yaxis={"categoryorder": "total ascending"}, margin=dict(l=0, r=0, t=10, b=0),
                            coloraxis_showscale=False)
        apply_chart_theme(chart)
        st.plotly_chart(chart, width="stretch")
    with second:
        st.subheader("Curva ABC de faturamento")
        pareto = ranked.assign(Acumulado=ranked["Faturamento"].cumsum() / total_revenue * 100).head(max(top_n, 12))
        chart = px.line(pareto, x="Produto", y="Acumulado", markers=True, color_discrete_sequence=chart_colors())
        chart.add_hline(y=80, line_dash="dash", line_color="#C2A06C", annotation_text="80%")
        chart.update_layout(height=420, yaxis_title="Acumulado (%)", margin=dict(l=0, r=0, t=10, b=0))
        chart.update_traces(hovertemplate="%{x}<br><b>%{y:.1f}%</b> acumulado<extra></extra>")
        apply_chart_theme(chart)
        st.plotly_chart(chart, width="stretch")

    best = frame.sort_values("Margem", ascending=False).iloc[0]
    worst = frame.sort_values("Margem").iloc[0]
    st.caption(f"Maior margem: {best['Produto']} ({best['Margem']:.1f}%) · Menor margem: {worst['Produto']} ({worst['Margem']:.1f}%)")
    st.dataframe(
        _with_currency(frame, ["Faturamento", "Lucro"]), width="stretch", hide_index=True,
        column_config={
            "Unidades": st.column_config.NumberColumn(format="%d"),
            "Margem": st.column_config.NumberColumn(format="%.1f%%"),
            "Participação": st.column_config.ProgressColumn(format="%.1f%%", min_value=0, max_value=100),
        },
    )
    _export_buttons(frame, f"produtos_{start:%Y%m%d}_{end:%Y%m%d}", "reports.products_export")


# --------------------------------------------------------------------------- horários

def _peak_report(session: Session) -> None:
    window_label = persistent_segmented_control(
        "Janela de análise", ["7 dias", "15 dias", "30 dias", "90 dias"], key="reports.peak_window", default="30 dias")
    window_days = int(window_label.split()[0])
    end = local_today()
    start = end - timedelta(days=window_days - 1)
    created = session.scalars(select(Order.created_at).where(*_sold_between(start, end))).all()
    st.caption(f"Pedidos de {start:%d/%m/%Y} a {end:%d/%m/%Y}")
    if not created:
        st.info("Sem dados para identificar horários de pico.")
        return
    weekdays = ["Seg", "Ter", "Qua", "Qui", "Sex", "Sáb", "Dom"]
    frame = pd.DataFrame({"Dia": [moment.weekday() for moment in created], "Hora": [moment.hour for moment in created]})
    by_hour = frame.groupby("Hora").size().rename("Pedidos").reset_index()
    by_day = frame.groupby("Dia").size()
    busiest_hour = int(by_hour.loc[by_hour["Pedidos"].idxmax(), "Hora"])
    quietest_hour = int(by_hour.loc[by_hour["Pedidos"].idxmin(), "Hora"])
    _kpis([
        ("Horário de pico", f"{busiest_hour:02d}h", f"{int(by_hour['Pedidos'].max())} pedidos na janela", ""),
        ("Menor movimento", f"{quietest_hour:02d}h", "Entre horários com vendas", ""),
        ("Dia mais forte", weekdays[int(by_day.idxmax())], f"{int(by_day.max())} pedidos", ""),
        ("Média diária", f"{len(created) / window_days:.1f}", "Pedidos por dia", ""),
    ])
    view = persistent_segmented_control("Visualização", ["Mapa de calor", "Por hora"], key="reports.peak_view",
                                        default="Mapa de calor")
    if view == "Mapa de calor":
        hours = list(range(int(frame["Hora"].min()), int(frame["Hora"].max()) + 1))
        pivot = (frame.groupby(["Dia", "Hora"]).size().unstack(fill_value=0)
                 .reindex(index=range(7), columns=hours, fill_value=0))
        chart = px.imshow(pivot.values, x=[f"{hour:02d}h" for hour in hours], y=weekdays, aspect="auto",
                          color_continuous_scale=chart_scale(), text_auto=True, labels={"color": "Pedidos"})
        chart.update_layout(height=380, margin=dict(l=0, r=0, t=10, b=0))
        chart.update_traces(hovertemplate="%{y} às %{x}<br><b>%{z} pedido(s)</b><extra></extra>")
        apply_chart_theme(chart)
        st.plotly_chart(chart, width="stretch", config={"displayModeBar": False})
    else:
        by_hour["Faixa"] = by_hour["Hora"].map(lambda hour: f"{int(hour):02d}h")
        by_hour["Tipo"] = "Demais horários"
        by_hour.loc[by_hour["Hora"] == busiest_hour, "Tipo"] = "Pico de pedidos"
        by_hour.loc[by_hour["Hora"] == quietest_hour, "Tipo"] = "Menor movimento"
        chart = px.bar(
            by_hour, x="Pedidos", y="Faixa", orientation="h", color="Tipo", text="Pedidos",
            color_discrete_map={"Pico de pedidos": chart_colors()[1], "Menor movimento": "#A98B73", "Demais horários": chart_colors()[0]},
            category_orders={"Tipo": ["Pico de pedidos", "Menor movimento", "Demais horários"]},
        )
        chart.update_layout(height=380, margin=dict(l=0, r=0, t=8, b=0), legend_title_text="",
                            yaxis={"categoryorder": "array", "categoryarray": by_hour["Faixa"].tolist()})
        chart.update_traces(textposition="outside", cliponaxis=False)
        apply_chart_theme(chart)
        st.plotly_chart(chart, width="stretch", config={"displayModeBar": False})


# --------------------------------------------------------------------------- caixa

def _cash_report(session: Session) -> None:
    start, end = _period()
    sessions = session.scalars(select(CashSession).where(*day_range(CashSession.opened_at, start, end))
                               .order_by(CashSession.opened_at.desc())).all()
    movements = session.scalars(select(CashMovement).where(*day_range(CashMovement.created_at, start, end))
                                .order_by(CashMovement.created_at.desc())).all()
    entries = float(sum(item.amount for item in movements if item.movement_type == "Entrada"))
    exits = float(sum(item.amount for item in movements if item.movement_type != "Entrada"))
    _kpis([
        ("Turnos", str(len(sessions)), "Abertos no período", ""),
        ("Entradas", currency(entries), f"{sum(item.movement_type == 'Entrada' for item in movements)} lançamentos", ""),
        ("Saídas", currency(exits), f"{sum(item.movement_type != 'Entrada' for item in movements)} lançamentos", ""),
        ("Saldo do período", currency(entries - exits), "Entradas menos saídas", ""),
    ])
    if not movements:
        st.info("Sem movimentações no período.")
        return
    frame = pd.DataFrame([{
        "Data": item.created_at.date(), "Data e hora": item.created_at, "Tipo": "Entrada" if item.movement_type == "Entrada" else "Saída",
        "Forma": item.method, "Valor": float(item.amount), "Descrição": item.description,
    } for item in movements])
    daily = frame.groupby(["Data", "Tipo"], as_index=False)["Valor"].sum()
    chart = px.bar(daily, x="Data", y="Valor", color="Tipo", barmode="group",
                   color_discrete_map={"Entrada": chart_colors()[0], "Saída": chart_colors()[2]})
    chart.update_layout(height=320, legend_title_text="")
    apply_chart_theme(chart)
    st.plotly_chart(chart.update_traces(hovertemplate="%{x}<br><b>R$ %{y:,.2f}</b><extra></extra>"), width="stretch")

    type_column, method_column = st.columns(2)
    types = ["Entrada", "Saída"]
    chosen_types = type_column.multiselect("Tipo", types, default=types)
    methods = sorted(frame["Forma"].unique())
    chosen_methods = method_column.multiselect("Forma", methods, default=methods)
    filtered = frame[frame["Tipo"].isin(chosen_types) & frame["Forma"].isin(chosen_methods)]
    st.subheader("Movimentações de caixa")
    shown = _with_currency(filtered.drop(columns=["Data"]), ["Valor"])
    shown["Data e hora"] = filtered["Data e hora"].map(date_time)
    st.dataframe(shown, width="stretch", hide_index=True)
    st.caption(f"{len(filtered)} lançamento(s) · total {currency(float(filtered['Valor'].sum()))}")
    _export_buttons(filtered.drop(columns=["Data"]), f"caixa_{start:%Y%m%d}_{end:%Y%m%d}", "reports.cash_export")
    if sessions:
        st.subheader("Turnos")
        st.dataframe([{"Operador": item.operator, "Abertura": date_time(item.opened_at),
                       "Fechamento": date_time(item.closed_at),
                       "Saldo final": currency(item.closing_balance) if item.closing_balance is not None else "Aberto",
                       "Diferença na gaveta": (f"{item.difference:+.2f}".replace(".", ",") if item.difference is not None else "—")}
                      for item in sessions], width="stretch", hide_index=True)


# --------------------------------------------------------------------------- estoque

def _stock_report(session: Session) -> None:
    rows = session.execute(select(Product, Stock).join(Stock, Stock.product_id == Product.id).order_by(Product.name)).all()
    if not rows:
        st.info("Nenhum item com estoque cadastrado.")
        return
    # Mesma regra da tela de Estoque (média ponderada de 14 dias): as duas telas não podem divergir.
    # Produtos inativos ficam fora da recomendação, mas continuam na posição e no valor em estoque.
    recommendations = {item["product"].id: item for item in purchase_recommendations(session)}
    records = []
    for product, stock in rows:
        recommendation = recommendations.get(product.id)
        daily_use = float(recommendation["daily_average"]) if recommendation else 0.0
        quantity, minimum = float(stock.quantity), float(stock.minimum_quantity)
        records.append({
            "Produto": product.name, "Situação": stock_level(quantity, minimum), "Saldo": quantity, "Mínimo": minimum,
            "Consumo/dia": round(daily_use, 2),
            "Dias de cobertura": round(quantity / daily_use, 1) if daily_use else None,
            "Comprar": float(recommendation["suggested_quantity"]) if recommendation else 0.0,
            "Valor em estoque": quantity * float(product.cost_price or 0),
        })
    frame = pd.DataFrame(records)
    counts = frame["Situação"].value_counts()
    _kpis([
        ("Itens", str(len(frame)), "Com saldo cadastrado", ""),
        ("Zerados ou críticos", str(int(counts.get("Zerado", 0) + counts.get("Crítico", 0))), "Pedem reposição agora", ""),
        ("Em atenção", str(int(counts.get("Atenção", 0))), "Abaixo de 50% do mínimo", ""),
        ("Valor em estoque", currency(float(frame["Valor em estoque"].sum())), "Saldo × custo cadastrado", ""),
    ])
    status_column, search_column = st.columns([3, 2])
    statuses = list(STATUS_ORDER)
    chosen = status_column.multiselect("Situação", statuses, default=statuses)
    search = search_column.text_input("Buscar item", placeholder="Nome do produto")
    filtered = frame[frame["Situação"].isin(chosen)]
    if search:
        filtered = filtered[filtered["Produto"].str.contains(search, case=False, regex=False)]
    filtered = filtered.assign(_ordem=filtered["Situação"].map(STATUS_ORDER)).sort_values(
        ["_ordem", "Dias de cobertura"], na_position="last").drop(columns="_ordem")

    chart_data = filtered.dropna(subset=["Dias de cobertura"]).head(12)
    if not chart_data.empty:
        st.subheader("Cobertura de estoque (dias)")
        chart = px.bar(chart_data, x="Dias de cobertura", y="Produto", orientation="h", color="Dias de cobertura",
                       color_continuous_scale=chart_scale())
        chart.update_layout(
            height=420, margin=dict(l=0, r=0, t=10, b=0), coloraxis_colorbar_title="Dias",
            yaxis={"categoryorder": "array", "categoryarray": chart_data["Produto"].tolist()[::-1]},
        )
        chart.add_vline(x=7, line_dash="dash", line_color="#C2A06C", annotation_text="Meta 7 dias",
                        annotation_position="top right")
        apply_chart_theme(chart)
        st.plotly_chart(chart, width="stretch")
    shown = _with_currency(filtered, ["Valor em estoque"])
    shown["Situação"] = filtered["Situação"].map(STATUS_BADGE)
    st.dataframe(shown, width="stretch", hide_index=True)
    _export_buttons(filtered, f"estoque_{local_today():%Y%m%d}", "reports.stock_export")


# --------------------------------------------------------------------------- financeiro

def _finance_report(session: Session) -> None:
    start, end = _period()
    payables = session.scalars(select(Payable).where(Payable.due_date >= start, Payable.due_date <= end)
                               .order_by(Payable.due_date)).all()
    receivables = session.scalars(select(Receivable).where(Receivable.due_date >= start, Receivable.due_date <= end)
                                  .order_by(Receivable.due_date)).all()
    open_payables = [item for item in payables if item.status in ("Aberto", "Vencido")]
    open_receivables = [item for item in receivables if item.status == "Aberto"]
    # Pela data, não pelo status: o status "Vencido" só é gravado quando alguém abre a tela Financeiro.
    today = local_today()
    overdue = [item for item in open_payables if item.due_date < today]
    _kpis([
        ("Contas em aberto", currency(float(sum(item.amount for item in open_payables))),
         f"{len(open_payables)} no período", ""),
        ("Vencidas", currency(float(sum(item.amount for item in overdue))),
         f"{len(overdue)} requerem acompanhamento", ""),
        ("Recebíveis previstos", currency(float(sum(item.amount for item in open_receivables))),
         f"{len(open_receivables)} no período", ""),
        ("Saldo previsto", currency(float(sum(item.amount for item in open_receivables)
                                          - sum(item.amount for item in open_payables))), "A receber menos a pagar", ""),
    ])
    if not payables and not receivables:
        st.info("Sem contas com vencimento no período.")
        return
    timeline = pd.DataFrame(
        [{"Vencimento": item.due_date, "Tipo": "A pagar", "Valor": float(item.amount)} for item in payables]
        + [{"Vencimento": item.due_date, "Tipo": "A receber", "Valor": float(item.amount)} for item in receivables]
    ).groupby(["Vencimento", "Tipo"], as_index=False)["Valor"].sum()
    chart = px.bar(timeline, x="Vencimento", y="Valor", color="Tipo", barmode="group",
                   color_discrete_map={"A pagar": chart_colors()[2], "A receber": chart_colors()[0]})
    chart.update_layout(height=320, legend_title_text="")
    apply_chart_theme(chart)
    st.plotly_chart(chart.update_traces(hovertemplate="%{x}<br><b>R$ %{y:,.2f}</b><extra></extra>"), width="stretch")

    pay_tab, receive_tab = st.tabs([f"A pagar ({len(payables)})", f"A receber ({len(receivables)})"])
    with pay_tab:
        statuses = sorted({item.status for item in payables})
        chosen = st.multiselect("Status", statuses, default=statuses, key="reports.finance_status") if statuses else []
        pay_frame = pd.DataFrame([{
            "Vencimento": item.due_date, "Descrição": item.description, "Categoria": item.category,
            "Tipo": "Fixa" if item.category in FIXED_EXPENSES else "Variável",
            "Valor": float(item.amount), "Status": item.status,
        } for item in payables if item.status in chosen])
        if pay_frame.empty:
            st.info("Nenhuma conta a pagar com esses filtros.")
        else:
            shown = _with_currency(pay_frame, ["Valor"])
            shown["Vencimento"] = pay_frame["Vencimento"].map(date_only)
            st.dataframe(shown, width="stretch", hide_index=True)
            fixed = float(pay_frame.loc[pay_frame["Tipo"] == "Fixa", "Valor"].sum())
            st.caption(f"Fixas {currency(fixed)} · Variáveis {currency(float(pay_frame['Valor'].sum()) - fixed)}")
            _export_buttons(pay_frame, f"contas_pagar_{start:%Y%m%d}_{end:%Y%m%d}", "reports.payables_export")
    with receive_tab:
        receive_frame = pd.DataFrame([{
            "Vencimento": item.due_date, "Descrição": item.description, "Valor": float(item.amount), "Status": item.status,
        } for item in receivables])
        if receive_frame.empty:
            st.info("Nenhum recebível no período.")
        else:
            shown = _with_currency(receive_frame, ["Valor"])
            shown["Vencimento"] = receive_frame["Vencimento"].map(date_only)
            st.dataframe(shown, width="stretch", hide_index=True)
            _export_buttons(receive_frame, f"recebiveis_{start:%Y%m%d}_{end:%Y%m%d}", "reports.receivables_export")


# --------------------------------------------------------------------------- DRE

def _dre_figures(session: Session, start: date, end: date) -> dict[str, float]:
    gross, _ = _sales_totals(session, start, end)
    discounts = float(session.scalar(select(func.coalesce(func.sum(Comanda.discount), 0)).where(
        Comanda.status == "Fechada", *day_range(Comanda.closed_at, start, end))) or 0)
    costs = float(cmv_for_period(session, start, end)["cost"])
    # "Despesas pagas no período": conta pela data do pagamento. O vencimento só vale para
    # registros antigos sem paid_at.
    expenses = float(session.scalar(select(func.coalesce(func.sum(Payable.amount), 0)).where(
        Payable.status == "Pago",
        or_(and_(*day_range(Payable.paid_at, start, end)),
            and_(Payable.paid_at.is_(None), Payable.due_date >= start, Payable.due_date <= end)),
    )) or 0)
    net = gross - discounts
    return {"gross": gross, "discounts": discounts, "net": net, "costs": costs, "gross_profit": net - costs,
            "expenses": expenses, "operating": net - costs - expenses}


def _dre_report(session: Session) -> None:
    start, end = _period()
    current = _dre_figures(session, start, end)
    previous_start, previous_end = _previous_period(start, end)
    previous = _dre_figures(session, previous_start, previous_end)

    def lines(figures: dict[str, float]) -> list[tuple[str, float]]:
        return [("Receita bruta", figures["gross"]), ("(-) Descontos", -figures["discounts"]),
                ("Receita líquida", figures["net"]), ("(-) Custos dos produtos", -figures["costs"]),
                ("Lucro bruto", figures["gross_profit"]), ("(-) Despesas pagas", -figures["expenses"]),
                ("Lucro operacional", figures["operating"]), ("(-) Impostos", 0.0),
                ("Lucro líquido", figures["operating"])]

    _kpis([
        ("Receita líquida", currency(current["net"]), "Bruta menos descontos", _trend(current["net"], previous["net"])),
        ("Lucro bruto", currency(current["gross_profit"]), "Após custo dos produtos",
         _trend(current["gross_profit"], previous["gross_profit"])),
        ("Lucro operacional", currency(current["operating"]), "Após despesas pagas",
         _trend(current["operating"], previous["operating"])),
        ("Margem operacional", f"{current['operating'] / current['net']:.1%}" if current["net"] else "-",
         "Lucro operacional ÷ receita líquida", ""),
    ])
    rows = []
    for (label, value), (_, before) in zip(lines(current), lines(previous)):
        rows.append({
            "Demonstrativo": label, "Valor": currency(value),
            "% Receita líquida": f"{value / current['net']:.1%}" if current["net"] else "-",
            f"Período anterior ({_period_label(previous_start, previous_end)})": currency(before),
            "Variação": f"{(value - before) / abs(before):+.0%}" if before else "-",
        })
    st.dataframe(rows, width="stretch", hide_index=True)
    waterfall = go.Figure(go.Waterfall(
        name="DRE", orientation="v", measure=["absolute", "relative", "relative", "relative", "total"],
        x=["Receita bruta", "Descontos", "Custos", "Despesas", "Lucro operacional"],
        y=[current["gross"], -current["discounts"], -current["costs"], -current["expenses"], current["operating"]],
        connector={"line": {"color": "rgba(48,37,29,0.35)"}},
        increasing={"marker": {"color": chart_colors()[0]}}, decreasing={"marker": {"color": chart_colors()[2]}},
        totals={"marker": {"color": chart_colors()[1]}},
        text=[currency(current["gross"]), currency(-current["discounts"]), currency(-current["costs"]),
              currency(-current["expenses"]), currency(current["operating"])],
        textposition="outside", hovertemplate="%{x}<br><b>R$ %{y:,.2f}</b><extra></extra>",
    ))
    waterfall.update_layout(height=360, margin=dict(l=0, r=0, t=10, b=0), showlegend=False)
    apply_chart_theme(waterfall)
    st.plotly_chart(waterfall, width="stretch")
    st.caption("DRE gerencial estimada: descontos vêm das comandas fechadas; despesas, das contas pagas no período. "
               "Impostos seguem zerados até serem parametrizados.")
    _export_buttons(pd.DataFrame(rows), f"dre_{start:%Y%m%d}_{end:%Y%m%d}", "reports.dre_export")
