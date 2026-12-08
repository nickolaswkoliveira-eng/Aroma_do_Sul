import unittest
from datetime import date

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from database.connection import Base
from models.entities import Payable, Product, Purchase, Stock, StockMovement
from services.domain import product_unit_costs, register_purchase, weighted_average_cost
from tests.seed_data import seed_demo_data


class WeightedAverageTests(unittest.TestCase):
    def test_blends_by_quantity(self):
        self.assertEqual(weighted_average_cost(10, 4.00, 10, 6.00), 5.00)
        self.assertEqual(weighted_average_cost(30, 4.00, 10, 8.00), 5.00)

    def test_empty_or_negative_stock_does_not_weigh(self):
        self.assertEqual(weighted_average_cost(0, 4.00, 5, 6.00), 6.00)
        self.assertEqual(weighted_average_cost(-3, 4.00, 5, 6.00), 6.00)

    def test_rounds_to_cents(self):
        self.assertEqual(weighted_average_cost(1, 1.00, 2, 1.50), 1.33)


class PurchaseTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.session = Session(self.engine)
        seed_demo_data(self.session)
        self.beans = self.session.scalar(select(Product).where(Product.code == "INS001"))
        self.cappuccino = self.session.scalar(select(Product).where(Product.name == "Cappuccino"))

    def tearDown(self):
        self.session.close()
        self.engine.dispose()

    def _stock(self, product):
        return self.session.scalar(select(Stock.quantity).where(Stock.product_id == product.id))

    def test_purchase_adds_stock_updates_average_cost_and_leaves_history(self):
        stock_before = self._stock(self.beans)
        cost_before = self.beans.cost_price
        new_unit_cost = cost_before + 10
        result = register_purchase(self.session, self.beans.id, 5, new_unit_cost, "Torra Sul", responsible="Ana")
        self.session.refresh(self.beans)
        self.assertAlmostEqual(self._stock(self.beans), stock_before + 5)
        expected = weighted_average_cost(stock_before, cost_before, 5, new_unit_cost)
        self.assertAlmostEqual(self.beans.cost_price, expected)
        self.assertGreater(self.beans.cost_price, cost_before)
        self.assertAlmostEqual(result["new_cost"], expected)
        purchase = self.session.scalar(select(Purchase))
        self.assertEqual((purchase.supplier, purchase.responsible), ("Torra Sul", "Ana"))
        self.assertAlmostEqual(purchase.total, round(5 * new_unit_cost, 2))
        self.assertAlmostEqual(purchase.previous_cost, cost_before)
        movement = self.session.scalars(select(StockMovement).where(
            StockMovement.product_id == self.beans.id).order_by(StockMovement.id.desc())).first()
        self.assertEqual((movement.movement_type, movement.quantity), ("Entrada", 5))
        self.assertIn("Compra", movement.reason)

    def test_new_cost_flows_into_recipe_cost_of_sold_products(self):
        before = product_unit_costs(self.session, {self.cappuccino.id})[self.cappuccino.id]
        register_purchase(self.session, self.beans.id, 1, self.beans.cost_price + 100)
        after = product_unit_costs(self.session, {self.cappuccino.id})[self.cappuccino.id]
        self.assertGreater(after, before)

    def test_optional_payable_is_created_with_the_purchase_total(self):
        due = date(2030, 1, 15)
        register_purchase(self.session, self.beans.id, 2, 40.0, "Torra Sul", due_date=due)
        payable = self.session.scalar(select(Payable))
        purchase = self.session.scalar(select(Purchase))
        self.assertEqual((payable.amount, payable.due_date, payable.category, payable.status),
                         (80.0, due, "Insumos", "Aberto"))
        self.assertIn("Torra Sul", payable.description)
        self.assertEqual(purchase.payable_id, payable.id)

    def test_no_payable_without_due_date(self):
        register_purchase(self.session, self.beans.id, 2, 40.0)
        self.assertIsNone(self.session.scalar(select(Payable)))

    def test_validations(self):
        with self.assertRaisesRegex(ValueError, "quantidade"):
            register_purchase(self.session, self.beans.id, 0, 10)
        with self.assertRaisesRegex(ValueError, "custo"):
            register_purchase(self.session, self.beans.id, 1, 0)
        with self.assertRaisesRegex(ValueError, "não encontrado"):
            register_purchase(self.session, 9999, 1, 10)
        with self.assertRaisesRegex(ValueError, "preparado na hora"):
            register_purchase(self.session, self.cappuccino.id, 1, 10)
        self.assertIsNone(self.session.scalar(select(Purchase)))

    def test_ready_product_without_stock_row_gets_one(self):
        water = Product(code="PRT900", name="Água 500ml", unit="un", cost_price=0, sale_price=5, requires_preparation=False)
        self.session.add(water)
        self.session.commit()
        register_purchase(self.session, water.id, 24, 1.5)
        self.session.refresh(water)
        self.assertEqual(self._stock(water), 24)
        self.assertEqual(water.cost_price, 1.5)


if __name__ == "__main__":
    unittest.main()
