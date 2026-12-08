"""LGPD/AppSec, itens médios restantes: M1 (retenção), M5 (inatividade), M7 (backup), M8, M9 e M10 (contas)."""
from contextlib import closing
from datetime import timedelta
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from config import postgres_tls_args
from database.connection import Base
from models.entities import Audit, Comanda, Customer, LoginAudit, Order, OrderItem, Product, User, UserSession
from services import auth, retention
from services.privacy import ANONYMIZED_PREFIX
from utils.clock import local_now

ROOT = Path(__file__).resolve().parents[1]


def _session() -> Session:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    session = Session(engine)
    auth.seed_access_control(session)
    return session


def _user(session: Session, username: str = "ana", password: str = "senha-pessoal-123",
          role: str = "CAIXA", **extra) -> User:
    return auth.create_user(session, username, username.title(), password, role, "Admin", **extra)


class RetentionTests(unittest.TestCase):
    def setUp(self):
        self.session = _session()
        self.now = local_now()
        self.user = _user(self.session)

    def tearDown(self):
        self.session.close()

    def _session_row(self, token: str, *, expires_days: int, revoked_days: int | None = None) -> None:
        self.session.add(UserSession(
            user_id=self.user.id, token_hash=auth._token_hash(token), created_at=self.now - timedelta(days=200),
            last_seen_at=self.now, expires_at=self.now + timedelta(days=expires_days),
            revoked_at=None if revoked_days is None else self.now - timedelta(days=revoked_days)))
        self.session.commit()

    def _customer_with_order(self, name: str, days_ago: int, status: str = "Finalizado") -> Customer:
        product = self.session.scalar(select(Product)) or Product(code="CAF", name="Café", sale_price=5)
        customer = Customer(name=name)
        self.session.add_all([product, customer])
        self.session.flush()
        order = Order(customer_id=customer.id, status=status, total=5, notes="alergia a amendoim",
                      created_at=self.now - timedelta(days=days_ago))
        self.session.add(order)
        self.session.flush()
        self.session.add(OrderItem(order_id=order.id, product_id=product.id, unit_price=5, notes="sem lactose"))
        self.session.commit()
        return customer

    def test_old_sessions_and_login_attempts_are_purged_and_recent_ones_kept(self):
        self._session_row("ativa", expires_days=10)
        self._session_row("revogada-ha-pouco", expires_days=10, revoked_days=5)
        self._session_row("revogada-antiga", expires_days=10, revoked_days=120)
        self._session_row("vencida-antiga", expires_days=-100)
        self.session.add_all([LoginAudit(username="x", created_at=self.now - timedelta(days=200)),
                              LoginAudit(username="y", created_at=self.now - timedelta(days=10))])
        self.session.commit()
        result = retention.run_retention(self.session, self.now)
        self.assertEqual((result.sessions, result.login_attempts), (2, 1))
        remaining = set(self.session.scalars(select(UserSession.token_hash)))
        self.assertEqual(remaining, {auth._token_hash("ativa"), auth._token_hash("revogada-ha-pouco")})
        self.assertEqual(list(self.session.scalars(select(LoginAudit.username))), ["y"])

    def test_inactive_customers_are_anonymized_keeping_sales(self):
        old = self._customer_with_order("Cliente Antigo", days_ago=800)
        recent = self._customer_with_order("Cliente Recente", days_ago=30)
        busy = self._customer_with_order("Cliente Em Preparo", days_ago=800, status="Em preparo")
        open_tab = self._customer_with_order("Cliente Com Comanda", days_ago=800)
        self.session.add(Comanda(customer_id=open_tab.id, status="Aberta"))
        self.session.commit()
        result = retention.run_retention(self.session, self.now)
        self.assertEqual(result.customers, 1)
        names = {c.id: c.name for c in self.session.scalars(select(Customer))}
        self.assertEqual(names[old.id], f"{ANONYMIZED_PREFIX}{old.id}")
        for kept in (recent, busy, open_tab):
            self.assertFalse(names[kept.id].startswith(ANONYMIZED_PREFIX))
        old_order = self.session.scalar(select(Order).where(Order.customer_id == old.id))
        self.assertEqual((old_order.notes, float(old_order.total)), ("", 5))
        self.assertEqual(self.session.scalar(select(OrderItem.notes).where(OrderItem.order_id == old_order.id)), "")
        entry = self.session.scalar(select(Audit).where(Audit.action == "Retenção de dados aplicada"))
        self.assertNotIn("Cliente Antigo", entry.details)

    def test_runs_at_most_once_per_day(self):
        self.assertIsNotNone(retention.run_retention_if_due(self.session, self.now))
        self.assertIsNone(retention.run_retention_if_due(self.session, self.now + timedelta(hours=2)))
        self.assertIsNotNone(retention.run_retention_if_due(self.session, self.now + timedelta(days=1)))
        self.assertIsNotNone(retention.last_run(self.session))


class IdleSessionTests(unittest.TestCase):
    def setUp(self):
        self.session = _session()
        self.user = _user(self.session)
        self.token = auth.issue_user_session(self.session, self.user, "teste")
        self.row = self.session.scalar(select(UserSession))

    def tearDown(self):
        self.session.close()

    def test_active_session_is_valid_and_activity_is_recorded_sparingly(self):
        self.row.last_seen_at = local_now() - timedelta(minutes=30)
        self.session.commit()
        self.assertTrue(auth.validate_user_session(self.session, self.token))
        self.assertLess(local_now() - self.row.last_seen_at, timedelta(minutes=1))

    def test_idle_session_is_revoked_for_open_tab_and_cookie(self):
        self.row.last_seen_at = local_now() - timedelta(hours=auth.AUTH_IDLE_TIMEOUT_HOURS + 1)
        self.session.commit()
        self.assertFalse(auth.validate_user_session(self.session, self.token))
        self.assertIsNotNone(self.row.revoked_at)
        self.assertIsNone(auth.restore_user_from_session_token(self.session, self.token))

    def test_revoked_session_stops_an_open_tab(self):
        auth.reset_user_password(self.session, self.user, "outra-senha-temporaria", "Admin")
        self.assertFalse(auth.validate_user_session(self.session, self.token))


class AccountTests(unittest.TestCase):
    def setUp(self):
        self.session = _session()

    def tearDown(self):
        self.session.close()

    def test_password_set_by_someone_else_is_temporary(self):
        user = _user(self.session)
        self.assertTrue(user.must_change_password)
        first_admin = _user(self.session, "dono", role="ADMINISTRADOR", temporary_password=False)
        self.assertFalse(first_admin.must_change_password)
        auth.reset_user_password(self.session, first_admin, "senha-nova-temporaria", "Outro admin")
        self.assertTrue(first_admin.must_change_password)

    def test_change_own_password_keeps_current_session_and_drops_others(self):
        user = _user(self.session)
        current = auth.issue_user_session(self.session, user, "caixa")
        other = auth.issue_user_session(self.session, user, "celular")
        with self.assertRaises(ValueError):
            auth.change_own_password(self.session, user, "errada-errada-1", "nova-senha-pessoal", current)
        with self.assertRaises(ValueError):
            auth.change_own_password(self.session, user, "senha-pessoal-123", "curta", current)
        with self.assertRaises(ValueError):
            auth.change_own_password(self.session, user, "senha-pessoal-123", "senha-pessoal-123", current)
        auth.change_own_password(self.session, user, "senha-pessoal-123", "nova-senha-pessoal", current)
        self.assertFalse(user.must_change_password)
        self.assertTrue(auth.validate_user_session(self.session, current))
        self.assertFalse(auth.validate_user_session(self.session, other))
        self.assertIsNotNone(auth.authenticate(self.session, "ana", "nova-senha-pessoal"))

    def test_rename_and_offboard(self):
        admin = _user(self.session, "admin", role="ADMINISTRADOR")
        user = _user(self.session)
        token = auth.issue_user_session(self.session, user)
        auth.rename_user(self.session, user, "  Ana   Paula ", "Admin")
        self.assertEqual(user.full_name, "Ana Paula")
        with self.assertRaises(ValueError):
            auth.rename_user(self.session, user, "", "Admin")
        auth.offboard_user(self.session, user, "Admin", acting_user_id=admin.id)
        self.assertFalse(user.active)
        self.assertFalse(auth.validate_user_session(self.session, token))
        self.assertIsNotNone(self.session.scalar(select(Audit).where(Audit.action == "Desligamento registrado")))
        with self.assertRaises(ValueError):
            auth.offboard_user(self.session, admin, "Admin", acting_user_id=admin.id)   # não se desliga sozinho

    def test_migration_0013_follows_0012(self):
        path = ROOT / "alembic" / "versions" / "0013_temporary_password.py"
        spec = spec_from_file_location("migration_0013", path)
        module = module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual((module.revision, module.down_revision), ("0013", "0012"))


class BackupAndConnectionTests(unittest.TestCase):
    def test_sqlite_download_has_no_sessions_or_login_attempts_but_keeps_users(self):
        from services.database_backup import export_sqlite_backup

        with tempfile.TemporaryDirectory() as directory:
            engine = create_engine(f"sqlite:///{Path(directory) / 'loja.db'}")
            Base.metadata.create_all(engine)
            with Session(engine) as session:
                auth.seed_access_control(session)
                user = _user(session)
                auth.issue_user_session(session, user)
                session.add(LoginAudit(username="ana", success=True))
                session.commit()
            data = export_sqlite_backup(engine)
            engine.dispose()
            exported = Path(directory) / "exportado.sqlite3"
            exported.write_bytes(data)
            with closing(sqlite3.connect(exported)) as connection:
                count = lambda table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                self.assertEqual((count("sessoes_usuario"), count("auditoria_login")), (0, 0))
                self.assertEqual(count("usuarios"), 1)

    def test_pg_dump_skips_session_and_login_data(self):
        from services import postgres_backup

        commands = []

        def fake_run(command, environment):
            commands.append(command)
            if command[0] == "pg_dump":
                Path(command[command.index("--file") + 1]).write_bytes(b"dump")

        with mock.patch.object(postgres_backup, "_run", side_effect=fake_run):
            postgres_backup.dump_database("postgresql+psycopg://u:p@host:5432/db")
        self.assertIn("--exclude-table-data=public.sessoes_usuario", commands[0])
        self.assertIn("--exclude-table-data=public.auditoria_login", commands[0])

    def test_postgres_connections_require_tls_unless_url_says_otherwise(self):
        self.assertEqual(postgres_tls_args("postgresql+psycopg://u:p@db.example:5432/postgres"),
                         {"sslmode": "require"})
        self.assertEqual(postgres_tls_args("postgresql+psycopg://u:p@h/db?sslmode=verify-full"), {})
        self.assertEqual(postgres_tls_args("sqlite:///x.db"), {})


def _forced_change_app():
    import streamlit as st
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import StaticPool

    import app as app_module
    from database.connection import Base
    from models.entities import User
    from services import auth

    @st.cache_resource
    def _engine():
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        with Session(engine) as s:
            auth.seed_access_control(s)
            auth.create_user(s, "bia", "Bia", "senha-temporaria-1", "CAIXA", "Admin")
        return engine

    with Session(_engine()) as session:
        user = session.scalar(select(User).where(User.username == "bia"))
        st.text(f"MUST_CHANGE:{user.must_change_password}")
        if user.must_change_password:
            app_module._force_password_change(session, user)


class ForcedPasswordChangeTests(unittest.TestCase):
    def setUp(self):
        import streamlit as st

        st.cache_resource.clear()

    def test_temporary_password_must_be_replaced_before_using_the_app(self):
        from streamlit.testing.v1 import AppTest

        app = AppTest.from_function(_forced_change_app, default_timeout=60).run()
        self.assertEqual(app.text[0].value, "MUST_CHANGE:True")
        app.text_input(key="auth.forced.current").set_value("senha-temporaria-1")
        app.text_input(key="auth.forced.new").set_value("minha-senha-nova-1")
        app.text_input(key="auth.forced.confirm").set_value("outra-coisa-qualquer")
        app.button(key="auth.forced.submit").click().run()
        self.assertIn("não confere", app.error[0].value)
        app.text_input(key="auth.forced.confirm").set_value("minha-senha-nova-1")
        app.button(key="auth.forced.submit").click().run()
        self.assertEqual(len(app.exception), 0, [e.value for e in app.exception])
        self.assertEqual(app.text[0].value, "MUST_CHANGE:False")


class NotesHintTests(unittest.TestCase):
    def test_notes_fields_carry_privacy_hint_and_limit(self):
        from pages import orders

        self.assertIn("só o necessário", orders.NOTES_PRIVACY_HELP)
        self.assertLessEqual(orders.NOTES_MAX_CHARS, 200)


if __name__ == "__main__":
    unittest.main()
