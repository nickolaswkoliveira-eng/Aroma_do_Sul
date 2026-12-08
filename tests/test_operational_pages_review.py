"""Regressões da revisão de pages/dashboard.py, pages/orders.py, pages/kitchen.py e pages/finance.py."""
import unittest
from datetime import date, datetime, timedelta

from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session

from database.connection import Base
from models.entities import CashMovement, CashSession, Order, OrderItem, Product
from pages.dashboard import _average_production_minutes, _sales_by_day, _slow_orders
from pages.orders import _order_counters, _sales_ranking, _with_auto_print
from tests.seed_data import seed_demo_data
from utils.clock import local_today


class OperationalPagesTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.session = Session(self.engine)
        seed_demo_data(self.session)
        self.cash = CashSession(operator="Ana")
        self.session.add(self.cash)
        self.session.commit()

    def tearDown(self):
        self.session.close()
        self.engine.dispose()

    def _count_statements(self) -> list:
        statements = []
        event.listen(self.engine, "before_cursor_execute", lambda *args: statements.append(args[2]))
        return statements

    def test_sales_by_day_fills_gaps_and_uses_one_query(self):
        today = date(2026, 12, 3)
        for day, amount in ((today, 30), (today - timedelta(days=2), 12.5)):
            self.session.add(CashMovement(cash_session_id=self.cash.id, movement_type="Entrada", method="Pix",
                                          amount=amount, description="Comanda #1",
                                          created_at=datetime.combine(day, datetime.min.time()).replace(hour=23)))
        self.session.add(CashMovement(cash_session_id=self.cash.id, movement_type="Entrada", method="Pix",
                                      amount=999, description="Suprimento", created_at=datetime(2026, 12, 3, 9)))
        self.session.commit()
        statements = self._count_statements()
        self.assertEqual(_sales_by_day(self.session, today - timedelta(days=3), today), [0.0, 12.5, 0.0, 30.0])
        self.assertEqual(len(statements), 1)

    def test_slow_order_started_yesterday_is_still_flagged(self):
        now = datetime(2026, 12, 3, 0, 20)
        started = now - timedelta(minutes=45)  # criado e iniciado ontem, às 23h35
        self.session.add(Order(status="Em preparo", total=10, created_at=started, started_at=started))
        self.session.add(Order(status="Em preparo", total=10, created_at=now, started_at=now))
        self.session.commit()
        self.assertEqual(_slow_orders(self.session, now, 15), 1)

    def test_average_production_ignores_cancelled_orders(self):
        today = local_today()
        moment = datetime.combine(today, datetime.min.time()).replace(hour=10)
        self.session.add(Order(status="Finalizado", total=10, created_at=moment, started_at=moment,
                               ready_at=moment + timedelta(minutes=10)))
        self.session.add(Order(status="Cancelado", total=10, created_at=moment, started_at=moment,
                               ready_at=moment + timedelta(minutes=90)))
        self.session.commit()
        self.assertAlmostEqual(_average_production_minutes(self.session, today), 10)

    def test_order_counters_in_a_single_query(self):
        now = datetime.combine(local_today(), datetime.min.time()).replace(hour=12)
        self.session.add_all([
            Order(status="Recebido", total=1, created_at=now),
            Order(status="Em preparo", total=1, created_at=now),
            Order(status="Finalizado", total=1, created_at=now, finished_at=now),
            Order(status="Finalizado", total=1, created_at=now - timedelta(days=1),
                  finished_at=now - timedelta(days=1)),
        ])
        self.session.commit()
        statements = self._count_statements()
        self.assertEqual(_order_counters(self.session), (2, 1, 1))
        self.assertEqual(len(statements), 1)

    def test_sales_ranking_ignores_old_and_cancelled_orders(self):
        products = self.session.scalars(select(Product).where(Product.sale_price > 0).limit(3)).all()
        today = date(2026, 12, 3)
        for product, status, created in (
            (products[0], "Finalizado", datetime(2026, 12, 2, 10)),
            (products[1], "Cancelado", datetime(2026, 12, 2, 10)),
            (products[2], "Finalizado", datetime(2026, 10, 1, 10)),  # fora da janela de 30 dias
        ):
            order = Order(status=status, total=5, created_at=created)
            self.session.add(order)
            self.session.flush()
            self.session.add(OrderItem(order_id=order.id, product_id=product.id, quantity=3, unit_price=5))
        self.session.commit()
        popular, last_sold = _sales_ranking(self.session, today)
        self.assertEqual(popular, {products[0].id})
        self.assertEqual(set(last_sold), {products[0].id})

    def test_auto_print_script_is_added_once(self):
        html = _with_auto_print("<html><body>x</body></html>")
        self.assertEqual(html.count("window.print()"), 1)
        self.assertTrue(html.endswith("</script></body></html>"))


if __name__ == "__main__":
    unittest.main()
