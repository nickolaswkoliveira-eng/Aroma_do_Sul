"""Regressões dos bugs achados na revisão de services/domain.py (SQLite em memória)."""
import unittest
from datetime import timedelta

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from database.connection import Base
from models.entities import CashMovement, Comanda, Product, Stock, StockMovement
from services.domain import (
    add_cash_movement, add_payable, apply_comanda_discount, cancel_order, close_comanda, comanda_balance,
    create_order, move_stock, open_cash, projected_cash, purchase_recommendations, update_order_status,
)
from services.manager_pin import set_manager_pin
from tests.seed_data import seed_demo_data
from utils.clock import local_now, local_today


class ReviewFixesTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.session = Session(self.engine)
        seed_demo_data(self.session)

    def tearDown(self):
        self.session.close()
        self.engine.dispose()

    def test_projection_includes_overdue_and_due_today_payables(self):
        open_cash(self.session, 1000, "Turno")
        add_payable(self.session, "Aluguel atrasado", "Fixas", 500, local_today(), local_today() - timedelta(days=3))
        add_payable(self.session, "Conta de hoje", "Fixas", 200, local_today(), local_today())
        projection = list(projected_cash(self.session, 7))
        self.assertEqual(projection[0]["Saldo projetado"], 300.0)
        self.assertEqual(projection[-1]["Saldo projetado"], 300.0)

    def test_cancelling_order_clamps_discount_so_comanda_can_close(self):
        open_cash(self.session, 0, "Turno")
        product = self.session.scalar(select(Product).where(Product.name == "Café coado"))
        first = create_order(self.session, [{"product_id": product.id, "quantity": 4}], customer_name="Ana")
        for status in ("Em preparo", "Pronto", "Entregue", "Finalizado"):
            update_order_status(self.session, first, status)
        comanda = self.session.scalar(select(Comanda).where(Comanda.status == "Aberta"))
        pending = create_order(self.session, [{"product_id": product.id, "quantity": 4}], comanda_id=comanda.id)
        set_manager_pin(self.session, "4321", "Gerente")
        apply_comanda_discount(self.session, comanda, comanda.total - 0.01, "cortesia", "4321")
        cancel_order(self.session, pending, "cliente desistiu")
        self.assertEqual(comanda_balance(self.session, comanda)["remaining"], 0.01)
        close_comanda(self.session, comanda, "Pix")
        self.assertEqual(comanda.status, "Fechada")

    def test_stock_adjustment_to_zero_is_allowed(self):
        stock = self.session.scalar(select(Stock).where(Stock.quantity > 0).limit(1))
        move_stock(self.session, stock.product_id, "Ajuste", 0, "contagem física")
        self.assertEqual(stock.quantity, 0)
        with self.assertRaises(ValueError):
            move_stock(self.session, stock.product_id, "Entrada", 0)
        with self.assertRaisesRegex(ValueError, "não encontrado"):
            move_stock(self.session, 999_999, "Entrada", 1)

    def test_sub_cent_and_nan_amounts_are_rejected(self):
        cash = open_cash(self.session, 100, "Turno")
        for amount in (0.001, float("nan")):
            with self.assertRaisesRegex(ValueError, "maior que zero"):
                add_cash_movement(self.session, cash, "Entrada", "Suprimento", amount, "teste")
        self.assertEqual(self.session.scalars(
            select(CashMovement).where(CashMovement.cash_session_id == cash.id)).all(), [])

    def test_recommendation_reason_when_only_previous_week_has_usage(self):
        stock = self.session.scalar(select(Stock).where(Stock.quantity > 0).limit(1))
        self.session.query(StockMovement).filter(StockMovement.product_id == stock.product_id).delete()
        self.session.add(StockMovement(product_id=stock.product_id, movement_type="Saída", quantity=7, reason="x",
                                       created_at=local_now() - timedelta(days=10)))
        self.session.commit()
        item = next(i for i in purchase_recommendations(self.session) if i["product"].id == stock.product_id)
        self.assertEqual(item["reason"], "Sem saídas nesta semana; média da semana anterior.")
        self.assertAlmostEqual(item["daily_average"], 1.0)


if __name__ == "__main__":
    unittest.main()
