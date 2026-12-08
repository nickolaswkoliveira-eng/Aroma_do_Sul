"""LGPD/AppSec, itens baixos: B1 (texto digitado), B2 (bloqueio por origem), B3 (TV), B4 (clientes.notes), B5."""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import tempfile
import unittest

from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import Session
from streamlit.testing.v1 import AppTest

from database.connection import Base, _ensure_runtime_schema
from models.entities import Audit, Customer, LoginAudit
from services import auth

ROOT = Path(__file__).resolve().parents[1]


def _migration(name: str):
    spec = spec_from_file_location(name, ROOT / "alembic" / "versions" / f"{name}.py")
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class LoginRecordTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        Base.metadata.create_all(engine)
        self.session = Session(engine)
        auth.seed_access_control(self.session)
        auth.create_user(self.session, "ana", "Ana", "senha-pessoal-123", "CAIXA", "Admin")

    def tearDown(self):
        self.session.close()

    def test_text_typed_for_unknown_user_is_not_stored(self):
        typed = "MinhaSenhaSecreta!"            # pessoa digitou a senha no campo de usuário
        self.assertIsNone(auth.authenticate(self.session, typed, "x", "10.0.0.1"))
        stored = self.session.scalar(select(LoginAudit.username).order_by(LoginAudit.id.desc()))
        self.assertNotIn(typed, stored)
        self.assertTrue(stored.startswith("?"))
        responsible = self.session.scalar(select(Audit.responsible).order_by(Audit.id.desc()))
        self.assertEqual(responsible, "DESCONHECIDO")
        auth.authenticate(self.session, "ana", "errada-errada", "10.0.0.1")    # usuário real continua nomeado
        self.assertEqual(self.session.scalar(select(LoginAudit.username).order_by(LoginAudit.id.desc())), "ana")

    def test_unknown_user_is_still_rate_limited(self):
        for _ in range(auth.MAX_LOGIN_FAILURES):
            auth.authenticate(self.session, "nao-existe", "x", "10.0.0.1")
        with self.assertRaises(ValueError):
            auth.authenticate(self.session, "nao-existe", "x", "10.0.0.1")

    def test_lock_is_per_origin_with_a_global_ceiling(self):
        for _ in range(auth.MAX_LOGIN_FAILURES):
            auth.authenticate(self.session, "ana", "errada-errada", "203.0.113.9")       # alguém de fora
        with self.assertRaises(ValueError):
            auth.authenticate(self.session, "ana", "errada-errada", "203.0.113.9")
        # O caixa, em outra origem, continua conseguindo entrar.
        self.assertIsNotNone(auth.authenticate(self.session, "ana", "senha-pessoal-123", "192.168.0.10"))
        for index in range(auth.MAX_LOGIN_FAILURES_ANY_ORIGIN):
            try:
                auth.authenticate(self.session, "ana", "errada-errada", f"198.51.100.{index}")
            except ValueError:
                pass
        with self.assertRaises(ValueError):
            auth.authenticate(self.session, "ana", "senha-pessoal-123", "192.168.0.10")

    def test_ip_address_is_never_stored(self):
        auth.authenticate(self.session, "ana", "errada-errada", "203.0.113.9")
        origin = self.session.scalar(select(LoginAudit.origin).order_by(LoginAudit.id.desc()))
        self.assertTrue(origin)
        self.assertNotIn("203.0.113.9", origin)
        self.assertEqual(len(origin), 16)

    def test_migration_0014_follows_0013(self):
        module = _migration("0014_login_origin")
        self.assertEqual((module.revision, module.down_revision), ("0014", "0013"))


class KitchenTvNameTests(unittest.TestCase):
    def test_tv_shows_only_first_name(self):
        from pages.kitchen import tv_display_name

        self.assertEqual(tv_display_name("Ana Paula Souza"), "Ana")
        self.assertEqual(tv_display_name("  "), "")
        self.assertEqual(tv_display_name("Cliente anonimizado #7"), "")


class CustomerNotesRemovalTests(unittest.TestCase):
    def test_legacy_notes_column_is_dropped_before_new_inserts(self):
        with tempfile.TemporaryDirectory() as directory:
            engine = create_engine(f"sqlite:///{Path(directory) / 'antigo.db'}")
            Base.metadata.create_all(engine)
            with engine.begin() as connection:            # banco antigo: coluna NOT NULL sem valor padrão
                connection.execute(text("ALTER TABLE clientes ADD COLUMN notes TEXT NOT NULL DEFAULT ''"))
            _ensure_runtime_schema(engine)
            columns = {column["name"] for column in inspect(engine).get_columns("clientes")}
            self.assertNotIn("notes", columns)
            with Session(engine) as session:
                session.add(Customer(name="Ana"))
                session.commit()
                self.assertEqual(session.scalar(select(Customer.name)), "Ana")
            engine.dispose()

    def test_migration_0015_follows_0014(self):
        module = _migration("0015_drop_customer_notes")
        self.assertEqual((module.revision, module.down_revision), ("0015", "0014"))


def _audit_filter_app():
    import streamlit as st
    from datetime import timedelta
    from sqlalchemy import create_engine, func, select
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import StaticPool

    from database.connection import Base
    from models.entities import Audit
    from pages import settings
    from utils.clock import local_now

    @st.cache_resource
    def _engine():
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        now = local_now()
        with Session(engine) as s:
            s.add_all([Audit(responsible="Ana", action="Login realizado", created_at=now),
                       Audit(responsible="Ana", action="Caixa aberto", created_at=now - timedelta(days=40)),
                       Audit(responsible="Bruno", action="Login realizado", created_at=now)])
            s.commit()
        return engine

    with Session(_engine()) as session:
        conditions = settings._render_audit_filters(session)
        count = session.scalar(select(func.count(Audit.id)).where(*conditions))
        st.text(f"COUNT:{count}")
        if conditions:
            settings._render_audit_export(session, conditions, count)


class AuditFilterTests(unittest.TestCase):
    def setUp(self):
        import streamlit as st

        st.cache_resource.clear()

    def test_filter_by_responsible_and_period(self):
        from datetime import timedelta

        from utils.clock import local_today

        app = AppTest.from_function(_audit_filter_app, default_timeout=60).run()
        self.assertEqual(app.text[0].value, "COUNT:3")
        self.assertEqual(app.selectbox(key="settings.audit.who").options, ["Todos", "Ana", "Bruno"])
        app.selectbox(key="settings.audit.who").set_value("Ana").run()
        self.assertEqual(app.text[0].value, "COUNT:2")
        app.date_input(key="settings.audit.start").set_value(local_today() - timedelta(days=7)).run()
        self.assertEqual(app.text[0].value, "COUNT:1")
        self.assertEqual(len(app.exception), 0, [e.value for e in app.exception])


if __name__ == "__main__":
    unittest.main()
