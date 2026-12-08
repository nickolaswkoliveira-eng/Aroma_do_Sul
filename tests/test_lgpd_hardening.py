"""Correções da AUDITORIA_LGPD.md: C1 (API pública do Supabase), C2 (homologação), H1 (dados do cliente)."""
import unittest

from sqlalchemy import create_engine
from streamlit.testing.v1 import AppTest

from config import homologation_guard
from database.postgres_security import HARDEN_PUBLIC_SCHEMA_SQL, harden_public_schema, unprotected_tables


class HomologationGuardTests(unittest.TestCase):
    def test_homologation_is_refused_outside_local_sqlite(self):
        with self.assertRaisesRegex(ValueError, "MODO_HOMOLOGACAO"):
            homologation_guard(True, False, "postgresql+psycopg://user@host/db")
        with self.assertRaisesRegex(ValueError, "MODO_HOMOLOGACAO"):
            homologation_guard(True, True, "sqlite:///cafeteria.db")

    def test_allowed_combinations(self):
        homologation_guard(True, False, "sqlite:///cafeteria.db")                 # testes e uso local
        homologation_guard(False, True, "postgresql+psycopg://user@host/db")      # produção normal
        homologation_guard(False, False, "postgresql+psycopg://user@host/db")


class PostgresSecurityTests(unittest.TestCase):
    def test_is_a_no_op_outside_postgres(self):
        engine = create_engine("sqlite://")
        with engine.begin() as connection:
            harden_public_schema(connection)
            self.assertEqual(unprotected_tables(connection), [])
        engine.dispose()

    def test_sql_locks_only_own_tables_and_revokes_api_roles(self):
        sql = HARDEN_PUBLIC_SCHEMA_SQL
        self.assertIn("ENABLE ROW LEVEL SECURITY", sql)
        self.assertNotIn("FORCE ROW LEVEL SECURITY", sql)       # o dono (o app) continua enxergando os dados
        self.assertIn("tableowner = current_user", sql)
        for role in ("anon", "authenticated"):
            self.assertIn(f"'{role}'", sql)
        for target in ("TABLES", "SEQUENCES", "FUNCTIONS"):
            self.assertIn(f"REVOKE ALL ON ALL {target} IN SCHEMA public", sql)
            self.assertIn(f"ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON {target}", sql)

    def test_migration_chain_ends_in_0012(self):
        import importlib.util
        from pathlib import Path

        path = Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0012_lock_public_api.py"
        spec = importlib.util.spec_from_file_location("migration_0012", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual((module.revision, module.down_revision), ("0012", "0011"))


def _orders_app():
    import streamlit as st
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import StaticPool

    from database.connection import Base
    from models.entities import Customer, Product
    from pages import orders
    from services.domain import open_cash
    from tests.seed_data import seed_demo_data

    @st.cache_resource
    def _engine():
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        with Session(engine) as s:
            seed_demo_data(s)
            open_cash(s, 0, "Turno")
        return engine

    st.session_state.setdefault("orders.live_refresh", False)
    st.session_state.setdefault("orders.auto_print", False)
    orders.get_session = lambda: Session(_engine())
    with Session(_engine()) as session:
        if "cart" not in st.session_state:
            cappuccino = session.scalar(select(Product).where(Product.name == "Cappuccino"))
            st.session_state.cart = {f"{cappuccino.id}:": {"product_id": cappuccino.id, "quantity": 1,
                                                          "notes": "", "addons": []}}
        orders.render(session)
        st.text("CUSTOMERS:" + ";".join(f"{c.name}|{c.phone}" for c in session.scalars(select(Customer))))


class CustomerFieldsTests(unittest.TestCase):
    def setUp(self):
        import streamlit as st

        st.cache_resource.clear()

    def test_customer_data_is_cleared_after_the_order_is_placed(self):
        app = AppTest.from_function(_orders_app, default_timeout=60).run()
        app.text_input(key="orders.customer_name").set_value("Ana Teste").run()
        app.text_input(key="orders.notes").set_value("sem açúcar").run()
        next(button for button in app.button if button.label == "Finalizar Pedido").click().run()
        self.assertEqual(len(app.exception), 0, [e.value for e in app.exception])
        customers = next(t.value for t in app.text if t.value.startswith("CUSTOMERS:"))
        self.assertIn("Ana Teste|", customers)                             # o pedido foi gravado com o nome
        app.session_state["cart"] = {}
        app.run()
        self.assertEqual(app.text_input(key="orders.customer_name").value, "")
        self.assertEqual(app.text_input(key="orders.notes").value, "")

    def test_phone_is_not_collected(self):
        app = AppTest.from_function(_orders_app, default_timeout=60).run()
        self.assertNotIn("orders.customer_phone", [w.key for w in app.text_input])
        self.assertNotIn("Telefone (opcional)", [w.label for w in app.text_input])
        app.text_input(key="orders.customer_name").set_value("Bruno Teste").run()
        next(button for button in app.button if button.label == "Finalizar Pedido").click().run()
        customers = next(t.value for t in app.text if t.value.startswith("CUSTOMERS:"))
        self.assertIn("Bruno Teste|;", customers + ";")                    # cliente gravado sem telefone


if __name__ == "__main__":
    unittest.main()
