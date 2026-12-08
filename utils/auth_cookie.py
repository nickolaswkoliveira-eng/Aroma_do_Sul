from __future__ import annotations

import json
from datetime import timedelta

import streamlit as st
import streamlit.components.v1 as components

from config import AUTH_COOKIE_NAME, AUTH_COOKIE_SAMESITE, AUTH_COOKIE_SECURE, AUTH_SESSION_TTL_DAYS


def read_session_cookie() -> str:
    return (st.context.cookies.get(AUTH_COOKIE_NAME) or "").strip()


def _set_cookie(assignment: str) -> None:
    """Grava o cookie no documento principal e, por garantia, também por um iframe de componente.

    Antes era só o iframe: ele carrega de forma assíncrona e, se o bloco que o contém some no mesmo rerun
    (o login é apagado logo após entrar) ou a página recarrega em seguida (troca de tema), o cookie nunca era
    gravado e a pessoa voltava para o login. O script no documento principal roda assim que o elemento monta;
    o iframe fica como reserva para hospedagens que bloqueiam JavaScript no st.html.
    """
    script = f"<script>document.cookie = {assignment};</script>"
    st.html(script, unsafe_allow_javascript=True)
    components.html(script, height=0, width=0)


def write_session_cookie(token: str) -> None:
    token = token.strip()
    if not token:
        return
    max_age = int(timedelta(days=AUTH_SESSION_TTL_DAYS).total_seconds())
    secure_flag = "; Secure" if AUTH_COOKIE_SECURE else ""
    _set_cookie(f'"{AUTH_COOKIE_NAME}=" + encodeURIComponent({json.dumps(token)}) + '
                f'"; Path=/; Max-Age={max_age}; SameSite={AUTH_COOKIE_SAMESITE}{secure_flag}"')


def clear_session_cookie() -> None:
    secure_flag = "; Secure" if AUTH_COOKIE_SECURE else ""
    _set_cookie(f'"{AUTH_COOKIE_NAME}=; Path=/; Max-Age=0; SameSite={AUTH_COOKIE_SAMESITE}{secure_flag}"')
