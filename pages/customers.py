"""Clientes: atendimento aos direitos do titular (LGPD, art. 18) por Administrador e Gerente."""
import re

import streamlit as st
from sqlalchemy.orm import Session

from components.layout import confirm_action, flash, section_heading
from services.privacy import (
    CustomerSummary, anonymize_customer, export_customer_csv, find_customers, merge_customers, rename_customer,
)
from utils.formatting import date_time

ALLOWED_ROLES = {"ADMINISTRADOR", "GERENTE"}
RESULT_LIMIT = 30
EXPORT_KEY = "customers.export"          # (id do cliente, bytes): um arquivo por vez, só na memória da sessão


def _acting_user() -> str:
    return st.session_state.get("acting_user", "SISTEMA_HOMOLOGACAO")


def _plain(text: str) -> str:
    """Nome digitado no balcão é texto, não Markdown: escapa *, _, [, ] etc. antes de exibir."""
    return re.sub(r"([\\`*_{}\[\]()#+\-.!|<>~$])", r"\\\1", text)


def _details(customer: CustomerSummary) -> str:
    last = f" · último em {date_time(customer.last_order_at)}" if customer.last_order_at else ""
    return f"Cadastro #{customer.id} · {customer.order_count} pedido(s){last}"


def _label(customer: CustomerSummary) -> str:
    return f"{customer.name} ({_details(customer)})"


def _anonymize(session: Session, customer: CustomerSummary) -> None:
    cleaned = anonymize_customer(session, customer.id, _acting_user())
    if st.session_state.get(EXPORT_KEY, (None,))[0] == customer.id:
        st.session_state.pop(EXPORT_KEY, None)
    flash(f"Cliente #{customer.id} anonimizado. {cleaned} pedido(s) mantidos sem dados pessoais.",
          ":material/person_off:")


def _render_customer(session: Session, customer: CustomerSummary) -> None:
    with st.container(border=True):
        st.markdown(f"**{_plain(customer.name)}**" if not customer.anonymized else f"_{_plain(customer.name)}_")
        st.caption(_details(customer))
        if customer.anonymized:
            st.caption("Dados pessoais já removidos. Pedidos e valores continuam nos relatórios.")
            return
        fix_column, export_column, delete_column = st.columns(3)
        with fix_column.popover("Corrigir nome", icon=":material/edit:", use_container_width=True):
            new_name = st.text_input("Nome correto", value=customer.name, max_chars=120,
                                     key=f"customers.name.{customer.id}")
            if st.button("Salvar", key=f"customers.save.{customer.id}", type="primary"):
                try:
                    rename_customer(session, customer.id, new_name, _acting_user())
                except ValueError as error:
                    session.rollback()
                    st.error(str(error))
                else:
                    flash("Nome corrigido.")
                    st.rerun()
        prepared = st.session_state.get(EXPORT_KEY)
        if prepared and prepared[0] == customer.id:
            export_column.download_button(
                "Baixar dados (CSV)", prepared[1], file_name=f"cliente-{customer.id}-dados.csv", mime="text/csv",
                icon=":material/download:", key=f"customers.download.{customer.id}", width="stretch",
            )
        elif export_column.button("Exportar dados", icon=":material/description:",
                                  key=f"customers.export.{customer.id}", width="stretch"):
            try:
                st.session_state[EXPORT_KEY] = (customer.id, export_customer_csv(session, customer.id, _acting_user()))
            except ValueError as error:
                session.rollback()
                st.error(str(error))
            else:
                st.rerun()
        if delete_column.button("Anonimizar", icon=":material/person_off:", key=f"customers.anonymize.{customer.id}",
                                width="stretch"):
            confirm_action(
                f"customers.anonymize_dialog.{customer.id}", "Anonimizar cliente?",
                f"O nome de **{_plain(customer.name)}** vira \"Cliente anonimizado #{customer.id}\", e o telefone e as "
                f"observações de {customer.order_count} pedido(s) são apagados. Pedidos e valores continuam nos "
                "relatórios. Esta ação não pode ser desfeita. Cópias de backup antigas expiram pelo prazo de retenção.",
                lambda target=customer: _anonymize(session, target), confirm_label="Anonimizar",
            )


def _render_merge(session: Session, results: list[CustomerSummary]) -> None:
    candidates = {customer.id: customer for customer in results if not customer.anonymized}
    with st.expander("Unificar cadastros repetidos", icon=":material/merge:"):
        st.caption("Cada pedido com nome criava um cadastro novo. Se estes cadastros são **da mesma pessoa**, "
                   "una-os para que exportar ou anonimizar alcance todo o histórico dela. O app nunca une sozinho: "
                   "nomes iguais podem ser pessoas diferentes.")
        if len(candidates) < 2:
            st.caption("Busque um nome que retorne ao menos dois cadastros.")
            return
        chosen = st.multiselect("Cadastros da mesma pessoa", list(candidates),
                                format_func=lambda value: _label(candidates[value]), key="customers.merge.ids")
        if len(chosen) < 2:
            return
        keep_id = st.selectbox("Manter qual cadastro", chosen, format_func=lambda value: _label(candidates[value]),
                               key="customers.merge.keep")
        if st.button("Unificar", type="primary", key="customers.merge.submit"):
            duplicates = [value for value in chosen if value != keep_id]

            def _merge() -> None:
                removed = merge_customers(session, keep_id, duplicates, _acting_user())
                st.session_state.pop(EXPORT_KEY, None)
                st.session_state["customers.merge.reset"] = True
                flash(f"{removed} cadastro(s) unidos ao #{keep_id}.", ":material/merge:")

            confirm_action("customers.merge_dialog", "Unificar cadastros?",
                           f"Os pedidos de {len(duplicates)} cadastro(s) passam para o #{keep_id}, e esses "
                           "cadastros são removidos. Esta ação não pode ser desfeita.",
                           _merge, confirm_label="Unificar")


def render(session: Session) -> None:
    section_heading("Clientes", "Consulta, correção, exportação e anonimização de dados pessoais (LGPD)")
    if st.session_state.get("current_role") not in ALLOWED_ROLES:
        st.error("Acesso restrito a administradores e gerentes.")
        return
    if st.session_state.pop("customers.merge.reset", False):
        st.session_state.pop("customers.merge.ids", None)
        st.session_state.pop("customers.merge.keep", None)
    st.caption("Use esta tela quando um cliente pedir para ver, corrigir, receber ou apagar os próprios dados. "
               "Cada ação fica registrada na auditoria com o número do cadastro.")
    search_column, toggle_column = st.columns([3, 1], vertical_alignment="bottom")
    term = search_column.text_input("Buscar por nome", key="customers.search", placeholder="Ex.: Ana")
    include_anonymized = toggle_column.toggle("Mostrar anonimizados", key="customers.include_anonymized")
    results = find_customers(session, term, limit=RESULT_LIMIT, include_anonymized=include_anonymized)
    if not results:
        st.info("Nenhum cliente encontrado." if term.strip() else "Nenhum cliente cadastrado ainda.")
        return
    if not term.strip():
        st.caption(f"Mostrando os {len(results)} clientes com pedido mais recente. Busque pelo nome para filtrar.")
    _render_merge(session, results)
    for customer in results:
        _render_customer(session, customer)
