import json
import unittest

from streamlit.testing.v1 import AppTest


def _commands_app():
    import json

    import streamlit as st
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    from models.entities import Order, Product
    from pages import commands
    from sqlalchemy import create_engine
    from sqlalchemy.pool import StaticPool

    from database.connection import Base
    from services.domain import create_order, open_cash, update_order_status
    from tests.seed_data import seed_demo_data

    @st.cache_resource
    def _engine():
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        with Session(engine) as s:
            seed_demo_data(s)
            open_cash(s, 0, "Turno")
            cappuccino = s.scalar(select(Product).where(Product.name == "Cappuccino"))
            ready = create_order(s, [{"product_id": cappuccino.id, "quantity": 1}], table_number=2)
            for status in ("Em preparo", "Pronto"):
                update_order_status(s, ready, status)
        return engine

    engine = _engine()
    with Session(engine) as session:
        commands.render(session, can_add=True, can_close=True)
        st.text("DATA:" + json.dumps({
            "orders": [[o.id, o.table_number, o.status] for o in session.scalars(select(Order))],
            "page": st.session_state.get("active_page"),
            "table": st.session_state.get("orders.table_number"),
            "target": st.session_state.get("orders.comanda_target"),
        }))


def _purchase_app():
    import json

    import streamlit as st
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    from models.entities import Product, Purchase
    from pages import inventory
    from sqlalchemy import create_engine
    from sqlalchemy.pool import StaticPool

    from database.connection import Base
    from services.domain import create_order, open_cash, update_order_status
    from tests.seed_data import seed_demo_data

    @st.cache_resource
    def _engine():
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        with Session(engine) as s:
            seed_demo_data(s)
            open_cash(s, 0, "Turno")
            cappuccino = s.scalar(select(Product).where(Product.name == "Cappuccino"))
            ready = create_order(s, [{"product_id": cappuccino.id, "quantity": 1}], table_number=2)
            for status in ("Em preparo", "Pronto"):
                update_order_status(s, ready, status)
        return engine

    engine = _engine()
    with Session(engine) as session:
        inventory._render_purchases_tab(session)
        beans = session.scalar(select(Product).where(Product.code == "INS001"))
        st.text("DATA:" + json.dumps({
            "purchases": [[p.quantity, p.unit_cost, p.supplier] for p in session.scalars(select(Purchase))],
            "beans_cost": float(beans.cost_price),
        }))


def _data(app: AppTest) -> dict:
    marker = next(element.value for element in app.text if element.value.startswith("DATA:"))
    return json.loads(marker[len("DATA:"):])


class TablesAndPurchasesUiTests(unittest.TestCase):
    def setUp(self):
        import streamlit as st

        st.cache_resource.clear()

    def test_map_shows_state_per_table_and_free_table_opens_the_order_screen(self):
        app = AppTest.from_function(_commands_app, default_timeout=120).run()
        self.assertEqual(len(app.exception), 0, [e.value for e in app.exception])
        html = " ".join(element.value for element in app.markdown)
        self.assertIn("Mapa de mesas", [element.value for element in app.subheader])
        self.assertIn("tmap-servir", html)                       # mesa 2 com pedido pronto
        self.assertEqual(html.count('class="tmap-card tmap-livre"'), 4)
        keys = {button.key for button in app.button}
        self.assertTrue({"tmap_open_1", "tmap_add_2", "tmap_view_2"} <= keys)
        self.assertNotIn("tmap_open_2", keys)

        next(button for button in app.button if button.key == "tmap_open_3").click().run()
        self.assertEqual(len(app.exception), 0, [e.value for e in app.exception])
        self.assertEqual(app.session_state["active_page"], "Pedidos")
        self.assertEqual(app.session_state["orders.table_number"], 3)
        self.assertNotIn("orders.comanda_target", app.session_state)

    def test_purchase_form_previews_average_and_registers(self):
        app = AppTest.from_function(_purchase_app, default_timeout=120).run()
        self.assertEqual(len(app.exception), 0, [e.value for e in app.exception])
        before = _data(app)["beans_cost"]
        next(w for w in app.selectbox if str(w.key).startswith("inventory.purchase.product.")).select("Grãos de café · kg").run()
        quantity_input = next(w for w in app.number_input if str(w.key).startswith("inventory.purchase.qty."))
        cost_input = next(w for w in app.number_input if str(w.key).startswith("inventory.purchase.cost."))
        quantity_input.set_value(5.0).run()
        cost_input.set_value(before + 20).run()
        self.assertTrue(any("custo médio" in element.value and "→" in element.value for element in app.info))
        next(w for w in app.text_input if str(w.key).startswith("inventory.purchase.supplier.")).set_value("Torra Sul").run()
        next(button for button in app.button if button.key == "inventory.purchase.submit").click().run()
        self.assertEqual(len(app.exception), 0, [e.value for e in app.exception])
        data = _data(app)
        self.assertEqual(data["purchases"], [[5.0, before + 20, "Torra Sul"]])
        self.assertGreater(data["beans_cost"], before)


if __name__ == "__main__":
    unittest.main()
