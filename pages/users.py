from sqlalchemy import select
from sqlalchemy.orm import Session
import streamlit as st

from components.layout import confirm_action, flash, section_heading
from models.entities import Role, User
from services.auth import (
    ADMIN_ROLE, FULL_NAME_MAX_LENGTH, create_user, offboard_user, rename_user, reset_user_password,
    update_user_access,
)
from utils.session_state import persistent_selectbox, persistent_text_input


def _acting_user() -> str:
    return st.session_state.get("acting_user", "SISTEMA_HOMOLOGACAO")


def _render_new_user(session: Session, roles_by_id: dict[int, Role]) -> None:
    username = persistent_text_input("Usuário", key="users.new.username")
    full_name = persistent_text_input("Nome completo", key="users.new.full_name")
    password = st.text_input("Senha inicial", type="password", key="users.new.password",
                             help="Senha temporária: a pessoa cria a própria senha no primeiro acesso.")
    default_role = next((role.id for role in roles_by_id.values() if role.name == "ATENDENTE"), next(iter(roles_by_id)))
    role_id = persistent_selectbox("Perfil", list(roles_by_id), key="users.new.role", default=default_role,
                                   format_func=lambda value: roles_by_id[value].name)
    if st.button("Criar usuário", type="primary", key="users.new.submit"):
        try:
            create_user(session, username, full_name, password, roles_by_id[role_id].name, _acting_user())
            flash("Usuário criado.")  # st.success sumia no st.rerun()
            st.rerun()
        except ValueError as error:  # antes: Exception, que mostrava erro interno do banco na tela
            st.error(str(error))


def _set_active(session: Session, user: User, active: bool) -> None:
    try:
        update_user_access(session, user, active=active, responsible=_acting_user(),
                           acting_user_id=st.session_state.get("user_id"))
    except ValueError:
        session.rollback()
        raise
    flash(f"{user.full_name} bloqueado e desconectado." if not active else f"{user.full_name} ativado.",
          ":material/block:" if not active else ":material/check_circle:")


def _offboard(session: Session, user: User) -> None:
    try:
        offboard_user(session, user, _acting_user(), acting_user_id=st.session_state.get("user_id"))
    except ValueError:
        session.rollback()
        raise
    flash(f"Desligamento de {user.full_name} registrado. Acesso bloqueado e sessões encerradas.",
          ":material/person_remove:")


def _render_account_tools(session: Session, user: User) -> None:
    rename_column, offboard_column = st.columns(2)
    with rename_column.popover("Corrigir nome", icon=":material/edit:", use_container_width=True):
        new_name = st.text_input("Nome completo", value=user.full_name, max_chars=FULL_NAME_MAX_LENGTH,
                                 key=f"users.{user.id}.full_name")
        if st.button("Salvar nome", key=f"users.{user.id}.rename", type="primary"):
            try:
                rename_user(session, user, new_name, _acting_user())
            except ValueError as error:
                session.rollback()
                st.error(str(error))
            else:
                flash("Nome corrigido.")
                st.rerun()
    if offboard_column.button("Registrar desligamento", icon=":material/person_remove:",
                              key=f"users.{user.id}.offboard", width="stretch"):
        confirm_action(
            f"users.offboard.{user.id}", "Registrar desligamento?",
            f"{user.full_name} ({user.username}) perde o acesso agora, em todos os aparelhos. O cadastro e o "
            "histórico de ações continuam guardados para conferência de caixa e auditoria. A data do desligamento "
            "fica registrada na auditoria.",
            lambda target=user: _offboard(session, target), confirm_label="Registrar desligamento",
        )


def _render_user(session: Session, user: User, roles_by_id: dict[int, Role]) -> None:
    with st.container(border=True):
        role_name = roles_by_id[user.role_id].name if user.role_id in roles_by_id else "Sem perfil"
        status = "Ativo" if user.active else "Bloqueado"
        if user.active and user.must_change_password:
            status += " · senha temporária (troca no próximo acesso)"
        st.write(f"**{user.full_name}** · {user.username} · {role_name} · {status}")
        _render_account_tools(session, user)
        first, second = st.columns(2)
        with first:
            user_role_id = persistent_selectbox("Alterar perfil", list(roles_by_id), key=f"users.{user.id}.role",
                                                default=user.role_id or next(iter(roles_by_id)),
                                                format_func=lambda value: roles_by_id[value].name)
        new_password = second.text_input("Resetar senha", type="password", key=f"password_{user.id}")
        save_column, status_column = st.columns(2)
        try:
            if save_column.button("Salvar perfil", key=f"save_role_{user.id}"):
                update_user_access(session, user, role_id=user_role_id, responsible=_acting_user(),
                                   acting_user_id=st.session_state.get("user_id"))
                flash("Perfil atualizado.")
                st.rerun()
            if status_column.button("Bloquear" if user.active else "Ativar", key=f"active_{user.id}"):
                if user.active:
                    confirm_action(
                        f"users.block.{user.id}", "Bloquear usuário?",
                        f"{user.full_name} ({user.username}) será desconectado agora de todos os aparelhos e não "
                        "conseguirá entrar até ser ativado de novo.",
                        lambda target=user: _set_active(session, target, False), confirm_label="Bloquear",
                    )
                else:
                    _set_active(session, user, True)
                    st.rerun()
            if new_password and st.button("Aplicar reset de senha", key=f"reset_{user.id}"):
                reset_user_password(session, user, new_password, _acting_user())
                flash("Senha temporária definida. As sessões desse usuário foram encerradas e ele vai criar uma "
                      "senha pessoal no próximo acesso.")
                st.rerun()
        except ValueError as error:
            session.rollback()
            st.error(str(error))


def render(session: Session) -> None:
    section_heading("Usuários", "Administração de acesso e perfis")
    if st.session_state.get("current_role") != ADMIN_ROLE:
        st.error("Apenas administradores podem gerenciar usuários.")
        return
    roles_by_id = {role.id: role for role in session.scalars(select(Role).order_by(Role.name))}
    if not roles_by_id:
        st.error("Nenhum perfil cadastrado. Reinicie o aplicativo para recriar os perfis padrão.")
        return
    _render_new_user(session, roles_by_id)
    for user in session.scalars(select(User).order_by(User.username)):
        _render_user(session, user, roles_by_id)
