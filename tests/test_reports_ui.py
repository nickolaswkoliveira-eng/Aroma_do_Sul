import unittest

from streamlit.testing.v1 import AppTest

REPORTS = ("Vendas", "Produtos", "Horários", "Caixa", "Estoque", "Financeiro", "DRE")
PERIODS = ("Dia", "Semana", "Mês", "Ano", "Personalizado")


def _reports_app():
    """App de teste: relatórios sobre uma base em memória com 90 dias de dados de demonstração."""
    import streamlit as st
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import StaticPool

    from database.connection import Base
    from pages import reports
    from services.demo_data import populate_demo_data

    @st.cache_resource
    def _engine():
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        with Session(engine) as seed_session:
            populate_demo_data(seed_session)
        return engine

    with Session(_engine()) as session:
        reports.render(session)


class ReportsUiTests(unittest.TestCase):
    def _app(self) -> AppTest:
        app = AppTest.from_function(_reports_app, default_timeout=120).run()
        self.assertEqual(len(app.exception), 0, [e.value for e in app.exception])
        return app

    def test_all_reports_render_for_every_period(self):
        app = self._app()
        for report in REPORTS:
            app.segmented_control(key="reports.picker").set_value(report).run()
            self.assertEqual(app.session_state["report_section"], report)
            self.assertEqual(len(app.exception), 0, f"{report}: {[e.value for e in app.exception]}")
            if report in ("Horários", "Estoque"):
                continue  # não usam o seletor de período
            for period in PERIODS:
                app.segmented_control(key="reports.period").set_value(period).run()
                self.assertEqual(
                    len(app.exception), 0, f"{report}/{period}: {[e.value for e in app.exception]}")

    def test_sales_views_and_filters(self):
        app = self._app()
        app.segmented_control(key="reports.period").set_value("Ano").run()
        for view in ("Evolução", "Acumulado", "Por pagamento"):
            app.segmented_control(key="reports.sales_view").set_value(view).run()
            self.assertEqual(len(app.exception), 0, f"{view}: {[e.value for e in app.exception]}")
        cards = "\n".join(element.value for element in app.markdown)
        for label in ("Faturamento", "Descontos", "Ticket médio", "Pedidos"):
            self.assertIn(f'<div class="panel-label">{label}</div>', cards)
        # Há dados de demonstração: o período anual tem faturamento e a tabela de comandas aparece.
        self.assertGreater(len(app.dataframe), 0)
        self.assertEqual(sum(1 for element in app.subheader if element.value == "Comandas fechadas"), 1)

    def test_dre_discount_comes_from_closed_comandas(self):
        from sqlalchemy import create_engine, func, select
        from sqlalchemy.orm import Session
        from sqlalchemy.pool import StaticPool

        from database.connection import Base
        from models.entities import Comanda
        from pages.reports import _dre_figures
        from services.demo_data import populate_demo_data
        from utils.clock import local_today

        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        with Session(engine) as session:
            populate_demo_data(session)
            comanda = session.scalar(select(Comanda).where(Comanda.status == "Fechada").limit(1))
            self.assertIsNotNone(comanda)
            comanda.discount = 5.0
            session.commit()
            day = comanda.closed_at.date()
            expected = float(session.scalar(select(func.coalesce(func.sum(Comanda.discount), 0)).where(
                Comanda.status == "Fechada", func.date(Comanda.closed_at) == day)) or 0)
            figures = _dre_figures(session, day, day)
            self.assertGreaterEqual(figures["discounts"], 5.0)
            self.assertAlmostEqual(figures["discounts"], expected)
            self.assertAlmostEqual(figures["net"], figures["gross"] - figures["discounts"])
            self.assertAlmostEqual(figures["operating"], figures["net"] - figures["costs"] - figures["expenses"])
            self.assertLessEqual(day, local_today())
        engine.dispose()

    def test_product_report_sort_options(self):
        app = self._app()
        app.segmented_control(key="reports.picker").set_value("Produtos").run()
        app.segmented_control(key="reports.period").set_value("Ano").run()
        for sort_by in ("Unidades", "Faturamento", "Lucro", "Margem"):
            app.segmented_control(key="reports.products_sort").set_value(sort_by).run()
            self.assertEqual(len(app.exception), 0, f"{sort_by}: {[e.value for e in app.exception]}")

    def test_peak_report_views_and_windows(self):
        app = self._app()
        app.segmented_control(key="reports.picker").set_value("Horários").run()
        for window in ("7 dias", "15 dias", "30 dias", "90 dias"):
            app.segmented_control(key="reports.peak_window").set_value(window).run()
            for view in ("Mapa de calor", "Por hora"):
                app.segmented_control(key="reports.peak_view").set_value(view).run()
                self.assertEqual(
                    len(app.exception), 0, f"{window}/{view}: {[e.value for e in app.exception]}")


if __name__ == "__main__":
    unittest.main()
