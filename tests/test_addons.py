import unittest

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from database.connection import Base
from models.entities import Addon, OrderItem, OrderItemAddon, Product, RecipeItem, Stock
from services.domain import cancel_order, create_order, open_cash, update_order_status
from tests.seed_data import seed_demo_data


class AddonTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.session = Session(self.engine)
        seed_demo_data(self.session)
        open_cash(self.session, 0, "Turno")
        self.cappuccino = self.session.scalar(select(Product).where(Product.name == "Cappuccino"))
        self.beans = self.session.scalar(select(Product).where(Product.code == "INS001"))
        self.shot = Addon(name="Shot extra", price=3.0, ingredient_id=self.beans.id, ingredient_quantity=0.009)
        self.vegetal = Addon(name="Leite vegetal", price=2.0)
        self.session.add_all([self.shot, self.vegetal])
        self.session.commit()

    def tearDown(self):
        self.session.close()
        self.engine.dispose()

    def _beans(self) -> float:
        return self.session.scalar(select(Stock.quantity).where(Stock.product_id == self.beans.id))

    def _recipe_beans(self) -> float:
        return self.session.scalar(select(RecipeItem.quantity).where(
            RecipeItem.product_id == self.cappuccino.id, RecipeItem.ingredient_id == self.beans.id))

    def _line(self, quantity=1, addons=()):
        return {"product_id": self.cappuccino.id, "quantity": quantity, "addons": list(addons)}

    # ---- preço

    def test_addons_are_charged_per_unit_and_snapshotted(self):
        order = create_order(self.session, [self._line(2, [self.shot.id, self.vegetal.id])])
        self.assertAlmostEqual(order.total, (12 + 3 + 2) * 2)
        item = self.session.scalar(select(OrderItem).where(OrderItem.order_id == order.id))
        self.assertAlmostEqual(item.unit_price, 17)
        saved = self.session.scalars(select(OrderItemAddon).where(OrderItemAddon.order_item_id == item.id)).all()
        self.assertEqual({(row.name, row.price) for row in saved}, {("Shot extra", 3.0), ("Leite vegetal", 2.0)})
        self.shot.price = 10                                   # mudar o preço depois não altera pedidos antigos
        self.session.commit()
        self.assertAlmostEqual(self.session.get(type(order), order.id).total, 34)
        self.assertEqual(self.session.scalar(select(OrderItemAddon.price).where(
            OrderItemAddon.name == "Shot extra")), 3.0)

    def test_order_without_addons_is_unchanged(self):
        order = create_order(self.session, [{"product_id": self.cappuccino.id, "quantity": 1}])
        self.assertAlmostEqual(order.total, 12)
        self.assertEqual(self.session.scalars(select(OrderItemAddon)).all(), [])

    def test_same_addon_listed_twice_is_charged_once(self):
        order = create_order(self.session, [self._line(1, [self.shot.id, self.shot.id])])
        self.assertAlmostEqual(order.total, 15)

    def test_inactive_or_unknown_addon_is_rejected(self):
        self.vegetal.active = False
        self.session.commit()
        with self.assertRaisesRegex(ValueError, "Adicional indisponível"):
            create_order(self.session, [self._line(1, [self.vegetal.id])])
        with self.assertRaisesRegex(ValueError, "Adicional indisponível"):
            create_order(self.session, [self._line(1, [9999])])

    # ---- estoque

    def test_addon_ingredient_is_deducted_when_preparation_starts_and_restored_on_cancel(self):
        before = self._beans()
        order = create_order(self.session, [self._line(2, [self.shot.id])])
        self.assertAlmostEqual(self._beans(), before)                                 # nada baixa antes do preparo
        update_order_status(self.session, order, "Em preparo")
        expected = 2 * (self._recipe_beans() + 0.009)                                 # receita + adicional, por unidade
        self.assertAlmostEqual(self._beans(), before - expected)
        cancel_order(self.session, order, "Cliente desistiu", "Operador")
        self.assertAlmostEqual(self._beans(), before)

    def test_cancelling_before_preparation_does_not_restore_what_was_never_deducted(self):
        before = self._beans()
        order = create_order(self.session, [self._line(1, [self.shot.id])])
        cancel_order(self.session, order, "Cliente desistiu", "Operador")
        self.assertAlmostEqual(self._beans(), before)

    def test_addon_without_ingredient_does_not_touch_stock(self):
        before = self._beans()
        order = create_order(self.session, [self._line(1, [self.vegetal.id])])
        update_order_status(self.session, order, "Em preparo")
        self.assertAlmostEqual(self._beans(), before - self._recipe_beans())

    def test_insufficient_addon_ingredient_blocks_the_order(self):
        stock = self.session.scalar(select(Stock).where(Stock.product_id == self.beans.id))
        stock.quantity = self._recipe_beans() * 2 + 0.005     # cobre a receita, mas não o shot extra
        self.session.commit()
        create_order(self.session, [self._line(2)])           # sem adicional passa
        with self.assertRaisesRegex(ValueError, "Estoque insuficiente"):
            create_order(self.session, [self._line(2, [self.shot.id])])


if __name__ == "__main__":
    unittest.main()
