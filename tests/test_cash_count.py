import json
import unittest

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from streamlit.testing.v1 import AppTest

from database.connection import Base
from models.entities import Audit, CashSession
from services.domain import add_cash_movement, cash_balance, cash_summary, close_cash, open_cash


class CashCountTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.session = Session(self.engine)
        self.cash = open_cash(self.session, 100, "Ana")

    def tearDown(self):
        self.session.close()
        self.engine.dispose()

    def _move(self, kind, method, amount, text=""):
        add_cash_movement(self.session, self.cash, kind, method, amount, text)

    def test_only_physical_cash_counts_for_the_drawer(self):
        self._move("Entrada", "Dinheiro", 50, "Comanda #1")
        self._move("Entrada", "Pix", 80, "Comanda #2")
        self._move("Entrada", "Crédito", 40, "Comanda #3")
        self._move("Entrada", "Suprimento", 20, "Troco")
        self._move("Saída", "Sangria", 60, "Cofre")
        self._move("Saída", "Despesa", 15, "Gás")
        summary = cash_summary(self.session, self.cash)
        self.assertEqual(summary["expected_cash"], 100 + 50 + 20 - 60 - 15)
        self.assertEqual(summary["sales"], {"Dinheiro": 50, "Pix": 80, "Crédito": 40, "Débito": 0})
        self.assertEqual(summary["sales_total"], 170)
        self.assertEqual((summary["supplements"], summary["sangrias"], summary["expenses"]), (20, 60, 15))
        # o saldo "total movimentado" segue incluindo tudo, como antes
        self.assertEqual(cash_balance(self.session, self.cash), 100 + 50 + 80 + 40 + 20 - 60 - 15)

    def test_cannot_take_out_more_cash_than_the_drawer_has(self):
        with self.assertRaisesRegex(ValueError, "R\\$ 100.00 em dinheiro"):
            self._move("Saída", "Sangria", 150, "Cofre")
        self._move("Entrada", "Pix", 500, "Comanda #1")          # Pix não enche a gaveta
        with self.assertRaisesRegex(ValueError, "gaveta"):
            self._move("Saída", "Despesa", 101, "Gás")
        self._move("Saída", "Despesa", 100, "Gás")                 # exatamente o que há
        self.assertEqual(cash_summary(self.session, self.cash)["expected_cash"], 0)

    def test_method_and_type_must_match(self):
        with self.assertRaisesRegex(ValueError, "Suprimento"):
            self._move("Saída", "Suprimento", 10)
        with self.assertRaisesRegex(ValueError, "sangria"):
            self._move("Entrada", "Sangria", 10)

    def test_closing_with_count_records_expected_counted_and_difference(self):
        self._move("Entrada", "Dinheiro", 50, "Comanda #1")
        close_cash(self.session, self.cash, 145.0, "  troco errado na mesa 3 ")
        self.session.refresh(self.cash)
        self.assertEqual((self.cash.expected_cash, self.cash.counted_cash, self.cash.difference), (150, 145, -5))
        self.assertEqual(self.cash.close_notes, "troco errado na mesa 3")
        audit = self.session.scalars(select(Audit).where(Audit.action == "Fechamento de caixa")).one()
        self.assertIn("diferença R$ -5.00", audit.details)

    def test_closing_without_count_still_works_and_leaves_count_empty(self):
        close_cash(self.session, self.cash)
        self.session.refresh(self.cash)
        self.assertEqual(self.cash.expected_cash, 100)
        self.assertIsNone(self.cash.counted_cash)
        self.assertIsNone(self.cash.difference)

    def test_negative_count_is_rejected_and_shift_stays_open(self):
        with self.assertRaisesRegex(ValueError, "negativo"):
            close_cash(self.session, self.cash, -1)
        self.assertTrue(self.session.get(CashSession, self.cash.id).is_open)


def _cash_app():
    import json

    import streamlit as st
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import StaticPool

    from database.connection import Base
    from models.entities import CashMovement, CashSession
    from pages import cash
    from services.domain import open_cash

    @st.cache_resource
    def _engine():
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        with Session(engine) as s:
            open_cash(s, 100, "Ana")
        return engine

    with Session(_engine()) as session:
        cash.render(session)
        st.text("DATA:" + json.dumps({
            "movements": [[m.movement_type, m.method, float(m.amount), m.description]
                          for m in session.scalars(select(CashMovement).order_by(CashMovement.id))],
            "shifts": [[c.is_open, c.counted_cash, c.difference] for c in session.scalars(select(CashSession))],
        }))


def _data(app: AppTest) -> dict:
    marker = next(element.value for element in app.text if element.value.startswith("DATA:"))
    return json.loads(marker[len("DATA:"):])


class CashPageTests(unittest.TestCase):
    def setUp(self):
        import streamlit as st

        st.cache_resource.clear()

    def test_registering_a_sangria_needs_a_description_and_updates_the_drawer(self):
        app = AppTest.from_function(_cash_app, default_timeout=120).run()
        self.assertEqual(len(app.exception), 0, [e.value for e in app.exception])
        app.number_input(key="cash.amount.0").set_value(30.0).run()
        next(b for b in app.button if b.key == "cash.movement_button").click().run()
        self.assertTrue(any("Descreva" in e.value for e in app.error))      # sangria exige descrição
        app.text_input(key="cash.description.0").set_value("Cofre").run()
        next(b for b in app.button if b.key == "cash.movement_button").click().run()
        self.assertEqual(len(app.exception), 0, [e.value for e in app.exception])
        self.assertEqual(_data(app)["movements"], [["Saída", "Sangria", 30.0, "Cofre"]])
        self.assertTrue(any("R$ 70,00" in element.value for element in app.markdown))   # 100 − 30 na gaveta

    def test_closing_requires_the_count_and_records_the_difference(self):
        app = AppTest.from_function(_cash_app, default_timeout=120).run()
        close_button = next(b for b in app.button if b.key == "cash.close_button")
        self.assertTrue(close_button.disabled)                               # sem contagem não fecha
        app.number_input(key="cash.counted").set_value(95.0).run()
        self.assertTrue(any("Falta R$ 5,00" in w.value for w in app.warning))
        self.assertFalse(next(b for b in app.button if b.key == "cash.close_button").disabled)


if __name__ == "__main__":
    unittest.main()
