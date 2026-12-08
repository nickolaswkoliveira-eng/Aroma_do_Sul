"""Itens P0 e 13 da auditoria de UI/UX: desfazer na cozinha, contagem all-day e setas de tendência.

Os testes de tela (cancelar, desfazer, preferências) estão em test_kitchen_stations.py, num banco isolado.
"""
import unittest
from datetime import timedelta

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from database.connection import Base
from models.entities import Audit, Order, Product, Stock
from pages.dashboard import trend_delta
from pages.kitchen import Line, all_day_counts
from services.domain import cancel_order, create_order, open_cash, undo_order_status, update_order_status
from tests.seed_data import seed_demo_data


class UndoOrderStatusTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.session = Session(self.engine)
        seed_demo_data(self.session)
        open_cash(self.session, 0, "Turno")
        self.cappuccino = self.session.scalar(select(Product).where(Product.name == "Cappuccino"))
        self.beans = self.session.scalar(select(Product).where(Product.code == "INS001"))

    def tearDown(self):
        self.session.close()
        self.engine.dispose()

    def _beans(self) -> float:
        return self.session.scalar(select(Stock.quantity).where(Stock.product_id == self.beans.id))

    def _order(self) -> Order:
        return create_order(self.session, [{"product_id": self.cappuccino.id, "quantity": 2}])

    def test_undo_start_returns_ingredients_and_restart_consumes_again(self):
        before = self._beans()
        order = self._order()
        update_order_status(self.session, order, "Em preparo")
        consumed = before - self._beans()
        self.assertGreater(consumed, 0)
        self.assertEqual(undo_order_status(self.session, order, "Em preparo", "Cozinha"), "Recebido")
        self.assertAlmostEqual(self._beans(), before)
        self.assertIsNone(self.session.get(Order, order.id).started_at)
        update_order_status(self.session, order, "Em preparo")                 # baixa de novo, sem duplicar
        self.assertAlmostEqual(self._beans(), before - consumed)
        self.assertTrue(self.session.scalar(select(Audit.id).where(Audit.action == "Status do pedido desfeito")))

    def test_undo_ready_and_delivered_go_back_one_step_without_touching_stock(self):
        order = self._order()
        for status in ("Em preparo", "Pronto", "Entregue"):
            update_order_status(self.session, order, status)
        stock = self._beans()
        self.assertEqual(undo_order_status(self.session, order, "Entregue"), "Pronto")
        self.assertIsNone(self.session.get(Order, order.id).delivered_at)
        self.assertEqual(undo_order_status(self.session, order, "Pronto"), "Em preparo")
        self.assertIsNone(self.session.get(Order, order.id).ready_at)
        self.assertAlmostEqual(self._beans(), stock)

    def test_undo_is_refused_after_the_window(self):
        order = self._order()
        update_order_status(self.session, order, "Em preparo")
        order.started_at = order.started_at - timedelta(seconds=30)
        self.session.commit()
        with self.assertRaisesRegex(ValueError, "prazo"):
            undo_order_status(self.session, order, "Em preparo")
        self.assertEqual(self.session.get(Order, order.id).status, "Em preparo")

    def test_undo_is_refused_when_order_moved_on_or_is_final(self):
        order = self._order()
        update_order_status(self.session, order, "Em preparo")
        update_order_status(self.session, order, "Pronto")
        with self.assertRaisesRegex(ValueError, "mudou de etapa"):
            undo_order_status(self.session, order, "Em preparo")            # o toque era de outra etapa
        cancelled = self._order()
        cancel_order(self.session, cancelled, "Cliente desistiu")
        with self.assertRaisesRegex(ValueError, "mudou de etapa"):
            undo_order_status(self.session, cancelled, "Cancelado")
        received = self._order()
        with self.assertRaisesRegex(ValueError, "mudou de etapa"):
            undo_order_status(self.session, received, "Recebido")           # nada para desfazer


class KitchenAllDayTests(unittest.TestCase):
    def test_counts_only_items_to_produce_for_the_station(self):
        orders = [Order(id=1, status="Recebido"), Order(id=2, status="Em preparo"), Order(id=3, status="Pronto")]
        lines = {
            1: [Line(2, "Cappuccino", "", True, "Bar"), Line(1, "Água", "", False, "Bar")],
            2: [Line(1, "Cappuccino", "", True, "Bar"), Line(3, "Pão de queijo", "", True, "Forno")],
            3: [Line(5, "Cappuccino", "", True, "Bar")],                       # já pronto: não conta
        }
        self.assertEqual(all_day_counts(orders, lines), [("Cappuccino", 3), ("Pão de queijo", 3)])
        self.assertEqual(all_day_counts(orders, lines, "Forno"), [("Pão de queijo", 3)])
        self.assertEqual(all_day_counts([], {}), [])


class TrendDeltaTests(unittest.TestCase):
    def test_drop_starts_with_minus_so_streamlit_paints_it_red(self):
        self.assertEqual(trend_delta(-0.12, "vs ontem"), "-12% vs ontem")
        self.assertEqual(trend_delta(0.2, "vs ontem"), "+20% vs ontem")
        self.assertNotIn("↓", trend_delta(-0.5, "vs ontem"))


if __name__ == "__main__":
    unittest.main()
