"""Regressões da revisão de services/auth.py (SQLite em memória)."""
import unittest
from unittest import mock

from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import sessionmaker

from database.connection import Base
from models.entities import LoginAudit, Permission, Role, RolePermission, User, UserSession
from services import auth
from services.auth import (
    MAX_ACTIVE_SESSIONS_PER_USER, authenticate, can_access, create_user, issue_user_session, seed_access_control,
)


class AuthReviewFixesTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        # Igual ao app (database/connection.py): autoflush=False.
        self.session = sessionmaker(bind=self.engine, autoflush=False, expire_on_commit=False)()
        seed_access_control(self.session)
        self.user = create_user(self.session, "caixa1", "Caixa Um", "senha-muito-forte", "CAIXA")

    def tearDown(self):
        self.session.close()
        self.engine.dispose()

    def _active_sessions(self) -> int:
        return self.session.scalar(select(func.count(UserSession.id)).where(
            UserSession.user_id == self.user.id, UserSession.revoked_at.is_(None)))

    def test_active_session_limit_holds_with_autoflush_disabled(self):
        for _ in range(MAX_ACTIVE_SESSIONS_PER_USER + 3):
            issue_user_session(self.session, self.user)
        self.assertEqual(self._active_sessions(), MAX_ACTIVE_SESSIONS_PER_USER)

    def test_unknown_user_still_pays_the_password_hash_cost(self):
        with mock.patch.object(auth.pbkdf2_sha256, "verify", wraps=auth.pbkdf2_sha256.verify) as verify:
            self.assertIsNone(authenticate(self.session, "nao-existe", "qualquer-coisa"))
        verify.assert_called_once()  # sem isso, a resposta mais rápida revela quais usuários existem

    def test_oversized_username_does_not_break_login_audit(self):
        self.assertIsNone(authenticate(self.session, "x" * 500, "senha"))
        stored = self.session.scalar(select(LoginAudit.username).order_by(LoginAudit.id.desc()))
        self.assertLessEqual(len(stored), 80)

    def test_permissions_removed_from_code_are_revoked_on_seed(self):
        stale = Permission(key="finance_legacy", description="x")
        self.session.add(stale)
        self.session.flush()
        role = self.session.scalar(select(Role).where(Role.name == "CAIXA"))
        self.session.add(RolePermission(role_id=role.id, permission_id=stale.id))
        self.session.commit()
        self.assertTrue(can_access(self.session, self.user, "finance_legacy"))
        seed_access_control(self.session)
        self.assertFalse(can_access(self.session, self.user, "finance_legacy"))

    def test_menu_permission_checks_cost_one_query(self):
        counter = {"n": 0}
        listener = lambda *args, **kwargs: counter.__setitem__("n", counter["n"] + 1)  # noqa: E731
        event.listen(self.engine, "before_cursor_execute", listener)
        try:
            allowed = auth.permission_checker(self.session, self.user)
            results = {key: allowed(key) for key in ("orders", "cash", "finance", "settings", "kitchen:view")}
        finally:
            event.remove(self.engine, "before_cursor_execute", listener)
        self.assertEqual(results, {"orders": True, "cash": True, "finance": False, "settings": False,
                                   "kitchen:view": False})
        self.assertLessEqual(counter["n"], 1)


if __name__ == "__main__":
    unittest.main()
