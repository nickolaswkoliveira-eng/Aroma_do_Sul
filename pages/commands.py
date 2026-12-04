from html import escape

from sqlalchemy import select
from sqlalchemy.orm import Session
import streamlit as st

from components.layout import confirm_action, flash, metric_card, section_heading
from models.entities import CashSession, Comanda, ComandaOrder, Customer, Order, OrderItem, Product
from services.domain import (
    PAYMENT_METHODS, apply_comanda_discount, assign_comanda_table, close_comanda,
    comanda_balance, discount_from_percent, equal_share, receive_comanda_payment,
    remove_comanda_discount,
)
from services.manager_pin import has_manager_pin
from services.tables import CAN_CLOSE, EATING, FREE, PREPARING, SERVE, TableState, table_count, table_map
from utils.formatting import currency, date_time


def _acting_user() -> str:
    return st.session_state.get("acting_user", "SISTEMA_HOMOLOGACAO")


def _summary_strip(balance: dict[str, float]) -> None:
    cells = [("Subtotal", currency(balance["subtotal"]), "")]
    if balance["discount"] > 0:
        cells.append(("Desconto", f"−{currency(balance['discount'])}", "var(--discount-text)"))
    if balance["paid"] > 0:
        cells.append(("Já pago", currency(balance["paid"]), "var(--ok-text)"))
    cells.append(("Falta pagar", currency(balance["remaining"]), "var(--espresso)"))
    html = "".join(
        f'<div style="flex:1 1 110px;background:var(--surface);border:1px solid var(--line);border-radius:8px;'
        f'padding:.5rem .7rem"><div style="color:var(--muted);font-size:.72rem">{label}</div>'
        f'<div style="font-weight:700;font-size:1.05rem;color:{color or "var(--ink)"}">{value}</div></div>'
        for label, value, color in cells
    )
    st.markdown(f'<div style="display:flex;flex-wrap:wrap;gap:.5rem;margin:.2rem 0 .8rem">{html}</div>',
                unsafe_allow_html=True)


def _render_discount_panel(session: Session, comanda: Comanda, balance: dict[str, float]) -> None:
    applied = balance["discount"]
    if not has_manager_pin(session):
        st.caption("Desconto indisponível: o gerente ainda não definiu o PIN em Configurações.")
        return
    if applied > 0:
        st.caption(f"Desconto aplicado: {currency(applied)} · {comanda.discount_reason or 'sem motivo informado'}")
        def _remove_discount() -> None:
            remove_comanda_discount(session, comanda, _acting_user())
            flash("Desconto removido.", "🏷️")

        if st.button("Remover desconto", key=f"comanda_discount_remove_{comanda.id}"):
            confirm_action(
                f"comanda_discount_remove_{comanda.id}", "Remover desconto?",
                f"O desconto de {currency(applied)} da Comanda #{comanda.id} será removido e o total volta ao valor original.",
                _remove_discount, confirm_label="Remover desconto",
            )
    label = "Alterar desconto" if applied > 0 else "Dar desconto"
    if not st.toggle(label, key=f"comanda_discount_toggle_{comanda.id}"):
        return
    nonce = st.session_state.get(f"comanda_discount_nonce_{comanda.id}", 0)
    suffix = f"{comanda.id}_{nonce}"
    kind = st.segmented_control(
        "Tipo", ("R$", "%"), default="R$", key=f"comanda_discount_kind_{comanda.id}",
    ) or "R$"
    value = st.number_input(
        "Valor do desconto" + (" (%)" if kind == "%" else " (R$)"), min_value=0.0, value=0.0, step=1.0,
        format="%.2f", key=f"comanda_discount_value_{suffix}",
    )
    if kind == "%" and value > 0 and value < 100:
        st.caption(f"Equivale a {currency(discount_from_percent(balance['subtotal'], value))}")
    reason_text = st.text_input("Motivo (opcional)", max_chars=160, key=f"comanda_discount_reason_{suffix}")
    pin = st.text_input("PIN do gerente", type="password", max_chars=4, key=f"comanda_discount_pin_{suffix}")
    if st.button("Aplicar desconto", key=f"comanda_discount_apply_{comanda.id}", type="primary", width="stretch"):
        st.session_state[f"comanda_discount_nonce_{comanda.id}"] = nonce + 1
        try:
            amount = discount_from_percent(balance["subtotal"], value) if kind == "%" else value
            apply_comanda_discount(session, comanda, amount, reason_text, pin, _acting_user())
            st.toast(f"Desconto de {currency(amount)} aplicado.")
            st.rerun()
        except ValueError as error:
            st.error(str(error))


def _render_payment_panel(session: Session, comanda: Comanda, balance: dict[str, float], blocked: bool) -> None:
    remaining = balance["remaining"]
    if remaining <= 0:
        st.caption("Sem saldo a receber.")
        return
    cents = int(round(remaining * 100))
    mode = st.segmented_control(
        "Como receber", ("Valor total", "Dividir igualmente", "Valor livre"),
        default="Valor total", key=f"comanda_mode_{comanda.id}",
    ) or "Valor total"
    method = st.segmented_control(
        "Forma de pagamento", PAYMENT_METHODS, default=PAYMENT_METHODS[0], key=f"comanda_payment_{comanda.id}",
    ) or PAYMENT_METHODS[0]
    people = 1
    if mode == "Valor total":
        amount = remaining
    elif mode == "Dividir igualmente":
        left = st.session_state.get(f"comanda_split_left_{comanda.id}", 2)
        people = int(st.number_input(
            "Pessoas que ainda vão pagar", min_value=1, max_value=30, value=min(left, 30), step=1,
            key=f"comanda_people_{comanda.id}_{left}",
        ))
        amount = equal_share(remaining, people)
        st.caption(
            f"Valor desta pessoa: {currency(amount)}"
            + (" · a última paga o que sobrar" if people > 1 else "")
        )
    else:
        amount = st.number_input(
            "Valor a receber", min_value=0.01, max_value=remaining, value=remaining, step=1.0, format="%.2f",
            key=f"comanda_amount_{comanda.id}_{cents}",
        )
    if method == "Dinheiro" and st.toggle("Calcular troco", key=f"comanda_change_{comanda.id}"):
        given = st.number_input(
            "Valor entregue pelo cliente", min_value=0.0, value=0.0, step=1.0, format="%.2f",
            key=f"comanda_given_{comanda.id}_{cents}_{int(round(amount * 100))}",
        )
        if given >= amount > 0:
            st.success(f"Troco: {currency(given - amount)}")
        elif given > 0:
            st.warning(f"Faltam {currency(amount - given)} do valor entregue.")
    if st.button(
        f"Receber {currency(amount)} em {method}",
        key=f"comanda_close_{comanda.id}",
        type="primary",
        width="stretch",
        disabled=blocked,
    ):
        try:
            result = receive_comanda_payment(session, comanda, method, amount, _acting_user())
            if mode == "Dividir igualmente":
                st.session_state[f"comanda_split_left_{comanda.id}"] = max(people - 1, 1)
            if result["closed"]:
                st.toast(f"Comanda #{comanda.id} fechada. Recebido {currency(result['amount'])}.")
            else:
                st.toast(f"Recebido {currency(result['amount'])}. Falta {currency(result['remaining'])}.")
            st.rerun()
        except ValueError as error:
            st.error(str(error))


def _render_checkout(session: Session, comanda: Comanda, balance: dict[str, float], blocked: bool) -> None:
    in_progress = balance["paid"] > 0 or balance["discount"] > 0
    title = f"Receber pagamento · Falta {currency(balance['remaining'])}"
    with st.expander(title, icon=":material/credit_card:", expanded=in_progress):
        _summary_strip(balance)
        _render_discount_panel(session, comanda, balance)
        st.divider()
        _render_payment_panel(session, comanda, balance, blocked)


def _customer_label(session: Session, comanda: Comanda) -> str:
    customer = session.get(Customer, comanda.customer_id) if comanda.customer_id else None
    return customer.name if customer else "Cliente sem cadastro"


TABLE_STYLE = {
    FREE: ("livre", "Livre", "#B9AFA3"),
    PREPARING: ("preparando", "Preparando", "#C28A2B"),
    SERVE: ("servir", "Servir agora", "#2F7D4A"),
    EATING: ("consumindo", "Consumindo", "#76583F"),
    CAN_CLOSE: ("pode-fechar", "Pode fechar a conta", "#A8432F"),
}


def _elapsed(minutes: int) -> str:
    return f"{minutes} min" if minutes < 60 else f"{minutes // 60} h {minutes % 60:02d} min"


def _go_to_orders(table_number: int | None = None, comanda_id: int | None = None) -> None:
    """Abre a tela de pedidos já apontando para a mesa (nova comanda) ou para a comanda existente."""
    st.session_state.pop("orders.comanda_target", None)
    if comanda_id is not None:
        st.session_state["orders.comanda_target"] = comanda_id
    elif table_number is not None:
        st.session_state["orders.table_number"] = table_number  # mesa pré-selecionada em "Nova comanda"
    st.session_state.active_page = "Pedidos"
    st.query_params["pagina"] = "Pedidos"
    st.rerun()


def _table_card_html(table: TableState) -> str:
    slug, label, _ = TABLE_STYLE[table.state]
    if not table.occupied:
        detail = "Sem comanda aberta"
    else:
        parts = [f"Comanda #{table.comanda_id}" if table.comanda_id else "Pedido em andamento",
                 currency(table.total) if table.total > 0 else "sem itens", _elapsed(table.minutes_open)]
        detail = " · ".join(parts)
        if table.state == SERVE:
            detail += f"<br><b>{table.orders_ready} pedido(s) pronto(s)</b>"
        elif table.state == PREPARING:
            detail += f"<br>{table.orders_preparing} pedido(s) na cozinha"
    return (f'<div class="tmap-card tmap-{slug}"><div class="tmap-n">Mesa {table.number:02d}</div>'
            f'<div class="tmap-s">{label}</div><div class="tmap-m">{detail}</div></div>')


def _render_tables_panel(session: Session, can_add: bool, cash_is_open: bool) -> None:
    tables = table_map(session)
    st.subheader("Mapa de mesas")
    counts = {state: sum(table.state == state for table in tables) for state in TABLE_STYLE}
    legend = "".join(
        f'<span><span class="tmap-dot" style="background:{color}"></span>{label} · {counts[state]}</span>'
        for state, (_, label, color) in TABLE_STYLE.items()
    )
    st.markdown(f'<div class="tmap-legend">{legend}</div>', unsafe_allow_html=True)
    columns = st.columns(min(len(tables), 5))
    for table in tables:
        with columns[(table.number - 1) % len(columns)]:
            st.markdown(_table_card_html(table), unsafe_allow_html=True)
            if not table.occupied:
                if st.button("Abrir mesa", key=f"tmap_open_{table.number}", width="stretch",
                             disabled=not can_add or not cash_is_open,
                             help=None if cash_is_open else "Abra o caixa para registrar pedidos."):
                    _go_to_orders(table_number=table.number)
            else:
                add_column, view_column = st.columns(2)
                if add_column.button("＋ Pedido", key=f"tmap_add_{table.number}", width="stretch",
                                     disabled=not can_add or not cash_is_open):
                    _go_to_orders(table_number=table.number, comanda_id=table.comanda_id)
                if view_column.button("Conta", key=f"tmap_view_{table.number}", width="stretch",
                                      disabled=table.comanda_id is None,
                                      help=None if table.comanda_id else "A conta abre quando a cozinha finalizar o 1º pedido."):
                    st.session_state["commands.focus"] = table.comanda_id
                    st.rerun()


def _comanda_pending_orders(
    comanda: Comanda,
    links_by_comanda: dict[int, list[ComandaOrder]],
    orders_by_id: dict[int, Order],
) -> list[Order]:
    comanda_orders = [
        orders_by_id[link.order_id]
        for link in links_by_comanda.get(comanda.id, [])
        if link.order_id in orders_by_id
    ]
    return [order for order in comanda_orders if order.status not in ("Finalizado", "Cancelado")]


def render(
    session: Session,
    can_add: bool = False,
    can_close: bool = False,
) -> None:
    section_heading("Comandas", "Mapa de mesas, atendimentos abertos e cobrança no caixa")
    tables_total = table_count(session)
    open_comandas = session.scalars(
        select(Comanda)
        .where(Comanda.status == "Aberta")
        .order_by(Comanda.created_at)
    ).all()
    cash_is_open = session.scalar(
        select(CashSession.id).where(CashSession.is_open.is_(True)).limit(1)
    ) is not None
    metric_card("Comandas abertas", str(len(open_comandas)), "Aguardando fechamento")
    _render_tables_panel(session, can_add, cash_is_open)
    if not open_comandas:
        st.session_state.pop("commands.focus", None)
        st.success("Nenhuma comanda em aberto.")
        return
    focus_id = st.session_state.get("commands.focus")
    if focus_id not in {comanda.id for comanda in open_comandas}:
        st.session_state.pop("commands.focus", None)
        focus_id = None

    comanda_ids = [comanda.id for comanda in open_comandas]
    order_links = session.scalars(
        select(ComandaOrder).where(ComandaOrder.comanda_id.in_(comanda_ids))
    ).all()
    links_by_comanda: dict[int, list[ComandaOrder]] = {}
    for link in order_links:
        links_by_comanda.setdefault(link.comanda_id, []).append(link)
    order_ids = [link.order_id for link in order_links]
    orders = session.scalars(select(Order).where(Order.id.in_(order_ids))).all() if order_ids else []
    orders_by_id = {order.id: order for order in orders}
    order_items = session.scalars(
        select(OrderItem).where(OrderItem.order_id.in_(order_ids))
    ).all() if order_ids else []
    items_by_order: dict[int, list[OrderItem]] = {}
    for item in order_items:
        items_by_order.setdefault(item.order_id, []).append(item)
    product_ids = {item.product_id for item in order_items}
    products_by_id = {
        product.id: product for product in session.scalars(select(Product).where(Product.id.in_(product_ids))).all()
    } if product_ids else {}
    customer_ids = {comanda.customer_id for comanda in open_comandas if comanda.customer_id}
    customers_by_id = {
        customer.id: customer.name for customer in session.scalars(select(Customer).where(Customer.id.in_(customer_ids))).all()
    } if customer_ids else {}
    pending_by_comanda = {
        comanda.id: _comanda_pending_orders(comanda, links_by_comanda, orders_by_id)
        for comanda in open_comandas
    }

    if can_close:
        with st.expander("Finalização em lote por mesa"):
            if not cash_is_open:
                st.warning("Caixa fechado: abertura obrigatória para recebimentos.")
            ready = [
                comanda
                for comanda in open_comandas
                if comanda.table_number is not None and not pending_by_comanda.get(comanda.id)
            ]
            if not ready:
                st.caption("Nenhuma comanda de mesa pronta para fechamento em lote.")
            else:
                batch_labels = {
                    comanda.id: (
                        f"Mesa {comanda.table_number:02d} · Comanda #{comanda.id} · "
                        f"{currency(comanda_balance(session, comanda)['remaining'])}"
                    )
                    for comanda in ready
                }
                selected_comandas = st.multiselect(
                    "Mesas prontas para fechamento",
                    [comanda.id for comanda in ready],
                    format_func=lambda value: batch_labels[value],
                    key="comanda_batch_selection",
                )
                batch_method = st.selectbox(
                    "Forma de pagamento (lote)",
                    PAYMENT_METHODS,
                    key="comanda_batch_payment",
                )
                if st.button(
                    "Fechar comandas selecionadas",
                    key="comanda_batch_close",
                    type="primary",
                    disabled=not selected_comandas or not cash_is_open,
                    width="stretch",
                ):
                    closed: list[int] = []
                    errors: list[str] = []
                    for comanda_id in selected_comandas:
                        target = next((item for item in ready if item.id == comanda_id), None)
                        if target is None:
                            continue
                        try:
                            close_comanda(
                                session,
                                target,
                                batch_method,
                                st.session_state.get("acting_user", "SISTEMA_HOMOLOGACAO"),
                            )
                            closed.append(target.id)
                        except ValueError as error:
                            errors.append(f"Comanda #{target.id}: {error}")
                    for message in errors:
                        st.error(message)
                    if closed:
                        flash("Comandas fechadas: " + ", ".join(f"#{comanda_id}" for comanda_id in closed), ":material/receipt_long:")
                        if not errors:
                            st.rerun()

    if focus_id is not None:
        shown_comandas = [comanda for comanda in open_comandas if comanda.id == focus_id]
        info_column, clear_column = st.columns([4, 1], vertical_alignment="center")
        info_column.info(f"Mostrando só a Comanda #{focus_id}.")
        if clear_column.button("Ver todas", key="commands.focus_clear", width="stretch"):
            st.session_state.pop("commands.focus", None)
            st.rerun()
    else:
        shown_comandas = open_comandas
    for comanda in shown_comandas:
        customer_name = customers_by_id.get(comanda.customer_id, "Cliente sem cadastro")
        comanda_orders = [
            orders_by_id[link.order_id]
            for link in links_by_comanda.get(comanda.id, [])
            if link.order_id in orders_by_id
        ]
        pending_orders = pending_by_comanda.get(comanda.id, [])
        with st.container(key=f"comanda_{comanda.id}"):
            table_label = f"Mesa {comanda.table_number:02d}" if comanda.table_number is not None else "Sem mesa"
            st.markdown(f"### Comanda #{comanda.id} · {table_label} · {escape(customer_name)}")
            st.caption(f"Aberta às {date_time(comanda.created_at)}")
            balance = comanda_balance(session, comanda)
            st.markdown(f"**Total da conta · {currency(balance['subtotal'])}**")
            if balance["discount"] > 0 or balance["paid"] > 0:
                st.caption(f"Falta pagar {currency(balance['remaining'])}")
            for order in comanda_orders:
                st.markdown(f"**Pedido #{order.id} · {order.status}**")
                items = items_by_order.get(order.id, [])
                for item in items:
                    product = products_by_id.get(item.product_id)
                    if product:
                        st.write(
                            f"{item.quantity}× {product.name} · "
                            f"{currency(item.quantity * item.unit_price)}"
                        )
            if pending_orders:
                st.info(
                    "Há pedidos em preparo. A conta poderá ser fechada quando "
                    "todos forem finalizados na cozinha."
                )
            actions = st.columns([1, 1])
            if can_add:
                with actions[0]:
                    if st.button(
                        "Adicionar pedido",
                        key=f"comanda_add_{comanda.id}",
                        width="stretch",
                        disabled=not cash_is_open,
                    ):
                        st.session_state["orders.comanda_target"] = comanda.id
                        st.session_state.active_page = "Pedidos"
                        st.query_params["pagina"] = "Pedidos"
                        st.rerun()
            else:
                actions[0].caption("Sem permissão para adicionar pedidos.")
            with actions[1]:
                table_number = st.selectbox(
                    "Mesa",
                    [None, *range(1, tables_total + 1)],
                    index=(
                        comanda.table_number
                        if comanda.table_number in range(1, tables_total + 1)
                        else 0
                    ),
                    format_func=lambda value: "Sem mesa / balcão" if value is None else f"Mesa {value:02d}",
                    key=f"comanda_table_{comanda.id}",
                )
                if st.button("Salvar mesa", key=f"comanda_table_save_{comanda.id}", width="stretch"):
                    try:
                        assign_comanda_table(
                            session,
                            comanda,
                            table_number,
                            st.session_state.get("acting_user", "SISTEMA_HOMOLOGACAO"),
                        )
                        flash("Mesa atualizada.", "🪑")
                        st.rerun()
                    except ValueError as error:
                        st.error(str(error))
            if not can_close:
                actions[1].caption("A cobrança é restrita ao Caixa.")
            if not cash_is_open:
                st.warning("Caixa fechado: abertura obrigatória para novos pedidos e recebimentos.")
            if can_close:
                _render_checkout(session, comanda, balance, bool(pending_orders) or not cash_is_open)
            st.divider()
