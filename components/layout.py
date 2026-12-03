import base64
from collections.abc import Callable, Sequence
from html import escape
from pathlib import Path

import streamlit as st

from config import APP_NAME


LOGO_PATH = Path(__file__).parent / "assets" / "cafe-aroma-do-sul.jpg"
THEME_PATH = Path(__file__).parent / "assets" / "theme.css"


@st.cache_data(show_spinner=False)
def _theme_css() -> str:
    # O CSS fica em arquivo próprio (components/assets/theme.css); é lido uma vez e reaproveitado a cada rerun.
    return THEME_PATH.read_text(encoding="utf-8")


def configure_page() -> None:
    st.set_page_config(page_title=APP_NAME, page_icon="☕", layout="wide")
    st.markdown(f"<style>{_theme_css()}</style>", unsafe_allow_html=True)


@st.cache_data(show_spinner=False)
def _encoded_logo() -> str:
    # Evita reler e recodificar o arquivo em base64 a cada rerun; o logo é fixo em disco.
    logo_path = LOGO_PATH.with_name("cafe-aroma-do-sul-mark.jpg")
    return base64.b64encode(logo_path.read_bytes()).decode("ascii")


def brand_lockup() -> None:
    encoded_logo = _encoded_logo()
    st.markdown(
        f'<div class="brand-lockup"><img src="data:image/jpeg;base64,{encoded_logo}" '
        f'alt="{escape(APP_NAME)}"><span>{escape(APP_NAME)}</span></div>',
        unsafe_allow_html=True,
    )


def flash(message: str, icon: str = "✅") -> None:
    """Agenda um toast para a próxima renderização; sobrevive ao st.rerun() que vem logo após a ação."""
    st.session_state["_flash_toast"] = (message, icon)


def show_flash() -> None:
    pending = st.session_state.pop("_flash_toast", None)
    if pending:
        st.toast(pending[0], icon=pending[1])


def confirm_action(key: str, title: str, message: str, on_confirm: Callable[[], None],
                   confirm_label: str = "Confirmar") -> None:
    """Abre um diálogo de confirmação padrão (Cancelar / Confirmar) para ações irreversíveis.

    Chame logo após o clique no botão que inicia a ação; `on_confirm` só roda se o usuário confirmar.
    Erros de validação (ValueError) são exibidos dentro do próprio diálogo, sem fechá-lo.
    """
    @st.dialog(title)
    def _dialog() -> None:
        st.write(message)
        cancel_column, confirm_column = st.columns(2)
        if cancel_column.button("Cancelar", key=f"{key}.cancel", width="stretch"):
            st.rerun()
        if confirm_column.button(confirm_label, key=f"{key}.confirm", type="primary", width="stretch"):
            try:
                on_confirm()
            except ValueError as error:
                st.error(str(error))
                return
            st.rerun()

    _dialog()


NAV_ICONS = {
    "Início": "🏠", "Pedidos": "🛒", "Comandas": "🧾", "Cozinha": "👨‍🍳", "Caixa": "💰", "Estoque": "📦",
    "Visão geral": "📈", "Relatórios": "📊", "Financeiro": "💳", "Central de Inteligência": "🧠",
    "Configurações": "⚙️", "Usuários": "👤",
}


def _nav_button(label: str, destination: str, prefix: str, active_page: str,
                on_navigate: Callable[[str], None], icon: bool = True, key_suffix: str = "") -> None:
    # A chave carrega "active" para o CSS destacar a página atual; o clique usa on_click
    # para que o destaque já reflita o destino na próxima renderização.
    active = destination == active_page
    key = f"{prefix}_active_{destination}{key_suffix}" if active else f"{prefix}_{destination}{key_suffix}"
    st.button(label, key=key, icon=NAV_ICONS.get(destination) if icon else None, width="stretch",
              on_click=on_navigate, args=(destination,))


def top_navigation(groups: dict[str, list[tuple[str, str]]], user_name: str,
                   on_navigate: Callable[[str], None],
                   on_logout: Callable[[], None] | None = None,
                   mobile_destinations: Sequence[str] = (),
                   primary: Sequence[str] = (),
                   active_page: str = "Início") -> None:
    """Navegação: módulos operacionais sempre visíveis + "Mais" no desktop/tablet; barra inferior no celular."""
    group_items = [(label, items) for label, items in groups.items() if items]
    group_destinations = {destination for _, items in group_items for _, destination in items}
    with st.container(key="top_navigation"):
        columns = st.columns([1.9, 1.05, *([1.3] * len(primary)), *([1.05] if group_items else []), 1.6],
                             vertical_alignment="center")
        with columns[0]:
            brand_lockup()
        with columns[1]:
            _nav_button("Início", "Início", "nav", active_page, on_navigate)
        for column, destination in zip(columns[2:2 + len(primary)], primary):
            with column:
                _nav_button(destination, destination, "nav", active_page, on_navigate)
        if group_items:
            with columns[-2]:
                more_key = "nav_more_active" if active_page in group_destinations else "nav_more"
                with st.container(key=more_key):
                    with st.popover("Mais", icon=":material/menu:", use_container_width=True):
                        for label, items in group_items:
                            st.markdown(f'<div class="nav-group-label">{escape(label)}</div>', unsafe_allow_html=True)
                            for item_label, destination in items:
                                _nav_button(item_label, destination, "navmore", active_page, on_navigate)
        with columns[-1]:
            with st.popover(user_name, icon="👤", use_container_width=True):
                st.caption("Sessão ativa")
                if on_logout and st.button("Sair", key="logout_button", width="stretch"):
                    on_logout()

    bottom_primary = list(primary)[:3]
    extra = [d for d in dict.fromkeys((
        *primary, *group_destinations, *mobile_destinations,
    )) if d not in bottom_primary]
    with st.container(key="top_navigation_mobile"):
        brand_column, profile_column = st.columns([3, 1], vertical_alignment="center")
        with brand_column:
            brand_lockup()
        with profile_column:
            with st.popover("", icon="👤", use_container_width=True):
                st.caption(user_name)
                if on_logout and st.button("Sair", key="mobile_logout_button", width="stretch"):
                    on_logout()
    with st.container(key="bottom_navigation"):
        slots = ["Início", *bottom_primary]
        bar = st.columns(len(slots) + (1 if extra else 0))
        for column, destination in zip(bar, slots):
            with column:
                _nav_button(destination, destination, "bnav", active_page, on_navigate)
        if extra:
            with bar[-1]:
                more_key = "bnav_more_active" if active_page in extra else "bnav_more"
                with st.container(key=more_key):
                    with st.popover("Mais", icon=":material/menu:", use_container_width=True):
                        for destination in extra:
                            _nav_button(destination, destination, "bnavmore", active_page, on_navigate)


def metric_card(label: str, value: str, note: str = "", trend: str = "", prominent: bool = False) -> None:
    value_class = "panel-value panel-value--hero" if prominent else "panel-value"
    trend_class = "panel-trend panel-trend--down" if trend.startswith("↓") else "panel-trend"
    trend_markup = f'<div class="{trend_class}">{escape(trend)}</div>' if trend else ""
    st.markdown(
        f'<div class="panel panel-kpi"><div class="panel-label">{escape(label)}</div>'
        f'<div class="{value_class}">{escape(value)}</div>{trend_markup}'
        f'<div class="panel-note">{escape(note)}</div></div>',
        unsafe_allow_html=True,
    )


def section_heading(title: str, description: str = "") -> None:
    st.markdown(f'<div class="eyebrow">{escape(APP_NAME)} · Gestão</div>', unsafe_allow_html=True)
    st.title(title)
    if description:
        st.caption(description)
