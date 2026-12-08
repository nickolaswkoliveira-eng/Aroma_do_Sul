"""Regras da Central de Inteligência: transformam os dados da operação em alertas priorizados.

Cada regra é uma função pequena `(session, today) -> list[Insight]`, independente das demais e
sem dependência de Streamlit, para poder ser testada isoladamente. `collect_insights` executa
todas e devolve o resultado ordenado por severidade.
"""
import logging
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import combinations

from sqlalchemy import extract, func, select
from sqlalchemy.orm import Session

from models.entities import Comanda, Order, OrderItem, Payable, Product, RecipeItem
from services.domain import cmv_for_period, product_unit_costs, purchase_recommendations
from utils.clock import day_range, local_today
from utils.formatting import currency

logger = logging.getLogger(__name__)

CRITICAL, WARNING, OPPORTUNITY, INFO = "Crítico", "Atenção", "Oportunidade", "Informativo"
SEVERITY_ORDER = {CRITICAL: 0, WARNING: 1, OPPORTUNITY: 2, INFO: 3}
CATEGORIES = ("Estoque", "Vendas", "Financeiro", "Operação")

WINDOW_DAYS = 30
CMV_TARGET = 0.35
MARGIN_FLOOR = 0.50          # abaixo disso o produto é sinalizado
MARGIN_MIN_UNITS = 5         # evita julgar item com pouquíssima venda
DISCOUNT_VALUE_ALERT = 0.05  # descontos acima de 5% do valor vendido
DISCOUNT_COUNT_ALERT = 0.20  # ou em mais de 20% das comandas
COMBO_MIN_PAIRS = 3
COMBO_MIN_LIFT = 1.2


@dataclass(frozen=True)
class Insight:
    key: str                       # identificador estável (usado para dispensar o alerta)
    category: str
    severity: str
    highlight: str                 # o número que resume o alerta (ex.: "−12%")
    what: str
    action: str
    destination: str | None = None  # módulo para abrir no botão de ação
    action_label: str = ""


def _window(today: date) -> tuple[date, date]:
    """Os últimos WINDOW_DAYS dias, contando hoje (30 dias, não 31)."""
    return today - timedelta(days=WINDOW_DAYS - 1), today


def _sold_between(start: date, end: date) -> tuple:
    return (*day_range(Order.created_at, start, end), Order.status != "Cancelado")


def _revenue(session: Session, start: date, end: date) -> float:
    return float(session.scalar(
        select(func.coalesce(func.sum(Order.total), 0)).where(*_sold_between(start, end))) or 0)


def week_comparison_window(today: date) -> tuple[date, date, date, date]:
    """Semana atual até hoje e o MESMO trecho da semana anterior (mesmos dias da semana)."""
    week_start = today - timedelta(days=today.weekday())
    elapsed = (today - week_start).days
    previous_start = week_start - timedelta(days=7)
    return week_start, today, previous_start, previous_start + timedelta(days=elapsed)


# --------------------------------------------------------------------------- vendas

def rule_sales_vs_last_week(session: Session, today: date) -> list[Insight]:
    start, end, previous_start, previous_end = week_comparison_window(today)
    previous = _revenue(session, previous_start, previous_end)
    if not previous:
        return []
    change = (_revenue(session, start, end) - previous) / previous
    falling = change <= -0.15
    return [Insight(
        "sales_week", "Vendas", WARNING if falling else INFO, f"{change:+.0%}",
        f"As vendas {'caíram' if change < 0 else 'cresceram'} {abs(change):.0%} frente aos mesmos dias da semana passada "
        f"({previous_start:%d/%m} a {previous_end:%d/%m}).",
        "Revisar horários, mix de produtos e divulgação." if falling
        else ("Monitorar a capacidade da cozinha." if change > 0 else "Acompanhar nos próximos dias."),
        "Relatórios", "Ver vendas",
    )]


def rule_top_product(session: Session, today: date) -> list[Insight]:
    revenue_expr = func.sum(OrderItem.quantity * OrderItem.unit_price)
    top = session.execute(
        select(Product.id, Product.name, revenue_expr.label("revenue"))
        .join(OrderItem, OrderItem.product_id == Product.id).join(Order, Order.id == OrderItem.order_id)
        .where(*_sold_between(today, today))
        .group_by(Product.id, Product.name).order_by(revenue_expr.desc()).limit(1)
    ).first()
    total = _revenue(session, today, today)
    if not top or not total:
        return []
    share = float(top.revenue) / total
    ingredients = session.scalars(
        select(Product.name).join(RecipeItem, RecipeItem.ingredient_id == Product.id)
        .where(RecipeItem.product_id == top.id)).all()
    return [Insight(
        "top_product", "Vendas", INFO, f"{share:.0%}",
        f"{top.name} é o item de maior faturamento hoje.",
        f"Garantir {', '.join(ingredients)}." if ingredients else "Revisar custo e disponibilidade do produto.",
        "Estoque", "Ver estoque",
    )]


def rule_combo(session: Session, today: date) -> list[Insight]:
    rows = session.execute(
        select(OrderItem.order_id, OrderItem.product_id).join(Order, Order.id == OrderItem.order_id)
        .where(*_sold_between(*_window(today)))).all()
    baskets: dict[int, set[int]] = {}
    for order_id, product_id in rows:
        baskets.setdefault(order_id, set()).add(product_id)
    if len(baskets) < COMBO_MIN_PAIRS:
        return []
    singles: Counter[int] = Counter()
    pairs: Counter[tuple[int, int]] = Counter()
    for products in baskets.values():
        singles.update(products)
        pairs.update(combinations(sorted(products), 2))
    total = len(baskets)
    best = None
    for (first, second), together in pairs.items():
        if together < COMBO_MIN_PAIRS:
            continue
        # lift > 1: o par sai junto mais do que o acaso explicaria (evita "café + água" só por serem populares)
        lift = together * total / (singles[first] * singles[second])
        if lift >= COMBO_MIN_LIFT and (best is None or (lift, together) > (best[0], best[1])):
            best = (lift, together, first, second)
    if best is None:
        return []
    lift, together, first, second = best
    names = dict(session.execute(select(Product.id, Product.name).where(Product.id.in_((first, second)))).all())
    return [Insight(
        "combo", "Vendas", OPPORTUNITY, f"{together}×",
        f"{names[first]} + {names[second]} saíram juntos em {together} pedidos nos últimos {WINDOW_DAYS} dias, "
        f"{lift:.1f}× mais do que o acaso explicaria.",
        "Avaliar a oferta dos dois itens como combo.",
    )]


def rule_margin(session: Session, today: date) -> list[Insight]:
    rows = session.execute(
        select(Product.id, Product.name, func.sum(OrderItem.quantity).label("units"),
               func.sum(OrderItem.quantity * OrderItem.unit_price).label("revenue"))
        .join(OrderItem, OrderItem.product_id == Product.id).join(Order, Order.id == OrderItem.order_id)
        .where(*_sold_between(*_window(today)))
        .group_by(Product.id, Product.name)).all()
    if not rows:
        return []
    costs = product_unit_costs(session, {row.id for row in rows})
    total_revenue = sum(float(row.revenue or 0) for row in rows)
    low, missing_cost = [], []
    for row in rows:
        units, revenue = float(row.units or 0), float(row.revenue or 0)
        unit_cost = float(costs.get(row.id, 0) or 0)
        if unit_cost <= 0:
            missing_cost.append(row.name)
            continue
        margin = (revenue - units * unit_cost) / revenue if revenue else 0.0
        if units >= MARGIN_MIN_UNITS and margin < MARGIN_FLOOR:
            low.append((margin, revenue, row.name))
    insights = []
    if low:
        low.sort(key=lambda item: item[1], reverse=True)
        share = sum(item[1] for item in low) / total_revenue if total_revenue else 0.0
        listed = ", ".join(f"{name} ({margin:.0%})" for margin, _, name in low[:3])
        insights.append(Insight(
            "margin_low", "Vendas", WARNING if share >= 0.15 else OPPORTUNITY, f"{min(item[0] for item in low):.0%}",
            f"{len(low)} produto(s) com margem abaixo de {MARGIN_FLOOR:.0%} e {share:.0%} do faturamento: {listed}.",
            "Revisar o preço de venda ou o custo da ficha técnica.", "Estoque", "Ver produtos",
        ))
    if missing_cost:
        insights.append(Insight(
            "margin_missing_cost", "Financeiro", WARNING, str(len(missing_cost)),
            f"{len(missing_cost)} produto(s) vendidos sem custo cadastrado ({', '.join(sorted(missing_cost)[:3])}"
            f"{'…' if len(missing_cost) > 3 else ''}). CMV e margens ficam subestimados.",
            "Cadastrar o custo ou a ficha técnica desses itens.", "Estoque", "Cadastrar custos",
        ))
    return insights


# --------------------------------------------------------------------------- estoque

def rule_stock(session: Session, today: date) -> list[Insight]:
    actions = [item for item in purchase_recommendations(session, today=today) if item["needs_action"]]
    if not actions:
        return []
    empty = [item for item in actions if item["stock"].quantity <= 0]
    names = ", ".join(item["product"].name for item in (empty or actions)[:3])
    what = (f"{len(empty)} item(ns) zerado(s): {names}." if empty
            else f"{len(actions)} item(ns) abaixo do nível recomendado: {names}.")
    return [Insight(
        "stock_actions", "Estoque", CRITICAL if empty else WARNING, str(len(empty) or len(actions)),
        what, "Conferir as sugestões de compra no Estoque.", "Estoque", "Ver recomendações",
    )]


# --------------------------------------------------------------------------- financeiro

def rule_payables(session: Session, today: date) -> list[Insight]:
    open_payables = session.scalars(select(Payable).where(
        Payable.status.in_(("Aberto", "Vencido")), Payable.due_date <= today + timedelta(days=7))).all()
    # "Vencido" não depende de alguém ter atualizado o status: qualquer conta aberta com data passada conta.
    overdue = [item for item in open_payables if item.due_date < today]
    due_soon = [item for item in open_payables if item.due_date >= today]
    insights = []
    if overdue:
        total = float(sum(item.amount for item in overdue))
        insights.append(Insight(
            "payables_overdue", "Financeiro", CRITICAL, currency(total),
            f"{len(overdue)} conta(s) vencida(s) somam {currency(total)}.",
            "Regularizar os pagamentos para evitar multa e juros.", "Financeiro", "Ver contas",
        ))
    if due_soon:
        total = float(sum(item.amount for item in due_soon))
        insights.append(Insight(
            "payables_soon", "Financeiro", WARNING, currency(total),
            f"{len(due_soon)} conta(s) vencem nos próximos 7 dias, somando {currency(total)}.",
            "Conferir o fluxo projetado e programar os pagamentos.", "Financeiro", "Ver contas",
        ))
    return insights


def rule_cmv(session: Session, today: date) -> list[Insight]:
    cmv = cmv_for_period(session, today.replace(day=1), today)
    if not cmv["revenue"]:
        return []
    above = cmv["ratio"] > CMV_TARGET
    return [Insight(
        "cmv", "Financeiro", WARNING if above else INFO, f"{cmv['ratio']:.0%}",
        f"O CMV do mês está {'acima' if above else 'dentro'} da referência de {CMV_TARGET:.0%}.",
        "Revisar custos da ficha técnica, perdas e preços de compra." if above
        else "Manter a conferência de custos e perdas.",
        "Relatórios", "Ver DRE",
    )]


def rule_discounts(session: Session, today: date) -> list[Insight]:
    closed = session.execute(select(Comanda.total, Comanda.discount, Comanda.discount_by, Comanda.discount_reason).where(
        Comanda.status == "Fechada", *day_range(Comanda.closed_at, *_window(today)))).all()
    given = [row for row in closed if float(row.discount or 0) > 0]
    if not given:
        return []
    total_discount = float(sum(row.discount for row in given))
    total_sold = float(sum(row.total for row in closed)) or 1.0
    value_share, count_share = total_discount / total_sold, len(given) / len(closed)
    by_operator: Counter[str] = Counter()
    for row in given:
        by_operator[row.discount_by or "Não identificado"] += float(row.discount)
    top_operator, top_value = by_operator.most_common(1)[0]
    without_reason = sum(1 for row in given if not (row.discount_reason or "").strip())
    alert = value_share >= DISCOUNT_VALUE_ALERT or count_share >= DISCOUNT_COUNT_ALERT
    what = (f"{len(given)} de {len(closed)} comandas fechadas ({count_share:.0%}) tiveram desconto, somando "
            f"{currency(total_discount)}. Quem mais concedeu: {top_operator} ({currency(top_value)}).")
    if without_reason:
        what += f" {without_reason} sem motivo informado."
    return [Insight(
        "discounts", "Financeiro", WARNING if alert else INFO, f"{value_share:.1%}",
        what, "Conferir os motivos e quem tem acesso ao PIN do gerente.", "Comandas", "Ver comandas",
    )]


# --------------------------------------------------------------------------- operação

def rule_prep_time(session: Session, today: date) -> list[Insight]:
    rows = session.execute(select(Order.started_at, Order.ready_at).where(
        Order.started_at.is_not(None), Order.ready_at.is_not(None), *_sold_between(*_window(today)))).all()
    if not rows:
        return []
    average = sum((ready - started).total_seconds() for started, ready in rows) / len(rows) / 60
    return [Insight(
        "prep_time", "Operação", INFO, f"{average:.0f} min",
        f"Tempo médio de preparo nos últimos {WINDOW_DAYS} dias ({len(rows)} pedidos).",
        "Revisar escala e etapas de preparo se o tempo aumentar.", "Cozinha", "Abrir cozinha",
    )]


def rule_peak_hour(session: Session, today: date) -> list[Insight]:
    # Agrega por hora no banco: 24 linhas no máximo, em vez de um registro por pedido.
    hour_expr = extract("hour", Order.created_at)
    count_expr = func.count(Order.id)
    peak = session.execute(
        select(hour_expr, count_expr).where(*_sold_between(*_window(today)))
        .group_by(hour_expr).order_by(count_expr.desc(), hour_expr).limit(1)).first()
    if peak is None:
        return []
    hour, count = int(peak[0]), int(peak[1])
    return [Insight(
        "peak_hour", "Operação", INFO, f"{hour:02d}h",
        f"Maior movimento entre {hour:02d}:00 e {(hour + 1) % 24:02d}:00, com {count} pedido(s) nos últimos {WINDOW_DAYS} dias.",
        "Planejar equipe e pré-preparo para esse intervalo.", "Relatórios", "Ver horários",
    )]


RULES: tuple[Callable[[Session, date], list[Insight]], ...] = (
    rule_stock, rule_payables, rule_discounts, rule_margin, rule_sales_vs_last_week, rule_cmv,
    rule_top_product, rule_combo, rule_prep_time, rule_peak_hour,
)


def collect_insights(session: Session, today: date | None = None) -> list[Insight]:
    today = today or local_today()
    insights = []
    for rule in RULES:
        try:
            insights.extend(rule(session, today))
        except Exception:
            # Uma regra com defeito (ou dado inesperado) não pode esconder os demais alertas.
            logger.exception("Falha na regra de insight %s", rule.__name__)
            session.rollback()  # no PostgreSQL, a transação abortada bloquearia as próximas consultas
    return sorted(insights, key=lambda item: (SEVERITY_ORDER[item.severity], CATEGORIES.index(item.category)))
