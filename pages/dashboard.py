from datetime import date, datetime, timedelta
from html import escape
from collections.abc import Callable, Sequence
from sqlalchemy import func, select
from sqlalchemy.orm import Session
import streamlit as st

from components.charts import meter_html, sparkline_svg
from components.layout import asset_uri, home_ambient, section_heading, steam_particles
from models.entities import CashMovement, CashSession, Order, OrderItem, Payable, Product, Stock
from services.domain import cash_balance, cash_summary, cmv_for_period, purchase_recommendations, stock_level
from utils.clock import day_range, local_now, local_today
from utils.formatting import currency
from utils.revenue_labels import RECEIVED_HELP, RECEIVED_LABEL


SALE_METHODS = ("Dinheiro", "Pix", "Crédito", "Débito")
DEFAULT_PRODUCTION_MINUTES = 15


def trend_delta(change: float, comparison: str) -> str:
    """Delta para st.metric. O Streamlit só pinta de vermelho (seta para baixo) o texto que começa com "-";
    por isso o sinal vai na frente, e a seta fica por conta dele (antes "↓ 12%" aparecia verde)."""
    return f"{change:+.0%} {comparison}"


def _sales_by_day(session: Session, start: date, end: date) -> list[float]:
    """Recebimentos de comandas por dia, de `start` a `end` (dias sem venda valem 0), numa única consulta."""
    day = func.date(CashMovement.created_at)
    rows = session.execute(
        select(day, func.coalesce(func.sum(CashMovement.amount), 0)).where(
            CashMovement.movement_type == "Entrada",
            CashMovement.method.in_(SALE_METHODS),
            CashMovement.description.like("Comanda #%"),
            *day_range(CashMovement.created_at, start, end),
        ).group_by(day)
    ).all()
    # SQLite devolve a data como texto; PostgreSQL, como date.
    by_day = {date.fromisoformat(str(value)[:10]): float(total or 0) for value, total in rows}
    return [by_day.get(start + timedelta(days=offset), 0.0) for offset in range((end - start).days + 1)]


def _average_production_minutes(session: Session, today: date) -> float:
    rows = session.execute(select(Order.started_at, Order.ready_at).where(
        Order.started_at.is_not(None), Order.ready_at.is_not(None), Order.status != "Cancelado",
        *day_range(Order.created_at, today - timedelta(days=29), today))).all()
    if not rows:
        return DEFAULT_PRODUCTION_MINUTES
    return sum((ready - started).total_seconds() for started, ready in rows) / len(rows) / 60


def _slow_orders(session: Session, now: datetime, average: float) -> int:
    """Pedidos em preparo há mais de 150% do tempo médio, de qualquer dia (não só os criados hoje)."""
    started = session.scalars(select(Order.started_at).where(
        Order.status == "Em preparo", Order.started_at.is_not(None))).all()
    return sum((now - moment).total_seconds() / 60 > average * 1.5 for moment in started)


def render_operational_home(session: Session, user_name: str, available_pages: Sequence[str],
                            on_navigate: Callable[[str], None]) -> None:
    hour = local_now().hour
    greeting = "Bom dia" if hour < 12 else "Boa tarde" if hour < 18 else "Boa noite"
    first_name = user_name.split()[0] if user_name and user_name != "Homologação" else ""
    greeting_text = f"{greeting}, {first_name}." if first_name else f"{greeting}."
    home_ambient()
    # A navegação principal já está na barra superior; a home só destaca a ação mais frequente.
    with st.container(key="home_actions"):
        intro_column, action_column = st.columns([3, 1], vertical_alignment="center")
        with intro_column:
            overlay = ("linear-gradient(90deg, #4A3527 0%, #4A3527 34%, rgba(74,53,39,.45) 60%, "
                       "rgba(74,53,39,.03) 100%)")
            st.markdown(
                f'<div class="home-hero" style="background-image:{overlay},url({asset_uri("foto-banner.jpg")})">'
                f'<div class="home-steam">{steam_particles(7)}</div>'
                f'<div class="home-eyebrow">Central de operação</div>'
                f'<div class="home-title">{escape(greeting_text)}</div>'
                '<div class="home-description">O que você precisa fazer agora?</div></div>',
                unsafe_allow_html=True,
            )
        with action_column:
            if "Pedidos" in available_pages:
                st.button("＋  Novo pedido", key="home_action_Pedidos", type="primary", width="stretch",
                          on_click=on_navigate, args=("Pedidos",))

    _render_operational_home_summary(session, available_pages, on_navigate)


def _render_operational_home_summary(session: Session, available_pages: Sequence[str],
                                     on_navigate: Callable[[str], None]) -> None:
    today = local_today()
    # (rótulo, valor, ajuda, texto do botão, destino, em alerta?) — cada indicador é também o atalho do módulo.
    summary = []
    extras: dict[str, str] = {}
    if "Visão geral" in available_pages or "Relatórios" in available_pages:
        week = _sales_by_day(session, today - timedelta(days=6), today)  # 1 consulta (antes: 7)
        revenue = week[-1]
        destination = "Visão geral" if "Visão geral" in available_pages else "Relatórios"
        summary.append((RECEIVED_LABEL, currency(revenue), RECEIVED_HELP,
                        "Ver indicadores", destination, False))
        extras[RECEIVED_LABEL] = (sparkline_svg(week, "sales", "últimos 7 dias")
                                 or '<div class="kpi-spark kpi-spark--empty"><span class="kpi-spark-label">sem vendas nos últimos 7 dias</span></div>')
    active_orders = session.scalar(select(func.count(Order.id)).where(
        Order.status.in_(("Recebido", "Em preparo")))) or 0
    order_targets = [page for page in ("Cozinha", "Pedidos") if page in available_pages]
    if order_targets:
        summary.append(("Pedidos em andamento", str(active_orders), "Recebidos ou em preparo",
                        f"Abrir {order_targets[0].lower()}", order_targets[0], False))
    if "Caixa" in available_pages:
        cash = session.scalar(select(CashSession).where(CashSession.is_open.is_(True)))
        summary.append(("Caixa", currency(cash_summary(session, cash)["expected_cash"]) if cash else "Fechado",
                        "Dinheiro na gaveta" if cash else "Nenhum turno aberto",
                        "Ver caixa" if cash else "Abrir caixa", "Caixa", cash is None))
    stock_recommendations = []
    if "Estoque" in available_pages:
        stock_rows = session.execute(select(Stock.quantity, Stock.minimum_quantity)).all()
        critical = sum(stock_level(quantity, minimum) in ("Zerado", "Crítico")
                       for quantity, minimum in stock_rows)
        summary.append(("Estoque crítico", str(critical), "Itens zerados ou até 20% do mínimo",
                        "Ver estoque", "Estoque", critical > 0))
        if stock_rows:
            extras["Estoque crítico"] = meter_html(critical / len(stock_rows), "alert" if critical else "ok")
        stock_recommendations = [item for item in purchase_recommendations(session)
                                 if item["needs_action"]]
    if summary:
        st.subheader("Resumo rápido")
        with st.container(key="home_summary_metrics"):
            summary_columns = st.columns(len(summary))
            for column, (label, value, help_text, button_label, destination, alert) in zip(summary_columns, summary):
                with column:
                    with st.container(key=f"kpi_{'alert' if alert else 'ok'}_{destination.replace(' ', '_')}"):
                        st.metric(label, value, help=help_text)
                        if label in extras:
                            st.markdown(extras[label], unsafe_allow_html=True)
                        st.button(button_label, key=f"home_kpi_{destination}", width="stretch",
                                  on_click=on_navigate, args=(destination,))

    if stock_recommendations and "Estoque" in available_pages:
        recommendation = stock_recommendations[0]
        product = recommendation["product"]
        text_column, button_column = st.columns([3, 1], vertical_alignment="center")
        text_column.markdown(
            f'<div class="attention-row">Sugestão de compra: {recommendation["suggested_quantity"]:.0f} '
            f'{escape(product.unit)} de {escape(product.name)}</div>',
            unsafe_allow_html=True,
        )
        button_column.button("Ver recomendações", key="home.stock_recommendations", width="stretch",
                             on_click=on_navigate, args=("Estoque",))

def render(session: Session) -> None:
    section_heading("Visão geral", "Indicadores gerenciais do negócio")
    today = local_today()
    yesterday = today - timedelta(days=1)
    # Faturamento de hoje, de ontem e média dos 7 dias anteriores na MESMA base (recebimentos no caixa).
    history = _sales_by_day(session, today - timedelta(days=7), today)
    revenue, yesterday_revenue = history[-1], history[-2]
    in_progress = session.scalar(select(func.count(Order.id)).where(Order.status.in_(("Recebido", "Em preparo")))) or 0
    waiting = session.scalar(select(func.count(Order.id)).where(Order.status == "Recebido")) or 0
    completed = session.scalar(select(func.count(Order.id)).where(
        Order.status == "Finalizado", *day_range(Order.finished_at, today, today))) or 0
    yesterday_completed = session.scalar(select(func.count(Order.id)).where(
        Order.status == "Finalizado", *day_range(Order.finished_at, yesterday, yesterday))) or 0
    cash = session.scalar(select(CashSession).where(CashSession.is_open.is_(True)))
    stock_rows = session.execute(select(Stock.quantity, Stock.minimum_quantity)).all()
    stock_levels = [stock_level(quantity, minimum) for quantity, minimum in stock_rows]
    critical = sum(level in ("Zerado", "Crítico") for level in stock_levels)
    attention = sum(level == "Atenção" for level in stock_levels)
    top_product = session.execute(select(Product.name, func.sum(OrderItem.quantity).label("units"))
                                  .join(OrderItem, OrderItem.product_id == Product.id)
                                  .join(Order, Order.id == OrderItem.order_id)
                                  .where(*day_range(Order.created_at, today, today), Order.status != "Cancelado")
                                  .group_by(Product.id, Product.name)
                                  .order_by(func.sum(OrderItem.quantity).desc()).limit(1)).first()
    revenue_trend = ""
    average_day = sum(history[:-1]) / 7
    if average_day:
        revenue_trend = trend_delta((float(revenue) - average_day) / average_day, "vs média de 7 dias")
    elif yesterday_revenue:
        revenue_trend = trend_delta((float(revenue) - float(yesterday_revenue)) / float(yesterday_revenue), "vs ontem")
    completed_trend = ""
    if yesterday_completed:
        completed_trend = trend_delta((completed - yesterday_completed) / yesterday_completed, "vs ontem")
    values = [
        (RECEIVED_LABEL, currency(float(revenue)), RECEIVED_HELP, revenue_trend),
        ("Pedidos ativos", str(in_progress), f"{waiting} aguardando preparo", ""),
        ("Pedidos concluídos", str(completed), "Hoje", completed_trend),
        ("Caixa", "Aberto" if cash else "Fechado", f"{currency(cash_balance(session, cash))} hoje" if cash else "Nenhum turno aberto", ""),
        ("Estoque crítico", str(critical), "Itens em nível crítico", ""),
        ("Mais vendido", top_product[0] if top_product else "Sem vendas",
         f"{top_product[1]} unidades hoje" if top_product else "Aguardando pedidos", ""),
    ]
    st.subheader("Resumo do dia")
    for start in (0, 3):
        cols = st.columns(3)
        for column, (label, value, note, trend) in zip(cols, values[start:start + 3]):
            with column:
                st.metric(label, value, delta=trend or None, help=note)

    month_start = today.replace(day=1)
    week_start = today - timedelta(days=today.weekday())
    month_metrics = cmv_for_period(session, month_start, today)
    week_metrics = cmv_for_period(session, week_start, today)
    day_metrics = cmv_for_period(session, today, today)
    st.subheader("CMV")
    cmv_cols = st.columns(3)
    for column, label, metric in zip(cmv_cols, ("Hoje", "Semana", "Mês"),
                                     (day_metrics, week_metrics, month_metrics)):
        if metric["revenue"]:
            ratio = metric["ratio"]
            note = "Dentro da faixa recomendada" if ratio <= .35 else "Acima da meta recomendada"
            with column:
                st.metric(f"CMV · {label}", f"{ratio:.0%}", help=note)
        else:
            with column:
                st.metric(f"CMV · {label}", "—", help="Nenhuma venda no período")

    slow_orders = _slow_orders(session, local_now(), _average_production_minutes(session, today))
    due_soon = session.scalar(select(func.count(Payable.id)).where(
        Payable.status.in_(("Aberto", "Vencido")),
        Payable.due_date <= today + timedelta(days=7))) or 0
    # Só o que os cartões acima NÃO mostram: caixa, faturamento e estoque crítico já têm seu próprio indicador.
    st.subheader("Atenção hoje")
    attention_items = []
    if attention:
        attention_items.append((":material/warning:", f"{attention} produto(s) em atenção no estoque."))
    if slow_orders:
        attention_items.append((":material/timer:", f"{slow_orders} pedido(s) ultrapassaram 150% do tempo médio de produção."))
    if due_soon:
        attention_items.append((":material/receipt_long:", f"{due_soon} conta(s) vencida(s) ou com vencimento nos próximos 7 dias."))
    if month_metrics["revenue"] and month_metrics["ratio"] > .35:
        attention_items.append((":material/warning:", f"CMV mensal em {month_metrics['ratio']:.0%}, acima da referência de 35%. Revise custos e perdas."))
    if not attention_items:
        attention_items.append((":material/check_circle:", "Nenhum alerta adicional no momento."))
    for icon, message in attention_items:
        st.markdown(f"{icon} {message}")
