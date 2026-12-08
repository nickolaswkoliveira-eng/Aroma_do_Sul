"""LGPD/AppSec, itens médios: M2 (erros), M3 (hash de senha), M4 (HTML escapado) e M6 (operador do caixa)."""
from pathlib import Path
import tomllib
import unittest

from passlib.hash import pbkdf2_sha256
from sqlalchemy import create_engine, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from streamlit.testing.v1 import AppTest

from database.connection import Base
from models.entities import User
from services import auth
from utils.errors import safe_error_message

ROOT = Path(__file__).resolve().parents[1]


class SafeErrorTests(unittest.TestCase):
    def test_validation_message_is_shown_as_is(self):
        self.assertEqual(safe_error_message("Falhou", ValueError("Informe o valor.")), "Informe o valor.")

    def test_technical_error_becomes_a_reference_and_goes_to_the_log(self):
        error = OperationalError("SELECT * FROM usuarios WHERE senha = 'x'", {"p": "Ana"},
                                 Exception("connection to db.secret-host:5432 failed for user postgres"))
        with self.assertLogs("aroma.errors", level="ERROR") as logs:
            message = safe_error_message("Não foi possível salvar", error)
        self.assertTrue(message.startswith("Não foi possível salvar. Código de referência"))
        for leaked in ("secret-host", "postgres", "SELECT", "Ana"):
            self.assertNotIn(leaked, message)
        reference = message.split("suporte: ")[1][:8]
        self.assertIn(reference, logs.output[0])

    def test_engines_hide_sql_parameters_and_streamlit_hides_tracebacks(self):
        from database.connection import demo_engine, engine

        self.assertTrue(engine.hide_parameters)
        self.assertTrue(demo_engine.hide_parameters)
        with open(ROOT / ".streamlit" / "config.toml", "rb") as config:
            self.assertEqual(tomllib.load(config)["client"]["showErrorDetails"], "none")


class PasswordHashTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        Base.metadata.create_all(engine)
        self.session = Session(engine)
        auth.seed_access_control(self.session)
        # Usuário criado antes da mudança: hash com o custo antigo da biblioteca (29 mil iterações).
        self.user = User(username="ana", full_name="Ana", password_hash=pbkdf2_sha256.hash("senha-antiga-123"))
        self.session.add(self.user)
        self.session.commit()

    def tearDown(self):
        self.session.close()

    def test_new_hashes_use_600k_rounds(self):
        self.assertIn(f"$pbkdf2-sha256${auth.PBKDF2_ROUNDS}$", auth.hash_password("uma-senha-qualquer"))
        self.assertGreaterEqual(auth.PBKDF2_ROUNDS, 600_000)

    def test_legacy_hash_is_upgraded_on_successful_login(self):
        self.assertTrue(auth.password_needs_rehash(self.user.password_hash))
        self.assertIsNotNone(auth.authenticate(self.session, "ana", "senha-antiga-123"))
        stored = self.session.scalar(select(User.password_hash).where(User.username == "ana"))
        self.assertIn("$pbkdf2-sha256$600000$", stored)
        self.assertFalse(auth.password_needs_rehash(stored))
        self.assertIsNotNone(auth.authenticate(self.session, "ana", "senha-antiga-123"))   # continua entrando

    def test_legacy_manager_pin_is_upgraded_when_used(self):
        from models.entities import AppSetting
        from services.manager_pin import PIN_SETTING_KEY, verify_manager_pin

        self.session.add(AppSetting(key=PIN_SETTING_KEY, value=pbkdf2_sha256.hash("4321")))
        self.session.commit()
        verify_manager_pin(self.session, "4321", "Gerente")
        self.session.commit()
        stored = self.session.get(AppSetting, PIN_SETTING_KEY).value
        self.assertIn("$pbkdf2-sha256$600000$", stored)
        verify_manager_pin(self.session, "4321", "Gerente")                              # continua valendo

    def test_wrong_password_does_not_touch_the_hash(self):
        before = self.user.password_hash
        self.assertIsNone(auth.authenticate(self.session, "ana", "senha-errada-000"))
        self.assertEqual(self.session.scalar(select(User.password_hash).where(User.username == "ana")), before)


def _orders_with_html_product():
    import streamlit as st
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import StaticPool

    from database.connection import Base
    from models.entities import Product
    from pages import orders
    from services.domain import open_cash
    from tests.seed_data import seed_demo_data

    @st.cache_resource
    def _engine():
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        with Session(engine) as s:
            seed_demo_data(s)
            s.add(Product(code="X<1>", name='<img src=x onerror="alert(1)">Bolo', sale_price=9,
                          requires_preparation=False))
            s.commit()
            open_cash(s, 0, "Turno")
        return engine

    st.session_state.setdefault("orders.live_refresh", False)
    st.session_state.setdefault("orders.auto_print", False)
    orders.get_session = lambda: Session(_engine())
    with Session(_engine()) as session:
        orders.render(session)


def _cash_app():
    import streamlit as st
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import StaticPool

    from database.connection import Base
    from models.entities import CashSession
    from pages import cash

    @st.cache_resource
    def _engine():
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        return engine

    st.session_state.setdefault("acting_user", "Maria Caixa")
    with Session(_engine()) as session:
        cash.render(session)
        st.text("OPERATORS:" + ";".join(session.scalars(select(CashSession.operator))))


class HtmlAndOperatorTests(unittest.TestCase):
    def setUp(self):
        import streamlit as st

        st.cache_resource.clear()

    def test_product_card_escapes_registered_text(self):
        app = AppTest.from_function(_orders_with_html_product, default_timeout=60).run()
        self.assertEqual(len(app.exception), 0, [e.value for e in app.exception])
        cards = [element.value for element in app.markdown if 'class="product-card"' in element.value]
        self.assertTrue(cards)
        joined = "\n".join(cards)
        self.assertNotIn("<img", joined)
        self.assertIn("&lt;img", joined)
        self.assertIn("X&lt;1&gt;", joined)

    def test_cash_is_opened_in_the_name_of_the_logged_user(self):
        app = AppTest.from_function(_cash_app, default_timeout=60).run()
        self.assertEqual(len(app.exception), 0, [e.value for e in app.exception])
        operator_input = next(widget for widget in app.text_input if widget.label == "Operador")
        self.assertTrue(operator_input.disabled)
        self.assertEqual(operator_input.value, "Maria Caixa")
        next(button for button in app.button if button.label == "Abrir caixa").click().run()
        self.assertEqual(len(app.exception), 0, [e.value for e in app.exception])
        operators = next(t.value for t in app.text if t.value.startswith("OPERATORS:"))
        self.assertEqual(operators, "OPERATORS:Maria Caixa")


if __name__ == "__main__":
    unittest.main()
