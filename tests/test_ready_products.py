import unittest

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from database.connection import Base
from models.entities import OrderItem, Product, RecipeItem, Stock
from services.domain import (
    KIND_PREPARED, KIND_READY, KIND_SUPPLY, cancel_order, classify_products, create_order, open_cash,
    product_requires_preparation, update_order_status,
)
from tests.seed_data import seed_demo_data


class ReadyProductTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.session = Session(self.engine)
        seed_demo_data(self.session)
        open_cash(self.session, 0, "Turno teste")
        self.cappuccino = self.session.scalar(select(Product).where(Product.name == "Cappuccino"))
        self.water = self._product("PRT001", "Água mineral", price=4, cost=1.5, quantity=10, prepare=False)

    def tearDown(self):
        self.session.close()
        self.engine.dispose()

    def _product(self, code, name, price, cost=0.0, quantity=None, prepare=None) -> Product:
        product = Product(code=code, name=name, sale_price=price, cost_price=cost, unit="un",
                          requires_preparation=prepare)
        self.session.add(product)
        self.session.flush()
        if quantity is not None:
            self.session.add(Stock(product_id=product.id, quantity=quantity, minimum_quantity=2))
        self.session.commit()
        return product

    def _stock(self, product: Product) -> float:
        return self.session.scalar(select(Stock.quantity).where(Stock.product_id == product.id))

    def _ingredient_stock(self) -> float:
        recipe = self.session.scalar(select(RecipeItem).where(RecipeItem.product_id == self.cappuccino.id).limit(1))
        return self.session.scalar(select(Stock.quantity).where(Stock.product_id == recipe.ingredient_id))

    # ---- regra por produto

    def test_explicit_flag_wins_over_recipe(self):
        self.assertTrue(product_requires_preparation(self.session, self.cappuccino))  # legado: ficha técnica
        self.assertFalse(product_requires_preparation(self.session, self.water))
        self.cappuccino.requires_preparation = False
        self.assertFalse(product_requires_preparation(self.session, self.cappuccino))

    def test_classify_products(self):
        supply = self.session.scalar(select(Product).where(Product.code == "INS001"))
        kinds = classify_products(self.session, [self.cappuccino, self.water, supply])
        self.assertEqual(kinds[self.cappuccino.id], KIND_PREPARED)
        self.assertEqual(kinds[self.water.id], KIND_READY)
        self.assertEqual(kinds[supply.id], KIND_SUPPLY)

    # ---- pedido só com item pronto

    def test_ready_only_order_skips_the_kitchen_and_deducts_stock_now(self):
        order = create_order(self.session, [{"product_id": self.water.id, "quantity": 3}])
        self.assertEqual(order.status, "Finalizado")
        self.assertEqual(self._stock(self.water), 7)
        self.assertFalse(self.session.scalar(select(OrderItem.requires_preparation).where(OrderItem.order_id == order.id)))

    def test_ready_item_cannot_be_sold_without_stock(self):
        with self.assertRaisesRegex(ValueError, "Estoque insuficiente"):
            create_order(self.session, [{"product_id": self.water.id, "quantity": 11}])
        self.assertEqual(self._stock(self.water), 10)

    # ---- pedido misto

    def test_mixed_order_sends_only_prepared_items_to_the_kitchen(self):
        coffee_before = self._ingredient_stock()
        order = create_order(self.session, [{"product_id": self.cappuccino.id, "quantity": 1},
                                            {"product_id": self.water.id, "quantity": 2}])
        self.assertEqual(order.status, "Recebido")
        self.assertEqual(self._stock(self.water), 8)                  # pronto: baixou na hora
        self.assertEqual(self._ingredient_stock(), coffee_before)     # preparado: só baixa ao iniciar
        flags = {item.product_id: item.requires_preparation
                 for item in self.session.scalars(select(OrderItem).where(OrderItem.order_id == order.id))}
        self.assertEqual(flags, {self.cappuccino.id: True, self.water.id: False})

        update_order_status(self.session, order, "Em preparo")
        self.assertEqual(self._stock(self.water), 8)                  # não baixa duas vezes
        self.assertLess(self._ingredient_stock(), coffee_before)

    def test_cancelling_before_preparation_returns_only_ready_items(self):
        coffee_before = self._ingredient_stock()
        order = create_order(self.session, [{"product_id": self.cappuccino.id, "quantity": 1},
                                            {"product_id": self.water.id, "quantity": 2}])
        cancel_order(self.session, order, "Cliente desistiu", "Operador")
        self.assertEqual(self._stock(self.water), 10)
        self.assertEqual(self._ingredient_stock(), coffee_before)

    def test_cancelling_after_preparation_returns_everything_once(self):
        coffee_before = self._ingredient_stock()
        order = create_order(self.session, [{"product_id": self.cappuccino.id, "quantity": 1},
                                            {"product_id": self.water.id, "quantity": 2}])
        update_order_status(self.session, order, "Em preparo")
        cancel_order(self.session, order, "Cliente desistiu", "Operador")
        self.assertEqual(self._stock(self.water), 10)
        self.assertAlmostEqual(self._ingredient_stock(), coffee_before)

    # ---- preparado sem ficha técnica

    def test_prepared_product_without_recipe_asks_for_the_recipe(self):
        cake = self._product("PRD001", "Bolo do dia", price=9, prepare=True)
        with self.assertRaisesRegex(ValueError, "ficha técnica"):
            create_order(self.session, [{"product_id": cake.id, "quantity": 1}])

    def test_legacy_product_without_flag_and_without_recipe_still_sells_from_its_own_stock(self):
        legacy = self._product("LEG001", "Barra de cereal", price=5, quantity=4, prepare=None)
        order = create_order(self.session, [{"product_id": legacy.id, "quantity": 1}])
        self.assertEqual(order.status, "Finalizado")
        self.assertEqual(self._stock(legacy), 3)


if __name__ == "__main__":
    unittest.main()
