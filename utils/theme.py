"""Tema claro/escuro do app.

A preferência fica num cookie (o servidor lê para escolher o CSS) e é espelhada na chave do localStorage em que o
Streamlit guarda o tema nativo, para tabelas, menus e calendários acompanharem. O tema nativo só é relido ao carregar
a página; por isso trocar de tema recarrega o app.
"""
from __future__ import annotations

import json

import streamlit as st

THEME_COOKIE = "cafe_tema"
AUTO, LIGHT, DARK = "Automático", "Claro", "Escuro"
THEME_OPTIONS = (AUTO, LIGHT, DARK)
DEFAULT_THEME = DARK
_COOKIE_VALUES = {AUTO: "auto", LIGHT: "claro", DARK: "escuro"}
_NATIVE_NAMES = {AUTO: "System", LIGHT: "Light", DARK: "Dark"}  # valores que o Streamlit grava no localStorage
_REQUEST_KEY = "_theme_request"
_FORCE_DARK_KEY = "_theme_force_dark"


def theme_preference() -> str:
    saved = st.context.cookies.get(THEME_COOKIE)
    return next((name for name, value in _COOKIE_VALUES.items() if value == saved), DEFAULT_THEME)


def app_is_dark() -> bool:
    """Tema escolhido para o app, sem considerar telas que forçam o escuro."""
    preference = theme_preference()
    if preference == AUTO:
        return st.context.theme.type != "light"
    return preference == DARK


def force_dark(active: bool) -> None:
    """Marca se a tela atual fica escura mesmo com o app claro (cozinha)."""
    st.session_state[_FORCE_DARK_KEY] = active


def is_dark() -> bool:
    return bool(st.session_state.get(_FORCE_DARK_KEY)) or app_is_dark()


def request_theme(preference: str) -> None:
    if preference in THEME_OPTIONS:
        st.session_state[_REQUEST_KEY] = preference


def sync_browser_theme() -> None:
    """Grava a preferência no navegador e recarrega só quando o tema nativo estiver diferente dela."""
    requested = st.session_state.pop(_REQUEST_KEY, None)
    preference = requested or theme_preference()
    script = """
    <script>(function () {
      try {
        const key = "stActiveTheme-" + window.location.pathname + "-v2", want = JSON.stringify(%(native)s);
        const secure = window.location.protocol === "https:" ? "; Secure" : "";
        if (%(requested)s) document.cookie = "%(cookie)s=%(value)s; Path=/; Max-Age=31536000; SameSite=Lax" + secure;
        const changed = window.localStorage.getItem(key) !== want;
        if (changed) window.localStorage.setItem(key, want);
        if ((changed && window.localStorage.getItem(key) === want) || %(requested)s) window.location.reload();
      } catch (error) { /* navegador sem armazenamento: mantém o tema nativo atual */ }
    })();</script>
    """ % {
        "native": json.dumps(_NATIVE_NAMES[preference]), "cookie": THEME_COOKIE,
        "value": _COOKIE_VALUES[preference], "requested": "true" if requested else "false",
    }
    st.html(script, unsafe_allow_javascript=True)