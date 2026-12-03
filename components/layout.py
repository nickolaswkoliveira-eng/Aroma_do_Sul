import base64
from collections.abc import Callable, Sequence
from html import escape
from pathlib import Path

import streamlit as st

from config import APP_NAME


LOGO_PATH = Path(__file__).parent / "assets" / "cafe-aroma-do-sul.jpg"


def configure_page() -> None:
    st.set_page_config(page_title=APP_NAME, page_icon="☕", layout="wide")
    st.markdown("""
    <style>
    :root {
      --ink: #30251D;
      --muted: #5F5146;
      --beige: #E8DCCB;
      --line: #E5D9CA;
      --accent: #76583F;
      --green: #426B50;
      --surface: #FFFFFF;
      --canvas: #F7F4EF;
      --espresso: #4A3527;
    }
    html, body, [data-testid="stAppViewContainer"] { font-family: Inter, "Segoe UI", Arial, sans-serif; }
    .block-container { width: min(100%, 1440px); padding: 1rem clamp(1rem, 3vw, 2.5rem) 2.5rem; }
    [data-testid="stSidebar"] { display: none; }
    header[data-testid="stHeader"] { display: none !important; }
    [data-testid="stAppViewContainer"] { background: var(--canvas); color: var(--ink); }
    [data-testid="stMainBlockContainer"] { padding-top: 1rem; }
    div[class*="st-key-top_navigation"] { border-bottom: 1px solid var(--line); margin-bottom: 2.2rem; padding-bottom: .55rem; }
    div[class*="st-key-top_navigation_mobile"] { display: none; }
    div[class*="st-key-top_navigation"] [data-testid="stPopover"] > button { min-height: 2.7rem; border: 0; background: transparent !important; color: var(--muted) !important; font-weight: 600; }
    div[class*="st-key-top_navigation"] [data-testid="stPopover"] > button:hover,
    div[class*="st-key-top_navigation"] [data-testid="stPopover"] > button[aria-expanded="true"] { color: var(--espresso); background: #F2EBE2; }
    div[class*="st-key-top_navigation"] button { background-color: transparent !important; border-color: transparent !important; color: var(--muted) !important; }
    div[class*="st-key-top_navigation"] button:hover { background-color: #F2EBE2 !important; color: var(--espresso) !important; }
    div[class*="st-key-top_navigation"] .brand-lockup { min-height: 2.8rem; }
    div[class*="st-key-top_navigation"] .brand-lockup img { width: 42px; height: 42px; }
    div[class*="st-key-top_navigation"] [data-testid="stPopoverBody"] { min-width: 220px; border: 1px solid var(--line); border-radius: 10px; box-shadow: 0 12px 30px rgba(48, 37, 29, .12); }
    div[class*="st-key-top_navigation"] [data-testid="stPopoverBody"] div.stButton > button { border: 0; justify-content: flex-start; background: transparent !important; }
    div[class*="st-key-top_navigation"] [data-testid="stPopoverBody"] div.stButton > button:hover { background: #F2EBE2 !important; }
    .home-intro { padding: .5rem 0 1.5rem; }
    .home-eyebrow { color: var(--accent); font-size: .75rem; font-weight: 700; letter-spacing: .1em; text-transform: uppercase; }
    .home-title { margin: .35rem 0 .25rem; color: var(--espresso); font: 650 clamp(1.8rem, 4vw, 2.5rem)/1.15 system-ui, sans-serif; letter-spacing: -.04em; }
    .home-description { color: var(--muted); font-size: 1rem; }
    .home-status { margin-top: 2.2rem; padding-top: 1.2rem; border-top: 1px solid var(--line); }
    .home-status-label { color: var(--muted); font-size: .78rem; }
    .home-status-value { color: var(--ink); font-size: 1rem; font-weight: 650; margin-top: .25rem; }
    [data-testid="stMetric"] { background: transparent; border: 0; padding: .35rem 0; }
    [data-testid="stMetricLabel"], [data-testid="stCaption"], [data-testid="stWidgetLabel"] { color: var(--muted) !important; }
    [data-testid="stMetricValue"], [data-testid="stMetricDelta"] { color: var(--ink) !important; }
    [data-testid="stAlert"] [data-testid="stAlertContainer"] {
      background-color: #E8F1FA !important;
      color: var(--ink) !important;
    }
    [data-testid="stAlertContainer"]:has([data-testid="stAlertContentWarning"]) { background-color: #FFF3D7 !important; }
    [data-testid="stAlertContainer"]:has([data-testid="stAlertContentError"]) { background-color: #FCE8E5 !important; }
    [data-testid="stAlertContainer"]:has([data-testid="stAlertContentSuccess"]) { background-color: #E8F3EA !important; }
    [data-testid="stAlert"] [data-testid="stMarkdownContainer"] { color: var(--ink) !important; }
    [data-testid="stAlert"] [data-testid="stMarkdownContainer"] a { color: #233F9A !important; }
    div.stButton > button { border-radius: 8px; min-height: 2.5rem; border-color: var(--line); background-color: var(--surface) !important; color: var(--ink) !important; transition: border-color .16s ease, background-color .16s ease; }
    div.stButton > button:not([kind="primary"]) { background-color: var(--surface) !important; border-color: var(--line) !important; color: var(--ink) !important; }
    div.stButton > button[kind="primary"] { background-color: var(--espresso) !important; border-color: var(--espresso); color: #FFFFFF !important; }
    div.stButton > button:hover { border-color: var(--accent); color: var(--espresso) !important; background: #F2EBE2 !important; }
    div.stButton > button[kind="primary"]:hover { background: var(--accent) !important; color: #FFFFFF !important; }
    div[data-testid="stDownloadButton"] > button, div[data-testid="stFormSubmitButton"] > button, div[data-testid="stLinkButton"] a {
      border-radius: 8px; min-height: 2.5rem; background-color: var(--surface) !important; border: 1px solid var(--line) !important; color: var(--ink) !important;
    }
    div[data-testid="stDownloadButton"] > button *, div[data-testid="stFormSubmitButton"] > button *, div[data-testid="stLinkButton"] a * { color: inherit !important; }
    div[data-testid="stDownloadButton"] > button:hover, div[data-testid="stFormSubmitButton"] > button:hover, div[data-testid="stLinkButton"] a:hover {
      background-color: #F2EBE2 !important; border-color: var(--accent) !important; color: var(--espresso) !important;
    }
    div[data-testid="stDownloadButton"] > button[kind="primary"], div[data-testid="stFormSubmitButton"] > button[kind="primary"], div[data-testid="stLinkButton"] a[kind="primary"] {
      background-color: var(--espresso) !important; border-color: var(--espresso) !important; color: #FFFFFF !important;
    }
    div[data-testid="stDownloadButton"] > button[kind="primary"]:hover, div[data-testid="stFormSubmitButton"] > button[kind="primary"]:hover, div[data-testid="stLinkButton"] a[kind="primary"]:hover {
      background-color: var(--accent) !important; color: #FFFFFF !important;
    }
    [data-testid="stSelectbox"] [data-baseweb="select"] > div { background-color: var(--surface); border-color: var(--line); color: var(--ink) !important; }
    [data-testid="stSelectbox"] [data-baseweb="select"] input { color: var(--ink) !important; }
    [data-testid="stWidgetLabel"] p, label, legend { color: var(--ink) !important; }
    div[data-baseweb="input"] input, div[data-baseweb="textarea"] textarea,
    div[data-baseweb="input"] input::placeholder, div[data-baseweb="textarea"] textarea::placeholder {
      color: var(--ink) !important; background-color: var(--surface);
    }
    div[data-testid="stForm"] { background: var(--surface); border: 1px solid var(--line); border-radius: 10px; padding: 1rem; }
    .eyebrow { color: var(--accent); text-transform: uppercase; font-size: .7rem; letter-spacing: .08em; font-weight: 700; }
    .brand-lockup { display: flex; align-items: center; gap: .8rem; min-height: 64px; color: var(--espresso); font: 650 1.15rem/1.2 system-ui, sans-serif; letter-spacing: -.02em; }
    .brand-lockup img { width: 58px; height: 58px; object-fit: cover; object-position: center; border: 1px solid var(--line); border-radius: 50%; background: var(--espresso); }
    .panel { background: var(--surface); border: 1px solid var(--line); border-radius: 10px; padding: 1rem 1.15rem; height: 100%; }
    .panel-kpi { min-height: 128px; display: flex; flex-direction: column; justify-content: center; }
    .panel-label { color: var(--muted); font-size: .82rem; margin-bottom: .35rem; }
    .panel-value { color: var(--ink); font-size: 1.25rem; font-weight: 650; line-height: 1.15; }
    .panel-value--hero { font-size: 3rem; font-variant-numeric: tabular-nums; line-height: 1.05; overflow-wrap: anywhere; }
    .panel-note { color: var(--muted); font-size: .78rem; margin-top: .4rem; }
    .panel-trend { color: var(--green); font-size: .78rem; font-weight: 700; margin-top: .35rem; }
    .status-pill { color: var(--ink); font-weight: 650; }
    h1, h2, h3 { font-family: system-ui, sans-serif; color: var(--espresso); letter-spacing: -.025em; }
    h1 { margin-top: .1rem; margin-bottom: .2rem; }
    [data-testid="stTab"] { color: var(--muted) !important; }
    [data-testid="stTab"][aria-selected="true"] { color: var(--espresso) !important; border-bottom-color: var(--accent) !important; }
    [data-testid="stDataFrame"] *, [data-testid="stTable"] * { color: var(--ink); }
    a { color: #464FEB; text-decoration: none; }
    a:hover { text-decoration: underline; }
    :focus-visible { outline: 3px solid var(--accent); outline-offset: 2px; }
    [data-testid="stExpander"] details, [data-testid="stExpander"] summary { background: var(--surface) !important; color: var(--ink) !important; }
    [data-testid="stExpander"] summary:hover, [data-testid="stExpander"] summary:focus, [data-testid="stExpander"] summary:active { background: #FCFAF7 !important; color: var(--ink) !important; }
    [data-testid="stExpander"] summary * { color: var(--ink) !important; }
    [data-testid="stToggle"] label, [data-testid="stToggle"] label * { background: transparent !important; color: var(--ink) !important; }
    /* ---- Movimento e feedback ---- */
    [data-stale="true"] { opacity: .6; transition: opacity .15s ease; }
    [data-testid="stStatusWidget"], [data-testid="stAppViewBlockContainer"] > [data-testid="stSkeleton"] { display: none !important; }
    /* Barra fina no topo enquanto o app processa; o atraso evita piscar em reruns rápidos. */
    [data-testid="stApp"][data-test-script-state="running"]::before {
      content: ""; position: fixed; top: 0; left: 0; width: 100%; height: 3px; z-index: 100000; pointer-events: none;
      background: linear-gradient(90deg, transparent, var(--accent), transparent) no-repeat; background-size: 40% 100%;
      animation: aroma-progress 1s linear .25s infinite backwards;
    }
    @keyframes aroma-progress { from { background-position: -40% 0; } to { background-position: 140% 0; } }
    @keyframes aroma-in { from { opacity: 0; transform: translateY(6px); } to { opacity: 1; transform: none; } }
    .home-intro, .panel, .insight-card, .product-card, div[class*="st-key-module_card_"] { animation: aroma-in .22s ease-out both; }
    div.stButton > button, div[data-testid="stDownloadButton"] > button, div[data-testid="stFormSubmitButton"] > button {
      transition: transform .12s ease, box-shadow .16s ease, border-color .16s ease, background-color .16s ease;
    }
    div.stButton > button:hover, div[data-testid="stDownloadButton"] > button:hover, div[data-testid="stFormSubmitButton"] > button:hover {
      transform: translateY(-1px); box-shadow: 0 4px 12px rgba(48, 37, 29, .12);
    }
    div.stButton > button:active, div[data-testid="stDownloadButton"] > button:active, div[data-testid="stFormSubmitButton"] > button:active {
      transform: translateY(0) scale(.98); box-shadow: none;
    }
    div[class*="st-key-module_card_"]:hover, .product-card:hover { transform: translateY(-2px); box-shadow: 0 8px 20px rgba(48, 37, 29, .10); }
    div[class*="st-key-module_card_"], .product-card { transition: transform .16s ease, box-shadow .16s ease, border-color .16s ease, background-color .16s ease; }
    [data-testid="stToast"], [data-testid="stToastContainer"] > div { border-radius: 10px; box-shadow: 0 10px 28px rgba(48, 37, 29, .18); }
    @media (prefers-reduced-motion: reduce) {
      [data-testid="stApp"] *, [data-testid="stApp"]::before { animation-duration: 0s !important; animation-delay: 0s !important; transition-duration: 0s !important; }
    }
    /* Toque (tablet/celular): alvos maiores. */
    @media (pointer: coarse) {
      div.stButton > button, div[data-testid="stDownloadButton"] > button, div[data-testid="stFormSubmitButton"] > button { min-height: 2.9rem; }
    }
    /* ---- Navegação principal ---- */
    div[class*="st-key-top_navigation"] div.stButton > button:hover { transform: none; box-shadow: none; }
    div[class*="st-key-top_navigation"] div.stButton > button { white-space: nowrap; padding-inline: .5rem; }
    div[class*="st-key-top_navigation"] div[class*="st-key-nav_active_"] button,
    div[class*="st-key-top_navigation"] div[class*="st-key-navmore_active_"] button {
      background-color: #F2EBE2 !important; color: var(--espresso) !important; font-weight: 700; box-shadow: inset 0 -3px 0 var(--accent);
    }
    div[class*="st-key-top_navigation"] div[class*="st-key-nav_more_active"] [data-testid="stPopover"] > button {
      background: #F2EBE2 !important; color: var(--espresso) !important; font-weight: 700; box-shadow: inset 0 -3px 0 var(--accent);
    }
    div[class*="st-key-top_navigation"] [data-testid="stPopoverBody"] .nav-group-label { color: var(--muted); font-size: .7rem; font-weight: 700; letter-spacing: .08em; text-transform: uppercase; margin: .5rem 0 .15rem .4rem; }
    /* ---- Barra inferior (celular) ---- */
    div[class*="st-key-bottom_navigation"] { display: none; }
    div[class*="st-key-module_card_"] { min-height: 176px; background: var(--surface); border: 1px solid var(--line); border-radius: 10px; padding: 1rem; transition: border-color .16s ease, background-color .16s ease; }
    div[class*="st-key-module_card_"]:hover { background: #FCFAF7; border-color: var(--accent); }
    .module-icon { font-size: 1.5rem; line-height: 1; margin-bottom: .7rem; }
    .module-title { color: var(--espresso); font: 600 1.05rem system-ui, sans-serif; margin: 0 0 .35rem; }
    .module-description { color: var(--muted); min-height: 2rem; font-size: .84rem; margin-bottom: .5rem; }
    .module-indicators { display: flex; gap: .4rem; flex-wrap: wrap; color: var(--accent); font-size: .73rem; margin-bottom: .5rem; }
    .module-indicator { border: 1px solid var(--line); border-radius: 5px; padding: .18rem .4rem; }
    .product-card { min-height: 258px; border: 1px solid var(--line); border-radius: 10px; padding: .85rem; background: var(--surface); transition: border-color .16s ease, background-color .16s ease; }
    .product-card:hover { background: #FCFAF7; border-color: var(--accent); }
    .inventory-table-wrap { max-height: 540px; overflow: auto; border: 1px solid var(--line); border-radius: 8px; }
    .inventory-table { border-collapse: separate; border-spacing: 0; width: 100%; color: var(--ink); font-size: .88rem; }
    .inventory-table th { position: sticky; top: 0; background: #F2EBE2; color: var(--espresso); text-align: left; padding: .75rem; border-bottom: 1px solid var(--line); }
    .inventory-table td { padding: .65rem .75rem; border-bottom: 1px solid var(--line); }
    .inventory-table tr:nth-child(even) td { background: #FCFAF7; }
    .inventory-table tbody tr:hover td { background: #F1E8DD; }
    .stock-badge { display: inline-block; border-radius: 999px; padding: .2rem .5rem; font-size: .72rem; font-weight: 700; }
    .stock-critical { color: #8E332A; background: #FCE8E5; }
    .stock-attention { color: #7C5200; background: #FFF3D7; }
    .stock-healthy { color: #315D3B; background: #E8F3EA; }
    .age-badge { display: inline-block; margin-left: .4rem; border-radius: 999px; padding: .1rem .5rem; font-size: .72rem; font-weight: 700; vertical-align: middle; }
    .age-ok { color: #315D3B; background: #E8F3EA; }
    .age-warn { color: #7C5200; background: #FFF3D7; }
    .age-late { color: #8E332A; background: #FCE8E5; }
    div[class*="st-key-kitchen_order_"] { border: 1px solid var(--line); border-radius: 10px; padding: .8rem; background: var(--surface); margin-bottom: .6rem; transition: box-shadow .16s ease, border-color .16s ease; }
    div[class*="st-key-kitchen_order_"]:hover { border-color: var(--accent); box-shadow: 0 6px 16px rgba(48, 37, 29, .08); }
    .attention-row { color: var(--ink); font-weight: 600; padding: .55rem .8rem; border-left: 3px solid #D9A441; background: #FFF8E8; border-radius: 6px; }
    div[class*="st-key-home_attention"] [data-testid="stHorizontalBlock"] { gap: .6rem; margin-bottom: .35rem; }
    .insight-card { background: var(--surface); border: 1px solid var(--line); border-left: 3px solid var(--accent); border-radius: 8px; padding: .9rem 1rem; min-height: 100px; }
    [class*="st-key-order_summary_panel"] { position: sticky; top: 1rem; }
    @media (max-width: 720px) {
      .block-container { padding: .75rem .9rem 2rem; }
      div[class*="st-key-home_actions"] [data-testid="stHorizontalBlock"] { flex-wrap: wrap; gap: .6rem; }
      div[class*="st-key-home_actions"] [data-testid="stColumn"] { flex: 1 1 calc(50% - .3rem) !important; min-width: calc(50% - .3rem) !important; }
      .panel-kpi { min-height: 110px; }
      .panel-value--hero { font-size: 2.1rem; }
      div[class*="st-key-module_card_"] { min-height: 160px; }
      .product-card { min-height: 0; }
      .brand-lockup { font-size: .92rem; }
      .brand-lockup img { width: 38px; height: 38px; }
      div[class*="st-key-top_navigation"] { margin-bottom: 1.4rem; }
      .home-status { margin-top: 1.5rem; }
    }
    @media (max-width: 900px) {
      div[class*="st-key-top_navigation"] { display: none; }
      div[class*="st-key-top_navigation_mobile"] { display: block; border-bottom: 1px solid var(--line); margin-bottom: 1.1rem; padding-bottom: .5rem; }
      .block-container { padding-bottom: 6rem; }
      div[class*="st-key-bottom_navigation"] {
        display: block; position: fixed; left: 0; right: 0; bottom: 0; z-index: 999; background: var(--surface);
        border-top: 1px solid var(--line); box-shadow: 0 -6px 20px rgba(48, 37, 29, .08);
        padding: .3rem .4rem calc(.3rem + env(safe-area-inset-bottom, 0px));
      }
      div[class*="st-key-bottom_navigation"] [data-testid="stHorizontalBlock"] { flex-wrap: nowrap !important; gap: .15rem; }
      div[class*="st-key-bottom_navigation"] [data-testid="stColumn"] { flex: 1 1 0 !important; min-width: 0 !important; }
      div[class*="st-key-bottom_navigation"] button,
      div[class*="st-key-bottom_navigation"] [data-testid="stPopover"] > button {
        flex-direction: column; min-height: 3.3rem; padding: .25rem 0; gap: .05rem; border: 0 !important;
        background: transparent !important; color: var(--muted) !important; font-size: .68rem; line-height: 1.1; box-shadow: none; transform: none;
      }
      div[class*="st-key-bottom_navigation"] button > div { flex-direction: column; gap: .05rem; align-items: center; }
      div[class*="st-key-bottom_navigation"] button p { font-size: .68rem; margin: 0; }
      div[class*="st-key-bottom_navigation"] button span[data-testid="stIconEmoji"], div[class*="st-key-bottom_navigation"] button span[data-testid="stIconMaterial"] { font-size: 1.35rem; }
      div[class*="st-key-bottom_navigation"] div[class*="st-key-bnav_active_"] button,
      div[class*="st-key-bottom_navigation"] div[class*="st-key-bnav_more_active"] [data-testid="stPopover"] > button {
        color: var(--espresso) !important; font-weight: 700; background: #F2EBE2 !important; border-radius: 10px;
      }
      div[class*="st-key-bottom_navigation"] [data-testid="stPopoverBody"] button { flex-direction: row; min-height: 2.8rem; font-size: .9rem; justify-content: flex-start; }
      div[class*="st-key-bottom_navigation"] [data-testid="stPopoverBody"] button > div { flex-direction: row; }
      div[class*="st-key-bottom_navigation"] [data-testid="stPopoverBody"] button p { font-size: .9rem; }
      /* O Streamlit empilha colunas em 100% de largura abaixo de ~640px; essas regras
         restauram uma grade compacta de 2 por linha para grades de métricas e cards,
         evitando que cada item ocupe uma tela inteira no celular. */
      [data-testid="stHorizontalBlock"]:has(> [data-testid="stColumn"] [data-testid="stMetric"]),
      [data-testid="stHorizontalBlock"]:has(> [data-testid="stColumn"] .panel-kpi),
      [data-testid="stHorizontalBlock"]:has(> [data-testid="stColumn"] [class*="st-key-module_card_"]),
      [data-testid="stHorizontalBlock"]:has(> [data-testid="stColumn"] .product-card),
      [data-testid="stHorizontalBlock"]:has(> [data-testid="stColumn"] .kanban-count) {
        flex-wrap: wrap !important;
        row-gap: .6rem;
      }
      [data-testid="stHorizontalBlock"]:has(> [data-testid="stColumn"] [data-testid="stMetric"]) > [data-testid="stColumn"],
      [data-testid="stHorizontalBlock"]:has(> [data-testid="stColumn"] .panel-kpi) > [data-testid="stColumn"],
      [data-testid="stHorizontalBlock"]:has(> [data-testid="stColumn"] [class*="st-key-module_card_"]) > [data-testid="stColumn"],
      [data-testid="stHorizontalBlock"]:has(> [data-testid="stColumn"] .product-card) > [data-testid="stColumn"],
      [data-testid="stHorizontalBlock"]:has(> [data-testid="stColumn"] .kanban-count) > [data-testid="stColumn"] {
        flex: 1 1 calc(50% - .5rem) !important;
        min-width: calc(50% - .5rem) !important;
      }
      /* Catálogo de produtos do pedido rápido (QR Code): força 2 por linha em vez de
         4 colunas espremidas, já que os botões não têm uma classe própria para o seletor genérico acima. */
      div[class*="st-key-orders_product_grid"] [data-testid="stHorizontalBlock"] { flex-wrap: wrap !important; row-gap: .6rem; }
      div[class*="st-key-orders_product_grid"] [data-testid="stColumn"] { flex: 1 1 calc(50% - .5rem) !important; min-width: calc(50% - .5rem) !important; }
      /* Chips de categoria do pedido rápido: 3 por linha em vez de empilhados 1 a 1. */
      div[class*="st-key-orders_category_chips"] [data-testid="stHorizontalBlock"] { flex-wrap: wrap !important; row-gap: .4rem; }
      div[class*="st-key-orders_category_chips"] [data-testid="stColumn"] { flex: 1 1 calc(33.333% - 11px) !important; min-width: calc(33.333% - 11px) !important; }
      div[class*="st-key-orders_category_chips"] div.stButton > button { min-height: 2.2rem; font-size: .82rem; padding: .25rem .4rem; }
      .panel-kpi { min-height: 110px; }
      .panel-note { font-size: .72rem; }
    }
    </style>
    """, unsafe_allow_html=True)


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
        columns = st.columns([2.3, 1, *([1.15] * len(primary)), *([1.05] if group_items else []), 1.5],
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
    trend_markup = f'<div class="panel-trend">{escape(trend)}</div>' if trend else ""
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


def module_card(icon: str, title: str, description: str, key: str, indicators: list[str] | None = None,
                selected: bool = False, button_label: str = "Entrar →",
                button_key: str | None = None) -> bool:
    with st.container(key=f"module_card_{key}"):
        indicators_markup = "".join(f'<span class="module-indicator">{escape(item)}</span>' for item in indicators or [])
        st.markdown(
            f'<div class="module-icon">{escape(icon)}</div><div class="module-title">{escape(title)}</div>'
            f'<div class="module-description">{escape(description)}</div>'
            f'<div class="module-indicators">{indicators_markup}</div>',
            unsafe_allow_html=True,
        )
        return st.button(button_label, key=button_key or f"open_module_{key}", width="stretch",
                         type="primary" if selected else "secondary")
