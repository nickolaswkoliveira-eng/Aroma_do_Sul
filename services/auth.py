from collections.abc import Callable
from datetime import timedelta
import hashlib
import secrets

from passlib.hash import pbkdf2_sha256
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from config import AUTH_IDLE_TIMEOUT_HOURS, AUTH_SESSION_TTL_DAYS
from models.entities import AppSetting, Audit, LoginAudit, Permission, Role, RolePermission, User, UserSession
from utils.clock import local_now


ROLE_PERMISSIONS = {
    "ADMINISTRADOR": ["*"],
    "GERENTE": [
        "orders",
        "orders:create",
        "orders:update",
        "orders:status",
        "kitchen:view",
        "inventory",
        "cash",
        "reports",
        "basic_reports",
        "finance",
        "intelligence",
        "settings",
        "customers",
    ],
    "CAIXA": ["orders", "orders:create", "orders:update", "cash", "reports", "basic_reports"],
    "ATENDENTE": ["orders", "orders:create", "orders:update", "kitchen:view"],
    "COZINHA": ["kitchen:view", "orders:status"],
}
MAX_ACTIVE_SESSIONS_PER_USER = 4
ACTIVITY_TOUCH_MINUTES = 5            # grava "última atividade" no máximo a cada 5 min (não a cada clique)
FULL_NAME_MAX_LENGTH = 120
MAX_LOGIN_FAILURES = 5                 # por usuário e origem
MAX_LOGIN_FAILURES_ANY_ORIGIN = 20     # por usuário, somando todas as origens
ORIGIN_SALT_SETTING = "login_origem_sal"
LOGIN_LOCK_MINUTES = 15
USERNAME_MAX_LENGTH = 80  # usuarios.username, auditoria_login.username e auditoria.responsible
ADMIN_ROLE = "ADMINISTRADOR"
PASSWORD_MIN_LENGTH = 12
# PBKDF2-SHA256 com 600 mil iterações (recomendação OWASP). O padrão da biblioteca era 29 mil: hashes antigos
# continuam válidos e são refeitos com o custo novo no próximo login bem-sucedido (authenticate).
PBKDF2_ROUNDS = 600_000
_password_hasher = pbkdf2_sha256.using(rounds=PBKDF2_ROUNDS)
# Hash de uma senha aleatória: usuário inexistente custa o mesmo tempo que senha errada (sem enumeração por tempo).
_DUMMY_PASSWORD_HASH = _password_hasher.hash(secrets.token_urlsafe(16))


def seed_access_control(session: Session) -> None:
    """Sincroniza perfis e permissões com ROLE_PERMISSIONS (o código é a fonte da verdade).

    Também revoga vínculos que saíram do código: antes eles ficavam valendo para sempre no banco.
    Poucas consultas no total, em vez de uma por perfil, permissão e vínculo.
    """
    roles = {role.name: role for role in session.scalars(select(Role).where(Role.name.in_(ROLE_PERMISSIONS)))}
    for role_name in ROLE_PERMISSIONS.keys() - roles.keys():
        roles[role_name] = Role(name=role_name, description=f"Perfil {role_name.lower()}")
        session.add(roles[role_name])
    wanted_keys = {key for keys in ROLE_PERMISSIONS.values() for key in keys if key != "*"}
    permissions = {p.key: p for p in session.scalars(select(Permission).where(Permission.key.in_(wanted_keys)))}
    for key in sorted(wanted_keys - permissions.keys()):
        permissions[key] = Permission(key=key, description=key.replace(":", " ").replace("_", " ").title())
        session.add(permissions[key])
    session.flush()

    wanted_pairs = {(roles[role_name].id, permissions[key].id)
                    for role_name, keys in ROLE_PERMISSIONS.items() if role_name != ADMIN_ROLE for key in keys}
    managed_role_ids = [roles[name].id for name in ROLE_PERMISSIONS if name != ADMIN_ROLE]
    existing = session.execute(select(RolePermission.id, RolePermission.role_id, RolePermission.permission_id)
                               .where(RolePermission.role_id.in_(managed_role_ids))).all()
    existing_pairs = {(role_id, permission_id) for _, role_id, permission_id in existing}
    stale_ids = [row_id for row_id, role_id, permission_id in existing if (role_id, permission_id) not in wanted_pairs]
    if stale_ids:
        session.execute(delete(RolePermission).where(RolePermission.id.in_(stale_ids)))
    session.add_all(RolePermission(role_id=role_id, permission_id=permission_id)
                    for role_id, permission_id in wanted_pairs - existing_pairs)
    session.commit()


def hash_password(password: str) -> str:
    return _password_hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """Aceita hashes de qualquer custo: o número de iterações vem gravado no próprio hash."""
    try:
        return pbkdf2_sha256.verify(password, password_hash)
    except (ValueError, TypeError):
        return False


def password_needs_rehash(password_hash: str) -> bool:
    try:
        return _password_hasher.needs_update(password_hash)
    except (ValueError, TypeError):
        return False


def user_permissions(session: Session, user: User) -> frozenset[str]:
    """Todas as permissões do usuário em UMA consulta. ADMINISTRADOR recebe {"*"}."""
    if not user.role_id:
        return frozenset()
    rows = session.execute(
        select(Role.name, Permission.key)
        .select_from(Role)
        .outerjoin(RolePermission, RolePermission.role_id == Role.id)
        .outerjoin(Permission, Permission.id == RolePermission.permission_id)
        .where(Role.id == user.role_id)
    ).all()
    if not rows:
        return frozenset()
    if rows[0][0] == ADMIN_ROLE:
        return frozenset({"*"})
    return frozenset(key for _, key in rows if key is not None)


def permission_checker(session: Session, user: User) -> Callable[[str], bool]:
    """Para checar várias permissões seguidas (menu): carrega uma vez, responde em memória."""
    granted = user_permissions(session, user)
    return lambda permission: "*" in granted or permission in granted


def can_access(session: Session, user: User, permission: str) -> bool:
    return permission_checker(session, user)(permission)


def _unknown_username_marker(username: str) -> str:
    """B1: o texto digitado num usuário que não existe não é gravado (às vezes é a própria senha).

    Fica só uma impressão curta, suficiente para contar tentativas repetidas do mesmo texto no bloqueio.
    """
    return "?" + hashlib.sha256(username.encode("utf-8")).hexdigest()[:16]


def _origin_salt(session: Session) -> str:
    setting = session.get(AppSetting, ORIGIN_SALT_SETTING)
    if setting is None or not setting.value:
        setting = AppSetting(key=ORIGIN_SALT_SETTING, value=secrets.token_hex(16))
        session.add(setting)
        session.flush()
    return setting.value


def login_origin(session: Session, ip_address: str | None) -> str:
    """B2: origem do acesso como impressão com sal (o IP em si, dado pessoal, nunca é gravado)."""
    if not ip_address:
        return ""
    digest = hashlib.sha256(f"{_origin_salt(session)}|{ip_address}".encode("utf-8")).hexdigest()
    return digest[:16]


def authenticate(session: Session, username: str, password: str, ip_address: str | None = None) -> User | None:
    username = (username or "").strip()[:USERNAME_MAX_LENGTH]
    account = session.scalar(select(User).where(User.username == username)) if username else None
    recorded_name = username if account is not None else _unknown_username_marker(username)
    origin = login_origin(session, ip_address)
    cutoff = local_now() - timedelta(minutes=LOGIN_LOCK_MINUTES)
    recent_failures = (select(func.count(LoginAudit.id))
                       .where(LoginAudit.username == recorded_name, LoginAudit.success.is_(False),
                              LoginAudit.created_at >= cutoff))
    # B2: o bloqueio normal vale por usuário E origem, para que alguém de fora não trave a conta de quem está no
    # caixa errando senhas de propósito. Um teto maior por usuário, de qualquer origem, segura ataque distribuído.
    from_this_origin = session.scalar(recent_failures.where(LoginAudit.origin == origin)) or 0
    from_anywhere = session.scalar(recent_failures) or 0
    if from_this_origin >= MAX_LOGIN_FAILURES or from_anywhere >= MAX_LOGIN_FAILURES_ANY_ORIGIN:
        raise ValueError(f"Muitas tentativas inválidas. Aguarde {LOGIN_LOCK_MINUTES} minutos antes de tentar novamente.")

    user = account if account is not None and account.active else None
    # Sempre roda o PBKDF2, exista o usuário ou não: o tempo de resposta não revela quem está cadastrado.
    password_ok = verify_password(password or "", user.password_hash if user else _DUMMY_PASSWORD_HASH)
    success = user is not None and password_ok
    if success and password_needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)    # só aqui a senha em texto existe: migra o hash sem atrito
    session.add(LoginAudit(username=recorded_name, success=success, origin=origin))
    session.add(Audit(responsible=username if account is not None else "DESCONHECIDO",
                      action="Login realizado" if success else "Tentativa de login inválida"))
    session.commit()
    return user if success else None


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def issue_user_session(session: Session, user: User, user_agent: str = "") -> str:
    token = secrets.token_urlsafe(48)
    now = local_now()
    token_hash = _token_hash(token)
    session.add(UserSession(
        user_id=user.id,
        token_hash=token_hash,
        user_agent=user_agent[:200],
        created_at=now,
        last_seen_at=now,
        expires_at=now + timedelta(days=AUTH_SESSION_TTL_DAYS),
    ))
    # O app usa autoflush=False: sem este flush a sessão nova não aparece na consulta abaixo
    # e o usuário fica com MAX + 1 sessões ativas.
    session.flush()
    active_sessions = session.scalars(
        select(UserSession)
        .where(
            UserSession.user_id == user.id,
            UserSession.revoked_at.is_(None),
            UserSession.expires_at >= now,
        )
        .order_by(UserSession.created_at.desc())
    ).all()
    for stale in active_sessions[MAX_ACTIVE_SESSIONS_PER_USER:]:
        stale.revoked_at = now
    session.commit()
    return token


def restore_user_from_session_token(session: Session, token: str) -> User | None:
    token = token.strip()
    if not token:
        return None
    now = local_now()
    session_row = session.scalar(
        select(UserSession).where(UserSession.token_hash == _token_hash(token))
    )
    if session_row is None or session_row.revoked_at is not None or session_row.expires_at < now:
        return None
    if _is_idle(session_row, now):
        session_row.revoked_at = now
        session.commit()
        return None
    user = session.get(User, session_row.user_id)
    if user is None or not user.active:
        session_row.revoked_at = now
        session.commit()
        return None
    session_row.last_seen_at = now
    session_row.expires_at = now + timedelta(days=AUTH_SESSION_TTL_DAYS)
    session.commit()
    return user


def _is_idle(session_row: UserSession, now) -> bool:
    if AUTH_IDLE_TIMEOUT_HOURS <= 0 or session_row.last_seen_at is None:
        return False
    return now - session_row.last_seen_at > timedelta(hours=AUTH_IDLE_TIMEOUT_HOURS)


def validate_user_session(session: Session, token: str) -> bool:
    """Confere, a cada interação, se a sessão de quem já está na tela continua valendo (M5).

    Antes só a restauração pelo cookie checava: quem estava com a aba aberta seguia logado mesmo depois de
    bloqueado, de ter a senha trocada ou de horas sem uso. A atividade é gravada no máximo a cada 5 minutos.
    """
    token = (token or "").strip()
    if not token:
        return False
    now = local_now()
    session_row = session.scalar(select(UserSession).where(UserSession.token_hash == _token_hash(token)))
    if session_row is None or session_row.revoked_at is not None or session_row.expires_at < now:
        return False
    if _is_idle(session_row, now):
        session_row.revoked_at = now
        session.commit()
        return False
    if now - session_row.last_seen_at > timedelta(minutes=ACTIVITY_TOUCH_MINUTES):
        session_row.last_seen_at = now
        session_row.expires_at = now + timedelta(days=AUTH_SESSION_TTL_DAYS)
        session.commit()
    return True


def revoke_user_session(session: Session, token: str) -> None:
    token = token.strip()
    if not token:
        return
    session_row = session.scalar(
        select(UserSession).where(UserSession.token_hash == _token_hash(token))
    )
    if session_row is None or session_row.revoked_at is not None:
        return
    session_row.revoked_at = local_now()
    session.commit()


def _revoke_all_sessions(session: Session, user_id: int) -> None:
    session.execute(update(UserSession).where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None))
                    .values(revoked_at=local_now()).execution_options(synchronize_session=False))


def reset_user_password(session: Session, user: User, new_password: str, responsible: str) -> None:
    """Troca a senha e derruba as sessões abertas: se a senha vazou, quem já entrou sai junto."""
    if len((new_password or "").strip()) < PASSWORD_MIN_LENGTH:
        raise ValueError(f"A nova senha precisa ter ao menos {PASSWORD_MIN_LENGTH} caracteres.")
    user.password_hash = hash_password(new_password)
    user.must_change_password = True      # senha definida por outra pessoa é temporária (M10)
    _revoke_all_sessions(session, user.id)
    session.add(Audit(responsible=responsible[:80], action="Senha de usuário redefinida",
                      details=f"{user.username} · sessões abertas encerradas · troca obrigatória no próximo acesso"))
    session.commit()


def change_own_password(session: Session, user: User, current_password: str, new_password: str,
                        keep_token: str = "") -> None:
    """O próprio usuário troca a senha (M10). As outras sessões dele caem; a atual continua."""
    if not verify_password(current_password or "", user.password_hash):
        raise ValueError("Senha atual incorreta.")
    if len((new_password or "").strip()) < PASSWORD_MIN_LENGTH:
        raise ValueError(f"A nova senha precisa ter ao menos {PASSWORD_MIN_LENGTH} caracteres.")
    if verify_password(new_password, user.password_hash):
        raise ValueError("A nova senha precisa ser diferente da atual.")
    user.password_hash = hash_password(new_password)
    user.must_change_password = False
    now = local_now()
    others = update(UserSession).where(UserSession.user_id == user.id, UserSession.revoked_at.is_(None))
    if keep_token.strip():
        others = others.where(UserSession.token_hash != _token_hash(keep_token.strip()))
    session.execute(others.values(revoked_at=now).execution_options(synchronize_session=False))
    session.add(Audit(responsible=user.full_name[:80], action="Senha alterada pelo próprio usuário",
                      details=f"{user.username} · outras sessões encerradas"))
    session.commit()


def rename_user(session: Session, user: User, full_name: str, responsible: str) -> None:
    """Correção do nome do funcionário (LGPD art. 18, III)."""
    cleaned = " ".join((full_name or "").split())
    if not cleaned:
        raise ValueError("Informe o nome completo.")
    if len(cleaned) > FULL_NAME_MAX_LENGTH:
        raise ValueError(f"O nome pode ter no máximo {FULL_NAME_MAX_LENGTH} caracteres.")
    if cleaned == user.full_name:
        return
    user.full_name = cleaned
    session.add(Audit(responsible=responsible[:80], action="Nome de usuário corrigido", details=user.username))
    session.commit()


def offboard_user(session: Session, user: User, responsible: str, acting_user_id: int | None = None) -> None:
    """Desligamento (M10): bloqueia, derruba as sessões e registra a data do fim do vínculo.

    O cadastro e a trilha de auditoria ficam: sustentam a conferência de caixa e a defesa em processos
    (LGPD art. 7º, VI e art. 16). O registro de data é a própria entrada da auditoria.
    """
    if user.active:
        update_user_access(session, user, active=False, responsible=responsible, acting_user_id=acting_user_id)
    session.add(Audit(responsible=responsible[:80], action="Desligamento registrado",
                      details=f"{user.username} · acesso bloqueado e sessões encerradas"))
    session.commit()


def _other_active_admins(session: Session, user_id: int) -> int:
    return session.scalar(
        select(func.count(User.id)).join(Role, Role.id == User.role_id)
        .where(Role.name == ADMIN_ROLE, User.active.is_(True), User.id != user_id)) or 0


def update_user_access(session: Session, user: User, *, role_id: int | None = None, active: bool | None = None,
                       responsible: str, acting_user_id: int | None = None) -> None:
    """Altera perfil e/ou situação garantindo que sempre reste um administrador ativo."""
    if active is False and acting_user_id is not None and user.id == acting_user_id:
        raise ValueError("Você não pode bloquear o próprio usuário.")
    new_role = session.get(Role, role_id) if role_id is not None else None
    if role_id is not None and new_role is None:
        raise ValueError("Perfil não encontrado.")
    current_role = session.get(Role, user.role_id) if user.role_id else None
    target_role = new_role or current_role
    target_active = user.active if active is None else active
    was_admin = bool(user.active and current_role and current_role.name == ADMIN_ROLE)
    stays_admin = bool(target_active and target_role and target_role.name == ADMIN_ROLE)
    if was_admin and not stays_admin and not _other_active_admins(session, user.id):
        raise ValueError("Este é o único administrador ativo: cadastre ou ative outro antes de alterá-lo.")
    changes = []
    if new_role is not None and new_role.id != user.role_id:
        user.role_id = new_role.id
        changes.append(f"perfil {new_role.name}")
    if active is not None and active != user.active:
        user.active = active
        changes.append("ativado" if active else "bloqueado")
        if not active:
            _revoke_all_sessions(session, user.id)
    if not changes:
        return
    session.add(Audit(responsible=responsible[:80], action="Acesso de usuário alterado",
                      details=f"{user.username}: {', '.join(changes)}"))
    session.commit()


def create_user(session: Session, username: str, full_name: str, password: str, role_name: str,
                responsible: str = "SISTEMA_HOMOLOGACAO", temporary_password: bool = True) -> User:
    """`temporary_password`: senha criada por outra pessoa precisa ser trocada no primeiro acesso (M10)."""
    username, full_name = username.strip(), full_name.strip()
    if not username or not full_name or len(password.strip()) < PASSWORD_MIN_LENGTH:
        raise ValueError(f"Informe usuário, nome e senha com ao menos {PASSWORD_MIN_LENGTH} caracteres.")
    if len(username) > USERNAME_MAX_LENGTH or len(full_name) > 120:
        raise ValueError(f"Usuário até {USERNAME_MAX_LENGTH} caracteres e nome até 120.")
    if session.scalar(select(User.id).where(User.username == username)):
        raise ValueError("Este usuário já está cadastrado.")
    role = session.scalar(select(Role).where(Role.name == role_name))
    if role is None:
        raise ValueError("Perfil não encontrado.")
    user = User(username=username, full_name=full_name, password_hash=hash_password(password),
                role_id=role.id, active=True, must_change_password=temporary_password)
    session.add(user)
    session.add(Audit(responsible=responsible, action="Usuário cadastrado", details=f"{username} · {role_name}"))
    try:
        session.commit()
    except IntegrityError:
        # Dois cadastros simultâneos do mesmo usuário: a constraint unique decide; a tela recebe ValueError.
        session.rollback()
        raise ValueError("Este usuário já está cadastrado.") from None
    return user
