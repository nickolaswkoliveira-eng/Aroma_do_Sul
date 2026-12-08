from datetime import timedelta
from html import escape

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session
import streamlit as st
import streamlit.components.v1 as components

from components.layout import metric_card, section_heading
from components.order_actions import cancel_button, render_cancel_dialog
from database.connection import get_session
from models.entities import Addon, CashSession, Category, Comanda, Customer, Order, OrderItem, Product, Stock
from services.domain import create_order
from services.tables import table_count
from services.kitchen_ticket import build_kitchen_ticket_html
from utils.clock import day_range, local_today
from utils.formatting import currency, date_time
from utils.session_state import (
    PERSISTENT_WIDGETS, persist_value, persistent_selectbox, persistent_text_input,
    persistent_widget, persistent_toggle,
)

QUICK_MODE_STYLE = """
<style>
div[class*="st-key-quick_add_"] button {
  min-height: 4rem !important;
  font-size: 1.05rem !important;
  font-weight: 700 !important;
}
</style>
"""


def _line_key(product_id: int, addon_ids) -> str:
    """Cada combinação produto + adicionais é uma linha: "Cappuccino" e "Cappuccino + shot extra" não se misturam."""
    return f"{product_id}:{'-'.join(str(addon_id) for addon_id in sorted(addon_ids))}"


def _add_to_cart(product_id: int, addon_ids=()) -> None:
    key = _line_key(product_id, addon_ids)
    line = st.session_state.cart.setdefault(
        key, {"product_id": product_id, "quantity": 0, "notes": "", "addons": sorted(addon_ids)})
    line["quantity"] += 1


def _remove_line(key: str) -> None:
    st.session_state.cart.pop(key, None)
    for prefix in ("orders.cart_note.", "orders.cart_addons."):
        st.session_state.pop(f"{prefix}{key}", None)


def _change_line_quantity(key: str, delta: int) -> None:
    line = st.session_state.cart.get(key)
    if line is None:
        return
    line["quantity"] += delta
    if line["quantity"] <= 0:
        _remove_line(key)


def _apply_line_addons(key: str) -> None:
    """Ao trocar os adicionais a linha muda de identidade; se já existir igual, as quantidades se somam."""
    selected = sorted(st.session_state.get(f"orders.cart_addons.{key}", []))
    cart = st.session_state.cart
    line = cart.pop(key, None)
    if line is None:
        return
    st.session_state.pop(f"orders.cart_addons.{key}", None)
    st.session_state.pop(f"orders.cart_note.{key}", None)
    new_key = _line_key(line["product_id"], selected)
    line["addons"] = selected
    existing = cart.get(new_key)
    if existing is not None:
        existing["quantity"] += line["quantity"]
        existing["notes"] = existing["notes"] or line["notes"]
    else:
        cart[new_key] = line


def _unit_price(product: Product, item: dict, addons_by_id: dict[int, Addon]) -> float:
    return float(product.sale_price) + sum(float(addons_by_id[addon_id].price)
                                           for addon_id in item.get("addons", []) if addon_id in addons_by_id)


def _render_cart_line(key: str, product: Product, item: dict, quick_mode: bool,
                      addons_by_id: dict[int, Addon], active_addons: list[Addon]) -> None:
    """Linha do carrinho: nome, adicionais, total, − / + / ×, e (no balcão) adicionais e observação."""
    chosen = [addons_by_id[addon_id].name for addon_id in item.get("addons", []) if addon_id in addons_by_id]
    line, decrease, increase, remove = st.columns([4, 1, 1, 1], vertical_alignment="center")
    line.markdown(
        f"**{item['quantity']}× {product.name}**"
        + (f"  \n＋ {', '.join(chosen)}" if chosen else "")
        + f"  \n{currency(_unit_price(product, item, addons_by_id) * item['quantity'])}"
    )
    changed = False
    if decrease.button("−", key=f"decrease_order_item_{key}", help="Diminuir quantidade", width="stretch"):
        _change_line_quantity(key, -1)
        changed = True
    if increase.button("+", key=f"increase_order_item_{key}", help="Aumentar quantidade", width="stretch"):
        _change_line_quantity(key, 1)
        changed = True
    if remove.button("×", key=f"remove_order_item_{key}", help="Remover item", width="stretch"):
        _remove_line(key)
        changed = True
    if changed:
        st.rerun(scope="fragment")
    if quick_mode:
        return
    addon_column, note_column = st.columns(2)
    if active_addons:
        with addon_column.popover(f"＋ Adicionais ({len(chosen)})" if chosen else "＋ Adicionais", use_container_width=True):
            st.multiselect(
                "Adicionais deste item", [addon.id for addon in active_addons], default=item.get("addons", []),
                key=f"orders.cart_addons.{key}", on_change=_apply_line_addons, args=(key,),
                format_func=lambda value: f"{addons_by_id[value].name} (+{currency(addons_by_id[value].price)})",
            )
            st.caption("Valem para todas as unidades desta linha.")
    with note_column.popover(item["notes"] if item.get("notes") else "Observação", icon=":material/edit_note:", use_container_width=True):
        item["notes"] = st.text_input("Observação do item", value=item.get("notes", ""),
                                      key=f"orders.cart_note.{key}", placeholder="Ex.: sem açúcar",
                                      max_chars=NOTES_MAX_CHARS, help=NOTES_PRIVACY_HELP)


PRINT_SCRIPT = "<script>window.onload=function(){window.focus();window.print();};</script>"


def _with_auto_print(ticket_html: str) -> str:
    return ticket_html.replace("</body>", f"{PRINT_SCRIPT}</body>", 1)


def _query_table_number(raw_value: str | None, limit: int) -> int | None:
    if not raw_value:
        return None
    if not str(raw_value).isdigit():
        return None
    value = int(raw_value)
    if value < 1 or value > limit:
        return None
    return value


def _order_counters(session: Session) -> tuple[int, int, int]:
    """Ativos, aguardando e concluídos hoje numa única consulta (o painel roda a cada 8 s por aparelho)."""
    today = local_today()
    finished_today = and_(Order.status == "Finalizado", *day_range(Order.finished_at, today, today))
    active, waiting, completed = session.execute(select(
        func.sum(case((Order.status.in_(("Recebido", "Em preparo")), 1), else_=0)),
        func.sum(case((Order.status == "Recebido", 1), else_=0)),
        func.sum(case((finished_today, 1), else_=0)),
    ).where(or_(Order.status.in_(("Recebido", "Em preparo")), finished_today))).one()
    return int(active or 0), int(waiting or 0), int(completed or 0)


def _sales_ranking(session: Session, today) -> tuple[set[int], dict[int, object]]:
    """Mais vendidos (top 8) e última venda por produto nos últimos 30 dias, numa consulta.

    Antes eram duas consultas sobre TODO o histórico de itens, refeitas a cada clique no catálogo.
    """
    rows = session.execute(
        select(OrderItem.product_id, func.sum(OrderItem.quantity), func.max(Order.created_at))
        .join(Order, Order.id == OrderItem.order_id)
        .where(Order.status != "Cancelado", *day_range(Order.created_at, today - timedelta(days=29), today))
        .group_by(OrderItem.product_id)
    ).all()
    ranked = sorted(rows, key=lambda row: row[1] or 0, reverse=True)
    return {row[0] for row in ranked[:8]}, {row[0]: row[2] for row in rows}


def _render_live_orders_panel_content(session: Session) -> None:
    active_orders, waiting_orders, completed_today = _order_counters(session)
    status_cols = st.columns(3)
    with status_cols[0]:
        metric_card("Pedidos ativos", str(active_orders), "Em atendimento")
    with status_cols[1]:
        metric_card("Aguardando preparo", str(waiting_orders), "Na fila da cozinha")
    with status_cols[2]:
        metric_card("Concluídos hoje", str(completed_today), "Finalizados")
    latest_orders = session.scalars(select(Order).order_by(Order.created_at.desc()).limit(8)).all()
    with st.expander("Atualização em tempo real", expanded=False):
        st.caption("Pedidos do celular aparecem aqui automaticamente (atualização a cada 8 segundos).")
        for order in latest_orders:
            table_label = f"Mesa {order.table_number:02d}" if order.table_number is not None else "Sem mesa"
            line_column, cancel_column = st.columns([4, 1], vertical_alignment="center")
            line_column.write(
                f"**#{order.id} · {order.status} · {table_label}** · "
                f"{date_time(order.created_at)} · {currency(order.total)}"
            )
            with cancel_column:
                cancel_button(order, key=f"orders.cancel.{order.id}", label="Cancelar")


@st.fragment(run_every="8s")
def _render_live_orders_panel_auto() -> None:
    session = get_session()
    try:
        _render_live_orders_panel_content(session)
    finally:
        session.close()


def render(session: Session) -> None:
    quick_mode = st.query_params.get("acesso") == "atendimento"
    tables_total = table_count(session)
    locked_table_number = _query_table_number(st.query_params.get("mesa"), tables_total)
    if "cart" not in st.session_state:
        st.session_state.cart = {}
    if quick_mode:
        st.markdown(QUICK_MODE_STYLE, unsafe_allow_html=True)
        st.title("Novo pedido" + (f" · Mesa {locked_table_number:02d}" if locked_table_number is not None else ""))
        if locked_table_number is None:
            st.warning(f"Mesa inválida no QR Code. Use um QR de mesa entre 01 e {tables_total:02d}.")
    else:
        render_cancel_dialog()
        section_heading("Pedidos", "Monte o pedido e acompanhe o atendimento")
        live_refresh = persistent_toggle(
            "Atualizar pedidos em tempo real (8s)",
            key="orders.live_refresh",
            default=True,
        )
        if live_refresh:
            _render_live_orders_panel_auto()
        else:
            _render_live_orders_panel_content(session)
    _render_order_builder(quick_mode, locked_table_number)


@st.fragment
def _render_order_builder(quick_mode: bool, locked_table_number: int | None) -> None:
    session = get_session()
    try:
        _render_order_builder_content(session, quick_mode, locked_table_number)
    finally:
        session.close()


CLEAR_CUSTOMER_FLAG = "orders.clear_customer"
# LGPD (M8): observações recebem alergias, que são dado de saúde. A dica pede só o necessário para o preparo.
NOTES_MAX_CHARS = 200
NOTES_PRIVACY_HELP = ("Escreva só o necessário para o preparo (ex.: \"sem amendoim — alergia\"). "
                      "Não registre diagnósticos, documentos ou contatos.")
# LGPD (minimização): o telefone não é usado em nenhuma funcionalidade, então não é coletado.
# Reative só quando houver finalidade definida (ex.: aviso por WhatsApp) e aviso de privacidade correspondente.
COLLECT_CUSTOMER_PHONE = False
CUSTOMER_FIELDS = ("orders.customer_name", "orders.customer_phone", "orders.notes")


def _clear_customer_fields() -> None:
    """Dados do cliente valem para um pedido só. Antes, nome e telefone ficavam preenchidos e o pedido seguinte
    podia ser gravado em nome de outra pessoa (LGPD: exatidão e confidencialidade)."""
    if not st.session_state.pop(CLEAR_CUSTOMER_FLAG, False):
        return
    durable = st.session_state.get(PERSISTENT_WIDGETS, {})
    for key in CUSTOMER_FIELDS:
        st.session_state.pop(key, None)
        durable.pop(key, None)


def _render_order_builder_content(session: Session, quick_mode: bool, locked_table_number: int | None) -> None:
    _clear_customer_fields()
    flash = st.session_state.pop("orders.flash", None)
    if flash:
        st.success(flash)
    print_now = st.session_state.pop("orders.print_now", None)
    if print_now:
        components.html(print_now, height=0)
    if quick_mode:
        st.session_state["orders.auto_print"] = False
    else:
        with st.expander("Impressão da cozinha (80 mm)", icon=":material/print:"):
            st.toggle("Imprimir automaticamente ao finalizar", value=True, key="orders.auto_print")
            last_ticket = st.session_state.get("orders.last_ticket")
            if last_ticket and st.button("Reimprimir último pedido", key="orders.reprint"):
                st.session_state["orders.print_now"] = _with_auto_print(last_ticket)
                st.rerun(scope="fragment")
            st.caption("Na janela de impressão, escolha a I7 Plus e papel 80 mm. Dica: ative a impressão direta (kiosk) no navegador para não abrir a janela.")
    products = session.scalars(select(Product).where(Product.active.is_(True), Product.sale_price > 0).order_by(Product.name)).all()
    categories = session.scalars(select(Category).where(Category.active.is_(True)).order_by(Category.name)).all()
    open_comandas = session.scalars(
        select(Comanda).where(Comanda.status == "Aberta").order_by(Comanda.created_at)
    ).all()
    cash_open = session.scalar(select(CashSession.id).where(CashSession.is_open.is_(True)).limit(1)) is not None
    if not cash_open:
        st.warning("Caixa fechado. Abra um turno no módulo Caixa para registrar novos pedidos.")
    comanda_ids = {comanda.id for comanda in open_comandas}
    if st.session_state.get("orders.comanda_target") not in comanda_ids:
        st.session_state.pop("orders.comanda_target", None)
    locked_comanda = None
    if quick_mode and locked_table_number is not None:
        table_comandas = [comanda for comanda in open_comandas if comanda.table_number == locked_table_number]
        if table_comandas:
            locked_comanda = table_comandas[0]
            st.session_state["orders.comanda_target"] = locked_comanda.id
        else:
            st.session_state.pop("orders.comanda_target", None)
    customer_ids = {comanda.customer_id for comanda in open_comandas if comanda.customer_id is not None}
    customers_by_id = {
        customer.id: customer.name
        for customer in session.scalars(select(Customer).where(Customer.id.in_(customer_ids))).all()
    } if customer_ids else {}
    comanda_labels = {
        comanda.id: (
            f"Comanda #{comanda.id} · "
            f"{f'Mesa {comanda.table_number:02d} · ' if comanda.table_number is not None else ''}"
            f"{customers_by_id.get(comanda.customer_id, 'Cliente sem cadastro')} · "
            f"{currency(comanda.total)}"
        )
        for comanda in open_comandas
    }
    products_by_id = {product.id: product for product in products}
    all_addons = session.scalars(select(Addon).order_by(Addon.name)).all()
    addons_by_id = {addon.id: addon for addon in all_addons}
    active_addons = [addon for addon in all_addons if addon.active]
    category_by_id = {category.id: category.name for category in categories}
    stock_by_product = {stock.product_id: stock for stock in session.scalars(select(Stock).where(
        Stock.product_id.in_(products_by_id) if products_by_id else Stock.id == -1)).all()}
    favorites = st.session_state.setdefault("orders.favorites", set())
    popular_ids, last_sold = _sales_ranking(session, local_today())
    category_names = ["Todas"] + [category.name for category in categories]
    if quick_mode:
        category_column, search_column = st.columns([1, 2])
        with category_column:
            selected_category = persistent_selectbox("Categoria", category_names, key="orders.category", default="Todas")
        with search_column:
            search = persistent_text_input("Buscar produto", key="orders.search", placeholder="Nome ou código")
        quick_buttons_per_row = 5
        with st.container(key="orders_category_chips"):
            for start in range(0, len(category_names), quick_buttons_per_row):
                chunk = category_names[start:start + quick_buttons_per_row]
                row = st.columns(len(chunk))
                for index, name in enumerate(chunk):
                    with row[index]:
                        if st.button(
                            name,
                            key=f"quick_category_{start + index}",
                            width="stretch",
                            type="primary" if selected_category == name else "secondary",
                        ):
                            st.session_state["orders.category"] = name
                            persist_value("orders.category", name)
                            st.session_state["orders.catalog_page"] = 1
                            st.rerun(scope="fragment")
        filter_mode = "Todos"
    else:
        category_column, mode_column, search_column = st.columns([1, 1, 2])
        with category_column:
            selected_category = persistent_selectbox("Categoria", category_names, key="orders.category", default="Todas")
        with mode_column:
            filter_mode = persistent_selectbox("Exibir", ["Todos", "Favoritos", "Mais vendidos", "Últimos vendidos"],
                                               key="orders.product_filter", default="Todos")
        with search_column:
            search = persistent_text_input("Buscar produto", key="orders.search", placeholder="Nome ou código")
    visible = [product for product in products
               if (selected_category == "Todas" or category_by_id.get(product.category_id) == selected_category)
               and (filter_mode != "Favoritos" or product.id in favorites)
               and (filter_mode != "Mais vendidos" or product.id in popular_ids)
               and (filter_mode != "Últimos vendidos" or product.id in last_sold)
               and (not search or search.casefold() in product.name.casefold() or search.casefold() in product.code.casefold())]
    visible.sort(key=lambda product: (
        product.id not in favorites,
        product.id not in popular_ids,
        -(last_sold[product.id].timestamp() if product.id in last_sold else 0),
        product.name.casefold(),
    ))
    page_size = 12 if quick_mode else 9
    total_visible = len(visible)
    page_count = max(1, (total_visible + page_size - 1) // page_size)
    catalog_page = min(int(st.session_state.get("orders.catalog_page", 1)), page_count)
    st.session_state["orders.catalog_page"] = catalog_page
    page_start = (catalog_page - 1) * page_size
    visible = visible[page_start:page_start + page_size]
    catalog, summary = st.columns([2.15, 1], gap="large")
    with catalog:
        if not quick_mode:
            st.caption(f"{total_visible} produtos disponíveis")  # antes mostrava só os da página (máx. 9)
        if not visible:
            st.info("Nenhum produto corresponde aos filtros atuais.")
        with st.container(key="orders_product_grid"):
            grid = st.columns(4 if quick_mode else 3)
            for index, product in enumerate(visible):
                with grid[index % (4 if quick_mode else 3)]:
                    if quick_mode:
                        if st.button(
                            f"{product.name}\n{currency(product.sale_price)}",
                            key=f"quick_add_{product.id}",
                            width="stretch",
                            disabled=not cash_open,
                        ):
                            _add_to_cart(product.id)
                        st.caption(f"{product.code} · {category_by_id.get(product.category_id, 'Produto')}")
                    else:
                        with st.container(key=f"product_card_{product.id}"):
                            stock = stock_by_product.get(product.id)
                            stock_label = f"{stock.quantity:g} {product.unit} em estoque" if stock else "Sem saldo cadastrado"
                            # Nome, categoria, código e unidade são digitados no cadastro: entram escapados no HTML.
                            category_label = escape(category_by_id.get(product.category_id, "Produto"))
                            st.markdown(f'<div class="product-card"><div class="panel-label">{category_label}</div>'
                                        f'<div class="module-title">{escape(product.name)}</div>'
                                        f'<div class="panel-value">{escape(currency(product.sale_price))}</div>'
                                        f'<div class="panel-note">{escape(product.code)} · {escape(stock_label)}</div></div>',
                                        unsafe_allow_html=True)
                            favorite_column, add_column = st.columns([1, 3], vertical_alignment="center")
                            with favorite_column:
                                if st.button("★" if product.id in favorites else "☆", key=f"favorite_{product.id}",
                                             width="stretch",
                                             help="Remover dos favoritos" if product.id in favorites else "Adicionar aos favoritos"):
                                    if product.id in favorites:
                                        favorites.remove(product.id)
                                    else:
                                        favorites.add(product.id)
                                    st.rerun(scope="fragment")
                            with add_column:
                                in_cart = sum(line["quantity"] for line in st.session_state.cart.values()
                                              if line["product_id"] == product.id)
                                if st.button(f"＋ Adicionar{f' · {in_cart} no pedido' if in_cart else ''}",
                                             key=f"add_{product.id}", width="stretch", type="primary" if in_cart else "secondary",
                                             disabled=not cash_open):
                                    _add_to_cart(product.id)
                                    st.toast(f"{product.name} adicionado", icon=":material/shopping_cart:")
        if page_count > 1:
            previous, page_label, next_button = st.columns([1, 2, 1])
            if previous.button("←", help="Produtos anteriores", disabled=catalog_page <= 1, key="orders.catalog.previous"):
                st.session_state["orders.catalog_page"] = catalog_page - 1
                st.rerun(scope="fragment")
            page_label.caption(f"Produtos {page_start + 1}–{page_start + len(visible)} de {total_visible} · página {catalog_page}/{page_count}")
            if next_button.button("→", help="Mais produtos", disabled=catalog_page >= page_count, key="orders.catalog.next"):
                st.session_state["orders.catalog_page"] = catalog_page + 1
                st.rerun(scope="fragment")
    subtotal = sum(_unit_price(products_by_id[item["product_id"]], item, addons_by_id) * item["quantity"]
                   for item in st.session_state.cart.values() if item["product_id"] in products_by_id)
    with summary:
        with st.container(key="order_summary_panel"):
            st.markdown("### Resumo do pedido")
            st.caption(f"{sum(item['quantity'] for item in st.session_state.cart.values())} itens")
            if not st.session_state.cart:
                st.caption("Adicione produtos para começar.")
            for line_key, item in list(st.session_state.cart.items()):
                product = products_by_id.get(item["product_id"])
                if not product:
                    continue
                _render_cart_line(line_key, product, item, quick_mode, addons_by_id, active_addons)
            st.divider()
            # Desconto é dado na comanda (com PIN do gerente), não no pedido: a linha fixa "R$ 0,00" saiu.
            st.markdown(f"### Total · {currency(subtotal)}")
            table_options = [None, *range(1, table_count(session) + 1)]
            if quick_mode and locked_table_number is not None:
                selected_comanda_id = locked_comanda.id if locked_comanda is not None else None
                selected_table_number = locked_table_number
                if selected_comanda_id is not None:
                    st.caption(
                        f"Pedido vinculado à Comanda #{selected_comanda_id} · Mesa {locked_table_number:02d}"
                    )
                else:
                    st.caption(f"Novo pedido para Mesa {locked_table_number:02d}")
            else:
                comanda_options = [None, *(comanda.id for comanda in open_comandas)]
                selected_comanda_id = st.selectbox(
                    "Vincular a uma comanda aberta",
                    comanda_options,
                    format_func=lambda value: "Nova comanda" if value is None else comanda_labels[value],
                    key="orders.comanda_target",
                )
            if selected_comanda_id is not None:
                selected_comanda = next(
                    comanda for comanda in open_comandas if comanda.id == selected_comanda_id
                )
                customer_label = customers_by_id.get(selected_comanda.customer_id, "")  # já carregado acima
                table_label = (
                    f"Mesa {selected_comanda.table_number:02d}"
                    if selected_comanda.table_number is not None
                    else "Sem mesa"
                )
                st.caption(
                    f"Este pedido será somado à Comanda #{selected_comanda_id}"
                    + (f" · {customer_label}" if customer_label else "")
                    + f" · {table_label}"
                    + " e enviado à cozinha como um novo lote."
                )
                customer_name = ""
                phone = ""
                selected_table_number = selected_comanda.table_number
            else:
                if quick_mode and locked_table_number is not None:
                    selected_table_number = locked_table_number
                else:
                    selected_table_number = st.selectbox(
                        "Mesa",
                        table_options,
                        format_func=lambda value: "Sem mesa / balcão" if value is None else f"Mesa {value:02d}",
                        key="orders.table_number",
                    )
                if quick_mode:
                    customer_name = st.text_input("Nome do cliente (opcional)", **persistent_widget("orders.customer_name", ""))
                    phone = ""
                else:
                    customer_name = st.text_input("Cliente (opcional)", **persistent_widget("orders.customer_name", ""))
                    phone = (st.text_input("Telefone (opcional)", **persistent_widget("orders.customer_phone", ""))
                             if COLLECT_CUSTOMER_PHONE else "")
            notes_label = "Observações rápidas" if quick_mode else "Observações do pedido"
            notes = st.text_input(notes_label, max_chars=NOTES_MAX_CHARS, help=NOTES_PRIVACY_HELP,
                                  placeholder="Ex.: sem amendoim (alergia)", **persistent_widget("orders.notes", ""))
            if st.button(
                "Finalizar Pedido",
                type="primary",
                width="stretch",
                disabled=not st.session_state.cart or not cash_open,
            ):
                try:
                    created = create_order(session, [dict(item) for item in st.session_state.cart.values()],
                                           customer_name if selected_comanda_id is None else "",
                                           phone, notes,
                                           st.session_state.get("acting_user", "SISTEMA_HOMOLOGACAO"),
                                           comanda_id=selected_comanda_id,
                                           table_number=selected_table_number)
                    st.session_state.cart = {}
                    for stale_key in [key for key in st.session_state
                                      if str(key).startswith(("orders.cart_note.", "orders.cart_addons."))]:
                        st.session_state.pop(stale_key, None)
                    # Os campos já foram desenhados neste rerun; a limpeza acontece no início do próximo.
                    st.session_state[CLEAR_CUSTOMER_FLAG] = True
                    table_suffix = f" · Mesa {created.table_number:02d}" if created.table_number is not None else ""
                    outcome = (
                        "registrado com entrega imediata." if created.status == "Finalizado"
                        else "enviado para preparo."
                    )
                    ticket = build_kitchen_ticket_html(session, created)  # monta uma vez (cada montagem consulta o banco)
                    st.session_state["orders.last_ticket"] = ticket
                    if st.session_state.get("orders.auto_print", True):
                        st.session_state["orders.print_now"] = _with_auto_print(ticket)
                    st.session_state["orders.flash"] = (
                        f"Pedido #{created.id} {outcome}"
                        + table_suffix
                        + (f" · Comanda #{selected_comanda_id}" if selected_comanda_id else "")
                    )
                    st.rerun()
                except ValueError as error:
                    session.rollback()
                    st.error(str(error))
