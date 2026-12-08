import unittest
from datetime import date, datetime, timedelta

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from streamlit.testing.v1 import AppTest

from database.connection import Base
from models.entities import Comanda, Order, OrderItem, Payable, Product
from services.insights import (
    CRITICAL, INFO, OPPORTUNITY, SEVERITY_ORDER, WARNING, collect_insights, rule_combo, rule_discounts,
    rule_margin, rule_payables, rule_sales_vs_last_week, week_comparison_window,
)
from tests.seed_data import seed_demo_data

TODAY = date(2026, 12, 3)  # quinta-feira


def _at(day: date, hour: int = 12) -> datetime:
    return datetime(day.year, day.month, day.day, hour, 0)


class InsightRulesTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.session = Session(self.engine)
        seed_demo_data(self.session)
        self.products = self.session.scalars(select(Product).where(Product.sale_price > 0).limit(4)).all()

    def tearDown(self):
        self.session.close()
        self.engine.dispose()

    def _order(self, day: date, total: float, product=None, quantity: int = 1) -> Order:
        order = Order(status="Finalizado", total=total, created_at=_at(day))
        self.session.add(order)
        self.session.flush()
        if product is not None:
            self.session.add(OrderItem(order_id=order.id, product_id=product.id, quantity=quantity,
                                       unit_price=total / quantity))
        self.session.commit()
        return order

    # ---- vendas

    def test_week_comparison_uses_the_same_weekdays(self):
        monday = date(2026, 12, 7)
        self.assertEqual(week_comparison_window(monday), (monday, monday, date(2026, 11, 30), date(2026, 11, 30)))
        self.assertEqual(week_comparison_window(TODAY),
                         (date(2026, 11, 30), TODAY, date(2026, 11, 23), date(2026, 11, 26)))

    def test_early_week_is_not_compared_against_a_whole_previous_week(self):
        # Semana passada inteira vendeu 700 (100/dia); esta semana, em 4 dias, vendeu 400 (100/dia): igual.
        for offset in range(7):
            self._order(date(2026, 11, 23) + timedelta(days=offset), 100)
        for offset in range(4):
            self._order(date(2026, 11, 30) + timedelta(days=offset), 100)
        insight = rule_sales_vs_last_week(self.session, TODAY)[0]
        self.assertEqual(insight.highlight, "+0%")
        self.assertEqual(insight.severity, INFO)

    def test_real_drop_is_flagged(self):
        for offset in range(4):
            self._order(date(2026, 11, 23) + timedelta(days=offset), 100)
            self._order(date(2026, 11, 30) + timedelta(days=offset), 50)
        insight = rule_sales_vs_last_week(self.session, TODAY)[0]
        self.assertEqual(insight.severity, WARNING)
        self.assertEqual(insight.highlight, "-50%")

    def test_combo_requires_more_than_popularity(self):
        first, second, third = self.products[:3]
        for _ in range(4):  # first+second sempre juntos
            order = self._order(TODAY - timedelta(days=2), 20, first)
            self.session.add(OrderItem(order_id=order.id, product_id=second.id, quantity=1, unit_price=5))
        for _ in range(6):  # third aparece sozinho
            self._order(TODAY - timedelta(days=1), 10, third)
        self.session.commit()
        insight = rule_combo(self.session, TODAY)[0]
        self.assertEqual(insight.severity, OPPORTUNITY)
        self.assertIn(first.name, insight.what)
        self.assertIn(second.name, insight.what)
        self.assertNotIn(third.name, insight.what)

    def test_low_margin_product_is_flagged_and_missing_cost_is_reported(self):
        # Produtos novos, sem ficha técnica: o custo unitário é o próprio cost_price.
        cheap = Product(code="T-MARGEM", name="Item margem baixa", sale_price=10, cost_price=8, unit="un")
        no_cost = Product(code="T-SEMCUSTO", name="Item sem custo", sale_price=10, cost_price=0, unit="un")
        self.session.add_all([cheap, no_cost])
        self.session.commit()
        self._order(TODAY - timedelta(days=1), 100, cheap, quantity=10)   # custo 80 de 100 => margem 20%
        self._order(TODAY - timedelta(days=1), 50, no_cost, quantity=5)
        keys = {item.key: item for item in rule_margin(self.session, TODAY)}
        self.assertIn("margin_low", keys)
        self.assertIn(cheap.name, keys["margin_low"].what)
        self.assertEqual(keys["margin_low"].highlight, "20%")
        self.assertIn("margin_missing_cost", keys)
        self.assertIn(no_cost.name, keys["margin_missing_cost"].what)
        self.assertNotIn(no_cost.name, keys["margin_low"].what)

    # ---- financeiro

    def test_overdue_payables_are_critical_and_formatted_in_brazilian_style(self):
        self.session.add(Payable(description="Aluguel", category="Aluguel", amount=1234.56,
                                 competence=TODAY, due_date=TODAY - timedelta(days=3), status="Aberto"))
        self.session.add(Payable(description="Internet", category="Internet", amount=100,
                                 competence=TODAY, due_date=TODAY + timedelta(days=2), status="Aberto"))
        self.session.commit()
        by_key = {item.key: item for item in rule_payables(self.session, TODAY)}
        self.assertEqual(by_key["payables_overdue"].severity, CRITICAL)
        self.assertIn("R$ 1.234,56", by_key["payables_overdue"].what)
        self.assertEqual(by_key["payables_soon"].severity, WARNING)

    def test_discount_rule_flags_heavy_discounting_and_missing_reasons(self):
        for index in range(4):
            self.session.add(Comanda(status="Fechada", total=100, discount=10 if index < 2 else 0,
                                     discount_by="Ana" if index < 2 else "", discount_reason="",
                                     closed_at=_at(TODAY - timedelta(days=index))))
        self.session.commit()
        insight = rule_discounts(self.session, TODAY)[0]
        self.assertEqual(insight.severity, WARNING)  # 20 de 400 = 5%
        self.assertIn("Ana", insight.what)
        self.assertIn("2 sem motivo", insight.what)
        self.assertEqual(insight.destination, "Comandas")

    def test_light_discounting_is_informational(self):
        for index in range(30):
            self.session.add(Comanda(status="Fechada", total=100, discount=1 if index == 0 else 0,
                                     discount_by="Ana", discount_reason="cortesia",
                                     closed_at=_at(TODAY - timedelta(days=index % 20))))
        self.session.commit()
        self.assertEqual(rule_discounts(self.session, TODAY)[0].severity, INFO)

    # ---- conjunto

    def test_collect_is_sorted_by_severity_with_unique_keys(self):
        self.session.add(Payable(description="Aluguel", category="Aluguel", amount=900,
                                 competence=TODAY, due_date=TODAY - timedelta(days=1), status="Aberto"))
        self._order(TODAY, 80, self.products[0], quantity=2)
        self.session.commit()
        insights = collect_insights(self.session, TODAY)
        keys = [item.key for item in insights]
        self.assertEqual(len(keys), len(set(keys)))
        ranks = [SEVERITY_ORDER[item.severity] for item in insights]
        self.assertEqual(ranks, sorted(ranks))
        self.assertEqual(insights[0].severity, CRITICAL)


def _intelligence_app():
    import streamlit as st
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import StaticPool

    from database.connection import Base
    from pages import intelligence
    from services.demo_data import populate_demo_data

    @st.cache_resource
    def _engine():
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        with Session(engine) as seed_session:
            populate_demo_data(seed_session)
        return engine

    st.session_state["_visible_pages"] = ["Estoque", "Financeiro", "Relatórios", "Comandas", "Cozinha"]
    with Session(_engine()) as session:
        intelligence.render(session)


class IntelligencePageTests(unittest.TestCase):
    def test_page_renders_filters_and_dismisses(self):
        app = AppTest.from_function(_intelligence_app, default_timeout=120).run()
        self.assertEqual(len(app.exception), 0, [e.value for e in app.exception])
        cards = [element.value for element in app.markdown if "insight-card" in element.value]
        self.assertGreater(len(cards), 0)
        # Cada insight tem botão para dispensar; dispensar um remove o cartão.
        dismiss_keys = [button.key for button in app.button if str(button.key).startswith("intelligence.dismiss.")]
        self.assertEqual(len(dismiss_keys), len(cards))
        app.button(key=dismiss_keys[0]).click().run()
        remaining = [element.value for element in app.markdown if "insight-card" in element.value]
        self.assertEqual(len(remaining), len(cards) - 1)
        self.assertEqual(len(app.exception), 0)
        app.button(key="intelligence.restore").click().run()
        restored = [element.value for element in app.markdown if "insight-card" in element.value]
        self.assertEqual(len(restored), len(cards))

    def test_action_button_navigates_to_the_module(self):
        app = AppTest.from_function(_intelligence_app, default_timeout=120).run()
        go_keys = [button.key for button in app.button if str(button.key).startswith("intelligence.go.")]
        self.assertTrue(go_keys)
        app.button(key=go_keys[0]).click().run()
        self.assertIn(app.session_state["active_page"], {"Estoque", "Financeiro", "Relatórios", "Comandas", "Cozinha"})


if __name__ == "__main__":
    unittest.main()
