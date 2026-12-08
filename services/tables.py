"""Mapa de mesas: quantidade configurável e estado de cada mesa em tempo real."""
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session

from models.entities import AppSetting, Audit, Comanda, ComandaOrder, Order
from utils.clock import local_now

DEFAULT_TABLE_COUNT = 5
MAX_TABLE_COUNT = 40
TABLE_COUNT_SETTING = "mesas.quantidade"

FREE = "Livre"
PREPARING = "Preparando"
SERVE = "Servir"
EATING = "Consumindo"
CAN_CLOSE = "Pode fechar"
# Quanto mais alto, mais urgente para o atendimento (ordena a lista de "precisam de atenção").
PRIORITY = {SERVE: 4, CAN_CLOSE: 3, PREPARING: 2, EATING: 1, FREE: 0}


@dataclass(frozen=True)
class TableState:
    number: int
    state: str
    comanda_id: int | None = None
    total: float = 0.0
    opened_at: datetime | None = None
    minutes_open: int = 0
    orders_preparing: int = 0
    orders_ready: int = 0

    @property
    def occupied(self) -> bool:
        return self.state != FREE


def table_count(session: Session) -> int:
    setting = session.get(AppSetting, TABLE_COUNT_SETTING)
    try:
        value = int(setting.value) if setting is not None else DEFAULT_TABLE_COUNT
    except ValueError:
        return DEFAULT_TABLE_COUNT
    return min(max(value, 1), MAX_TABLE_COUNT)


def set_table_count(session: Session, count: int, responsible: str = "SISTEMA_HOMOLOGACAO") -> None:
    if isinstance(count, bool) or int(count) != count:
        raise ValueError("Informe um número inteiro de mesas.")
    count = int(count)
    if count < 1 or count > MAX_TABLE_COUNT:
        raise ValueError(f"A quantidade de mesas deve ficar entre 1 e {MAX_TABLE_COUNT}.")
    # Conta também os pedidos ainda sem comanda (ela só nasce quando a cozinha finaliza o pedido):
    # antes, uma mesa com pedido em preparo podia ser "removida" e o pedido sumia do mapa.
    highest_comanda = session.scalar(select(func.max(Comanda.table_number)).where(Comanda.status == "Aberta")) or 0
    highest_order = session.scalar(select(func.max(Order.table_number)).where(
        Order.status.not_in(("Finalizado", "Cancelado")))) or 0
    highest_open = max(highest_comanda, highest_order)
    if count < highest_open:
        raise ValueError(f"A mesa {highest_open:02d} está em atendimento; feche-a antes de reduzir para {count} mesas.")
    setting = session.get(AppSetting, TABLE_COUNT_SETTING)
    if setting is None:
        session.add(AppSetting(key=TABLE_COUNT_SETTING, value=str(count)))
    else:
        setting.value = str(count)
    session.add(Audit(responsible=responsible, action="Quantidade de mesas alterada", details=f"{count} mesas"))
    session.commit()


def table_map(session: Session, now: datetime | None = None) -> list[TableState]:
    """Estado de todas as mesas (1..N), com a comanda aberta de cada uma e o andamento dos pedidos."""
    now = now or local_now()
    total_tables = table_count(session)
    comandas = session.scalars(
        select(Comanda).where(Comanda.status == "Aberta", Comanda.table_number.is_not(None))
        .order_by(Comanda.created_at)
    ).all()
    by_table: dict[int, Comanda] = {}
    for comanda in comandas:
        by_table.setdefault(comanda.table_number, comanda)
    statuses: dict[int, list[str]] = {}
    if by_table:
        rows = session.execute(
            select(ComandaOrder.comanda_id, Order.status)
            .join(Order, Order.id == ComandaOrder.order_id)
            .where(ComandaOrder.comanda_id.in_([c.id for c in by_table.values()]))
        ).all()
        for comanda_id, status in rows:
            statuses.setdefault(comanda_id, []).append(status)
    # A comanda de um pedido novo só nasce quando a cozinha o finaliza; até lá a mesa já está ocupada.
    unlinked: dict[int, list[tuple[str, float, datetime]]] = {}
    for number, status, total, created_at in session.execute(
        select(Order.table_number, Order.status, Order.total, Order.created_at)
        .where(Order.table_number.is_not(None), Order.status.not_in(("Finalizado", "Cancelado")),
               ~exists().where(ComandaOrder.order_id == Order.id))  # NOT EXISTS usa o índice único de order_id
        .order_by(Order.created_at)
    ):
        unlinked.setdefault(number, []).append((status, float(total), created_at))

    result: list[TableState] = []
    for number in range(1, total_tables + 1):
        comanda = by_table.get(number)
        waiting = unlinked.get(number, [])
        if comanda is None and not waiting:
            result.append(TableState(number=number, state=FREE))
            continue
        live = [status for status in (statuses.get(comanda.id, []) if comanda else []) if status != "Cancelado"]
        live += [status for status, _, _ in waiting]
        preparing = sum(status in ("Recebido", "Em preparo") for status in live)
        ready = sum(status == "Pronto" for status in live)
        if ready:
            state = SERVE
        elif preparing:
            state = PREPARING
        elif comanda is not None and live and all(status == "Finalizado" for status in live) and comanda.total > 0:
            state = CAN_CLOSE
        else:
            state = EATING
        opened_at = comanda.created_at if comanda else waiting[0][2]
        total = (float(comanda.total) if comanda else 0.0) + sum(amount for _, amount, _ in waiting)
        result.append(TableState(
            number=number, state=state, comanda_id=comanda.id if comanda else None, total=total,
            opened_at=opened_at, minutes_open=max(int((now - opened_at).total_seconds() // 60), 0),
            orders_preparing=preparing, orders_ready=ready,
        ))
    return result


def tables_needing_attention(tables: list[TableState]) -> list[TableState]:
    """Mesas com algo a fazer agora (pedido pronto para servir ou conta pronta para fechar), mais urgentes primeiro."""
    urgent = [table for table in tables if table.state in (SERVE, CAN_CLOSE)]
    return sorted(urgent, key=lambda table: (-PRIORITY[table.state], -table.minutes_open, table.number))
