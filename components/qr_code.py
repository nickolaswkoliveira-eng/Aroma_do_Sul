"""QR Code por mesa: abre a tela de Pedidos no modo rápido com a mesa já travada (uso do atendente, exige login)."""
from io import BytesIO
from urllib.parse import urlencode, urlsplit
from zipfile import ZIP_DEFLATED, ZipFile

import qrcode
import streamlit as st

COLUMNS = 5


def normalize_base_url(address: str) -> str:
    """Valida e devolve só esquema + host(:porta) + caminho, sem barra final, query ou fragmento."""
    parts = urlsplit(address.strip())
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError("Informe o endereço completo, começando com http:// ou https://.")
    return f"{parts.scheme}://{parts.netloc}{parts.path.rstrip('/')}"


def table_service_url(base_url: str, table_number: int) -> str:
    query = urlencode({"pagina": "Pedidos", "acesso": "atendimento", "mesa": f"{table_number:02d}"})
    return f"{base_url}/?{query}"


@st.cache_data(show_spinner=False, max_entries=500)
def qr_png(url: str) -> bytes:
    buffer = BytesIO()
    qrcode.make(url).save(buffer, format="PNG")
    return buffer.getvalue()


@st.cache_data(show_spinner=False, max_entries=20)
def qr_zip(base_url: str, table_total: int) -> bytes:
    """Todos os QRs em um .zip (mesa-01.png, mesa-02.png...) para imprimir de uma vez."""
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        for table_number in range(1, table_total + 1):
            archive.writestr(f"mesa-{table_number:02d}.png", qr_png(table_service_url(base_url, table_number)))
    return buffer.getvalue()


def _current_app_url() -> str:
    try:
        return normalize_base_url(str(getattr(st.context, "url", "") or ""))
    except ValueError:
        return ""


def render_qr(table_total: int) -> None:
    with st.expander("QR Code de atendimento por mesa"):
        st.caption(
            "Cada QR abre a tela de Pedidos no modo rápido, com a mesa já escolhida. "
            "O atendente precisa estar logado. Use o endereço que o celular consegue acessar."
        )
        address = st.text_input("Endereço da aplicação", value=_current_app_url(),
                                placeholder="https://seu-app.streamlit.app", key="orders.qr.base_url")
        if not address.strip():
            return
        try:
            base_url = normalize_base_url(address)
        except ValueError as error:
            st.error(str(error))
            return
        st.download_button(
            f"Baixar os {table_total} QR Codes (.zip)", qr_zip(base_url, table_total),
            file_name="qrcodes-mesas.zip", mime="application/zip", key="orders.qr.download",
            icon=":material/download:",
        )
        for row_start in range(1, table_total + 1, COLUMNS):
            columns = st.columns(COLUMNS)
            for column, table_number in zip(columns, range(row_start, min(row_start + COLUMNS, table_total + 1))):
                column.image(qr_png(table_service_url(base_url, table_number)), width=140,
                             caption=f"Mesa {table_number:02d}")
        st.code(table_service_url(base_url, 1), language="text")
