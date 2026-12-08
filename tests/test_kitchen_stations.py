import json
import unittest

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from streamlit.testing.v1 import AppTest

from database.connection import Base
from models.entities import Product, Station, Stock
from services.domain import create_order, open_cash
from services.kitchen_ticket import build_kitchen_ticket_html
from tests.seed_data import seed_demo_data
from services.stations import (
    active_stations, add_station, ensure_default_stations, rename_station, set_station_active,
)


class StationServiceTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.session = Session(self.engine)

    def tearDown(self):
        self.session.close()
        self.engine.dispose()

    def test_defaults_are_created_once_and_do_not_use_the_name_bar(self):
        ensure_default_stations(self.session)
        ensure_default_stations(self.session)
        names = [station.name for station in active_stations(self.session)]
        self.assertEqual(names, ["Cozinha", "Café"])
        self.assertNotIn("Bar", names)

    def test_rename_add_and_deactivate_rules(self):
        ensure_default_stations(self.session)
        cafe = self.session.scalar(select(Station).where(Station.name == "Café"))
        rename_station(self.session, cafe, "Barista")
        self.assertEqual(cafe.name, "Barista")
        with self.assertRaisesRegex(ValueError, "Já existe"):
            add_station(self.session, "cozinha")
        with self.assertRaisesRegex(ValueError, "Informe"):
            add_station(self.session, "  ")
        add_station(self.session, "Sobremesas")
        set_station_active(self.session, cafe, False)
        self.assertEqual([s.name for s in active_stations(self.session)], ["Cozinha", "Sobremesas"])
        kitchen = self.session.scalar(select(Station).where(Station.name == "Cozinha"))
        set_station_active(self.session, self.session.scalar(select(Station).where(Station.name == "Sobremesas")), False)
        with self.assertRaisesRegex(ValueError, "ao menos uma"):
            set_station_active(self.session, kitchen, False)


class TicketByStationTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.session = Session(self.engine)
        seed_demo_data(self.session)
        open_cash(self.session, 0, "Turno")

    def tearDown(self):
        self.session.close()
        self.engine.dispose()

    def _water(self) -> Product:
        water = Product(code="PRT001", name="Água mineral", sale_price=4, cost_price=1, unit="un",
                        requires_preparation=False)
        self.session.add(water)
        self.session.flush()
        self.session.add(Stock(product_id=water.id, quantity=10, minimum_quantity=1))
        self.session.commit()
        return water

    def test_one_ticket_per_station_with_only_its_items(self):
        cappuccino = self.session.scalar(select(Product).where(Product.name == "Cappuccino"))      # Café
        pao = self.session.scalar(select(Product).where(Product.name == "Pão de queijo"))           # Cozinha
        water = self._water()
        order = create_order(self.session, [{"product_id": cappuccino.id, "quantity": 2},
                                            {"product_id": pao.id, "quantity": 1},
                                            {"product_id": water.id, "quantity": 3}], table_number=3)
        html = build_kitchen_ticket_html(self.session, order, auto_print=True)
        self.assertEqual(html.count('<section class="ticket">'), 2)
        cozinha, cafe = html.split('<section class="ticket">')[1:]
        self.assertIn("<h1>COZINHA</h1>", cozinha)
        self.assertIn("1x</b> Pão de queijo", cozinha)
        self.assertNotIn("Cappuccino", cozinha)
        self.assertIn("<h1>CAFÉ</h1>", cafe)
        self.assertIn("2x</b> Cappuccino", cafe)
        self.assertNotIn("Pão de queijo", cafe)
        # item pronto: só um aviso na primeira via, nunca como item a preparar
        self.assertIn("Itens prontos (não preparar): 3x Água mineral", cozinha)
        self.assertNotIn("Água mineral", cafe)
        self.assertNotIn('<div class="item"><b>3x</b> Água', html)
        self.assertIn("window.print", html)

    def test_renamed_station_appears_on_the_ticket(self):
        cafe = self.session.scalar(select(Station).where(Station.name == "Café"))
        rename_station(self.session, cafe, "Barista")
        cappuccino = self.session.scalar(select(Product).where(Product.name == "Cappuccino"))
        order = create_order(self.session, [{"product_id": cappuccino.id, "quantity": 1}])
        self.assertIn("<h1>BARISTA</h1>", build_kitchen_ticket_html(self.session, order))


def _kitchen_app():
    import json

    import streamlit as st
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import StaticPool

    from database.connection import Base
    from models.entities import Order, Product, Stock
    from pages import kitchen
    from services.domain import cancel_order, create_order, open_cash
    from tests.seed_data import seed_demo_data

    @st.cache_resource
    def _engine():
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        with Session(engine) as s:
            seed_demo_data(s)
            open_cash(s, 0, "Turno")
            water = Product(code="PRT001", name="Água mineral", sale_price=4, cost_price=1, unit="un",
                            requires_preparation=False)
            s.add(water)
            s.flush()
            s.add(Stock(product_id=water.id, quantity=10, minimum_quantity=1))
            s.commit()
            by_name = {p.name: p for p in s.scalars(select(Product)).all()}
            create_order(s, [{"product_id": by_name["Cappuccino"].id, "quantity": 1}], customer_name="Ana")       # #1 Café
            create_order(s, [{"product_id": by_name["Pão de queijo"].id, "quantity": 2},
                             {"product_id": water.id, "quantity": 1}], table_number=2, notes="sem pressa")         # #2 Cozinha + pronto
            cancelled = create_order(s, [{"product_id": by_name["Café coado"].id, "quantity": 1}])                  # #3 cancelado
            cancel_order(s, cancelled, "Cliente desistiu", "Teste")
        return engine

    from components import order_actions

    if "kitchen.live_refresh" not in st.session_state:
        st.session_state["kitchen.live_refresh"] = False   # sem fragmento com atualização automática no teste
    st.session_state.setdefault("can_cancel_orders", True)
    kitchen.get_session = lambda: Session(_engine())
    order_actions.get_session = lambda: Session(_engine())
    with Session(_engine()) as session:
        kitchen.render(session)
        statuses = {o.id: o.status for o in session.scalars(select(Order)).all()}
        st.text("STATUS:" + json.dumps(statuses))


def _cards(app: AppTest) -> list[str]:
    return [element.value for element in app.markdown if "kcard-head" in element.value]


def _statuses(app: AppTest) -> dict[str, str]:
    marker = next(element.value for element in app.text if element.value.startswith("STATUS:"))
    return json.loads(marker[len("STATUS:"):])


class KitchenScreenTests(unittest.TestCase):
    def setUp(self):
        import streamlit as st

        st.cache_resource.clear()

    def _app(self) -> AppTest:
        app = AppTest.from_function(_kitchen_app, default_timeout=120).run()
        self.assertEqual(len(app.exception), 0, [e.value for e in app.exception])
        return app

    def test_board_lists_active_orders_only_and_shows_ready_items_as_a_reminder(self):
        app = self._app()
        cards = _cards(app)
        self.assertEqual(len(cards), 2)                                    # o pedido cancelado não aparece
        mixed = next(card for card in cards if "#2" in card)
        self.assertIn("2×</span> <span class=\"kcard-name\">Pão de queijo", mixed)
        self.assertIn("Levar do balcão: 1× Água mineral", mixed)
        self.assertNotIn('kcard-name">Água mineral', mixed)                 # a água não é item de preparo
        self.assertIn("sem pressa", mixed)
        self.assertIn("Mesa 02", mixed)
        self.assertIn("NOVO", mixed)
        self.assertTrue(any("</svg> Ana" in card for card in cards))

    def test_station_filter_shows_only_orders_with_items_for_that_station(self):
        app = self._app()
        app.segmented_control(key="kitchen.station").set_value("Café").run()
        cards = _cards(app)
        self.assertEqual(len(cards), 1)
        self.assertIn("Cappuccino", cards[0])
        app.segmented_control(key="kitchen.station").set_value("Cozinha").run()
        cards = _cards(app)
        self.assertEqual(len(cards), 1)
        self.assertIn("Pão de queijo", cards[0])
        self.assertNotIn("Cappuccino", cards[0])

    def test_all_view_tags_each_item_with_its_station(self):
        app = self._app()
        text = " ".join(_cards(app))
        self.assertIn('kcard-station">Café', text)
        self.assertIn('kcard-station">Cozinha', text)

    def test_status_button_advances_the_order(self):
        app = self._app()
        self.assertEqual(_statuses(app)["1"], "Recebido")
        app.button(key="status_1").click().run()
        self.assertEqual(len(app.exception), 0, [e.value for e in app.exception])
        self.assertEqual(_statuses(app)["1"], "Em preparo")
        self.assertEqual(_statuses(app)["2"], "Recebido")

    def test_fresh_orders_are_green_and_old_ones_turn_red(self):
        from datetime import datetime, timedelta

        from pages.kitchen import _clock
        from models.entities import Order

        now = datetime(2026, 12, 3, 12, 0)
        waiting = Order(status="Recebido", created_at=now - timedelta(minutes=3))
        self.assertEqual(_clock(waiting, now, 15), ("ok", 3))
        waiting.created_at = now - timedelta(minutes=6)
        self.assertEqual(_clock(waiting, now, 15)[0], "warn")
        waiting.created_at = now - timedelta(minutes=12)
        self.assertEqual(_clock(waiting, now, 15)[0], "late")
        cooking = Order(status="Em preparo", created_at=now - timedelta(minutes=30), started_at=now - timedelta(minutes=10))
        self.assertEqual(_clock(cooking, now, 15)[0], "ok")      # conta do início do preparo, não do pedido
        cooking.started_at = now - timedelta(minutes=23)
        self.assertEqual(_clock(cooking, now, 15)[0], "late")    # passou de 1,5× a média
        ready = Order(status="Pronto", created_at=now - timedelta(minutes=20), ready_at=now - timedelta(minutes=7))
        self.assertEqual(_clock(ready, now, 15)[0], "late")      # pronto esperando retirada
        delivered = Order(status="Entregue", created_at=now - timedelta(minutes=90), delivered_at=now - timedelta(minutes=60))
        self.assertEqual(_clock(delivered, now, 15)[0], "ok")    # entregue não gera alarme

    def test_new_orders_show_green_age_badge(self):
        app = self._app()
        self.assertEqual(len([card for card in _cards(app) if "age-ok" in card]), 2)

    # ---- auditoria de UI/UX (P0 e item 13)

    def test_all_day_strip_sums_items_to_produce(self):
        app = self._app()
        strip = next(element.value for element in app.markdown if "kstats--allday" in element.value)
        self.assertIn("<b>2×</b> Pão de queijo", strip)
        self.assertIn("<b>1×</b> Cappuccino", strip)
        self.assertNotIn("Água", strip)                                    # item pronto não entra na produção
        self.assertNotIn("Café coado", strip)                              # pedido cancelado também não

    def test_preferences_live_in_a_single_menu(self):
        app = self._app()
        popovers = app.get("popover")
        self.assertEqual(len(popovers), 1)
        keys = {toggle.key for toggle in popovers[0].toggle}
        # "Manter no tema escuro" só aparece com o app no tema claro.
        self.assertLessEqual({"kitchen.tv_mode", "kitchen.live_refresh", "kitchen.sound"}, keys)
        self.assertEqual(keys, {toggle.key for toggle in app.toggle})      # nenhum toggle solto fora do menu

    def test_undo_button_reverts_the_last_advance(self):
        app = self._app()
        self.assertFalse(any(button.key.startswith("kitchen.undo.") for button in app.button))
        app.button(key="status_1").click().run()
        self.assertEqual(_statuses(app)["1"], "Em preparo")
        undo = [button for button in app.button if button.key.startswith("kitchen.undo.1.")]
        self.assertEqual(len(undo), 1)                                     # só no cartão que acabou de avançar
        undo[0].click().run()
        self.assertEqual(len(app.exception), 0, [e.value for e in app.exception])
        self.assertEqual(_statuses(app)["1"], "Recebido")
        self.assertFalse(any(button.key.startswith("kitchen.undo.") for button in app.button))

    def test_cancel_requires_a_reason_and_cancels_the_order(self):
        app = self._app()
        app.button(key="kitchen.cancel.2.board").click().run()
        self.assertEqual(app.session_state["order_cancel.target"], 2)
        app.text_input(key="order_cancel.reason.2").set_value("ok").run()
        app.button(key="order_cancel.confirm").click().run()
        self.assertTrue(any("5 caracteres" in error.value for error in app.error))
        self.assertEqual(_statuses(app)["2"], "Recebido")
        app.text_input(key="order_cancel.reason.2").set_value("Lançado na mesa errada").run()
        app.button(key="order_cancel.confirm").click().run()
        self.assertEqual(len(app.exception), 0, [e.value for e in app.exception])
        self.assertNotIn("order_cancel.target", app.session_state)
        self.assertEqual(_statuses(app)["2"], "Cancelado")
        self.assertEqual(len(_cards(app)), 1)

    def test_cancel_button_is_hidden_without_permission(self):
        app = AppTest.from_function(_kitchen_app, default_timeout=120)
        app.session_state["can_cancel_orders"] = False
        app.run()
        self.assertFalse(any(button.key.startswith("kitchen.cancel.") for button in app.button))


if __name__ == "__main__":
    unittest.main()
