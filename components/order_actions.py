"""Ações sobre um pedido já lançado, compartilhadas por Cozinha, Comandas e Pedidos.

O cancelamento abre um diálogo FORA dos fragmentos ao vivo: o botão só marca o pedido-alvo e faz um rerun
completo; a página chama `render_cancel_dialog()` no topo. Assim a atualização de 8 s não fecha o diálogo
enquanto a pessoa digita o motivo.
"""
import streamlit as st

from components.layout import flash
from database.connection import get_session
from models.entities import Order
from services.domain import cancel_order
from utils.formatting import currency

CANCEL_TARGET = "order_cancel.target"
CANCEL_PERMISSION = "can_cancel_orders"
FINAL_STATUSES = ("Finalizado", "Cancelado")


def can_cancel_orders() -> bool:
    return bool(st.session_state.get(CANCEL_PERMISSION, False))


def cancel_button(order: Order, key: str, label: str = "Cancelar pedido") -> None:
    """Botão discreto que pede o cancelamento. Não aparece sem permissão ou para pedido já encerrado."""
    if not can_cancel_orders() or order.status in FINAL_STATUSES:
        return
    if st.button(label, key=key, type="tertiary", icon=":material/block:", help="Cancelar com motivo obrigatório"):
        st.session_state[CANCEL_TARGET] = order.id
        st.rerun(scope="app")


def _clear_target() -> None:
    st.session_state.pop(CANCEL_TARGET, None)


@st.dialog("Cancelar pedido", on_dismiss=_clear_target)
def _cancel_dialog(order_id: int, responsible: str) -> None:
    session = get_session()
    try:
        order = session.get(Order, order_id)
        if order is None or order.status in FINAL_STATUSES:
            st.info("Este pedido já foi encerrado e não pode mais ser cancelado.")
            if st.button("Fechar", key="order_cancel.close", width="stretch"):
                _clear_target()
                st.rerun()
            return
        table = f"Mesa {order.table_number:02d}" if order.table_number is not None else "Balcão"
        st.markdown(f"**Pedido #{order.id} · {table} · {currency(order.total)}**  \nEtapa atual: {order.status}")
        if order.started_at is not None:
            st.caption("O preparo já começou: os insumos baixados voltam ao estoque automaticamente.")
        reason = st.text_input("Motivo do cancelamento", key=f"order_cancel.reason.{order_id}", max_chars=200,
                               placeholder="Ex.: cliente desistiu, item lançado errado")
        back_column, confirm_column = st.columns(2)
        if back_column.button("Voltar", key="order_cancel.back", width="stretch"):
            _clear_target()
            st.rerun()
        if confirm_column.button("Cancelar pedido", key="order_cancel.confirm", type="primary", width="stretch"):
            try:
                cancel_order(session, order, reason, responsible)
            except ValueError as error:
                st.error(str(error))
                return
            _clear_target()
            st.session_state.pop(f"order_cancel.reason.{order_id}", None)
            flash(f"Pedido #{order_id} cancelado.", ":material/block:")
            st.rerun()
    finally:
        session.close()


def render_cancel_dialog() -> None:
    """Chame uma vez por página, fora de fragmentos. Abre o diálogo se algum botão pediu cancelamento."""
    order_id = st.session_state.get(CANCEL_TARGET)
    if order_id is None:
        return
    if not can_cancel_orders():
        _clear_target()
        return
    _cancel_dialog(order_id, st.session_state.get("acting_user", "SISTEMA_HOMOLOGACAO"))
