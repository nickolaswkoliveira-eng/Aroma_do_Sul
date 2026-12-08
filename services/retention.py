"""Retenção de dados pessoais (LGPD, art. 15 e 16; plano M1).

Uma vez por dia, na primeira abertura do app:
- apaga sessões de login encerradas ou vencidas há mais de RETENCAO_SESSOES_DIAS;
- apaga tentativas de login com mais de RETENCAO_LOGIN_DIAS;
- anonimiza clientes sem pedido há mais de RETENCAO_CLIENTES_MESES (nome, telefone e observações saem; pedidos e
  valores ficam, porque são registro fiscal).

A data da última execução fica no banco (configuracoes), então várias instâncias do app não repetem o trabalho.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session

from config import RETENCAO_CLIENTES_MESES, RETENCAO_LOGIN_DIAS, RETENCAO_SESSOES_DIAS
from models.entities import AppSetting, Comanda, Customer, LoginAudit, Order, OrderItem, UserSession
from services.domain import audit
from services.privacy import ANONYMIZED_PREFIX, IN_PROGRESS_STATUSES
from utils.clock import local_now

LAST_RUN_SETTING = "retencao_ultima_execucao"
RESPONSIBLE = "ROTINA_RETENCAO"


@dataclass(frozen=True)
class RetentionResult:
    sessions: int = 0
    login_attempts: int = 0
    customers: int = 0

    @property
    def total(self) -> int:
        return self.sessions + self.login_attempts + self.customers


def _months_ago(now: datetime, months: int) -> datetime:
    return now - timedelta(days=round(months * 30.44))


def purge_sessions(session: Session, now: datetime, days: int = RETENCAO_SESSOES_DIAS) -> int:
    cutoff = now - timedelta(days=days)
    result = session.execute(delete(UserSession).where(or_(
        UserSession.revoked_at < cutoff,
        UserSession.expires_at < cutoff,
    )))
    return result.rowcount or 0


def purge_login_attempts(session: Session, now: datetime, days: int = RETENCAO_LOGIN_DIAS) -> int:
    result = session.execute(delete(LoginAudit).where(LoginAudit.created_at < now - timedelta(days=days)))
    return result.rowcount or 0


def inactive_customer_ids(session: Session, now: datetime, months: int = RETENCAO_CLIENTES_MESES) -> list[int]:
    """Clientes ainda identificados cujo último pedido é anterior ao prazo, sem nada em andamento.

    Cadastros sem nenhum pedido também entram: não há registro fiscal que os justifique.
    """
    cutoff = _months_ago(now, months)
    last_order = (select(Order.customer_id, func.max(Order.created_at).label("last"))
                  .where(Order.customer_id.is_not(None)).group_by(Order.customer_id).subquery())
    busy_orders = select(Order.customer_id).where(Order.customer_id.is_not(None),
                                                  Order.status.in_(IN_PROGRESS_STATUSES))
    open_comandas = select(Comanda.customer_id).where(Comanda.customer_id.is_not(None), Comanda.status == "Aberta")
    query = (select(Customer.id)
             .outerjoin(last_order, last_order.c.customer_id == Customer.id)
             .where(Customer.name.not_like(f"{ANONYMIZED_PREFIX}%"),
                    or_(last_order.c.last.is_(None), last_order.c.last < cutoff),
                    Customer.id.not_in(busy_orders), Customer.id.not_in(open_comandas)))
    return list(session.scalars(query))


def anonymize_inactive_customers(session: Session, now: datetime, months: int = RETENCAO_CLIENTES_MESES) -> int:
    ids = inactive_customer_ids(session, now, months)
    for start in range(0, len(ids), 500):                       # lotes: IN (...) com limite de parâmetros
        batch = ids[start:start + 500]
        order_ids = select(Order.id).where(Order.customer_id.in_(batch))
        session.execute(update(OrderItem).where(OrderItem.order_id.in_(order_ids)).values(notes=""))
        session.execute(update(Order).where(Order.customer_id.in_(batch)).values(notes=""))
        for customer in session.scalars(select(Customer).where(Customer.id.in_(batch))):
            customer.name = f"{ANONYMIZED_PREFIX}{customer.id}"
            customer.phone = ""
            customer.notes = ""
    return len(ids)


def run_retention(session: Session, now: datetime | None = None) -> RetentionResult:
    now = now or local_now()
    result = RetentionResult(
        sessions=purge_sessions(session, now),
        login_attempts=purge_login_attempts(session, now),
        customers=anonymize_inactive_customers(session, now),
    )
    _record_run(session, now)
    if result.total:
        audit(session, "Retenção de dados aplicada",
              f"{result.sessions} sessão(ões) e {result.login_attempts} tentativa(s) de login apagadas; "
              f"{result.customers} cliente(s) anonimizados", RESPONSIBLE)
    session.commit()
    return result


def _record_run(session: Session, now: datetime) -> None:
    setting = session.get(AppSetting, LAST_RUN_SETTING)
    if setting is None:
        session.add(AppSetting(key=LAST_RUN_SETTING, value=now.isoformat(timespec="seconds")))
    else:
        setting.value = now.isoformat(timespec="seconds")


def last_run(session: Session) -> datetime | None:
    setting = session.get(AppSetting, LAST_RUN_SETTING)
    try:
        return datetime.fromisoformat(setting.value) if setting and setting.value else None
    except ValueError:
        return None


def run_retention_if_due(session: Session, now: datetime | None = None) -> RetentionResult | None:
    """Roda no máximo uma vez por dia (calendário local)."""
    now = now or local_now()
    previous = last_run(session)
    if previous is not None and previous.date() >= now.date():
        return None
    return run_retention(session, now)
