from collections import Counter
from dataclasses import dataclass
from datetime import timedelta
from html import escape
from time import monotonic

from sqlalchemy import select
import streamlit as st
import streamlit.components.v1 as components

from components.icons import svg_icon
from components.layout import empty_state, flash, section_heading
from components.order_actions import cancel_button, render_cancel_dialog
from database.connection import get_session
from models.entities import Customer, Order, OrderItem, OrderItemAddon, Product
from services.domain import UNDO_WINDOW_SECONDS, undo_order_status, update_order_status
from services.privacy import is_anonymized
from services.stations import resolve_station_name, station_names
from utils.clock import day_range, local_now, local_today
from utils.session_state import (
    persist_value, persistent_segmented_control, persistent_toggle, persistent_value,
)
from utils.theme import app_is_dark

TV_MODE_STYLE = """
<style>
div[class*="st-key-top_navigation"],
div[class*="st-key-top_navigation_mobile"],
div[class*="st-key-bottom_navigation"] { display: none !important; }
div[data-testid="stMainBlockContainer"] { max-width: none; padding: .75rem 1.5rem 1.5rem; }
div[data-testid="stMainBlockContainer"] .kcard-id { font-size: 2rem; }
div[data-testid="stMainBlockContainer"] .kcard-table { font-size: 1.4rem; }
div[data-testid="stMainBlockContainer"] .kcard-name { font-size: 1.45rem; }
div[data-testid="stMainBlockContainer"] .kcard-qty { font-size: 1.45rem; }
div[data-testid="stMainBlockContainer"] .kcard-age { font-size: 1.2rem; }
div[data-testid="stMainBlockContainer"] .kcol-title { font-size: 1.5rem; }
div[data-testid="stMainBlockContainer"] div.stButton > button { min-height: 3.4rem; font-size: 1.15rem; }
@media (max-width: 900px) {
  div[data-testid="stMainBlockContainer"] [data-testid="stHorizontalBlock"] { flex-wrap: wrap; }
  div[data-testid="stMainBlockContainer"] [data-testid="stColumn"] { flex: 1 1 calc(50% - 1rem) !important; }
}
</style>
"""

NEXT_STATUS = {"Recebido": "Em preparo", "Em preparo": "Pronto", "Pronto": "Entregue", "Entregue": "Finalizado"}
BUTTON_LABEL = {"Em preparo": "▶  Iniciar preparo", "Pronto": "✔  Pedido pronto",
                "Entregue": "Marcar entregue", "Finalizado": "Finalizar pedido"}
FLASH_ICON = {"Em preparo": ":material/local_fire_department:", "Pronto": ":material/check_circle:", "Entregue": ":material/inventory_2:", "Finalizado": ":material/flag:"}
BOARD_COLUMNS = ("Recebido", "Em preparo", "Pronto")
ALL_STATIONS = "Todas"
UNDOABLE = ("Em preparo", "Pronto", "Entregue")   # "Finalizado" já entrou na comanda: não tem desfazer
UNDO_KEY = "kitchen.undo"
TO_PRODUCE = ("Recebido", "Em preparo")


@dataclass(frozen=True)
class Line:
    quantity: int
    name: str
    notes: str
    prepared: bool
    station: str
    addons: tuple[str, ...] = ()


def _minutes_label(minutes: float | None) -> str:
    if minutes is None:
        return "—"
    if 0 < minutes < 1:
        return "<1 min"
    return f"{minutes:.0f} min"


def _load_lines(session, order_ids: list[int]) -> dict[int, list[Line]]:
    if not order_ids:
        return {}
    names, default = station_names(session)
    rows = session.execute(
        select(OrderItem.id, OrderItem.order_id, OrderItem.quantity, OrderItem.notes, OrderItem.requires_preparation,
               Product.name, Product.station_id)
        .join(Product, Product.id == OrderItem.product_id)
        .where(OrderItem.order_id.in_(order_ids)).order_by(OrderItem.id)
    ).all()
    addons: dict[int, list[str]] = {}
    for item_id, addon_name in session.execute(
            select(OrderItemAddon.order_item_id, OrderItemAddon.name)
            .where(OrderItemAddon.order_item_id.in_([row.id for row in rows])).order_by(OrderItemAddon.id)):
        addons.setdefault(item_id, []).append(addon_name)
    lines: dict[int, list[Line]] = {}
    for item_id, order_id, quantity, notes, prepared, name, station_id in rows:
        lines.setdefault(order_id, []).append(
            Line(quantity, name, notes or "", bool(prepared), resolve_station_name(station_id, names, default),
                 tuple(addons.get(item_id, ()))))
    return lines


def _thresholds(order: Order, average: float):
    if order.status == "Recebido":
        return order.created_at, 5, 10          # esperando alguém iniciar
    if order.status == "Em preparo":
        return order.started_at or order.created_at, average, average * 1.5
    if order.status == "Pronto":
        return order.ready_at or order.created_at, 3, 6   # esperando retirada
    return order.delivered_at or order.created_at, float("inf"), float("inf")


def _clock(order: Order, now, average: float) -> tuple[str, int]:
    """Urgência (ok/warn/late) e minutos na etapa atual: quanto tempo o pedido espera ali."""
    since, warn, late = _thresholds(order, average)
    minutes = int((now - since).total_seconds() // 60)
    return ("late" if minutes >= late else "warn" if minutes >= warn else "ok"), minutes


def _sla_fraction(order: Order, now, average: float) -> float | None:
    """Quanto do prazo da etapa já foi gasto (0 a 1); None quando a etapa não tem prazo."""
    since, _, late = _thresholds(order, average)
    if late == float("inf") or late <= 0:
        return None
    return max(0.0, min(1.0, (now - since).total_seconds() / 60 / late))


def _timeline(order: Order) -> str:
    steps = (("Recebido", order.created_at), ("Preparo", order.started_at), ("Pronto", order.ready_at),
             ("Entregue", order.delivered_at))
    return " · ".join(f"{label} {moment:%H:%M}" for label, moment in steps if moment)


def _card_markup(order: Order, lines: list[Line], customer: str, urgency: str, minutes: int,
                 station_filter: str, show_station: bool, sla: float | None = None) -> str:
    table = f"Mesa {order.table_number:02d}" if order.table_number is not None else "Balcão"
    prepared = [line for line in lines if line.prepared and station_filter in (ALL_STATIONS, line.station)]
    ready = [line for line in lines if not line.prepared]
    new_badge = ('<span class="kcard-new">NOVO</span>' if order.status == "Recebido" and minutes < 2 else "")
    items = "".join(
        f'<li><span class="kcard-qty">{line.quantity}×</span> <span class="kcard-name">{escape(line.name)}</span>'
        + (f' <span class="kcard-station">{escape(line.station)}</span>' if show_station else "")
        + (f'<div class="kcard-addon">＋ {escape(" · ".join(line.addons))}</div>' if line.addons else "")
        + (f'<div class="kcard-note">{escape(line.notes)}</div>' if line.notes else "")
        + "</li>"
        for line in prepared
    )
    customer_line = f'<div class="kcard-customer">{svg_icon("user")} {escape(customer)}</div>' if customer else ""
    order_note = f'<div class="kcard-note kcard-note--order">{svg_icon("pencil")} {escape(order.notes)}</div>' if order.notes else ""
    ready_line = (
        '<div class="kcard-ready">🥤 Levar do balcão: '
        + ", ".join(f"{line.quantity}× {escape(line.name)}" for line in ready) + "</div>"
    ) if ready else ""
    sla_bar = f'<div class="kcard-sla kcard-sla--{urgency}"><span style="--p:{sla * 100:.0f}%"></span></div>' if sla is not None else ""
    return (
        f'{sla_bar}<div class="kcard-head"><div><span class="kcard-id">#{order.id}</span> '
        f'<span class="kcard-table">{table}</span> {new_badge}</div>'
        f'<span class="age-badge age-{urgency} kcard-age">{minutes} min</span></div>'
        f'{customer_line}<ul class="kcard-items">{items}</ul>{order_note}{ready_line}'
        f'<div class="kcard-foot">{escape(_timeline(order))}</div>'
    )


BEEP_SCRIPT = """
<script>/* {nonce} */
(function () {{
  try {{
    const Ctx = window.AudioContext || window.webkitAudioContext;
    const ctx = new Ctx();
    const tone = (freq, start, length) => {{
      const osc = ctx.createOscillator(), gain = ctx.createGain();
      osc.type = "sine"; osc.frequency.value = freq;
      gain.gain.setValueAtTime(0.0001, ctx.currentTime + start);
      gain.gain.exponentialRampToValueAtTime(0.3, ctx.currentTime + start + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + start + length);
      osc.connect(gain); gain.connect(ctx.destination);
      osc.start(ctx.currentTime + start); osc.stop(ctx.currentTime + start + length + 0.05);
    }};
    tone(880, 0, 0.18); tone(1175, 0.22, 0.30);
  }} catch (error) {{}}
}})();
</script>
"""


def _announce_new_orders(active: list[Order]) -> None:
    """Toast + som quando chega pedido novo. A primeira renderização só memoriza a fila atual."""
    current_ids = {order.id for order in active if order.status == "Recebido"}
    seen = st.session_state.get("kitchen.seen_received_ids")
    st.session_state["kitchen.seen_received_ids"] = current_ids
    if seen is None:
        return
    new_ids = sorted(current_ids - seen)
    if not new_ids:
        return
    st.toast("Novo pedido na fila: " + ", ".join(f"#{order_id}" for order_id in new_ids), icon=":material/notifications_active:")
    if _preference("kitchen.sound", True):
        components.html(BEEP_SCRIPT.format(nonce=local_now().isoformat()), height=0)


def all_day_counts(orders: list[Order], lines_by_order: dict[int, list[Line]],
                   station: str = ALL_STATIONS) -> list[tuple[str, int]]:
    """Contagem "all-day": total de cada item a produzir (Recebido + Em preparo), do maior para o menor."""
    counts: Counter[str] = Counter()
    for order in orders:
        if order.status not in TO_PRODUCE:
            continue
        for line in lines_by_order.get(order.id, []):
            if line.prepared and station in (ALL_STATIONS, line.station):
                counts[line.name] += line.quantity
    return sorted(counts.items(), key=lambda item: (-item[1], item[0]))


def _all_day_markup(orders: list[Order], lines_by_order: dict[int, list[Line]], station: str) -> str:
    counts = all_day_counts(orders, lines_by_order, station)
    if not counts:
        return ""
    chips = "".join(f'<span class="kstat"><b>{quantity}×</b> {escape(name)}</span>' for name, quantity in counts)
    return f'<div class="kstats kstats--allday"><span class="kstat-label">A produzir</span>{chips}</div>'


def _stats_markup(session, now, today) -> tuple[str, float]:
    recent = session.execute(select(Order.started_at, Order.ready_at, Order.delivered_at).where(
        Order.created_at >= now - timedelta(days=30), Order.started_at.is_not(None),
        Order.ready_at.is_not(None))).all()
    production = [(ready - started).total_seconds() / 60 for started, ready, _ in recent]
    delivery = [(delivered - ready).total_seconds() / 60 for _, ready, delivered in recent if delivered]
    average = sum(production) / len(production) if production else 15
    totals = [(finished - created).total_seconds() / 60 for created, finished in session.execute(
        select(Order.created_at, Order.finished_at).where(
            Order.status == "Finalizado", *day_range(Order.finished_at, today, today))).all()]
    stats = [
        ("Produção média", _minutes_label(average if production else None)),
        ("Até entrega", _minutes_label(sum(delivery) / len(delivery) if delivery else None)),
        ("Mais rápido hoje", _minutes_label(min(totals) if totals else None)),
        ("Mais demorado hoje", _minutes_label(max(totals) if totals else None)),
    ]
    chips = "".join(f'<span class="kstat"><b>{value}</b> {label}</span>' for label, value in stats)
    return f'<div class="kstats">{chips}</div>', average


def _render_order_card(session, order: Order, lines: list[Line], customer: str, now, average: float,
                       station_filter: str, show_station: bool, responsible: str, context: str) -> None:
    urgency, minutes = _clock(order, now, average)
    with st.container(key=f"kitchen_order_{order.id}_{urgency}_{context}"):
        st.markdown(_card_markup(order, lines, customer, urgency, minutes, station_filter, show_station,
                                 _sla_fraction(order, now, average)),
                    unsafe_allow_html=True)
        next_status = NEXT_STATUS.get(order.status)
        if next_status and st.button(BUTTON_LABEL[next_status], key=f"status_{order.id}", width="stretch",
                                     type="primary" if order.status != "Entregue" else "secondary"):
            try:
                update_order_status(session, order, next_status, responsible)
                flash(f"Pedido #{order.id}: {next_status}", FLASH_ICON.get(next_status, ":material/check_circle:"))
                if next_status in UNDOABLE:
                    st.session_state[UNDO_KEY] = (order.id, next_status, monotonic())
                st.rerun()
            except ValueError as error:
                st.error(str(error))
        undo_column, cancel_column = st.columns(2)
        with undo_column:
            _undo_button(session, order, responsible, context)
        with cancel_column:
            cancel_button(order, key=f"kitchen.cancel.{order.id}.{context}", label="Cancelar")


def _pending_undo(order: Order) -> bool:
    pending = st.session_state.get(UNDO_KEY)
    if not pending:
        return False
    order_id, status, moment = pending
    if monotonic() - moment > UNDO_WINDOW_SECONDS:
        st.session_state.pop(UNDO_KEY, None)
        return False
    return order_id == order.id and status == order.status


def _undo_button(session, order: Order, responsible: str, context: str) -> None:
    """"↶ Desfazer" aparece só no cartão que acabou de avançar, por até UNDO_WINDOW_SECONDS."""
    if not _pending_undo(order):
        return
    if st.button("Desfazer", key=f"kitchen.undo.{order.id}.{context}", type="tertiary", icon=":material/undo:",
                 help=f"Voltar a etapa anterior (até {UNDO_WINDOW_SECONDS} s após o toque)"):
        st.session_state.pop(UNDO_KEY, None)
        try:
            previous = undo_order_status(session, order, order.status, responsible)
            flash(f"Pedido #{order.id} voltou para {previous}", ":material/undo:")
        except ValueError as error:
            flash(f"Pedido #{order.id}: {error}", ":material/error:")
        st.rerun()


def _render_queue_content(session, responsible: str, station: str = ALL_STATIONS,
                          show_auto_refresh_caption: bool = False) -> None:
    now, today = local_now(), local_today()
    active = session.scalars(
        select(Order).where(Order.status.notin_(("Finalizado", "Cancelado"))).order_by(Order.created_at)
    ).all()
    _announce_new_orders(active)
    stats, average = _stats_markup(session, now, today)
    st.markdown(stats, unsafe_allow_html=True)
    if show_auto_refresh_caption:
        st.markdown('<span class="live-badge"><i></i>Ao vivo</span>', unsafe_allow_html=True)
        st.caption("Atualização automática a cada 8 s")

    names, _ = station_names(session)
    show_station = len(names) > 1 and station == ALL_STATIONS
    lines_by_order = _load_lines(session, [order.id for order in active])
    customer_ids = {order.customer_id for order in active if order.customer_id}
    customers = dict(session.execute(select(Customer.id, Customer.name).where(Customer.id.in_(customer_ids))).all()) \
        if customer_ids else {}
    if st.session_state.get("kitchen.tv_mode"):
        customers = {key: tv_display_name(name) for key, name in customers.items()}

    def belongs(order: Order) -> bool:
        return any(line.prepared and station in (ALL_STATIONS, line.station)
                   for line in lines_by_order.get(order.id, []))

    board = [order for order in active if belongs(order)]
    all_day = _all_day_markup(board, lines_by_order, station)
    if all_day:
        st.markdown(all_day, unsafe_allow_html=True)
    columns = st.columns(len(BOARD_COLUMNS))
    for column, status in zip(columns, BOARD_COLUMNS):
        orders = [order for order in board if order.status == status]
        with column:
            st.markdown(f'<div class="kcol-title">{status} <span class="kanban-count">{len(orders)}</span></div>',
                        unsafe_allow_html=True)
            if not orders:
                st.caption("Nenhum pedido")
            for order in orders:
                _render_order_card(session, order, lines_by_order.get(order.id, []), customers.get(order.customer_id, ""),
                                   now, average, station, show_station, responsible, "board")

    delivered = [order for order in board if order.status == "Entregue"]
    if delivered:
        with st.expander(f"Entregues, aguardando fechamento ({len(delivered)})", expanded=True):
            for column, order in zip(st.columns(min(len(delivered), 3)), delivered[:3]):
                with column:
                    _render_order_card(session, order, lines_by_order.get(order.id, []), customers.get(order.customer_id, ""),
                                       now, average, station, show_station, responsible, "done")
            for order in delivered[3:]:
                _render_order_card(session, order, lines_by_order.get(order.id, []), customers.get(order.customer_id, ""),
                                   now, average, station, show_station, responsible, "done")
    if not board:
        empty_state("Cozinha em dia" if station == ALL_STATIONS else f"{station} em dia",
                    "Nenhum pedido pendente. Novos pedidos aparecem aqui sozinhos." if station == ALL_STATIONS
                    else "Nenhum pedido pendente nesta estação.")


@st.fragment(run_every="8s")
def _render_queue(responsible: str, station: str = ALL_STATIONS) -> None:
    session = get_session()
    try:
        _render_queue_content(session, responsible, station, show_auto_refresh_caption=True)
    finally:
        session.close()


def _render_compact_status(session) -> None:
    now = local_now()
    active = session.scalars(
        select(Order).where(Order.status.notin_(("Finalizado", "Cancelado"))).order_by(Order.created_at)
    ).all()
    if not active:
        st.success("Nenhum pedido em andamento.")
        return
    lines_by_order = _load_lines(session, [order.id for order in active])
    icons = {"Recebido": svg_icon("clock"), "Em preparo": svg_icon("flame"), "Pronto": svg_icon("check-circle"), "Entregue": svg_icon("package")}
    for order in active:
        table = f"Mesa {order.table_number:02d}" if order.table_number is not None else "Sem mesa"
        minutes = int((now - order.created_at).total_seconds() // 60)
        items = ", ".join(
            f"{line.quantity}× {escape(line.name)}" + (f" ({escape(' · '.join(line.addons))})" if line.addons else "")
            for line in lines_by_order.get(order.id, []))
        with st.container(key=f"kitchen_order_{order.id}_ok_status"):
            st.markdown(
                f'<div class="kcard-head"><div><span class="kcard-id">{icons.get(order.status, "")} #{order.id}</span> '
                f'<span class="kcard-table">{table}</span></div><span class="age-badge age-ok kcard-age">{minutes} min</span></div>'
                f'<div class="kcard-customer"><b>{order.status}</b></div><div class="kcard-foot">{items}</div>',
                unsafe_allow_html=True)


@st.fragment(run_every="8s")
def _render_compact_status_live() -> None:
    session = get_session()
    try:
        _render_compact_status(session)
    finally:
        session.close()


def _preference(key: str, default):
    """Preferência da tela mesmo quando o toggle não foi desenhado neste rerun (Modo TV)."""
    return st.session_state.get(key, persistent_value(key, default))


def tv_display_name(name: str) -> str:
    """B3: a TV pode estar à vista do salão; basta o primeiro nome para chamar o cliente."""
    if is_anonymized(name):
        return ""
    parts = (name or "").split()
    return parts[0] if parts else ""


def _leave_tv_mode() -> None:
    st.session_state["kitchen.tv_mode"] = False
    persist_value("kitchen.tv_mode", False)


def _render_preferences() -> bool:
    """Ajustes da tela agrupados num só menu; no Modo TV o menu some e fica só "Sair do Modo TV"."""
    persistent_toggle("Modo TV", key="kitchen.tv_mode", default=False,
                      help="Tela cheia para TV ou tablet fixo: letras maiores e sem a barra de navegação.")
    live_refresh = persistent_toggle("Atualizar automaticamente (8s)", key="kitchen.live_refresh", default=True)
    persistent_toggle("Aviso sonoro de pedido novo", key="kitchen.sound", default=True,
                      help="Toca um sinal quando chega pedido. O navegador só libera o som depois de um clique na página.")
    if not app_is_dark():
        persistent_toggle("Manter a cozinha no tema escuro", key="kitchen.dark", default=True)
    return live_refresh


def render(session) -> None:
    if st.query_params.get("acesso") == "atendimento":
        st.title("Status dos pedidos")
        _render_compact_status_live()
        return
    render_cancel_dialog()
    tv_mode = bool(_preference("kitchen.tv_mode", False))
    if tv_mode:
        # No Modo TV o toggle não é desenhado; manter a chave evita que o Streamlit a descarte no fim do rerun.
        st.session_state["kitchen.tv_mode"] = True
        title_column, exit_column = st.columns([5, 1], vertical_alignment="center")
        title_column.title("Modo TV · Fila da cozinha")
        title_column.caption("Acompanhamento ampliado · atualização automática a cada 8 segundos")
        exit_column.button("Sair do Modo TV", key="kitchen.tv_exit", icon=":material/close_fullscreen:",
                           on_click=_leave_tv_mode, width="stretch")
        st.markdown(TV_MODE_STYLE, unsafe_allow_html=True)
        live_refresh = bool(_preference("kitchen.live_refresh", True))
    else:
        title_column, prefs_column = st.columns([5, 1], vertical_alignment="bottom")
        with title_column:
            section_heading("Cozinha", "Fila de produção em tempo real")
        with prefs_column, st.popover("Preferências", icon=":material/tune:", use_container_width=True):
            live_refresh = _render_preferences()
    names, _ = station_names(session)
    station = ALL_STATIONS
    if len(names) > 1:
        station = persistent_segmented_control("Estação", [ALL_STATIONS, *names.values()], key="kitchen.station",
                                               default=ALL_STATIONS, label_visibility="collapsed")
    responsible = st.session_state.get("acting_user", "SISTEMA_HOMOLOGACAO")
    if live_refresh:
        _render_queue(responsible, station)
    else:
        # Sem fragmento, a sessão da página já serve: não precisa abrir outra conexão.
        _render_queue_content(session, responsible, station)
        if st.button("Atualizar agora", key="kitchen.refresh_now", type="primary"):
            st.rerun()
