import dataclasses
import unittest

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from database.connection import Base
from models.entities import Product
from services.domain import TABLE_MAX
from services.public_menu import PublicMenuItem, build_public_menu, table_menu_url
from tests.seed_data import seed_demo_data


class PublicMenuTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.session = Session(self.engine)
        seed_demo_data(self.session)

    def tearDown(self):
        self.session.close()
        self.engine.dispose()

    def test_menu_lists_only_active_priced_products(self):
        hidden = self.session.scalar(select(Product).where(Product.sale_price > 0).limit(1))
        hidden.active = False
        self.session.commit()
        names = {item.name for items in build_public_menu(self.session).values() for item in items}
        self.assertNotIn(hidden.name, names)
        self.assertTrue(names)

    def test_menu_never_exposes_internal_fields(self):
        field_names = {field.name for field in dataclasses.fields(PublicMenuItem)}
        self.assertEqual(field_names, {"product_id", "name", "price", "unit"})

    def test_table_url_validates_table_number(self):
        self.assertEqual(table_menu_url("http://x.local:8501/", 2), "http://x.local:8501/?cardapio=1&mesa=02")
        with self.assertRaises(ValueError):
            table_menu_url("http://x.local", 0)
        with self.assertRaises(ValueError):
            table_menu_url("http://x.local", TABLE_MAX + 1)


if __name__ == "__main__":
    unittest.main()
