"""LGPD H3, H4 e H6: direitos do titular, unificação de cadastros e aviso de privacidade."""
import unittest

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from streamlit.testing.v1 import AppTest

from database.connection import Base
from models.entities import Audit, Comanda, Customer, Order, OrderItem, Product
from services.privacy import (
    ANONYMIZED_PREFIX, anonymize_customer, export_customer_csv, find_customers, merge_customers, rename_customer,
)
from services.privacy_notice import DEFAULT_CONTACT, customer_notice, privacy_contact, set_privacy_contact, staff_notice


def _session() -> Session:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    return Session(engine)


def _order(session: Session, customer: Customer, status: str = "Finalizado", notes: str = "",
           item_notes: str = "") -> Order:
    product = session.scalar(select(Product).limit(1))
    if product is None:
        product = Product(code="CAP", name="Cappuccino", sale_price=12)
        session.add(product)
        session.flush()
    order = Order(customer_id=customer.id, status=status, notes=notes, total=12)
    session.add(order)
    session.flush()
    session.add(OrderItem(order_id=order.id, product_id=product.id, quantity=1, unit_price=12, notes=item_notes))
    session.commit()
    return order


class PrivacyServiceTests(unittest.TestCase):
    def setUp(self):
        self.session = _session()
        self.ana = Customer(name="Ana Souza", phone="(11) 90000-0000")
        self.bruno = Customer(name="Bruno")
        self.session.add_all([self.ana, self.bruno])
        self.session.commit()

    def tearDown(self):
        self.session.close()

    def test_search_is_case_insensitive_and_counts_orders(self):
        _order(self.session, self.ana)
        _order(self.session, self.ana)
        [found] = find_customers(self.session, "ana")
        self.assertEqual((found.id, found.order_count), (self.ana.id, 2))
        self.assertEqual(find_customers(self.session, "%"), [])                 # curinga do LIKE é texto literal

    def test_rename_corrects_the_name_and_audits_without_the_name(self):
        rename_customer(self.session, self.ana.id, "  Ana   Souza Lima ", "Gerente")
        self.assertEqual(self.session.get(Customer, self.ana.id).name, "Ana Souza Lima")
        entry = self.session.scalar(select(Audit).where(Audit.action == "Cliente corrigido"))
        self.assertNotIn("Ana", entry.details)
        with self.assertRaises(ValueError):
            rename_customer(self.session, self.ana.id, "", "Gerente")

    def test_export_contains_customer_and_order_history(self):
        _order(self.session, self.ana, notes="mesa da janela", item_notes="sem açúcar")
        data = export_customer_csv(self.session, self.ana.id, "Gerente").decode("utf-8-sig")
        self.assertIn("Ana Souza", data)
        self.assertIn("Cappuccino", data)
        self.assertIn("sem açúcar", data)
        self.assertIn("12,00", data)
        self.assertIsNotNone(self.session.scalar(select(Audit).where(Audit.action == "Dados do cliente exportados")))

    def test_anonymize_removes_identity_and_free_text_but_keeps_sales(self):
        order = _order(self.session, self.ana, notes="alergia a amendoim", item_notes="sem lactose")
        cleaned = anonymize_customer(self.session, self.ana.id, "Gerente")
        self.assertEqual(cleaned, 1)
        customer = self.session.get(Customer, self.ana.id)
        self.assertEqual(customer.name, f"{ANONYMIZED_PREFIX}{self.ana.id}")
        self.assertEqual((customer.phone, customer.notes), ("", ""))
        self.session.refresh(order)
        self.assertEqual(order.notes, "")
        self.assertEqual(float(order.total), 12)                                 # valor contábil intacto
        self.assertEqual(self.session.scalar(select(OrderItem.notes).where(OrderItem.order_id == order.id)), "")
        self.assertEqual(find_customers(self.session, "anonimizado"), [])        # some da busca padrão
        self.assertEqual(len(find_customers(self.session, "anonimizado", include_anonymized=True)), 1)
        entry = self.session.scalar(select(Audit).where(Audit.action == "Cliente anonimizado"))
        self.assertNotIn("Ana", entry.details)
        with self.assertRaises(ValueError):
            anonymize_customer(self.session, self.ana.id, "Gerente")
        with self.assertRaises(ValueError):
            rename_customer(self.session, self.ana.id, "Ana", "Gerente")

    def test_anonymize_waits_for_the_service_to_finish(self):
        _order(self.session, self.ana, status="Em preparo")
        with self.assertRaises(ValueError):
            anonymize_customer(self.session, self.ana.id, "Gerente")
        self.session.add(Comanda(customer_id=self.bruno.id, status="Aberta"))
        self.session.commit()
        with self.assertRaises(ValueError):
            anonymize_customer(self.session, self.bruno.id, "Gerente")

    def test_merge_moves_orders_and_comandas_and_removes_duplicates(self):
        duplicate = Customer(name="ana souza")
        self.session.add(duplicate)
        self.session.commit()
        order = _order(self.session, duplicate)
        comanda = Comanda(customer_id=duplicate.id, status="Fechada")
        self.session.add(comanda)
        self.session.commit()
        removed = merge_customers(self.session, self.ana.id, [duplicate.id, self.ana.id], "Gerente")
        self.assertEqual(removed, 1)
        self.assertIsNone(self.session.get(Customer, duplicate.id))
        self.session.refresh(order)
        self.session.refresh(comanda)
        self.assertEqual((order.customer_id, comanda.customer_id), (self.ana.id, self.ana.id))
        with self.assertRaises(ValueError):
            merge_customers(self.session, self.ana.id, [], "Gerente")


class PrivacyNoticeTests(unittest.TestCase):
    def test_contact_is_saved_and_used_in_both_notices(self):
        with _session() as session:
            self.assertEqual(privacy_contact(session), "")
            self.assertIn(DEFAULT_CONTACT, customer_notice("Loja", ""))
            set_privacy_contact(session, " privacidade@loja.example ", "Admin")
            contact = privacy_contact(session)
            self.assertEqual(contact, "privacidade@loja.example")
            self.assertIn(contact, customer_notice("Loja", contact))
            self.assertIn(contact, staff_notice("Loja", contact))
            with self.assertRaises(ValueError):
                set_privacy_contact(session, "x" * 500, "Admin")

    def test_customer_notice_matches_what_is_collected(self):
        text = customer_notice("Loja", "")
        self.assertIn("Não pedimos CPF, e-mail, endereço nem telefone", text)


class CustomersAccessTests(unittest.TestCase):
    def test_manager_sees_customers_module_and_attendant_does_not(self):
        from services.auth import ROLE_PERMISSIONS

        self.assertIn("customers", ROLE_PERMISSIONS["GERENTE"])
        for role in ("CAIXA", "ATENDENTE", "COZINHA"):
            self.assertNotIn("customers", ROLE_PERMISSIONS[role])
        from pages.registry import MODULES, navigation_layout, visible_modules

        attendant = visible_modules(MODULES, lambda key: key in ROLE_PERMISSIONS["ATENDENTE"],
                                    unrestricted=False, quick_access=False)
        self.assertNotIn("Clientes", attendant)
        manager = visible_modules(MODULES, lambda key: key in ROLE_PERMISSIONS["GERENTE"],
                                  unrestricted=False, quick_access=False)
        _, groups = navigation_layout(manager)
        self.assertIn(("Clientes", "Clientes"), groups["Gestão"])


def _customers_app():
    import streamlit as st
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import StaticPool

    from database.connection import Base
    from models.entities import Customer, Order
    from pages import customers

    @st.cache_resource
    def _engine():
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        with Session(engine) as s:
            s.add_all([Customer(name="Ana *negrito*"), Customer(name="Ana"), Customer(name="Carla")])
            s.flush()
            s.add(Order(customer_id=1, status="Finalizado", total=10))
            s.commit()
        return engine

    st.session_state.setdefault("current_role", "GERENTE")
    with Session(_engine()) as session:
        customers.render(session)


class CustomersPageTests(unittest.TestCase):
    def setUp(self):
        import streamlit as st

        st.cache_resource.clear()

    def test_search_export_and_restricted_access(self):
        app = AppTest.from_function(_customers_app, default_timeout=60).run()
        self.assertEqual(len(app.exception), 0, [e.value for e in app.exception])
        markdown = "\n".join(element.value for element in app.markdown)
        self.assertIn(r"**Ana \*negrito\***", markdown)                         # nome exibido como texto
        app.text_input(key="customers.search").set_value("carla").run()
        self.assertNotIn("Ana", "\n".join(element.value for element in app.markdown))
        app.button(key="customers.export.3").click().run()
        self.assertEqual(len(app.exception), 0, [e.value for e in app.exception])
        self.assertEqual(app.session_state["customers.export"][0], 3)

        denied = AppTest.from_function(_customers_app, default_timeout=60)
        denied.session_state["current_role"] = "ATENDENTE"
        denied.run()
        self.assertIn("Acesso restrito", denied.error[0].value)


def _privacy_link_app():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    import app as app_module
    from database.connection import Base
    from services.privacy_notice import set_privacy_contact

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        set_privacy_contact(session, "contato@loja.example", "Admin")
        app_module._privacy_link(session)


class LoginPrivacyLinkTests(unittest.TestCase):
    def test_login_screen_opens_the_notice_with_the_contact(self):
        app = AppTest.from_function(_privacy_link_app, default_timeout=60).run()
        app.button(key="auth.privacy").click().run()
        self.assertEqual(len(app.exception), 0, [e.value for e in app.exception])
        self.assertTrue(any("contato@loja.example" in element.value for element in app.markdown))


if __name__ == "__main__":
    unittest.main()
