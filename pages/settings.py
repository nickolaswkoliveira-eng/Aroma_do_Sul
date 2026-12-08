import csv
from datetime import datetime, time, timedelta
import io
import sqlite3

import streamlit as st
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from components.layout import flash, section_heading
from config import (
    APP_NAME, APP_TIMEZONE, AUTH_IDLE_TIMEOUT_HOURS, RETENCAO_AUTOMATICA, RETENCAO_CLIENTES_MESES,
    RETENCAO_LOGIN_DIAS, RETENCAO_SESSOES_DIAS, BACKUP_DIRECTORY, BACKUP_RETENTION_COUNT, DATABASE_URL,
    DEMO_DATABASE_URL, MODULO_DRE, MODULO_FINANCEIRO, MODULO_INTELIGENCIA,
    MODULO_CARDAPIO_QR, MODULO_NFE, MODULO_USUARIOS, MODULO_WHATSAPP, MODO_HOMOLOGACAO,
    MODO_DEMONSTRACAO,
)
from database.connection import demo_engine, engine
from models.entities import Audit, Category, DemoRecord, Order, Product, Station, User
from services.auth import verify_password
from services.manager_pin import has_manager_pin, set_manager_pin
from services.retention import last_run as last_retention_run
from services.privacy_notice import CONTACT_MAX_LENGTH, customer_notice, privacy_contact, set_privacy_contact
from services.stations import add_station, product_counts_by_station, rename_station, set_station_active
from services.tables import MAX_TABLE_COUNT, set_table_count, table_count
from services.data_reset import (
    RESET_CONFIRMATION_PHRASE, build_backup_download, clear_all_data, count_resettable_records,
)
from services.postgres_backup import BackupError
from services.demo_data import populate_demo_data
from services.database_backup import export_sqlite_backup, latest_automatic_backup
from services.database_health import database_health
from services.demo_environment import (
    delete_demo_data, export_demo_data, restore_demo_backup,
)
from utils.clock import local_now
from utils.errors import safe_error_message
from utils.formatting import date_time
from utils.session_state import persist_value


def _render_homologation(session) -> None:
    if st.session_state.get("current_role") != "ADMINISTRADOR":
        st.warning("Somente administradores podem alterar dados de demonstração.")
        return
    st.subheader("Homologação")
    st.warning(
        "Estas ações atuam exclusivamente no arquivo SQLite isolado de demonstração. "
        "Usuários, perfis, permissões e auditorias não marcadas como demo são preservados. "
        "A limpeza também registra sua própria operação na auditoria."
    )
    st.caption(
        "A limpeza remove somente registros com marca demo=True. "
        "Dados sem essa marca não são apagados."
    )
    has_demo_markers = session.scalar(
        select(DemoRecord.id).where(DemoRecord.demo.is_(True)).limit(1)
    )
    has_untagged_data = any((
        session.scalar(select(Category.id).limit(1)),
        session.scalar(select(Product.id).limit(1)),
        session.scalar(select(Order.id).limit(1)),
    ))
    if has_untagged_data and not has_demo_markers:
        st.warning(
            "Este banco contém registros sem marca demo=True, possivelmente criados "
            "por uma versão anterior. Eles serão preservados; revise e faça backup "
            "antes de tentar gerar um catálogo que possa ter códigos ou categorias repetidos."
        )
    if st.button("Popular Dados de Demonstração", type="primary", key="settings.populate_demo"):
        try:
            result = populate_demo_data(session)
            st.success(
                f"{result['days']} dias gerados: {result['orders']} pedidos, "
                f"{result['items']} itens, {result['cash_sessions']} turnos e "
                f"{result['stock_movements']} movimentações de estoque."
            )
        except (SQLAlchemyError, ValueError) as error:
            session.rollback()
            st.error(safe_error_message("Não foi possível gerar os dados de demonstração", error))

    with st.expander("Apagar Dados de Demonstração"):
        st.warning(
            'Será criado um backup automático antes da exclusão. '
            'Digite "CONFIRMAR" para prosseguir.'
        )
        delete_confirmation = st.text_input(
            'Digite "CONFIRMAR"',
            key="settings.demo_delete_confirmation",
        )
        if st.button(
            "Confirmar exclusão dos dados demo",
            disabled=delete_confirmation != "CONFIRMAR",
            key="settings.demo_delete",
        ):
            try:
                deleted_count, backup_path = delete_demo_data(
                    session,
                    st.session_state.get("acting_user", "SISTEMA_HOMOLOGACAO"),
                    "Dados de demonstração apagados",
                )
                st.success(
                    f"{deleted_count} registros demo apagados. "
                    f"Backup automático: {backup_path}"
                )
                st.session_state.pop("settings.demo_backup_download", None)
            except (SQLAlchemyError, OSError, ValueError, sqlite3.Error) as error:
                st.error(safe_error_message("Não foi possível apagar os dados demo", error))

    with st.expander("Reset Completo do Ambiente"):
        st.warning(
            'O reset remove todos os registros demo marcados, mas preserva usuários, '
            'perfis, permissões, dados sem marcação e auditorias não demo. '
            'A operação será registrada na auditoria. Digite "CONFIRMAR".'
        )
        reset_confirmation = st.text_input(
            'Digite "CONFIRMAR" para reset',
            key="settings.demo_reset_confirmation",
        )
        if st.button(
            "Confirmar reset do ambiente demo",
            disabled=reset_confirmation != "CONFIRMAR",
            key="settings.demo_reset",
        ):
            try:
                deleted_count, backup_path = delete_demo_data(
                    session,
                    st.session_state.get("acting_user", "SISTEMA_HOMOLOGACAO"),
                    "Reset completo do ambiente de demonstração",
                )
                st.success(
                    f"Reset concluído: {deleted_count} registros demo removidos. "
                    f"Backup automático: {backup_path}"
                )
                st.session_state.pop("settings.demo_backup_download", None)
            except (SQLAlchemyError, OSError, ValueError, sqlite3.Error) as error:
                st.error(safe_error_message("Não foi possível resetar o ambiente demo", error))

    st.markdown("#### Exportar Backup")
    if st.button("Preparar Backup para Download", key="settings.demo_export"):
        try:
            st.session_state["settings.demo_backup_download"] = export_demo_data(
                session,
                st.session_state.get("acting_user", "SISTEMA_HOMOLOGACAO"),
            )
            st.session_state["settings.demo_backup_filename"] = (
                f"cafeteria-demo-{local_now():%Y%m%d-%H%M%S}.sqlite3"
            )
        except (SQLAlchemyError, OSError, ValueError, sqlite3.Error) as error:
            st.error(safe_error_message("Não foi possível exportar o backup", error))
    backup_data = st.session_state.get("settings.demo_backup_download")
    if backup_data:
        st.download_button(
            "Baixar Backup",
            data=backup_data,
            file_name=st.session_state["settings.demo_backup_filename"],
            mime="application/vnd.sqlite3",
            key="settings.demo_download",
        )

    st.markdown("#### Importar Backup")
    uploaded_backup = st.file_uploader(
        "Selecione um backup SQLite exportado por este aplicativo",
        type=["sqlite3", "sqlite", "db"],
        max_upload_size=100,
        key="settings.demo_import_file",
    )
    import_confirmation = st.text_input(
        'Digite "CONFIRMAR" para substituir os dados demo pelo backup',
        key="settings.demo_import_confirmation",
    )
    if st.button(
        "Importar Backup",
        disabled=uploaded_backup is None or import_confirmation != "CONFIRMAR",
        key="settings.demo_import",
    ):
        try:
            backup_path = restore_demo_backup(
                session,
                uploaded_backup.getvalue(),
                st.session_state.get("acting_user", "SISTEMA_HOMOLOGACAO"),
            )
            st.success(
                f"Backup importado. Backup automático do estado anterior: {backup_path}"
            )
            st.session_state.pop("settings.demo_backup_download", None)
        except (SQLAlchemyError, OSError, ValueError, sqlite3.Error) as error:
            st.error(safe_error_message("Não foi possível importar o backup", error))


def _render_stations(session) -> None:
    st.subheader("Estações de preparo")
    with st.expander("Nomes e uso das estações (Cozinha, Café…)"):
        st.caption(
            "Cada item preparado sai de uma estação, e a tela Cozinha ganha um filtro por estação. "
            "Os nomes são livres: renomeie como preferir. Produto sem estação usa a primeira da lista."
        )
        stations = session.scalars(select(Station).order_by(Station.position, Station.id)).all()
        product_counts = product_counts_by_station(session)
        for station in stations:
            name_column, count_column, state_column = st.columns([3, 2, 2], vertical_alignment="center")
            new_name = name_column.text_input("Nome", value=station.name, key=f"settings.station.name.{station.id}",
                                              label_visibility="collapsed")
            count_column.caption(f"{product_counts.get(station.id, 0)} produto(s)")
            if new_name.strip() != station.name:
                if state_column.button("Salvar nome", key=f"settings.station.save.{station.id}"):
                    try:
                        rename_station(session, station, new_name)
                        flash("Estação renomeada.", "✏️")
                        st.rerun()
                    except ValueError as error:
                        st.error(str(error))
            else:
                active = state_column.toggle("Ativa", value=station.active, key=f"settings.station.active.{station.id}")
                if active != station.active:
                    try:
                        set_station_active(session, station, active)
                        st.rerun()
                    except ValueError as error:
                        st.error(str(error))
        new_station = st.text_input("Nova estação", key="settings.station.new", placeholder="Ex.: Chapa, Sobremesas")
        if st.button("Adicionar estação", key="settings.station.add"):
            try:
                add_station(session, new_station)
                flash("Estação criada.", "➕")
                st.rerun()
            except ValueError as error:
                st.error(str(error))


def _render_tables_setting(session) -> None:
    st.subheader("Mesas")
    with st.expander("Quantidade de mesas do salão"):
        current = table_count(session)
        st.caption("Define quantas mesas aparecem no Mapa de mesas (em Comandas) e nas listas de mesa dos pedidos.")
        wanted = st.number_input("Quantidade de mesas", min_value=1, max_value=MAX_TABLE_COUNT, value=current, step=1,
                                 key=f"settings.table_count.{current}")
        if int(wanted) != current and st.button("Salvar quantidade", key="settings.table_count.save"):
            try:
                set_table_count(session, int(wanted), st.session_state.get("acting_user", "SISTEMA_HOMOLOGACAO"))
                flash(f"Agora o salão tem {int(wanted)} mesas.", "🪑")
                st.rerun()
            except ValueError as error:
                st.error(str(error))


def _render_manager_pin(session) -> None:
    st.subheader("PIN de desconto")
    with st.expander("PIN do gerente para liberar descontos"):
        st.caption(
            "Todo desconto em comanda exige este PIN de 4 dígitos. Escolha um número que só o gerente conheça. "
            + ("Já existe um PIN definido; informar um novo substitui o atual." if has_manager_pin(session)
               else "Nenhum PIN definido ainda: descontos ficam bloqueados até você definir.")
        )
        user_id = st.session_state.get("user_id")
        user = session.get(User, user_id) if user_id else None
        nonce = st.session_state.get("settings.pin_nonce", 0)
        password = ""
        if user is not None:
            password = st.text_input("Sua senha", type="password", key=f"settings.pin_password_{nonce}")
        new_pin = st.text_input("Novo PIN (4 dígitos)", type="password", max_chars=4, key=f"settings.pin_new_{nonce}")
        if st.button("Salvar PIN", key="settings.pin_save"):
            if user is not None and not verify_password(password, user.password_hash):
                st.error("Senha incorreta.")
                return
            try:
                set_manager_pin(session, new_pin, st.session_state.get("acting_user", "SISTEMA_HOMOLOGACAO"))
            except ValueError as error:
                st.error(str(error))
                return
            st.session_state["settings.pin_nonce"] = nonce + 1
            flash("PIN do gerente salvo.", "🔐")  # st.toast se perdia no st.rerun()
            st.rerun()


def _render_privacy(session) -> None:
    st.subheader("Privacidade (LGPD)")
    contact = privacy_contact(session)
    if not contact:
        st.warning("Defina o canal de privacidade: é por ele que clientes e funcionários pedem acesso, correção "
                   "ou exclusão dos próprios dados (LGPD, art. 41).")
    with st.expander("Canal de contato e aviso para clientes", expanded=not contact):
        st.caption("E-mail, telefone ou WhatsApp da loja para assuntos de dados pessoais. Aparece no aviso de "
                   "privacidade da tela de login e no aviso para clientes.")
        wanted = st.text_input("Canal de privacidade", value=contact, max_chars=CONTACT_MAX_LENGTH,
                               placeholder="Ex.: privacidade@sualoja.com.br ou (11) 0000-0000",
                               key=f"settings.privacy_contact.{contact}")
        if wanted.strip() != contact and st.button("Salvar canal", key="settings.privacy_contact.save"):
            try:
                set_privacy_contact(session, wanted, st.session_state.get("acting_user", "SISTEMA_HOMOLOGACAO"))
            except ValueError as error:
                session.rollback()
                st.error(str(error))
            else:
                flash("Canal de privacidade salvo.", ":material/shield_person:")
                st.rerun()
        notice = customer_notice(APP_NAME, contact)
        st.markdown("**Aviso para clientes** · imprima e deixe visível no balcão ou no cardápio.")
        with st.container(border=True):
            st.markdown(notice)
        st.download_button("Baixar aviso para imprimir", notice.encode("utf-8"),
                           file_name="aviso-de-privacidade.md", mime="text/markdown",
                           icon=":material/download:", key="settings.privacy_notice_download")
    with st.expander("Retenção automática de dados"):
        previous = last_retention_run(session)
        st.markdown(
            f"- Sessões de login encerradas ou vencidas: apagadas após **{RETENCAO_SESSOES_DIAS} dias**\n"
            f"- Tentativas de login: apagadas após **{RETENCAO_LOGIN_DIAS} dias**\n"
            f"- Clientes sem pedido há mais de **{RETENCAO_CLIENTES_MESES} meses**: anonimizados "
            "(pedidos e valores continuam)\n"
            f"- Sessão sem uso por **{AUTH_IDLE_TIMEOUT_HOURS} h** é encerrada"
            + (" (desligado)" if AUTH_IDLE_TIMEOUT_HOURS == 0 else "")
        )
        st.caption("A rotina roda sozinha uma vez por dia. "
                   + (f"Última execução: {date_time(previous)}." if previous else "Ainda não executada.")
                   + ("" if RETENCAO_AUTOMATICA else " Rotina automática desligada (RETENCAO_AUTOMATICA=false)."))


def _render_data_reset(session) -> None:
    if st.session_state.get("current_role") != "ADMINISTRADOR":
        return
    st.subheader("Zona de perigo")
    with st.expander("Limpar todos os dados"):
        st.error(
            "Remove pedidos, comandas, caixa, financeiro, estoque, compras, produtos, adicionais, "
            "categorias, fichas técnicas, clientes e o histórico de auditoria. Usuários, perfis, "
            "permissões, estações, PIN do gerente e quantidade de mesas são mantidos. "
            "Esta ação não pode ser desfeita."
        )
        counts = count_resettable_records(session)
        st.caption(f"Registros que serão apagados: {sum(counts.values())}")
        st.markdown("**Antes de limpar: baixe um backup**")
        if st.button("Preparar backup completo", key="settings.data_reset_backup"):
            try:
                with st.spinner("Gerando backup..."):
                    st.session_state["settings.reset_backup"] = build_backup_download(
                        engine, DATABASE_URL, local_now(),
                    )
            except (BackupError, SQLAlchemyError, OSError, ValueError, sqlite3.Error) as error:
                st.session_state.pop("settings.reset_backup", None)
                st.error(safe_error_message("Não foi possível gerar o backup", error))
        prepared_backup = st.session_state.get("settings.reset_backup")
        if prepared_backup:
            data, file_name, mime = prepared_backup
            st.download_button("Baixar backup", data=data, file_name=file_name, mime=mime,
                               key="settings.reset_backup_download")
            st.caption("O arquivo contém todos os dados e os usuários (com senhas em hash). Guarde-o em local seguro.")
            if "portatil" in file_name:
                st.info("Backup portátil (SQLite): o pg_dump não está instalado neste servidor, então as tabelas foram copiadas diretamente.")
        user_id = st.session_state.get("user_id")
        user = session.get(User, user_id) if user_id else None
        password = ""
        if user is not None:
            password = st.text_input("Sua senha", type="password", key="settings.data_reset_password")
        phrase = st.text_input(
            f'Digite "{RESET_CONFIRMATION_PHRASE}" para confirmar',
            key="settings.data_reset_phrase",
        )
        if st.button(
            "Limpar todos os dados",
            type="primary",
            disabled=phrase != RESET_CONFIRMATION_PHRASE,
            key="settings.data_reset_submit",
        ):
            if user is not None and not verify_password(password, user.password_hash):
                st.error("Senha incorreta.")
                return
            try:
                removed = clear_all_data(session, st.session_state.get("acting_user", "SISTEMA_HOMOLOGACAO"))
            except (SQLAlchemyError, ValueError) as error:
                st.error(safe_error_message("Não foi possível limpar os dados", error))
                return
            st.session_state.cart = {}
            st.session_state.pop("settings.reset_backup", None)
            st.session_state.pop("orders.favorites", None)
            st.success(f"Limpeza concluída: {sum(removed.values())} registros removidos.")


AUDIT_ALL = "Todos"
AUDIT_EXPORT_LIMIT = 5000


def _render_audit_filters(session) -> list:
    """B5: filtro por responsável e período, para pedidos de acesso de funcionários e apuração de incidentes."""
    responsibles = [AUDIT_ALL, *session.scalars(select(Audit.responsible).distinct().order_by(Audit.responsible))]
    who_column, start_column, end_column = st.columns([2, 1, 1])
    who = who_column.selectbox("Responsável", responsibles, key="settings.audit.who")
    start = start_column.date_input("De", value=None, format="DD/MM/YYYY", key="settings.audit.start")
    end = end_column.date_input("Até", value=None, format="DD/MM/YYYY", key="settings.audit.end")
    conditions = []
    if who and who != AUDIT_ALL:
        conditions.append(Audit.responsible == who)
    if start:
        conditions.append(Audit.created_at >= datetime.combine(start, time.min))
    if end:
        conditions.append(Audit.created_at < datetime.combine(end + timedelta(days=1), time.min))
    signature = (who, start, end)
    if st.session_state.get("settings.audit.signature") != signature:   # filtro novo começa na página 1
        st.session_state["settings.audit.signature"] = signature
        st.session_state["settings.audit_page"] = 1
        persist_value("settings.audit_page", 1)
    return conditions


def _render_audit_export(session, conditions: list, total: int) -> None:
    rows = session.scalars(select(Audit).where(*conditions).order_by(Audit.created_at)
                           .limit(AUDIT_EXPORT_LIMIT)).all()
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";")
    writer.writerow(["Data e hora", "Responsável", "Ação", "Detalhes"])
    writer.writerows([date_time(row.created_at), row.responsible, row.action, row.details] for row in rows)
    st.download_button(f"Baixar registros filtrados (CSV, {min(total, AUDIT_EXPORT_LIMIT)})",
                       buffer.getvalue().encode("utf-8-sig"), file_name="auditoria-filtrada.csv",
                       mime="text/csv", icon=":material/download:", key="settings.audit.export")


def render(session) -> None:
    section_heading("Configurações", "Parâmetros gerais do ambiente")
    if st.session_state.get("current_role") not in {"ADMINISTRADOR", "GERENTE"}:
        st.error("Acesso restrito a administradores e gerentes.")
        return
    first, second = st.columns(2)
    with first:
        with st.container(border=True):
            st.subheader("Ambiente")
            st.write(f"**Modo de acesso:** {'Homologação' if MODO_HOMOLOGACAO else 'Produção'}")
            st.write(f"**Modo de dados:** {'Demonstração' if MODO_DEMONSTRACAO else 'Real'}")
            active_database = DEMO_DATABASE_URL if MODO_DEMONSTRACAO else DATABASE_URL
            database_label = (
                "SQLite" if active_database.startswith("sqlite")
                else "PostgreSQL" if active_database.startswith("postgresql") else "Banco externo"
            )
            st.write(f"**Banco:** {database_label}")
            st.write(f"**Fuso horário:** {APP_TIMEZONE}")
            st.write("**Usuário ativo:**", st.session_state.get("acting_user", "SISTEMA_HOMOLOGACAO"))
    with second:
        with st.container(border=True):
            st.subheader("Módulos")
            flags = {
                "Financeiro": MODULO_FINANCEIRO,
                "DRE": MODULO_DRE,
                "Inteligência": MODULO_INTELIGENCIA,
                "Usuários": MODULO_USUARIOS,
                "NFe": MODULO_NFE,
                "WhatsApp": MODULO_WHATSAPP,
                "Cardápio QR (base, em standby)": MODULO_CARDAPIO_QR,
            }
            for label, enabled in flags.items():
                st.write(f"{'Ativo' if enabled else 'Desativado'} · {label}")
    st.info("Os parâmetros de implantação são definidos em config.py e por variáveis de ambiente. Alterações operacionais são registradas no histórico de auditoria.")
    if not MODO_DEMONSTRACAO:
        st.subheader("Proteção do banco de dados")
        if engine.url.drivername.startswith("sqlite"):
            latest_backup = latest_automatic_backup(BACKUP_DIRECTORY)
            health = database_health(engine, BACKUP_DIRECTORY)
            st.write(f"**Pasta de backups:** `{BACKUP_DIRECTORY}`")
            st.write(f"**Conexão:** {'OK' if health['connected'] else 'Falha'}")
            st.write(f"**Integridade SQLite:** {health.get('integrity') or 'não verificada'}")
            if health.get("backup_age_minutes") is not None:
                st.write(f"**Backup atualizado há:** {health['backup_age_minutes']:.1f} min")
            st.write(
                "**Último backup automático:** "
                f"{latest_backup.name if latest_backup else 'Ainda não criado'}"
            )
            st.caption(
                "O SQLite recebe snapshots automáticos a cada 15 minutos de uso, "
                f"mantendo até {BACKUP_RETENTION_COUNT} cópias. O primeiro backup "
                "é criado após o banco já existir."
            )
            st.warning(
                "A pasta padrão fica neste computador. Ela não substitui uma cópia "
                "fora dele; configure BACKUP_DIRECTORY para armazenamento independente "
                "e teste a restauração periodicamente."
            )
            # M7: a cópia completa (com usuários) só sai para o Administrador; o Gerente vê só o status.
            is_admin = st.session_state.get("current_role") == "ADMINISTRADOR"
            if not is_admin:
                st.caption("Download do backup completo: apenas administradores.")
            elif st.button(
                "Preparar backup atual para download",
                key="settings.database_backup_export",
                help="Sessões de login e tentativas de acesso não entram no arquivo.",
            ):
                st.session_state.pop("settings.database_backup_download", None)
                try:
                    backup_data = export_sqlite_backup(engine)
                    session.add(Audit(
                        responsible=st.session_state.get(
                            "acting_user", "SISTEMA_HOMOLOGACAO",
                        ),
                        action="Backup do banco operacional exportado",
                        details="Cópia SQLite atual preparada para download.",
                        created_at=local_now(),
                    ))
                    session.commit()
                    st.session_state["settings.database_backup_download"] = (
                        backup_data
                    )
                    st.session_state["settings.database_backup_filename"] = (
                        f"cafeteria-backup-{local_now():%Y%m%d-%H%M%S}.sqlite3"
                    )
                except (OSError, ValueError, sqlite3.Error, SQLAlchemyError) as error:
                    session.rollback()
                    st.error(safe_error_message("Não foi possível preparar o backup", error))
            backup_data = st.session_state.get("settings.database_backup_download")
            if backup_data and is_admin:
                st.download_button(
                    "Baixar backup do banco operacional",
                    data=backup_data,
                    file_name=st.session_state["settings.database_backup_filename"],
                    mime="application/vnd.sqlite3",
                    key="settings.database_backup_download_button",
                )
        else:
            health = database_health(engine, BACKUP_DIRECTORY)
            st.write(f"**Conexão:** {'OK' if health['connected'] else 'Falha'}")
            if health.get("error"):
                st.error("Não foi possível consultar o banco. Código de referência para o suporte: "
                         f"{health['error']} (detalhes no log do servidor).")
            age = health.get("external_backup_age_hours")
            if age is None:
                st.error(
                    "Nenhum backup externo criptografado foi registrado ainda. "
                    "Configure e execute o backup diário descrito no README."
                )
            else:
                st.write(
                    f"**Último backup externo:** {health['external_backup_at']:%d/%m/%Y %H:%M} "
                    f"(há {age:.1f} h)"
                )
                if age > 26:
                    st.error("O backup externo está atrasado (mais de 26 horas). Verifique a automação.")
            st.caption(
                "Mantenha também os backups nativos do provedor do banco e teste a "
                "restauração periodicamente."
            )
    if MODO_DEMONSTRACAO:
        _render_homologation(session)
    _render_stations(session)
    _render_tables_setting(session)
    _render_manager_pin(session)
    _render_privacy(session)
    _render_data_reset(session)
    st.subheader("Auditoria recente")
    conditions = _render_audit_filters(session)
    page_size = 15
    total = session.scalar(select(func.count(Audit.id)).where(*conditions)) or 0
    page_count = max(1, (total + page_size - 1) // page_size)
    current_page = min(int(st.session_state.get("settings.audit_page", 1)), page_count)
    if current_page != st.session_state.get("settings.audit_page", 1):
        st.session_state["settings.audit_page"] = current_page
        persist_value("settings.audit_page", current_page)
    rows = session.scalars(select(Audit).where(*conditions).order_by(Audit.created_at.desc())
                           .offset((current_page - 1) * page_size).limit(page_size)).all()
    if rows and conditions:
        _render_audit_export(session, conditions, total)
    if rows:
        st.dataframe([{"Data e hora": date_time(row.created_at), "Responsável": row.responsible,
                       "Ação": row.action, "Detalhes": row.details} for row in rows],
                     width="stretch", hide_index=True)
        previous, page_label, next_button = st.columns([1, 2, 1])
        if previous.button("← Anterior", disabled=current_page <= 1, key="settings.audit.previous"):
            st.session_state["settings.audit_page"] = current_page - 1
            persist_value("settings.audit_page", current_page - 1)
            st.rerun()
        page_label.caption(f"Página {current_page} de {page_count}")
        if next_button.button("Próxima →", disabled=current_page >= page_count, key="settings.audit.next"):
            st.session_state["settings.audit_page"] = current_page + 1
            persist_value("settings.audit_page", current_page + 1)
            st.rerun()
    else:
        st.caption("Nenhuma ação registrada ainda.")
