"""Regressões encontradas na revisão de pages/reports.py e services/insights.py."""
import unittest
from datetime import date, datetime, timedelta

from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session

from database.connection import Base
from models.entities import CashMovement, Comanda, ComandaPayment, Order, Payable, Product
from pages.reports import _daily_sales_dataframe, _dre_figures
from services.domain import create_order, open_cash, receive_comanda_payment, update_order_status
from services.insights import collect_insights, rule_peak_hour, rule_prep_time
from tests.seed_data import seed_demo_data
from utils.clock import local_today

TODAY = date(2026, 12, 3)


class ReportsReviewTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.session = Session(self.engine)
        seed_demo_data(self.session)

    def tearDown(self):
        self.session.close()
        self.engine.dispose()

    def test_partial_payment_from_a_previous_day_is_not_lost(self):
        open_cash(self.session, 0, "Operador")
        product = self.session.scalar(select(Product).where(Product.name == "Café coado"))
        order = create_order(self.session, [{"product_id": product.id, "quantity": 2}], customer_name="Ana")
        for status in ("Em preparo", "Pronto", "Entregue", "Finalizado"):
            update_order_status(self.session, order, status)
        comanda = self.session.scalar(select(Comanda).where(Comanda.status == "Aberta"))
        total = float(comanda.total)
        receive_comanda_payment(self.session, comanda, "Dinheiro", 1.00, "Operador")
        yesterday = datetime.combine(local_today() - timedelta(days=1), datetime.min.time()).replace(hour=22)
        for model in (ComandaPayment, CashMovement):
            for row in self.session.scalars(select(model)):
                row.created_at = yesterday  # o pagamento parcial aconteceu ontem
        self.session.commit()
        receive_comanda_payment(self.session, comanda, "Pix", total - 1.00, "Operador")

        frame, summary = _daily_sales_dataframe(self.session, local_today())
        self.assertAlmostEqual(summary["total"], total)
        self.assertEqual(frame.iloc[0]["Forma de pagamento"], "Dinheiro + Pix")

    def test_dre_expenses_follow_the_payment_date(self):
        # Conta de janeiro paga em fevereiro: é despesa paga em fevereiro.
        self.session.add(Payable(description="Aluguel", category="Aluguel", amount=500,
                                 competence=date(2026, 1, 1), due_date=date(2026, 1, 10), status="Pago",
                                 paid_at=datetime(2026, 2, 5, 10)))
        self.session.commit()
        self.assertEqual(_dre_figures(self.session, date(2026, 1, 1), date(2026, 1, 31))["expenses"], 0)
        self.assertEqual(_dre_figures(self.session, date(2026, 2, 1), date(2026, 2, 28))["expenses"], 500)


class InsightWindowTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.session = Session(self.engine)
        seed_demo_data(self.session)

    def tearDown(self):
        self.session.close()
        self.engine.dispose()

    def test_window_has_exactly_30_days(self):
        self.session.add(Order(status="Finalizado", total=10, created_at=datetime(2026, 11, 3, 9)))   # 31º dia
        self.session.add(Order(status="Finalizado", total=10, created_at=datetime(2026, 11, 4, 15)))  # 30º dia
        self.session.commit()
        insight = rule_peak_hour(self.session, TODAY)[0]
        self.assertEqual(insight.highlight, "15h")
        self.assertIn("com 1 pedido(s)", insight.what)

    def test_prep_time_ignores_orders_after_the_reference_day(self):
        started = datetime(2026, 12, 2, 10)
        self.session.add(Order(status="Finalizado", total=10, created_at=started, started_at=started,
                               ready_at=started + timedelta(minutes=10)))
        later = datetime(2026, 12, 10, 10)
        self.session.add(Order(status="Finalizado", total=10, created_at=later, started_at=later,
                               ready_at=later + timedelta(minutes=50)))
        self.session.commit()
        insight = rule_prep_time(self.session, TODAY)[0]
        self.assertEqual(insight.highlight, "10 min")

    def test_one_failing_rule_does_not_hide_the_others(self):
        import services.insights as insights

        def broken(session, today):
            raise RuntimeError("falha simulada")

        self.session.add(Payable(description="Aluguel", category="Aluguel", amount=900,
                                 competence=TODAY, due_date=TODAY - timedelta(days=1), status="Aberto"))
        self.session.commit()
        original = insights.RULES
        insights.RULES = (broken, *original)
        try:
            keys = {item.key for item in collect_insights(self.session, TODAY)}
        finally:
            insights.RULES = original
        self.assertIn("payables_overdue", keys)

    def test_collect_insights_query_budget(self):
        statements = []
        event.listen(self.engine, "before_cursor_execute", lambda *args: statements.append(args[2]))
        collect_insights(self.session, TODAY)
        self.assertLessEqual(len(statements), 18, statements)


if __name__ == "__main__":
    unittest.main()
