"""Regressões da revisão de services/tables.py e pages/inventory.py."""
import unittest

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from database.connection import Base
from models.entities import Order, Product, Stock
from pages.inventory import _product_name_error, _usable_ingredients
from services.domain import KIND_PREPARED, classify_products
from tests.seed_data import seed_demo_data
from services.tables import set_table_count, table_count, table_map


class InventoryTablesReviewTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.session = Session(self.engine)
        seed_demo_data(self.session)

    def tearDown(self):
        self.session.close()
        self.engine.dispose()

    def test_cannot_drop_a_table_with_an_order_still_in_the_kitchen(self):
        set_table_count(self.session, 10)
        self.session.add(Order(status="Em preparo", total=12, table_number=8))  # ainda sem comanda
        self.session.commit()
        with self.assertRaisesRegex(ValueError, "mesa 08"):
            set_table_count(self.session, 5)
        self.assertEqual(table_count(self.session), 10)
        self.assertTrue(any(table.number == 8 and table.occupied for table in table_map(self.session)))
        set_table_count(self.session, 8)  # até a mesa ocupada continua permitido

    def test_prepared_product_without_stock_is_not_offered_as_ingredient(self):
        products = self.session.scalars(select(Product).where(Product.active.is_(True))).all()
        kinds = classify_products(self.session, products)
        usable = {product.id for product in _usable_ingredients(self.session, products)}
        stocked = set(self.session.scalars(select(Stock.product_id)))
        for product in products:
            if kinds[product.id] == KIND_PREPARED and product.id not in stocked:
                self.assertNotIn(product.id, usable, product.name)
            else:
                self.assertIn(product.id, usable, product.name)
        self.assertTrue(any(kinds[product.id] == KIND_PREPARED for product in products))

    def test_product_name_rules_apply_to_edit_too(self):
        first, second = self.session.scalars(select(Product).order_by(Product.id).limit(2)).all()
        self.assertEqual(_product_name_error(self.session, "", first.id), "Informe o nome.")
        self.assertIsNotNone(_product_name_error(self.session, second.name.upper(), first.id))
        self.assertIsNone(_product_name_error(self.session, first.name, first.id))  # manter o próprio nome
        self.assertIsNotNone(_product_name_error(self.session, first.name))  # cadastro novo com nome existente


if __name__ == "__main__":
    unittest.main()
