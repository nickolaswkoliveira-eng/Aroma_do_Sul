"""Tema claro/escuro do app.

A preferência é guardada no parâmetro de URL `tema` (lido e escrito só pelo servidor, sem JavaScript), por isso
funciona de forma confiável tanto local quanto em hospedagens como o Streamlit Community Cloud. Um cookie é mantido
como memória auxiliar entre visitas (quando o navegador já guardou um valor de uma troca anterior), e é espelhado,
de forma best-effort, na chave do localStorage em que o Streamlit guarda o tema nativo, para tabelas, menus e
calendários acompanharem. Essa sincronização via JavaScript depende de o navegador/hospedagem permitir o truque de
`unsafe_allow_javascript`; em plataformas que bloqueiam isso (ex.: Streamlit Community Cloud), ela é ignorada
silenciosamente e o tema do app continua funcionando normalmente através do parâmetro de URL.
"""
from __future__ import annotations

import json

import streamlit as st

THEME_COOKIE = "cafe_tema"
THEME_QUERY_PARAM = "tema"
AUTO, LIGHT, DARK = "Automático", "Claro", "Escuro"
THEME_OPTIONS = (AUTO, LIGHT, DARK)
DEFAULT_THEME = DARK
_COOKIE_VALUES = {AUTO: "auto", LIGHT: "claro", DARK: "escuro"}
_NATIVE_NAMES = {AUTO: "System", LIGHT: "Light", DARK: "Dark"}  # valores que o Streamlit grava no localStorage
_FORCE_DARK_KEY = "_theme_force_dark"


def theme_preference() -> str:
    from_query = st.query_params.get(THEME_QUERY_PARAM)
    from_cookie = st.context.cookies.get(THEME_COOKIE)
    saved = from_query or from_cookie
    return next((name for name, value in _COOKIE_VALUES.items() if value == saved), DEFAULT_THEME)


def reset_query_params(keep_theme: bool = True) -> None:
    """Limpa os parâmetros da URL (navegação/logout) preservando a preferência de tema, se houver."""
    current = st.query_params.get(THEME_QUERY_PARAM) if keep_theme else None
    st.query_params.clear()
    if current:
        st.query_params[THEME_QUERY_PARAM] = current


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


THEME_CHANGED_KEY = "_theme_changed"
# Fundo de cada tema (expressão JS), para a transição; o automático segue o sistema operacional.
_VEIL_COLORS = {
    AUTO: "(window.matchMedia('(prefers-color-scheme: light)').matches ? '#F7F4EF' : '#1E1712')",
    LIGHT: "'#F7F4EF'", DARK: "'#1E1712'",
}


def request_theme(preference: str) -> None:
    """Aplica a preferência imediatamente pela URL (fonte confiável e lida só no servidor)."""
    if preference in THEME_OPTIONS:
        st.query_params[THEME_QUERY_PARAM] = _COOKIE_VALUES[preference]
        # O app regrava o cookie de login neste rerun: a página vai recarregar logo em seguida.
        st.session_state[THEME_CHANGED_KEY] = True


def sync_browser_theme() -> None:
    """Espelha a preferência no cookie/localStorage do navegador, só por conveniência (nunca é exigido).

    O tema do app já fica correto via parâmetro de URL, lido inteiramente no servidor. Este script só tenta manter
    uma memória entre visitas (cookie) e deixar os widgets nativos do Streamlit (tabelas, menus, calendários)
    acompanhando o tema. Se o navegador ou a hospedagem bloquearem a execução do script (ex.: Streamlit Community
    Cloud), o try/catch ignora o erro silenciosamente e o app continua funcionando normalmente.
    """
    preference = theme_preference()
    script = """
    <script>(function () {
      try {
        const key = "stActiveTheme-" + window.location.pathname + "-v2", want = JSON.stringify(%(native)s);
        const secure = window.location.protocol === "https:" ? "; Secure" : "";
        document.cookie = "%(cookie)s=%(value)s; Path=/; Max-Age=31536000; SameSite=Lax" + secure;
        const changed = window.localStorage.getItem(key) !== want;
        if (changed) {
          window.localStorage.setItem(key, want);
          if (window.localStorage.getItem(key) !== want) return;
          // Recarregar é o único jeito de o tema nativo (tabelas, menus) mudar. Para não parecer travado,
          // um véu na cor do novo tema cobre a tela em fade, e o reload espera os outros scripts deste
          // rerun (como o do cookie de login) terminarem.
          if (!document.getElementById("theme-veil")) {
            const veil = document.createElement("div");
            veil.id = "theme-veil";
            veil.style.cssText = "position:fixed;inset:0;z-index:2147483647;opacity:0;" +
              "transition:opacity .18s ease;pointer-events:all";
            veil.style.background = %(veil)s;
            document.body.appendChild(veil);
            requestAnimationFrame(() => { veil.style.opacity = "1"; });
          }
          setTimeout(() => window.location.reload(), 260);
        }
      } catch (error) { /* navegador sem armazenamento: mantém o tema nativo atual */ }
    })();</script>
    """ % {
        "native": json.dumps(_NATIVE_NAMES[preference]), "cookie": THEME_COOKIE,
        "value": _COOKIE_VALUES[preference], "veil": _VEIL_COLORS[preference],
    }
    st.html(script, unsafe_allow_javascript=True)