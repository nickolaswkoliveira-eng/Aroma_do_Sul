"""Regressões da revisão de Usuários, Configurações e serviços de banco (limpeza, saúde)."""
import os
import tempfile
import time
import unittest
from datetime import timedelta
from pathlib import Path

from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import Session

from database.connection import Base
from models.entities import (
    Addon, AppSetting, Order, OrderItem, OrderItemAddon, Payable, Product, Purchase, Role, Station, User, UserSession,
)
from services.auth import (
    ADMIN_ROLE, issue_user_session, reset_user_password, restore_user_from_session_token, seed_access_control,
    update_user_access,
)
from services.data_reset import clear_all_data, count_resettable_records
from services.database_health import database_health
from services.manager_pin import set_manager_pin
from tests.seed_data import seed_demo_data
from services.tables import set_table_count
from utils.clock import local_today


def _engine_with_foreign_keys():
    """O PostgreSQL sempre aplica chave estrangeira; o SQLite só com este PRAGMA."""
    engine = create_engine("sqlite://")
    event.listen(engine, "connect", lambda connection, _: connection.execute("PRAGMA foreign_keys=ON"))
    Base.metadata.create_all(engine)
    return engine


class DataResetForeignKeyTests(unittest.TestCase):
    def test_reset_succeeds_with_addons_and_purchases_and_keeps_settings(self):
        engine = _engine_with_foreign_keys()
        with Session(engine) as session:
            seed_access_control(session)
            seed_demo_data(session)
            supply = session.scalar(select(Product).where(Product.sale_price <= 0))
            sold = session.scalar(select(Product).where(Product.sale_price > 0))
            addon = Addon(name="Shot extra", price=3, ingredient_id=supply.id, ingredient_quantity=1)
            payable = Payable(description="Nota", amount=10, competence=local_today(), due_date=local_today())
            order = Order(total=13)
            session.add_all([addon, payable, order])
            session.flush()
            item = OrderItem(order_id=order.id, product_id=sold.id, quantity=1, unit_price=13)
            session.add_all([item, Purchase(product_id=supply.id, quantity=1, unit_cost=10, total=10,
                                            payable_id=payable.id)])
            session.flush()
            session.add(OrderItemAddon(order_item_id=item.id, addon_id=addon.id, name="Shot extra", price=3))
            session.commit()
            set_manager_pin(session, "1234", "Admin")
            set_table_count(session, 9)
            stations = session.scalar(select(func.count(Station.id)))

            clear_all_data(session, "Admin")  # antes: IntegrityError (FOREIGN KEY constraint failed)

            self.assertEqual(sum(count for name, count in count_resettable_records(session).items()
                                 if name != "auditoria"), 0)
            for model in (Addon, OrderItemAddon, Purchase, Product):
                self.assertEqual(session.scalar(select(func.count()).select_from(model)), 0, model.__name__)
            self.assertEqual(session.scalar(select(func.count(AppSetting.key))), 2)  # PIN e mesas mantidos
            self.assertEqual(session.scalar(select(func.count(Station.id))), stations)
            self.assertGreater(session.scalar(select(func.count(Role.id))), 0)
        engine.dispose()


class UserAccessTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.session = Session(self.engine)
        seed_access_control(self.session)
        roles = {role.name: role for role in self.session.scalars(select(Role))}
        self.admin_role, self.other_role = roles[ADMIN_ROLE], next(r for n, r in roles.items() if n != ADMIN_ROLE)
        self.admin = User(username="admin", full_name="Admin", role_id=self.admin_role.id, password_hash="x")
        self.clerk = User(username="caixa", full_name="Caixa", role_id=self.other_role.id, password_hash="x")
        self.session.add_all([self.admin, self.clerk])
        self.session.commit()

    def tearDown(self):
        self.session.close()
        self.engine.dispose()

    def test_last_active_admin_cannot_be_demoted_or_blocked(self):
        with self.assertRaisesRegex(ValueError, "único administrador"):
            update_user_access(self.session, self.admin, role_id=self.other_role.id, responsible="Outro")
        with self.assertRaisesRegex(ValueError, "único administrador"):
            update_user_access(self.session, self.admin, active=False, responsible="Outro")
        self.session.refresh(self.admin)
        self.assertTrue(self.admin.active)
        self.assertEqual(self.admin.role_id, self.admin_role.id)
        # Com um segundo administrador, rebaixar o primeiro passa a ser permitido.
        update_user_access(self.session, self.clerk, role_id=self.admin_role.id, responsible="Admin")
        update_user_access(self.session, self.admin, role_id=self.other_role.id, responsible="Caixa")
        self.assertEqual(self.admin.role_id, self.other_role.id)

    def test_cannot_block_yourself(self):
        with self.assertRaisesRegex(ValueError, "próprio usuário"):
            update_user_access(self.session, self.clerk, active=False, responsible="Caixa",
                               acting_user_id=self.clerk.id)

    def test_password_reset_and_block_end_open_sessions(self):
        token = issue_user_session(self.session, self.clerk)
        reset_user_password(self.session, self.clerk, "uma-senha-nova-longa", "Admin")
        self.assertIsNone(restore_user_from_session_token(self.session, token))

        token = issue_user_session(self.session, self.clerk)
        update_user_access(self.session, self.clerk, active=False, responsible="Admin")
        self.assertIsNotNone(self.session.scalar(
            select(UserSession.revoked_at).where(UserSession.user_id == self.clerk.id).order_by(UserSession.id.desc())))

    def test_password_reset_rule_matches_user_creation(self):
        with self.assertRaisesRegex(ValueError, "12 caracteres"):
            reset_user_password(self.session, self.clerk, "   curta    ", "Admin")


class DatabaseHealthTests(unittest.TestCase):
    def test_backup_age_does_not_depend_on_time_zones(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "app.sqlite3"
            engine = create_engine(f"sqlite:///{database}")
            Base.metadata.create_all(engine)
            backups = Path(directory) / "backups"
            backups.mkdir()
            backup = backups / "cafeteria-20260101-1200.sqlite3"
            backup.write_bytes(database.read_bytes())
            ten_minutes_ago = time.time() - 600
            os.utime(backup, (ten_minutes_ago, ten_minutes_ago))
            health = database_health(engine, backups)
            engine.dispose()
        self.assertAlmostEqual(health["backup_age_minutes"], 10, delta=0.5)


if __name__ == "__main__":
    unittest.main()
