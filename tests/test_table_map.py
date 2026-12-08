import unittest
from datetime import timedelta

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from database.connection import Base
from models.entities import Comanda, ComandaOrder, Product
from services.domain import (
    cancel_order, close_comanda, create_order, open_cash, receive_comanda_payment, update_order_status,
)
from tests.seed_data import seed_demo_data
from services.tables import (
    CAN_CLOSE, EATING, FREE, PREPARING, SERVE, set_table_count, table_count, table_map, tables_needing_attention,
)
from utils.clock import local_now


class TableMapTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.session = Session(self.engine)
        seed_demo_data(self.session)
        open_cash(self.session, 0, "Turno")
        self.cappuccino = self.session.scalar(select(Product).where(Product.name == "Cappuccino"))

    def tearDown(self):
        self.session.close()
        self.engine.dispose()

    def _order(self, table, comanda_id=None):
        return create_order(self.session, [{"product_id": self.cappuccino.id, "quantity": 1}],
                            table_number=table, comanda_id=comanda_id)

    def _advance(self, order, *statuses):
        for status in statuses:
            update_order_status(self.session, order, status)

    def _state(self, number):
        return next(table for table in table_map(self.session) if table.number == number)

    def test_default_count_and_all_tables_free(self):
        tables = table_map(self.session)
        self.assertEqual(table_count(self.session), 5)
        self.assertEqual([table.number for table in tables], [1, 2, 3, 4, 5])
        self.assertTrue(all(table.state == FREE and not table.occupied for table in tables))

    def test_table_is_busy_as_soon_as_the_order_is_placed_even_before_a_comanda_exists(self):
        self._order(2)
        table = self._state(2)
        self.assertEqual(table.state, PREPARING)
        self.assertIsNone(table.comanda_id)
        self.assertTrue(table.occupied)
        self.assertEqual(self._state(1).state, FREE)

    def test_state_follows_the_order_lifecycle(self):
        order = self._order(3)
        self._advance(order, "Em preparo")
        self.assertEqual(self._state(3).state, PREPARING)
        self._advance(order, "Pronto")
        self.assertEqual(self._state(3).state, SERVE)
        self.assertEqual(self._state(3).orders_ready, 1)
        self._advance(order, "Entregue")
        self.assertEqual(self._state(3).state, EATING)
        self._advance(order, "Finalizado")
        table = self._state(3)
        self.assertEqual(table.state, CAN_CLOSE)
        self.assertIsNotNone(table.comanda_id)
        self.assertGreater(table.total, 0)
        close_comanda(self.session, self.session.get(Comanda, table.comanda_id), "Pix")
        self.assertEqual(self._state(3).state, FREE)

    def test_cancelled_order_is_ignored_and_does_not_block_payment(self):
        first = self._order(4)
        self._advance(first, "Em preparo", "Pronto", "Entregue", "Finalizado")
        comanda = self.session.scalar(select(Comanda).where(Comanda.table_number == 4))
        second = self._order(4, comanda_id=comanda.id)
        self.assertEqual(self._state(4).state, PREPARING)
        cancel_order(self.session, second, "Cliente desistiu")
        self.assertEqual(self._state(4).state, CAN_CLOSE)
        received = receive_comanda_payment(self.session, comanda, "Pix", self.session.get(Comanda, comanda.id).total)
        self.assertTrue(received["closed"])

    def test_two_orders_for_a_free_table_share_one_comanda_on_finalization(self):
        first = self._order(1)
        second = self._order(1)
        self._advance(first, "Em preparo", "Pronto", "Entregue", "Finalizado")
        self._advance(second, "Em preparo", "Pronto", "Entregue", "Finalizado")   # antes: ValueError de mesa ocupada
        comandas = self.session.scalars(select(Comanda).where(Comanda.table_number == 1)).all()
        self.assertEqual(len(comandas), 1)
        self.assertEqual(self.session.scalars(select(ComandaOrder).where(ComandaOrder.comanda_id == comandas[0].id)).all().__len__(), 2)
        self.assertAlmostEqual(comandas[0].total, first.total + second.total)

    def test_attention_list_puts_serve_before_close(self):
        ready = self._order(2)
        self._advance(ready, "Em preparo", "Pronto")
        done = self._order(5)
        self._advance(done, "Em preparo", "Pronto", "Entregue", "Finalizado")
        urgent = tables_needing_attention(table_map(self.session))
        self.assertEqual([(table.number, table.state) for table in urgent], [(2, SERVE), (5, CAN_CLOSE)])

    def test_minutes_open_counts_from_creation(self):
        order = self._order(2)
        later = local_now() + timedelta(minutes=37)
        table = next(item for item in table_map(self.session, now=later) if item.number == 2)
        self.assertGreaterEqual(table.minutes_open, 37)
        self.assertEqual(order.table_number, 2)

    def test_table_count_is_configurable_and_enforced(self):
        with self.assertRaisesRegex(ValueError, "Mesa inválida"):
            self._order(7)
        set_table_count(self.session, 8, "Gerente")
        self.assertEqual(table_count(self.session), 8)
        self.assertEqual(len(table_map(self.session)), 8)
        self._order(7)
        self.assertEqual(self._state(7).state, PREPARING)

    def test_table_count_validation_and_cannot_drop_below_an_open_table(self):
        for invalid in (0, 41, 2.5):
            with self.assertRaises(ValueError):
                set_table_count(self.session, invalid)
        set_table_count(self.session, 8)
        order = self._order(7)
        self._advance(order, "Em preparo", "Pronto", "Entregue", "Finalizado")
        with self.assertRaisesRegex(ValueError, "07"):
            set_table_count(self.session, 5)
        self.assertEqual(table_count(self.session), 8)


if __name__ == "__main__":
    unittest.main()
