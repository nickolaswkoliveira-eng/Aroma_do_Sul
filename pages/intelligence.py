from datetime import timedelta
from html import escape

import streamlit as st
from sqlalchemy.orm import Session

from components.icons import svg_icon
from components.layout import section_heading
from services.insights import CATEGORIES, CRITICAL, INFO, OPPORTUNITY, WARNING, Insight, collect_insights
from utils.clock import local_today
from utils.session_state import persistent_segmented_control

CATEGORY_ICONS = {"Estoque": svg_icon("package"), "Vendas": svg_icon("trending-up"), "Financeiro": svg_icon("wallet"), "Operação": svg_icon("sliders")}
SEVERITY_STYLE = {CRITICAL: ("critical", "🔴"), WARNING: ("warning", "🟡"), OPPORTUNITY: ("opportunity", "💡"),
                  INFO: ("info", "ℹ️")}
DISMISS_DAYS = 7
DISMISSED_KEY = "intelligence.dismissed"


def _go(destination: str) -> None:
    st.session_state.active_page = destination
    st.query_params["pagina"] = destination


def _dismiss(key: str) -> None:
    st.session_state.setdefault(DISMISSED_KEY, {})[key] = local_today() + timedelta(days=DISMISS_DAYS)


def _restore_dismissed() -> None:
    st.session_state[DISMISSED_KEY] = {}


def _summary_markup(insights: list[Insight]) -> str:
    chips = []
    for severity, label in ((CRITICAL, "crítico(s)"), (WARNING, "em atenção"), (OPPORTUNITY, "oportunidade(s)"),
                            (INFO, "informativo(s)")):
        count = sum(item.severity == severity for item in insights)
        if count:
            css, icon = SEVERITY_STYLE[severity]
            chips.append(f'<span class="insight-chip insight-chip--{css}">{icon} {count} {label}</span>')
    return f'<div class="insight-summary">{"".join(chips)}</div>'


def _render_card(insight: Insight, available_pages: list[str]) -> None:
    css, icon = SEVERITY_STYLE[insight.severity]
    with st.container(key=f"insight_{insight.key}"):
        st.markdown(
            f'<div class="insight-card insight-card--{css}">'
            f'<div class="insight-head"><span class="insight-badge">{icon} {escape(insight.severity)}</span>'
            f'<span class="insight-tag">{CATEGORY_ICONS[insight.category]} {escape(insight.category)}</span></div>'
            f'<div class="insight-value">{escape(insight.highlight)}</div>'
            f'<div class="insight-what">{escape(insight.what)}</div>'
            f'<div class="insight-action">➜ {escape(insight.action)}</div></div>',
            unsafe_allow_html=True,
        )
        action_column, dismiss_column = st.columns([3, 2])
        if insight.destination and insight.destination in available_pages:
            action_column.button(
                insight.action_label or f"Abrir {insight.destination}", key=f"intelligence.go.{insight.key}",
                on_click=_go, args=(insight.destination,), width="stretch",
                type="primary" if insight.severity == CRITICAL else "secondary",
            )
        dismiss_column.button(f"Dispensar {DISMISS_DAYS} dias", key=f"intelligence.dismiss.{insight.key}",
                              on_click=_dismiss, args=(insight.key,), width="stretch")


def render(session: Session) -> None:
    section_heading("Central de Inteligência", "Alertas e oportunidades calculados a partir da sua operação")
    available_pages = list(st.session_state.get("_visible_pages", []))
    today = local_today()
    dismissed = {key: until for key, until in st.session_state.get(DISMISSED_KEY, {}).items() if until >= today}
    st.session_state[DISMISSED_KEY] = dismissed

    insights = collect_insights(session, today)
    if not insights:
        st.info("Ainda não há dados suficientes para gerar insights. Registre vendas e movimentações para iniciar as análises.")
        return
    shown = [item for item in insights if item.key not in dismissed]
    st.markdown(_summary_markup(shown), unsafe_allow_html=True)

    present = [category for category in CATEGORIES if any(item.category == category for item in shown)]
    category = persistent_segmented_control("Área", ["Todas", *present], key="intelligence.category", default="Todas")
    filtered = [item for item in shown if category == "Todas" or item.category == category]

    if not filtered:
        st.success("Tudo em ordem por aqui. Nenhum alerta ativo nesta área.")
    columns = st.columns(2)
    for index, insight in enumerate(filtered):
        with columns[index % 2]:
            _render_card(insight, available_pages)

    if dismissed:
        st.caption(f"{len(dismissed)} alerta(s) dispensado(s) por {DISMISS_DAYS} dias (vale até encerrar a sessão).")
        st.button("Restaurar dispensados", key="intelligence.restore", on_click=_restore_dismissed)
