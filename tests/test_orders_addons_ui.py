import json
import unittest

from streamlit.testing.v1 import AppTest


def _orders_app():
    import json

    import streamlit as st
    from sqlalchemy import create_engine, func, select
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import StaticPool

    from database.connection import Base
    from models.entities import Addon, Order, OrderItem, OrderItemAddon, Product, Stock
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
            beans = s.scalar(select(Product).where(Product.code == "INS001"))
            s.add_all([Addon(name="Shot extra", price=3.0, ingredient_id=beans.id, ingredient_quantity=0.009),
                       Addon(name="Leite vegetal", price=2.0)])
            s.commit()
        return engine

    if "orders.live_refresh" not in st.session_state:
        st.session_state["orders.live_refresh"] = False
    orders.get_session = lambda: Session(_engine())
    with Session(_engine()) as session:
        orders.render(session)
        data = {
            "orders": [[o.id, float(o.total)] for o in session.scalars(select(Order).order_by(Order.id))],
            "unit_prices": [float(i.unit_price) for i in session.scalars(select(OrderItem).order_by(OrderItem.id))],
            "addon_rows": [r.name for r in session.scalars(select(OrderItemAddon).order_by(OrderItemAddon.id))],
            "cart": {k: {"q": v["quantity"], "addons": v["addons"]} for k, v in st.session_state.get("cart", {}).items()},
        }
        st.text("DATA:" + json.dumps(data))


def _data(app: AppTest) -> dict:
    marker = next(element.value for element in app.text if element.value.startswith("DATA:"))
    return json.loads(marker[len("DATA:"):])


class OrdersAddonsUiTests(unittest.TestCase):
    def setUp(self):
        import streamlit as st

        st.cache_resource.clear()

    def _app(self) -> AppTest:
        app = AppTest.from_function(_orders_app, default_timeout=120).run()
        self.assertEqual(len(app.exception), 0, [e.value for e in app.exception])
        return app

    def _add(self, app: AppTest, name: str) -> AppTest:
        # O botão "Adicionar" do produto tem a chave add_<id>; descobre o id pelo nome no cartão do produto.
        product_button = next(b for b in app.button if str(b.key).startswith("add_"))
        product_button.click().run()
        self.assertEqual(len(app.exception), 0, [e.value for e in app.exception])
        return app

    def test_add_item_then_choose_addons_reprices_and_rekeys_the_line(self):
        app = self._app()
        self._add(app, "primeiro produto")
        cart = _data(app)["cart"]
        self.assertEqual(len(cart), 1)
        (line_key, line), = cart.items()
        self.assertTrue(line_key.endswith(":"))                      # linha sem adicionais
        self.assertEqual(line["addons"], [])

        addon_widget = next(w for w in app.multiselect if w.key == f"orders.cart_addons.{line_key}")
        addon_widget.set_value([1, 2]).run()                           # Shot extra + Leite vegetal
        self.assertEqual(len(app.exception), 0, [e.value for e in app.exception])
        cart = _data(app)["cart"]
        (new_key, line), = cart.items()
        self.assertNotEqual(new_key, line_key)                         # a linha mudou de identidade
        self.assertEqual(line["addons"], [1, 2])
        self.assertEqual(line["q"], 1)
        summary = " ".join(element.value for element in app.markdown)
        self.assertIn("＋ Shot extra, Leite vegetal", summary)

    def test_same_product_with_and_without_addon_stay_as_separate_lines(self):
        # (os botões −/+ usam st.rerun(scope="fragment"), que o AppTest não simula; aqui só adicionar e trocar adicionais)
        app = self._app()
        self._add(app, "primeiro produto")
        self._add(app, "primeiro produto")                             # 2 unidades simples
        (line_key, line), = _data(app)["cart"].items()
        self.assertEqual(line["q"], 2)
        next(w for w in app.multiselect if w.key == f"orders.cart_addons.{line_key}").set_value([1]).run()
        self.assertEqual(len(_data(app)["cart"]), 1)                   # as 2 viraram "com shot extra"
        self._add(app, "primeiro produto")                             # nova unidade simples: linha separada
        cart = _data(app)["cart"]
        self.assertEqual(len(cart), 2)
        self.assertEqual(sorted((v["q"], tuple(v["addons"])) for v in cart.values()), [(1, ()), (2, (1,))])

        # dar o mesmo adicional à unidade simples funde as duas linhas (2 + 1 = 3 com shot extra)
        simple_key = next(key for key, value in cart.items() if value["addons"] == [])
        next(w for w in app.multiselect if w.key == f"orders.cart_addons.{simple_key}").set_value([1]).run()
        self.assertEqual(len(app.exception), 0, [e.value for e in app.exception])
        merged = _data(app)["cart"]
        self.assertEqual([(v["q"], tuple(v["addons"])) for v in merged.values()], [(3, (1,))])

    def test_finalizing_saves_price_and_addon_snapshot(self):
        app = self._app()
        self._add(app, "primeiro produto")
        (line_key, _), = _data(app)["cart"].items()
        next(w for w in app.multiselect if w.key == f"orders.cart_addons.{line_key}").set_value([1, 2]).run()
        finalize =next(b for b in app.button if b.label == "Finalizar Pedido")
        finalize.click().run()
        self.assertEqual(len(app.exception), 0, [e.value for e in app.exception])
        data = _data(app)
        self.assertEqual(len(data["orders"]), 1)
        self.assertEqual(sorted(data["addon_rows"]), ["Leite vegetal", "Shot extra"])
        # preço do item = preço do produto + 3,00 + 2,00; total do pedido = esse valor (1 unidade)
        self.assertAlmostEqual(data["unit_prices"][0], data["orders"][0][1])
        self.assertGreaterEqual(data["unit_prices"][0], 5.0)
        self.assertEqual(data["cart"], {})                             # carrinho limpo após enviar


if __name__ == "__main__":
    unittest.main()
