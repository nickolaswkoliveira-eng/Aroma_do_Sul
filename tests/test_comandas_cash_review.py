"""Regressões da revisão de pages/commands.py e pages/cash.py."""
import unittest

from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session

from database.connection import Base
from models.entities import CashMovement, CashSession, Comanda, ComandaPayment
from pages.cash import _payment_methods
from services.domain import comanda_balance, comanda_balances
from tests.seed_data import seed_demo_data


class ComandaCashReviewTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.session = Session(self.engine)
        seed_demo_data(self.session)
        self.cash = CashSession(operator="Ana")
        self.comandas = [Comanda(total=50, discount=5), Comanda(total=20), Comanda(total=10)]
        self.session.add_all([self.cash, *self.comandas])
        self.session.flush()
        self.session.add_all([
            ComandaPayment(comanda_id=self.comandas[0].id, method="Pix", amount=15),
            ComandaPayment(comanda_id=self.comandas[0].id, method="Dinheiro", amount=10),
            ComandaPayment(comanda_id=self.comandas[1].id, method="Crédito", amount=20),
        ])
        self.session.commit()

    def tearDown(self):
        self.session.close()
        self.engine.dispose()

    def test_batch_balances_match_single_balance_with_one_query(self):
        expected = {comanda.id: comanda_balance(self.session, comanda) for comanda in self.comandas}
        statements = []
        event.listen(self.engine, "before_cursor_execute", lambda *args: statements.append(args[2]))
        self.assertEqual(comanda_balances(self.session, self.comandas), expected)
        self.assertEqual(len(statements), 1)
        self.assertEqual(expected[self.comandas[0].id]["remaining"], 20.0)
        self.assertEqual(comanda_balances(self.session, []), {})

    def test_payment_methods_come_from_payments_with_legacy_fallback(self):
        legacy_id = 999  # comanda antiga: só existe o lançamento de caixa
        movements = [
            CashMovement(cash_session_id=self.cash.id, movement_type="Entrada", method="Débito",
                         amount=7, description=f"Comanda #{legacy_id}"),
            CashMovement(cash_session_id=self.cash.id, movement_type="Entrada", method="Dinheiro",
                         amount=7, description="Suprimento"),
        ]
        methods = _payment_methods(self.session, {self.comandas[0].id, self.comandas[2].id}, movements)
        self.assertEqual(methods[self.comandas[0].id], "Pix + Dinheiro")  # pago fora deste turno: ainda aparece
        self.assertEqual(methods[legacy_id], "Débito")
        self.assertNotIn(self.comandas[2].id, methods)


if __name__ == "__main__":
    unittest.main()
