import json
import unittest

from streamlit.testing.v1 import AppTest


def _inventory_app():
    import json

    import streamlit as st
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import StaticPool

    from database.connection import Base
    from models.entities import Product, Stock
    from pages import inventory
    from services.domain import classify_products
    from tests.seed_data import seed_demo_data

    @st.cache_resource
    def _engine():
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        with Session(engine) as seed_session:
            seed_demo_data(seed_session)
        return engine

    with Session(_engine()) as session:
        inventory.render(session)
        products = session.scalars(select(Product)).all()
        kinds = classify_products(session, products)
        has_stock = {row for row in session.scalars(select(Stock.product_id)).all()}
        snapshot = {p.name: {"code": p.code, "kind": kinds[p.id], "flag": p.requires_preparation,
                             "stock": p.id in has_stock, "price": float(p.sale_price)} for p in products}
        st.text("SNAPSHOT:" + json.dumps(snapshot))


def _snapshot(app: AppTest) -> dict:
    marker = next(element.value for element in app.text if element.value.startswith("SNAPSHOT:"))
    return json.loads(marker[len("SNAPSHOT:"):])


def _field(collection, label):
    return next(item for item in collection if item.label == label)


class InventoryRegistrationTests(unittest.TestCase):
    def setUp(self):
        import streamlit as st

        st.cache_resource.clear()  # cada teste começa com a base de demonstração limpa

    def _app(self) -> AppTest:
        app = AppTest.from_function(_inventory_app, default_timeout=120).run()
        self.assertEqual(len(app.exception), 0, [e.value for e in app.exception])
        return app

    def _submit(self, app: AppTest) -> AppTest:
        next(button for button in app.button if button.label == "Cadastrar").click()
        app.run()
        self.assertEqual(len(app.exception), 0, [e.value for e in app.exception])
        return app

    def test_ready_product_registers_with_auto_code_stock_and_no_kitchen(self):
        app = self._app()
        _field(app.text_input, "Nome").set_value("Água mineral 500 ml")
        _field(app.number_input, "Preço de venda (R$)").set_value(4.0)
        _field(app.number_input, "Em estoque agora").set_value(24.0)
        self._submit(app)
        item = _snapshot(app)["Água mineral 500 ml"]
        self.assertEqual(item["code"], "PRT001")          # código automático
        self.assertEqual(item["kind"], "Pronto")
        self.assertIs(item["flag"], False)                 # não passa pela cozinha
        self.assertTrue(item["stock"])                     # tem saldo próprio
        self.assertEqual(item["price"], 4.0)

    def test_second_ready_product_gets_next_code(self):
        app = self._app()
        for name in ("Refrigerante lata", "Suco de caixinha"):
            _field(app.text_input, "Nome").set_value(name)
            _field(app.number_input, "Preço de venda (R$)").set_value(6.0)
            self._submit(app)
        snapshot = _snapshot(app)
        self.assertEqual({snapshot["Refrigerante lata"]["code"], snapshot["Suco de caixinha"]["code"]},
                         {"PRT001", "PRT002"})

    def test_prepared_product_has_no_own_stock_and_points_to_the_recipe(self):
        app = self._app()
        app.segmented_control(key="inventory.product.kind").set_value("Preparado na hora").run()
        _field(app.text_input, "Nome").set_value("Café com leite")
        _field(app.number_input, "Preço de venda (R$)").set_value(9.0)
        self._submit(app)
        item = _snapshot(app)["Café com leite"]
        self.assertEqual(item["code"], "PRD001")
        self.assertEqual(item["kind"], "Preparado")
        self.assertIs(item["flag"], True)
        self.assertFalse(item["stock"])                    # sem linha "Zerado" fantasma no estoque
        # Depois de cadastrar, a aba Ficha técnica já abre no produto novo.
        self.assertIsNotNone(app.session_state["inventory.recipe.product"])

    def test_supply_is_not_sold_and_keeps_its_unit(self):
        app = self._app()
        app.segmented_control(key="inventory.product.kind").set_value("Insumo").run()
        _field(app.text_input, "Nome").set_value("Açúcar")
        _field(app.number_input, "Em estoque agora").set_value(5.0)
        self._submit(app)
        item = _snapshot(app)["Açúcar"]
        self.assertEqual(item["code"], "INS009")           # continua a sequência dos insumos de demonstração
        self.assertEqual(item["kind"], "Insumo")
        self.assertEqual(item["price"], 0.0)
        self.assertTrue(item["stock"])

    def test_duplicate_name_and_missing_price_are_rejected(self):
        app = self._app()
        _field(app.text_input, "Nome").set_value("Cappuccino")
        _field(app.number_input, "Preço de venda (R$)").set_value(5.0)
        self._submit(app)
        self.assertTrue(any("Já existe um produto" in error.value for error in app.error))
        app = self._app()
        _field(app.text_input, "Nome").set_value("Item sem preço")
        self._submit(app)
        self.assertTrue(any("Informe o preço" in error.value for error in app.error))
        self.assertNotIn("Item sem preço", _snapshot(app))


if __name__ == "__main__":
    unittest.main()
