from html import escape
from io import BytesIO

import pandas as pd
from sqlalchemy import func, select
from sqlalchemy.orm import Session
import streamlit as st

from components.layout import confirm_action, flash, metric_card, section_heading
from models.entities import (
    CashMovement, CashSession, Comanda, ComandaOrder, ComandaPayment, Order, OrderItem, OwnConsumption, Product,
)
from services.domain import (
    CASH_SALE_METHODS, add_cash_movement, cash_summary, close_cash, open_cash, register_own_consumption,
)
from utils.errors import safe_error_message
from utils.formatting import currency, date_time
from utils.session_state import persistent_number_input, persistent_segmented_control


def _payment_methods(session: Session, comanda_ids: set[int], movements: list[CashMovement]) -> dict[int, str]:
    """Formas de pagamento de cada comanda, pela tabela de pagamentos (vale mesmo se pagou em outro turno).

    Antes só se olhavam os lançamentos DESTE turno, pelo texto "Comanda #N": uma comanda finalizada neste
    turno e paga no seguinte saía com forma "-". O texto continua como reserva para comandas antigas
    (anteriores à tabela comanda_pagamentos).
    """
    methods: dict[int, list[str]] = {}
    if comanda_ids:
        for comanda_id, method in session.execute(
            select(ComandaPayment.comanda_id, ComandaPayment.method)
            .where(ComandaPayment.comanda_id.in_(comanda_ids)).order_by(ComandaPayment.id)
        ):
            methods.setdefault(comanda_id, []).append(method)
    legacy: dict[int, list[str]] = {}
    for movement in movements:
        code = movement.description.removeprefix("Comanda #").strip()
        if movement.description.startswith("Comanda #") and code.isdigit():
            legacy.setdefault(int(code), []).append(movement.method)
    for comanda_id, value in legacy.items():
        methods.setdefault(comanda_id, value)
    return {comanda_id: " + ".join(dict.fromkeys(value)) for comanda_id, value in methods.items()}


def _build_cash_close_excel(session: Session, cash_session: CashSession) -> bytes:
    opened_at = cash_session.opened_at
    closed_at = cash_session.closed_at or cash_session.opened_at
    movements = session.scalars(
        select(CashMovement)
        .where(CashMovement.cash_session_id == cash_session.id)
        .order_by(CashMovement.created_at)
    ).all()
    orders = session.scalars(
        select(Order).where(
            Order.status == "Finalizado",
            Order.finished_at.is_not(None),
            Order.finished_at >= opened_at,
            Order.finished_at <= closed_at,
        )
    ).all()
    order_ids = [order.id for order in orders]
    links = session.scalars(select(ComandaOrder).where(ComandaOrder.order_id.in_(order_ids))).all() if order_ids else []
    comanda_by_order = {link.order_id: link.comanda_id for link in links}
    payment_by_comanda = _payment_methods(session, set(comanda_by_order.values()), movements)
    order_items = session.scalars(select(OrderItem).where(OrderItem.order_id.in_(order_ids))).all() if order_ids else []
    items_by_order: dict[int, list[OrderItem]] = {}
    product_ids: set[int] = set()
    for item in order_items:
        items_by_order.setdefault(item.order_id, []).append(item)
        product_ids.add(item.product_id)
    products_by_id = {
        product.id: product for product in session.scalars(select(Product).where(Product.id.in_(product_ids))).all()
    } if product_ids else {}
    details = []
    for order in orders:
        comanda_id = comanda_by_order.get(order.id)
        payment_method = payment_by_comanda.get(comanda_id, "-") if comanda_id else "-"
        for item in items_by_order.get(order.id, []):
            product = products_by_id.get(item.product_id)
            if product is None:
                continue
            details.append({
                "Data": order.finished_at.date().isoformat() if order.finished_at else "-",
                "Hora": order.finished_at.strftime("%H:%M") if order.finished_at else "-",
                "Comanda": comanda_id if comanda_id else "-",
                "Pedido": order.id,
                "Produto": product.name,
                "Quantidade": item.quantity,
                "Valor unitário": float(item.unit_price),
                "Valor total": float(item.quantity * item.unit_price),
                "Forma de pagamento": payment_method,
            })
    entries = sum(movement.amount for movement in movements if movement.movement_type == "Entrada")
    exits = sum(movement.amount for movement in movements if movement.movement_type == "Saída")
    summary = pd.DataFrame([{
        "Operador": cash_session.operator,
        "Abertura": date_time(cash_session.opened_at),
        "Fechamento": date_time(cash_session.closed_at),
        "Saldo inicial": float(cash_session.opening_balance),
        "Entradas": float(entries),
        "Saídas": float(exits),
        "Saldo final": float(cash_session.closing_balance or 0),
        "Dinheiro esperado na gaveta": float(cash_session.expected_cash) if cash_session.expected_cash is not None else None,
        "Dinheiro contado": float(cash_session.counted_cash) if cash_session.counted_cash is not None else None,
        "Diferença": float(cash_session.difference) if cash_session.difference is not None else None,
        "Observação": cash_session.close_notes or "",
    }])
    output = BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        pd.DataFrame(details).to_excel(writer, sheet_name="Movimentacao", index=False)
        summary.to_excel(writer, sheet_name="Resumo", index=False)
    return output.getvalue()


def _render_own_consumption(session: Session) -> None:
    st.caption("Baixa o estoque e registra o custo como perda. Não altera o saldo do caixa.")
    products = session.scalars(select(Product).where(Product.active.is_(True)).order_by(Product.name)).all()
    options = {f"{product.name} ({product.code})": product.id for product in products}
    if not options:
        st.info("Nenhum produto cadastrado.")
        return
    first, second, third = st.columns([2, 1, 1.5])
    with first:
        label = st.selectbox("Produto", list(options), key="cash.own.product")
    with second:
        quantity = st.number_input("Quantidade", min_value=1, step=1, value=1, key="cash.own.quantity")
    with third:
        consumed_by = st.text_input("Quem consumiu (opcional)", key="cash.own.by")
    if st.button("Registrar consumo próprio", key="cash.own.submit"):
        try:
            cost = register_own_consumption(
                session, options[label], int(quantity), consumed_by,
                responsible=st.session_state.get("acting_user", "SISTEMA_HOMOLOGACAO"),
            )
            flash(f"Consumo registrado. Perda de {currency(cost)}.", ":material/edit_note:")
            st.rerun()
        except ValueError as error:
            st.error(str(error))
    recent = session.scalars(select(OwnConsumption).order_by(OwnConsumption.created_at.desc()).limit(10)).all()
    if recent:
        names = {product.id: product.name for product in products}
        st.dataframe([{
            "Data": date_time(item.created_at), "Produto": names.get(item.product_id, "-"),
            "Qtd": item.quantity, "Custo": currency(item.total_cost), "Quem": item.consumed_by or "-",
        } for item in recent], width="stretch", hide_index=True)


MOVEMENT_KINDS = {
    "Sangria": ("Saída", "Sangria", "Retirada de dinheiro da gaveta (para o cofre ou o banco).", True),
    "Suprimento": ("Entrada", "Suprimento", "Dinheiro colocado na gaveta, como troco.", False),
    "Despesa": ("Saída", "Despesa", "Pagamento feito com dinheiro da gaveta (gelo, gás, entregador…).", True),
    "Entrada avulsa": ("Entrada", "Dinheiro", "Dinheiro recebido fora de uma comanda.", False),
}
LIST_LIMIT = 15


def _acting_user() -> str:
    return st.session_state.get("acting_user", "SISTEMA_HOMOLOGACAO")


def _strip(cells: list[tuple[str, str, str]]) -> None:
    """Faixa de números compacta: (rótulo, valor, cor opcional). A cor vem do código; o texto é escapado."""
    html = "".join(
        f'<div style="flex:1 1 120px;background:var(--surface);border:1px solid var(--line);border-radius:8px;'
        f'padding:.5rem .7rem"><div style="color:var(--muted);font-size:.72rem">{escape(label)}</div>'
        f'<div style="font-weight:700;font-size:1.05rem;color:{color or "var(--ink)"}">{escape(value)}</div></div>'
        for label, value, color in cells
    )
    st.markdown(f'<div style="display:flex;flex-wrap:wrap;gap:.5rem;margin:.2rem 0 .8rem">{html}</div>',
                unsafe_allow_html=True)


def _difference_text(difference: float) -> tuple[str, str]:
    if abs(difference) < 0.005:
        return "Confere", "var(--ok-text)"
    if difference > 0:
        return f"Sobra de {currency(difference)}", "var(--warn-text)"
    return f"Falta {currency(-difference)}", "var(--bad-text)"


def _movement_label(item: CashMovement) -> str:
    if item.description.startswith("Comanda #"):
        return "Venda"
    return {"Sangria": "Sangria", "Suprimento": "Suprimento", "Despesa": "Despesa"}.get(
        item.method, "Entrada avulsa" if item.movement_type == "Entrada" else "Saída avulsa")


def _movement_rows(items: list[CashMovement]) -> list[dict]:
    return [{
        "Hora": f"{item.created_at:%H:%M}", "Tipo": _movement_label(item), "Forma": item.method,
        "Valor": ("+ " if item.movement_type == "Entrada" else "− ") + currency(item.amount),
        "Descrição": item.description or "—",
    } for item in items]


def _render_last_shift(session: Session) -> None:
    last = session.scalar(select(CashSession).where(CashSession.is_open.is_(False)).order_by(CashSession.closed_at.desc()))
    if last is None:
        return
    st.subheader("Último turno")
    cells = [("Operador", last.operator, ""), ("Fechado em", date_time(last.closed_at), "")]
    if last.counted_cash is None:
        cells.append(("Conferência", "Fechado sem contagem", "var(--muted)"))
    else:
        text, color = _difference_text(float(last.difference or 0))
        cells += [("Gaveta esperada", currency(last.expected_cash or 0), ""),
                  ("Gaveta contada", currency(last.counted_cash), ""), ("Resultado", text, color)]
    _strip(cells)
    if last.close_notes:
        st.caption(f"Observação: {last.close_notes}")


def _render_closed(session: Session) -> None:
    st.subheader("Abrir turno")
    first, second = st.columns([1, 1])
    with first:
        # O operador é sempre quem está logado: antes era texto livre ("Administrador" por padrão), e a quebra
        # de caixa podia ficar no nome da pessoa errada (LGPD art. 6º, V: exatidão do dado).
        operator = st.session_state.get("acting_user", "SISTEMA_HOMOLOGACAO")
        st.text_input("Operador", value=operator, disabled=True,      # sem key: acompanha quem está logado
                      help="O turno fica no nome de quem está logado. Para abrir em nome de outra pessoa, "
                           "ela precisa entrar com o próprio usuário.")
    with second:
        opening = persistent_number_input("Dinheiro inicial na gaveta (troco)", key="cash.opening_balance",
                                          default=0.0, min_value=0.0, step=10.0)
    if st.button("Abrir caixa", type="primary", key="cash.open_button"):
        try:
            open_cash(session, opening, operator)
            flash("Caixa aberto.", ":material/payments:")
            st.rerun()
        except ValueError as error:
            st.error(str(error))
    _render_last_shift(session)
    exported_cash_id = st.session_state.get("cash.last_closed_id")
    exported_cash = session.get(CashSession, exported_cash_id) if exported_cash_id else None
    if exported_cash and not exported_cash.is_open and exported_cash.closed_at:
        try:
            st.download_button(
                "Baixar fechamento em Excel",
                data=_build_cash_close_excel(session, exported_cash),
                file_name=f"fechamento-caixa-{exported_cash.closed_at:%Y%m%d-%H%M}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                key=f"cash.download.last.{exported_cash.id}",
            )
        except (ImportError, ValueError) as error:
            st.error(safe_error_message("Não foi possível gerar o Excel de fechamento", error))
    history = session.scalars(select(CashSession).order_by(CashSession.opened_at.desc()).limit(10)).all()
    if history:
        st.subheader("Turnos recentes")
        st.dataframe([{
            "Operador": item.operator, "Abertura": date_time(item.opened_at),
            "Gaveta esperada": currency(item.expected_cash) if item.expected_cash is not None else "—",
            "Gaveta contada": currency(item.counted_cash) if item.counted_cash is not None else "—",
            "Diferença": _difference_text(float(item.difference))[0] if item.difference is not None else "—",
            "Status": "Aberto" if item.is_open else "Fechado",
        } for item in history], width="stretch", hide_index=True)
    with st.expander("Consumo próprio (baixa de estoque, não mexe no caixa)"):
        _render_own_consumption(session)


def _render_movement_form(session: Session, cash: CashSession) -> None:
    st.subheader("Registrar movimento")
    kind = persistent_segmented_control("O que registrar?", list(MOVEMENT_KINDS), key="cash.kind",
                                        default="Sangria") or "Sangria"
    movement_type, method, hint, description_required = MOVEMENT_KINDS[kind]
    st.caption(hint + " As vendas já entram sozinhas quando a comanda é paga.")
    nonce = st.session_state.get("cash.form_nonce", 0)
    amount_column, description_column = st.columns([1, 2])
    amount = amount_column.number_input("Valor (R$)", min_value=0.0, value=0.0, step=5.0, format="%.2f",
                                        key=f"cash.amount.{nonce}")
    description = description_column.text_input(
        "Descrição" + (" (obrigatória)" if description_required else " (opcional)"), max_chars=200,
        key=f"cash.description.{nonce}", placeholder="Ex.: gás do fogão" if kind == "Despesa" else "")
    if st.button(f"Registrar {kind.lower()}", type="primary", key="cash.movement_button"):
        if amount <= 0:
            st.error("Informe um valor maior que zero.")
        elif description_required and not description.strip():
            st.error(f"Descreva a {kind.lower()} para o fechamento ficar claro.")
        else:
            try:
                add_cash_movement(session, cash, movement_type, method, amount, description.strip(), _acting_user())
                st.session_state["cash.form_nonce"] = nonce + 1
                flash(f"{kind} de {currency(amount)} registrada.", ":material/check_circle:")
                st.rerun()
            except ValueError as error:
                st.error(str(error))


def _render_close_section(session: Session, cash: CashSession, summary: dict) -> None:
    open_comandas = session.scalar(select(func.count(Comanda.id)).where(Comanda.status == "Aberta")) or 0
    with st.expander("Fechar caixa", icon=":material/lock:", expanded=False):
        expected = summary["expected_cash"]
        st.markdown(f"Dinheiro esperado na gaveta: **{currency(expected)}**")
        st.caption(
            f"Abertura {currency(summary['opening'])} + vendas em dinheiro {currency(summary['sales']['Dinheiro'])}"
            f" + suprimentos {currency(summary['supplements'])} − sangrias {currency(summary['sangrias'])}"
            f" − despesas {currency(summary['expenses'])}. Pix e cartão não entram na gaveta.")
        counted = st.number_input("Dinheiro contado na gaveta (R$)", min_value=0.0, value=None, step=1.0,
                                  format="%.2f", placeholder="Conte o dinheiro e informe o valor", key="cash.counted")
        difference = None
        if counted is not None:
            difference = round(float(counted) - expected, 2)
            text, _ = _difference_text(difference)
            (st.success if abs(difference) < 0.005 else st.warning)(text)
        notes = st.text_input("Observação (opcional)", max_chars=200, key="cash.close_notes",
                              placeholder="Ex.: troco dado a mais na mesa 3")
        if open_comandas:
            st.warning(f"Há {open_comandas} comanda(s) aberta(s). Com o caixa fechado não é possível receber nem lançar pedidos.")

        def _close_current_cash() -> None:
            close_cash(session, cash, float(counted), notes, _acting_user())
            st.session_state["cash.last_closed_id"] = cash.id
            flash(f"Caixa fechado. Gaveta: {_difference_text(difference)[0].lower()}.", ":material/lock:")

        if st.button("Fechar caixa", type="primary", key="cash.close_button", disabled=counted is None):
            confirm_action(
                "cash.close", "Fechar o caixa?",
                f"O turno de {cash.operator} será encerrado. Gaveta esperada {currency(expected)}, "
                f"contada {currency(counted)} ({_difference_text(difference)[0].lower()}). "
                "Novos pedidos ficam bloqueados até abrir outro turno.",
                _close_current_cash, confirm_label="Fechar caixa",
            )


def render(session: Session) -> None:
    section_heading("Caixa", "Abertura, recebimentos, saídas e conferência da gaveta")
    cash = session.scalar(select(CashSession).where(CashSession.is_open.is_(True)))
    if cash is None:
        _render_closed(session)
        return
    summary = cash_summary(session, cash)  # o saldo contábil (cash_balance) era lido e nunca usado
    cards = st.columns(4)
    with cards[0]:
        metric_card("Dinheiro na gaveta", currency(summary["expected_cash"]), "O que deve ter em notas e moedas", prominent=True)
    with cards[1]:
        metric_card("Vendas do turno", currency(summary["sales_total"]),
                    f"{sum(summary['sales_count'].values())} recebimento(s)", prominent=True)
    with cards[2]:
        metric_card("Sangrias e despesas", currency(summary["sangrias"] + summary["expenses"]),
                    "Saídas de dinheiro da gaveta", prominent=True)
    with cards[3]:
        metric_card("Operador", cash.operator, f"Aberto {date_time(cash.opened_at)}", prominent=True)
    _strip([(method, currency(summary["sales"][method]), "") for method in CASH_SALE_METHODS]
           + [("Troco inicial", currency(summary["opening"]), "")])

    _render_movement_form(session, cash)
    movements = session.scalars(select(CashMovement).where(CashMovement.cash_session_id == cash.id)
                                .order_by(CashMovement.created_at.desc(), CashMovement.id.desc())).all()
    st.subheader("Movimentos do turno")
    if not movements:
        st.caption("Nenhum movimento ainda. As vendas aparecem aqui quando a comanda é paga.")
    else:
        st.dataframe(_movement_rows(movements[:LIST_LIMIT]), width="stretch", hide_index=True)
        if len(movements) > LIST_LIMIT:
            with st.expander(f"Ver todos os {len(movements)} movimentos"):
                st.dataframe(_movement_rows(movements), width="stretch", hide_index=True)
    _render_close_section(session, cash, summary)
    with st.expander("Consumo próprio (baixa de estoque, não mexe no caixa)"):
        _render_own_consumption(session)
