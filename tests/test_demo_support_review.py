"""Revisão do lote final: ambiente demo, estações e comanda de cozinha."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from sqlalchemy import URL, create_engine, func, select
from sqlalchemy.orm import Session

from database.connection import Base
from models.entities import Product, Purchase, Station, Stock
from services import domain
from services.demo_data import populate_demo_data
from services.demo_environment import delete_demo_data
from services.domain import create_order, open_cash
from services.kitchen_ticket import build_kitchen_ticket_html
from tests.seed_data import seed_demo_data
from services.stations import product_counts_by_station, rename_station, set_station_active


class DemoCleanupCoversEveryOperationalTable(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        path = Path(self.directory.name) / "demo.sqlite3"
        self.engine = create_engine(URL.create("sqlite", database=str(path)))
        Base.metadata.create_all(self.engine)
        self.session = Session(self.engine)
        populate_demo_data(self.session)

    def tearDown(self):
        self.session.close()
        self.engine.dispose()
        self.directory.cleanup()

    def test_purchase_made_in_demo_mode_is_removed_with_the_demo_data(self):
        coffee = self.session.scalar(select(Product).where(Product.code == "INS001"))
        with mock.patch.object(domain, "MODO_DEMONSTRACAO", True):
            domain.register_purchase(self.session, coffee.id, 1, 50.0, responsible="Teste")
        self.assertEqual(self.session.scalar(select(func.count(Purchase.id))), 1)

        delete_demo_data(self.session, "ADMIN", "Dados de demonstração apagados",
                         self.engine, Path(self.directory.name) / "backups")

        # Antes, a compra ficava órfã (produto apagado) e podia "grudar" em um produto novo com o mesmo id.
        self.assertEqual(self.session.scalar(select(func.count(Purchase.id))), 0)

    def test_unmarked_purchase_of_a_demo_product_blocks_the_cleanup(self):
        coffee = self.session.scalar(select(Product).where(Product.code == "INS001"))
        self.session.add(Purchase(product_id=coffee.id, quantity=1, unit_cost=50, total=50))
        self.session.commit()
        with self.assertRaisesRegex(ValueError, "compras"):
            delete_demo_data(self.session, "ADMIN", "Dados de demonstração apagados",
                             self.engine, Path(self.directory.name) / "backups")


class StationAndTicketReview(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.session = Session(self.engine)
        seed_demo_data(self.session)
        open_cash(self.session, 0, "Turno")

    def tearDown(self):
        self.session.close()
        self.engine.dispose()

    def _station(self, name: str) -> Station:
        return self.session.scalar(select(Station).where(Station.name == name))

    def test_turning_off_an_already_inactive_station_is_not_blocked(self):
        cafe = self._station("Café")
        set_station_active(self.session, cafe, False)
        set_station_active(self.session, cafe, False)  # só resta a Cozinha ativa, mas o Café já estava desligado
        self.assertFalse(cafe.active)

    def test_product_counts_by_station_in_one_query(self):
        counts = product_counts_by_station(self.session)
        self.assertEqual(counts[self._station("Café").id], 3)  # Cappuccino, Café coado, Leite
        self.assertNotIn(self._station("Cozinha").id, counts)  # sem estação explícita = padrão, não contado

    def test_ticket_with_only_ready_items_uses_the_current_default_station_name(self):
        rename_station(self.session, self._station("Cozinha"), "Chapa")
        water = Product(code="PRT001", name="Água", sale_price=4, cost_price=1, unit="un",
                        requires_preparation=False)
        self.session.add(water)
        self.session.flush()
        self.session.add(Stock(product_id=water.id, quantity=10, minimum_quantity=1))
        self.session.commit()
        order = create_order(self.session, [{"product_id": water.id, "quantity": 1}])
        html = build_kitchen_ticket_html(self.session, order)
        self.assertIn("<h1>CHAPA</h1>", html)
        self.assertNotIn("<h1>COZINHA</h1>", html)


class TableQrCodeTests(unittest.TestCase):
    def test_url_opens_quick_orders_with_the_table_locked(self):
        from components.qr_code import normalize_base_url, table_service_url

        base = normalize_base_url(" https://cafe.example.com/app/?pagina=Caixa#x ")
        self.assertEqual(base, "https://cafe.example.com/app")
        self.assertEqual(table_service_url(base, 7),
                         "https://cafe.example.com/app/?pagina=Pedidos&acesso=atendimento&mesa=07")
        with self.assertRaisesRegex(ValueError, "http"):
            normalize_base_url("192.168.0.10:8501")

    def test_zip_has_one_png_per_configured_table(self):
        import zipfile
        from io import BytesIO

        from components.qr_code import qr_zip

        with zipfile.ZipFile(BytesIO(qr_zip("http://192.168.0.10:8501", 12))) as archive:
            names = archive.namelist()
            self.assertEqual(len(names), 12)
            self.assertEqual(names[-1], "mesa-12.png")
            self.assertTrue(archive.read("mesa-01.png").startswith(b"\x89PNG"))


if __name__ == "__main__":
    unittest.main()
