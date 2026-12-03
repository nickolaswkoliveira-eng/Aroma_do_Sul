import streamlit as st
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from components.layout import configure_page, show_flash, top_navigation
from components.qr_code import render_qr
from config import (
    APP_NAME, MODULO_DRE, MODULO_FINANCEIRO, MODULO_INTELIGENCIA,
    MODULO_USUARIOS, MODO_DEMONSTRACAO, MODO_HOMOLOGACAO,
)
from database.connection import get_session, init_database
from models.entities import Role, User
from pages import cash, commands, dashboard, finance, intelligence, inventory, kitchen, orders, reports, settings, users
from services.auth import (
    authenticate, can_access, create_user, issue_user_session,
    restore_user_from_session_token,
    revoke_user_session, seed_access_control,
)
from utils.auth_cookie import clear_session_cookie, read_session_cookie, write_session_cookie
from utils.session_state import RESET_SESSION_ON_RERUN, initialize_app_state, persistent_text_input


MODULES = {
    "Pedidos": (orders.render, "orders", "🛒", "Registre pedidos, clientes e observações."),
    "Comandas": (commands.render, "orders", "🧾", "Acompanhe contas abertas e receba no caixa."),
    "Cozinha": (kitchen.render, "kitchen:view", "👨‍🍳", "Acompanhe preparo e andamento em tempo real."),
    "Estoque": (inventory.render, "inventory", "📦", "Produtos, insumos e fichas técnicas."),
    "Caixa": (cash.render, "cash", "💰", "Abertura, movimentos e fechamento do turno."),
    "Relatórios": (reports.render, "reports", "📊", "Vendas, produtos, DRE e fluxo de caixa."),
    "Central de Inteligência": (intelligence.render, "intelligence", "🧠", "Insights automáticos sobre a operação."),
    "Configurações": (settings.render, "settings", "⚙️", "Ambiente, módulos e preferências."),
}


def _login(session):
    login_slot = st.empty()
    with login_slot.container():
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
                        create_user(session, username, full_name, password, "ADMINISTRADOR")
                        st.success("Administrador criado. Faça login para continuar.")
                        st.rerun()
                    except Exception as error:
                        session.rollback()
                        st.error(f"Não foi possível criar a conta: {error}")
            return False
        username = persistent_text_input("Usuário", key="auth.username")
        password = st.text_input("Senha", type="password")
        if st.button("Entrar", type="primary", width="stretch", key="auth.login.submit"):
            try:
                user = authenticate(session, username, password)
                if user:
                    st.session_state.user_id = user.id
                    headers = getattr(st.context, "headers", None)
                    user_agent = ""
                    if headers is not None:
                        user_agent = headers.get("User-Agent", "") or headers.get("user-agent", "")
                    session_token = issue_user_session(session, user, user_agent)
                    st.session_state.auth_session_token = session_token
                    write_session_cookie(session_token)
                    login_slot.empty()
                    return True
                st.error("Usuário ou senha inválidos, ou usuário bloqueado.")
            except ValueError as error:
                st.error(str(error))
    return False


def _navigate(destination: str) -> None:
    st.session_state.active_page = destination
    if destination == "Início":
        st.query_params.clear()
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
    st.query_params.clear()


@st.cache_resource(ttl=60, show_spinner=False)
def _init_database_throttled() -> bool:
    # Evita refazer schema e verificação de backup a cada interação; o backup segue a cada 15 min.
    init_database()
    return True


def _is_supabase_pause_error(error: Exception) -> bool:
    # O pooler do Supabase (Supavisor) devolve "tenant/user not found" quando o
    # projeto do plano gratuito foi pausado por inatividade (comum após ~7 dias sem conexões).
    message = str(error).lower()
    return "pooler.supabase.com" in message and (
        "tenant or user not found" in message
        or "tenant/user" in message
        or "enotfound" in message
    )


def main() -> None:
    configure_page()
    initialize_app_state()
    try:
        _init_database_throttled()
        session = get_session()
        if not st.session_state.get("_acl_seeded"):
            seed_access_control(session)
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
        with st.expander("Detalhes técnicos"):
            st.code(str(error), language="text")
        return
    try:
        if MODO_DEMONSTRACAO:
            st.warning("AMBIENTE DE DEMONSTRAÇÃO · Os dados são isolados em banco separado.", icon="🧪")
        current_user = None
        if not MODO_HOMOLOGACAO:
            user_id = st.session_state.get("user_id")
            current_user = session.get(User, user_id) if user_id else None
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
            else:
                token = str(st.session_state.get("auth_session_token", "") or "")
                if token and st.session_state.get("_cookie_written_token") != token:
                    write_session_cookie(token)
                    st.session_state["_cookie_written_token"] = token
        if MODO_HOMOLOGACAO:
            st.session_state.current_role = "ADMINISTRADOR"
            st.session_state.acting_user = "SISTEMA_HOMOLOGACAO"
        else:
            role_name = session.get(Role, current_user.role_id).name
            st.session_state.current_role = role_name
            st.session_state.acting_user = current_user.full_name
        enabled_modules = dict(MODULES)
        if not MODULO_INTELIGENCIA:
            enabled_modules.pop("Central de Inteligência", None)
        if MODULO_FINANCEIRO:
            enabled_modules["Financeiro"] = (finance.render, "finance", "🧾", "Contas, compromissos e projeções financeiras.")
        if MODULO_USUARIOS and not MODO_HOMOLOGACAO:
            enabled_modules["Usuários"] = (users.render, "*", "👤", "Usuários, perfis e permissões.")
        if not MODULO_DRE:
            st.session_state.reports_hide_dre = True
        else:
            st.session_state.reports_hide_dre = False
        if not MODULO_INTELIGENCIA:
            st.session_state.reports_hide_intelligence = True
        else:
            st.session_state.reports_hide_intelligence = False
        quick_access_mode = st.query_params.get("acesso") == "atendimento"
        visible = {}
        for name, target in enabled_modules.items():
            permission = target[1]
            if MODO_HOMOLOGACAO or permission is None:
                visible[name] = target
            elif name in ("Pedidos", "Comandas") and (can_access(session, current_user, "orders") or can_access(session, current_user, "orders:create")):
                visible[name] = target
            elif name == "Comandas" and can_access(session, current_user, "cash"):
                visible[name] = target
            elif name == "Relatórios" and can_access(session, current_user, "reports"):
                visible[name] = target
            elif name == "Configurações" and current_user and can_access(session, current_user, "settings"):
                visible[name] = target
            elif can_access(session, current_user, permission):
                visible[name] = target

        if quick_access_mode:
            allowed = {"Pedidos", "Comandas", "Cozinha"}
            visible = {name: target for name, target in visible.items() if name in allowed}

        if "Relatórios" in visible:
            visible["Visão geral"] = (dashboard.render, "reports", "◷", "Indicadores gerenciais do negócio.")

        # Módulos operacionais ficam sempre visíveis na barra; o restante vai para "Mais".
        primary_items = [name for name in ("Pedidos", "Comandas", "Cozinha", "Caixa", "Estoque")
                         if name in visible]
        management_items = []
        if "Visão geral" in visible:
            management_items.append(("Visão geral", "Visão geral"))
        for name in ("Relatórios", "Financeiro"):
            if name in visible:
                management_items.append((name, name))
        intelligence_items = (
            [("Central de Inteligência", "Central de Inteligência")]
            if "Central de Inteligência" in visible else []
        )
        configuration_items = [
            (name, name) for name in ("Configurações", "Usuários") if name in visible
        ]
        groups = {
            "Gestão": management_items,
            "Inteligência": intelligence_items,
            "Configurações": configuration_items,
        }
        profile_name = "Homologação" if MODO_HOMOLOGACAO else current_user.full_name
        if st.session_state.active_page == "Início":
            requested_page = st.query_params.get("pagina")
            if requested_page in visible:
                st.session_state.active_page = requested_page
            elif requested_page:
                st.query_params.clear()
        selected = st.session_state.active_page
        if selected != "Início" and selected not in visible:
            st.session_state.active_page = "Início"
            st.query_params.clear()
            st.rerun()
        top_navigation(
            groups,
            profile_name,
            _navigate,
            None if MODO_HOMOLOGACAO else _logout,
            mobile_destinations=tuple(visible),
            primary=primary_items,
            active_page=selected,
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
        render_function, _, _, _ = visible[selected]
        if selected == "Comandas":
            commands.render(
                session,
                can_add=MODO_HOMOLOGACAO or (
                    current_user is not None
                    and can_access(session, current_user, "orders:create")
                ),
                can_close=MODO_HOMOLOGACAO or (
                    current_user is not None
                    and can_access(session, current_user, "cash")
                ),
            )
        elif selected == "Pedidos":
            if not quick_access_mode:
                render_qr()
            render_function(session)
        else:
            render_function(session)
    finally:
        session.close()


if __name__ == "__main__":
    st.navigation([st.Page(main, title=APP_NAME, default=True)], position="hidden").run()
