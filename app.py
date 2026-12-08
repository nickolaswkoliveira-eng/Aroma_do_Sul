import streamlit as st
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from components.layout import (
    configure_page, enter_veil, flash, login_hero, login_logo, login_theme, show_flash, top_navigation,
)
from components.qr_code import render_qr
from config import (
    APP_NAME, MODULO_DRE, MODULO_FINANCEIRO, MODULO_INTELIGENCIA,
    MODULO_USUARIOS, MODO_DEMONSTRACAO, MODO_HOMOLOGACAO, RETENCAO_AUTOMATICA,
)
from database.connection import get_session, init_database
from models.entities import Role, User
from pages import commands, dashboard
from pages.registry import enabled_modules, navigation_layout, visible_modules
from services.privacy_notice import privacy_contact, staff_notice
from services.stations import ensure_default_stations
from services.tables import table_count
from services.auth import (
    authenticate, change_own_password, create_user, issue_user_session, permission_checker,
    restore_user_from_session_token,
    revoke_user_session, seed_access_control, validate_user_session,
)
from services.retention import run_retention_if_due
from utils.errors import failure_reference, safe_error_message
from utils.auth_cookie import clear_session_cookie, read_session_cookie, write_session_cookie
from utils.theme import THEME_CHANGED_KEY, app_is_dark, force_dark, reset_query_params, sync_browser_theme
from utils.session_state import RESET_SESSION_ON_RERUN, initialize_app_state, persistent_text_input, persistent_value


def _login_form(session, login_slot):
    login_logo()
    st.title(f"Acesso ao {APP_NAME}")
    users_count = session.scalar(select(User.id).limit(1))
    if not users_count:
        st.subheader("Configuração inicial")
        st.caption("Crie a conta de administrador para iniciar o ambiente de produção.")
        username = persistent_text_input("Usuário", key="auth.first_admin.username")
        full_name = persistent_text_input("Nome completo", key="auth.first_admin.full_name")
        password = st.text_input("Senha", type="password")
        confirmation = st.text_input("Confirmar senha", type="password")
        if st.button("Criar administrador", type="primary", key="auth.first_admin.submit"):
            if not username or not full_name or len(password) < 12:
                st.error("Preencha usuário e nome; a senha precisa ter ao menos 12 caracteres.")
            elif password != confirmation:
                st.error("As senhas não conferem.")
            else:
                try:
                    create_user(session, username, full_name, password, "ADMINISTRADOR", temporary_password=False)
                    st.success("Administrador criado. Faça login para continuar.")
                    st.rerun()
                except Exception as error:
                    session.rollback()
                    st.error(safe_error_message("Não foi possível criar a conta", error))
        return False
    username = persistent_text_input("Usuário", key="auth.username")
    password = st.text_input("Senha", type="password")
    if st.button("Entrar", type="primary", width="stretch", key="auth.login.submit"):
        try:
            user = authenticate(session, username, password, getattr(st.context, "ip_address", None))
            if user:
                st.session_state.user_id = user.id
                headers = getattr(st.context, "headers", None)
                user_agent = ""
                if headers is not None:
                    user_agent = headers.get("User-Agent", "") or headers.get("user-agent", "")
                session_token = issue_user_session(session, user, user_agent)
                st.session_state.auth_session_token = session_token
                # O cookie é gravado em main(), fora deste bloco: login_slot.empty() o apagaria antes de rodar.
                login_slot.empty()
                return True
            st.error("Usuário ou senha inválidos, ou usuário bloqueado.")
        except ValueError as error:
            st.error(str(error))
    return False


def _login(session):
    login_slot = st.empty()
    with login_slot.container():
        login_theme()
        if st.session_state.pop(SESSION_ENDED_KEY, False):
            st.toast("Sua sessão foi encerrada por inatividade ou por mudança de acesso. Entre novamente.",
                     icon=":material/lock_clock:")
        hero_column, form_column = st.columns([1, 1], gap="large", vertical_alignment="center")
        with hero_column:
            login_hero()
        with form_column:
            with st.container(key="login_card"):
                logged_in = _login_form(session, login_slot)
                if not logged_in:
                    _privacy_link(session)
                return logged_in
    return False


@st.dialog("Aviso de privacidade", width="large")
def _privacy_dialog(text: str) -> None:
    st.markdown(text)


def _privacy_link(session) -> None:
    """LGPD art. 9º: quem usa o sistema é informado do que é registrado antes de entrar."""
    if st.button("Aviso de privacidade", icon=":material/shield_person:", type="tertiary", key="auth.privacy"):
        _privacy_dialog(staff_notice(APP_NAME, privacy_contact(session)))


def _navigate(destination: str) -> None:
    st.session_state.active_page = destination
    if destination == "Início":
        reset_query_params()
    else:
        st.query_params["pagina"] = destination


def _logout() -> None:
    session_token = str(st.session_state.get("auth_session_token", "")).strip()
    if not session_token:
        session_token = read_session_cookie()
    if session_token:
        with get_session() as logout_session:
            revoke_user_session(logout_session, session_token)
    clear_session_cookie()
    st.session_state.pop("user_id", None)
    st.session_state.pop("auth_session_token", None)
    st.session_state[RESET_SESSION_ON_RERUN] = True
    reset_query_params()


@st.cache_resource(ttl=60, show_spinner=False)
def _init_database_throttled() -> bool:
    # Evita refazer schema e verificação de backup a cada interação; o backup segue a cada 15 min.
    init_database()
    return True


@st.cache_resource(ttl=3600, show_spinner=False)
def _apply_retention_hourly() -> bool:
    """LGPD (M1): confere de hora em hora se a retenção diária já rodou; nunca derruba o app."""
    if not RETENCAO_AUTOMATICA:
        return False
    try:
        with get_session() as retention_session:
            run_retention_if_due(retention_session)
    except Exception as error:
        failure_reference("Falha na rotina de retenção de dados", error)
    return True


SESSION_ENDED_KEY = "auth.session_ended"


def _force_password_change(session, user) -> None:
    """Senha temporária (cadastro ou reset feito por outra pessoa): troca obrigatória antes de usar o app."""
    with st.container(border=True):
        st.subheader("Crie uma senha pessoal")
        st.caption("Sua senha atual foi definida por outra pessoa. Para continuar, escolha uma senha só sua "
                   "(mínimo de 12 caracteres).")
        _password_form(session, user, "auth.forced")


def _password_form(session, user, prefix: str) -> None:
    current = st.text_input("Senha atual", type="password", key=f"{prefix}.current")
    new = st.text_input("Nova senha", type="password", key=f"{prefix}.new")
    confirmation = st.text_input("Confirmar nova senha", type="password", key=f"{prefix}.confirm")
    if st.button("Salvar nova senha", type="primary", key=f"{prefix}.submit"):
        if new != confirmation:
            st.error("A confirmação não confere com a nova senha.")
            return
        try:
            change_own_password(session, user, current, new, str(st.session_state.get("auth_session_token", "")))
        except ValueError as error:
            session.rollback()
            st.error(str(error))
            return
        for field in ("current", "new", "confirm"):
            st.session_state.pop(f"{prefix}.{field}", None)
        flash("Senha alterada. Os outros aparelhos conectados com o seu usuário foram desconectados.",
              ":material/lock_reset:")
        st.rerun()


@st.dialog("Trocar minha senha")
def _change_password_dialog() -> None:
    with get_session() as dialog_session:
        user = dialog_session.get(User, st.session_state.get("user_id"))
        if user is None:
            st.error("Sessão encerrada. Entre novamente.")
            return
        _password_form(dialog_session, user, "auth.change")


def _is_supabase_pause_error(error: Exception) -> bool:
    # O pooler do Supabase (Supavisor) devolve "tenant/user not found" quando o
    # projeto do plano gratuito foi pausado por inatividade (comum após ~7 dias sem conexões).
    message = str(error).lower()
    return "pooler.supabase.com" in message and (
        "tenant or user not found" in message
        or "tenant/user" in message
        or "enotfound" in message
    )


def _kitchen_stays_dark() -> bool:
    # Com o app no claro, a cozinha continua escura até alguém desligar a opção na própria tela.
    page = st.session_state.get("active_page", "Início")
    if page == "Início":
        page = st.query_params.get("pagina", page)
    return page == "Cozinha" and not app_is_dark() and persistent_value("kitchen.dark", True)


def main() -> None:
    force_dark(_kitchen_stays_dark())
    configure_page()
    sync_browser_theme()
    initialize_app_state()
    try:
        _init_database_throttled()
        _apply_retention_hourly()
        session = get_session()
        if not st.session_state.get("_acl_seeded"):
            seed_access_control(session)
            ensure_default_stations(session)
            st.session_state["_acl_seeded"] = True
    except (SQLAlchemyError, OSError, ValueError) as error:
        if _is_supabase_pause_error(error):
            st.error("O projeto Supabase parece estar pausado por inatividade.")
            st.markdown(
                "Projetos no plano gratuito do Supabase pausam automaticamente após alguns "
                "dias sem nenhuma conexão. Para reativar:\n\n"
                "1. Acesse o [painel do Supabase](https://supabase.com/dashboard) e abra o projeto.\n"
                "2. Clique em **Restore project** e aguarde 1–2 minutos.\n"
                "3. Recarregue esta página.\n\n"
                "Para evitar que isso se repita, configure um \"ping\" periódico no banco "
                "(por exemplo, publicando este repositório no GitHub e cadastrando os segredos "
                "`DATABASE_URL`, `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY` e "
                "`BACKUP_ENCRYPTION_KEY` para que o workflow agendado "
                "`.github/workflows/backup.yml` rode diariamente, ou use um monitor de uptime "
                "externo apontando para esta URL)."
            )
        else:
            st.error("Banco de dados indisponível ou protegido contra uma configuração insegura.")
            st.caption("As operações foram interrompidas para evitar perda ou gravação duplicada.")
        # O texto do erro pode trazer host, usuário do banco e SQL; esta tela aparece antes do login.
        reference = failure_reference("Falha ao abrir o banco", error)
        st.caption(f"Código de referência para o suporte: {reference} (detalhes no log do servidor).")
        return
    try:
        if MODO_DEMONSTRACAO:
            st.warning("AMBIENTE DE DEMONSTRAÇÃO · Os dados são isolados em banco separado.", icon=":material/science:")
        current_user = None
        if not MODO_HOMOLOGACAO:
            user_id = st.session_state.get("user_id")
            current_user = session.get(User, user_id) if user_id else None
            # M5: quem já está na tela também perde o acesso se a sessão foi revogada, venceu ou ficou ociosa.
            if current_user is not None and not validate_user_session(
                    session, str(st.session_state.get("auth_session_token", "") or "")):
                current_user = None
                st.session_state[SESSION_ENDED_KEY] = True
            if current_user is None:
                cookie_token = read_session_cookie()
                if cookie_token:
                    restored = restore_user_from_session_token(session, cookie_token)
                    if restored is not None:
                        st.session_state.user_id = restored.id
                        st.session_state.auth_session_token = cookie_token
                        current_user = restored
                        write_session_cookie(cookie_token)
                    else:
                        clear_session_cookie()
            if current_user is None or not current_user.active:
                st.session_state.pop("user_id", None)
                st.session_state.pop("auth_session_token", None)
                clear_session_cookie()
                if not _login(session):
                    return
                user_id = st.session_state.get("user_id")
                current_user = session.get(User, user_id) if user_id else None
                if current_user is None or not current_user.active:
                    return
                token = str(st.session_state.get("auth_session_token", "") or "")
                write_session_cookie(token)
                st.session_state["_cookie_written_token"] = token
                enter_veil()
            else:
                token = str(st.session_state.get("auth_session_token", "") or "")
                theme_changed = st.session_state.pop(THEME_CHANGED_KEY, False)  # a página vai recarregar
                if token and (theme_changed or st.session_state.get("_cookie_written_token") != token):
                    write_session_cookie(token)
                    st.session_state["_cookie_written_token"] = token
            if current_user.must_change_password:
                _force_password_change(session, current_user)
                if st.button("Sair", key="auth.forced.logout"):
                    _logout()
                    st.rerun()
                return
        if MODO_HOMOLOGACAO:
            st.session_state.current_role = "ADMINISTRADOR"
            st.session_state.acting_user = "SISTEMA_HOMOLOGACAO"
        else:
            role_name = session.get(Role, current_user.role_id).name
            st.session_state.current_role = role_name
            st.session_state.acting_user = current_user.full_name
        modules = enabled_modules(
            intelligence_on=MODULO_INTELIGENCIA,
            finance_on=MODULO_FINANCEIRO,
            users_on=MODULO_USUARIOS and not MODO_HOMOLOGACAO,
        )
        st.session_state.reports_hide_dre = not MODULO_DRE
        st.session_state.reports_hide_intelligence = not MODULO_INTELIGENCIA
        quick_access_mode = st.query_params.get("acesso") == "atendimento"
        # Uma consulta por rerun para todas as permissões (antes: 3 consultas por item do menu).
        allowed = (lambda _permission: True) if MODO_HOMOLOGACAO else permission_checker(session, current_user)
        visible = visible_modules(
            modules,
            allowed,
            unrestricted=MODO_HOMOLOGACAO,
            quick_access=quick_access_mode,
        )
        # Módulos operacionais ficam sempre visíveis na barra; o restante vai para "Mais".
        primary_items, groups = navigation_layout(visible)
        st.session_state["_visible_pages"] = list(visible)  # as páginas permitem atalhos só para o que o perfil acessa
        st.session_state["can_cancel_orders"] = allowed("orders:update") and not quick_access_mode
        profile_name = "Homologação" if MODO_HOMOLOGACAO else current_user.full_name
        if st.session_state.active_page == "Início":
            requested_page = st.query_params.get("pagina")
            if requested_page in visible:
                st.session_state.active_page = requested_page
            elif requested_page:
                reset_query_params()
        selected = st.session_state.active_page
        if selected != "Início" and selected not in visible:
            st.session_state.active_page = "Início"
            reset_query_params()
            st.rerun()
        top_navigation(
            groups,
            profile_name,
            _navigate,
            None if MODO_HOMOLOGACAO else _logout,
            mobile_destinations=tuple(visible),
            primary=primary_items,
            active_page=selected,
            on_change_password=None if MODO_HOMOLOGACAO else _change_password_dialog,
        )
        show_flash()
        if selected == "Início":
            dashboard.render_operational_home(
                session,
                profile_name if MODO_HOMOLOGACAO else current_user.full_name,
                list(visible),
                _navigate,
            )
            if st.session_state.active_page != selected:
                st.rerun()
            return
        render_function = visible[selected].render
        if selected == "Comandas":
            commands.render(
                session,
                can_add=allowed("orders:create"),
                can_close=allowed("cash"),
            )
        elif selected == "Pedidos":
            if not quick_access_mode:
                render_qr(table_count(session))
            render_function(session)
        else:
            render_function(session)
    finally:
        session.close()


if __name__ == "__main__":
    st.navigation([st.Page(main, title=APP_NAME, default=True)], position="hidden").run()
