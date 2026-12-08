import base64
from collections.abc import Callable, Sequence
from html import escape
from pathlib import Path

import streamlit as st

from config import APP_NAME
from utils.theme import THEME_OPTIONS, is_dark, request_theme, theme_preference


ASSETS = Path(__file__).parent / "assets"
THEME_PATH = ASSETS / "theme.css"            # base + tema claro
DARK_THEME_PATH = ASSETS / "theme-dark.css"  # só o que muda no escuro
MIME_TYPES = {".png": "image/png", ".jpg": "image/jpeg"}
# Fonte serifada do título (lembra as letras do logo). Se o navegador não conseguir baixá-la, cai em Georgia.
FONT_IMPORT = "@import url('https://fonts.googleapis.com/css2?family=Cormorant+Garamond:wght@500;600;700&display=swap');"


@st.cache_data(show_spinner=False)
def _theme_css(dark: bool) -> str:
    # O CSS fica em arquivos próprios (components/assets); é lido uma vez e reaproveitado a cada rerun.
    css = THEME_PATH.read_text(encoding="utf-8")
    return css + "\n" + DARK_THEME_PATH.read_text(encoding="utf-8") if dark else css


@st.cache_data(show_spinner=False)
def asset_uri(name: str) -> str:
    """Imagem de components/assets como data URI (lida e codificada uma vez; os arquivos são fixos em disco)."""
    path = ASSETS / name
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{MIME_TYPES[path.suffix.lower()]};base64,{encoded}"


@st.cache_data(show_spinner=False)
def _watermark_css() -> str:
    # Rosa dos ventos bem suave no fundo da página (a imagem já tem a transparência embutida).
    uri = asset_uri("logo-watermark.png")
    return (
        ':root { --wm: url(' + uri + '); }\n'
        '[data-testid="stAppViewContainer"] { background: var(--light-amber), var(--light-umber), '
        'linear-gradient(var(--wm-veil), var(--wm-veil)), var(--wm) no-repeat center center / min(62vw, 780px) fixed, var(--canvas); }\n'
        '@media (max-width: 900px) { [data-testid="stAppViewContainer"] { background: '
        'linear-gradient(var(--wm-veil), var(--wm-veil)), var(--wm) '
        'no-repeat center center / min(92vw, 440px) fixed, var(--canvas); } }'
    )


def configure_page() -> None:
    from PIL import Image

    st.set_page_config(page_title=APP_NAME, page_icon=Image.open(ASSETS / "logo-mark.png"), layout="wide")
    st.markdown(f"<style>{FONT_IMPORT}\n{_theme_css(is_dark())}\n{_watermark_css()}</style>", unsafe_allow_html=True)


def home_ambient() -> None:
    """Vapor dourado de fundo. Só no Início: nas telas de operação (cozinha ligada o dia todo num tablet)
    as 14 partículas animadas gastavam GPU e bateria sem ajudar em nada. O login tem o vapor próprio."""
    st.markdown(f'<div class="home-ambient">{steam_particles(14)}</div>', unsafe_allow_html=True)


def login_theme() -> None:
    """O login é sempre a cena escura da marca, mesmo com o app no tema claro."""
    if not is_dark():
        st.markdown(f"<style>{DARK_THEME_PATH.read_text(encoding='utf-8')}</style>", unsafe_allow_html=True)


def theme_selector(key: str) -> None:
    """Escolha de tema no menu do perfil. Trocar recarrega a página, então espera o pedido em montagem terminar."""
    def _apply() -> None:
        request_theme(st.session_state.get(key) or theme_preference())

    cart_open = bool(st.session_state.get("cart"))
    st.segmented_control("Tema", THEME_OPTIONS, default=theme_preference(), key=key, on_change=_apply,
                         disabled=cart_open)
    if cart_open:
        st.caption("Finalize ou limpe o pedido em montagem para trocar o tema.")


def brand_lockup() -> None:
    st.markdown(
        f'<div class="brand-lockup"><img src="{asset_uri("logo-mark.png")}" alt="">'
        f'<span>{escape(APP_NAME)}</span></div>',
        unsafe_allow_html=True,
    )


def steam_particles(count: int = 12) -> str:
    """Partículas de vapor/farinha (CSS puro); o mesmo vocabulário visual vale no login e no banner da home."""
    step = 90 / max(count - 1, 1)
    return "".join(
        f'<i style="--x:{5 + index * step:.1f}%;--d:{9 + (index * 5) % 7}s;--s:{2 + index % 3}px;--w:{-(index * 1.3):.1f}s"></i>'
        for index in range(count)
    )


def enter_veil() -> None:
    """Véu escuro que se dissolve logo após o login, para o app claro não "cortar" seco a cena noturna."""
    st.markdown('<div class="enter-veil"></div>', unsafe_allow_html=True)


def login_hero() -> None:
    """Cena do login: foto em tela cheia (zoom lento), sombra quente, vapor e a marca em texto sobre a imagem."""
    steam = steam_particles(12)
    st.markdown(
        '<div class="login-bg">'
        f'<div class="login-bg-img" style="background-image:url({asset_uri("foto-login.jpg")})"></div>'
        '<div class="login-bg-shade"></div>'
        f'<div class="login-steam">{steam}</div></div>'
        '<div class="login-hero">'
        f'<img class="login-compass" src="{asset_uri("logo-watermark.png")}" alt="">'
        f'<div class="login-name">{escape(APP_NAME)}</div>'
        '<div class="login-tagline">Pedidos, cozinha e caixa em um só lugar.</div></div>',
        unsafe_allow_html=True,
    )


def login_logo() -> None:
    st.markdown(f'<img class="login-logo" src="{asset_uri("logo-cream.png")}" alt="{escape(APP_NAME)}">',
                unsafe_allow_html=True)


def empty_state(title: str, message: str = "") -> None:
    """Estado vazio acolhedor (logo da casa ao lado da mensagem) para telas sem pendências."""
    st.markdown(
        '<div class="empty-state">'
        f'<img src="{asset_uri("logo-cream.png" if is_dark() else "logo-ink.png")}" alt="">'
        f'<div><div class="empty-state-title">{escape(title)}</div>'
        f'<div class="empty-state-text">{escape(message)}</div></div></div>',
        unsafe_allow_html=True,
    )


def flash(message: str, icon: str = ":material/check_circle:") -> None:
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
    "Início": ":material/home:", "Pedidos": ":material/shopping_cart:", "Comandas": ":material/receipt_long:",
    "Cozinha": ":material/restaurant:", "Caixa": ":material/payments:", "Estoque": ":material/inventory_2:",
    "Visão geral": ":material/monitoring:", "Relatórios": ":material/bar_chart:",
    "Financeiro": ":material/account_balance_wallet:", "Central de Inteligência": ":material/psychology:",
    "Configurações": ":material/settings:", "Usuários": ":material/person:",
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
        columns = st.columns([2.9, 1.05, *([1.3] * len(primary)), *([1.05] if group_items else []), 1.6],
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
            with st.popover(user_name, icon=":material/person:", use_container_width=True):
                st.caption("Sessão ativa")
                theme_selector("theme_selector")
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
            with st.popover("", icon=":material/person:", use_container_width=True):
                st.caption(user_name)
                theme_selector("theme_selector_mobile")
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
    st.markdown('<div class="title-rule"></div>', unsafe_allow_html=True)
