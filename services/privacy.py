"""Direitos do titular (LGPD, art. 18) para clientes: acesso, correção, exportação, anonimização e unificação.

Pedidos, comandas e valores são registros contábeis e ficam intactos: anonimizar troca só o que identifica a
pessoa (nome, telefone, anotações e observações em texto livre). A auditoria registra o número do cadastro,
nunca o nome, para que a própria trilha não guarde de novo o dado que acabou de ser apagado.
"""
import csv
from dataclasses import dataclass
from datetime import datetime
import io

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from models.entities import Comanda, Customer, Order, OrderItem, Product
from services.domain import audit

ANONYMIZED_PREFIX = "Cliente anonimizado #"
NAME_MAX_LENGTH = 120                                  # clientes.name
IN_PROGRESS_STATUSES = ("Recebido", "Em preparo", "Pronto")


@dataclass(frozen=True)
class CustomerSummary:
    id: int
    name: str
    order_count: int
    last_order_at: datetime | None

    @property
    def anonymized(self) -> bool:
        return is_anonymized(self.name)


def is_anonymized(name: str) -> bool:
    return (name or "").startswith(ANONYMIZED_PREFIX)


def find_customers(session: Session, term: str = "", limit: int = 50,
                   include_anonymized: bool = False) -> list[CustomerSummary]:
    """Busca por parte do nome (sem diferenciar maiúsculas); sem termo, lista os de pedido mais recente."""
    last_order = func.max(Order.created_at)
    query = (select(Customer.id, Customer.name, func.count(Order.id), last_order)
             .outerjoin(Order, Order.customer_id == Customer.id)
             .group_by(Customer.id, Customer.name))
    cleaned = term.strip().lower()
    if cleaned:
        query = query.where(func.lower(Customer.name).contains(cleaned, autoescape=True))
    if not include_anonymized:
        query = query.where(Customer.name.not_like(f"{ANONYMIZED_PREFIX}%"))
    query = query.order_by(last_order.desc().nulls_last(), Customer.id.desc()).limit(limit)
    return [CustomerSummary(row_id, name, count, last) for row_id, name, count, last in session.execute(query)]


def _customer(session: Session, customer_id: int) -> Customer:
    customer = session.get(Customer, customer_id)
    if customer is None:
        raise ValueError("Cliente não encontrado.")
    return customer


def rename_customer(session: Session, customer_id: int, new_name: str, responsible: str) -> None:
    """Correção (art. 18, III)."""
    customer = _customer(session, customer_id)
    if is_anonymized(customer.name):
        raise ValueError("Cadastro anonimizado não pode voltar a ter nome.")
    cleaned = " ".join(new_name.split())
    if not cleaned:
        raise ValueError("Informe o nome do cliente.")
    if len(cleaned) > NAME_MAX_LENGTH:
        raise ValueError(f"O nome pode ter no máximo {NAME_MAX_LENGTH} caracteres.")
    if is_anonymized(cleaned):
        raise ValueError("Esse nome é reservado para cadastros anonimizados.")
    if cleaned == customer.name:
        return
    customer.name = cleaned
    audit(session, "Cliente corrigido", f"Cliente #{customer.id}: nome corrigido", responsible)
    session.commit()


def export_customer_csv(session: Session, customer_id: int, responsible: str) -> bytes:
    """Acesso e portabilidade (art. 18, II e V): dados do cadastro e histórico de pedidos, em CSV para Excel."""
    customer = _customer(session, customer_id)
    rows = session.execute(
        select(Order.id, Order.created_at, Order.table_number, Order.status, Order.total, Order.notes,
               Product.name, OrderItem.quantity, OrderItem.unit_price, OrderItem.notes)
        .join(OrderItem, OrderItem.order_id == Order.id)
        .join(Product, Product.id == OrderItem.product_id)
        .where(Order.customer_id == customer.id)
        .order_by(Order.created_at, Order.id, OrderItem.id)
    ).all()
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";")
    writer.writerow(["Cadastro", "Nome", "Telefone", "Anotações"])
    writer.writerow([customer.id, customer.name, customer.phone or "", customer.notes or ""])
    writer.writerow([])
    writer.writerow(["Pedido", "Data e hora", "Mesa", "Situação", "Total do pedido", "Observação do pedido",
                     "Produto", "Quantidade", "Preço unitário", "Observação do item"])
    for order_id, created_at, table, status, total, order_notes, product, quantity, unit_price, item_notes in rows:
        writer.writerow([order_id, f"{created_at:%d/%m/%Y %H:%M}" if created_at else "", table or "", status,
                         f"{float(total):.2f}".replace(".", ","), order_notes or "", product, quantity,
                         f"{float(unit_price):.2f}".replace(".", ","), item_notes or ""])
    audit(session, "Dados do cliente exportados", f"Cliente #{customer.id}", responsible)
    session.commit()
    return buffer.getvalue().encode("utf-8-sig")


def _ensure_nothing_in_progress(session: Session, customer_ids: list[int], action: str) -> None:
    open_comanda = session.scalar(select(Comanda.id).where(Comanda.customer_id.in_(customer_ids),
                                                           Comanda.status == "Aberta").limit(1))
    active_order = session.scalar(select(Order.id).where(Order.customer_id.in_(customer_ids),
                                                         Order.status.in_(IN_PROGRESS_STATUSES)).limit(1))
    if open_comanda is not None or active_order is not None:
        raise ValueError(f"Há comanda aberta ou pedido em andamento para este cliente. "
                         f"Finalize o atendimento antes de {action}.")


def anonymize_customer(session: Session, customer_id: int, responsible: str) -> int:
    """Eliminação (art. 18, IV e VI) sem apagar registros fiscais. Devolve quantos pedidos foram limpos.

    Observações em texto livre saem junto porque costumam ter dado de saúde ("alergia a amendoim").
    """
    customer = _customer(session, customer_id)
    if is_anonymized(customer.name):
        raise ValueError("Este cadastro já está anonimizado.")
    _ensure_nothing_in_progress(session, [customer.id], "anonimizar")
    order_ids = list(session.scalars(select(Order.id).where(Order.customer_id == customer.id)))
    if order_ids:
        session.execute(update(Order).where(Order.id.in_(order_ids)).values(notes=""))
        session.execute(update(OrderItem).where(OrderItem.order_id.in_(order_ids)).values(notes=""))
    customer.name = f"{ANONYMIZED_PREFIX}{customer.id}"
    customer.phone = ""
    customer.notes = ""
    audit(session, "Cliente anonimizado",
          f"Cliente #{customer.id}: nome, telefone e observações de {len(order_ids)} pedido(s) removidos", responsible)
    session.commit()
    return len(order_ids)


def merge_customers(session: Session, keep_id: int, duplicate_ids: list[int], responsible: str) -> int:
    """Une cadastros repetidos da mesma pessoa (N2): pedidos e comandas passam para `keep_id`.

    A decisão de que são a mesma pessoa é sempre de quem opera: "Ana" no balcão pode ser mais de uma pessoa,
    então o app nunca junta cadastros sozinho. Devolve quantos cadastros foram removidos.
    """
    duplicates = [value for value in dict.fromkeys(duplicate_ids) if value != keep_id]
    if not duplicates:
        raise ValueError("Escolha ao menos um cadastro para unir ao principal.")
    keep = _customer(session, keep_id)
    found = list(session.scalars(select(Customer).where(Customer.id.in_(duplicates))))
    if len(found) != len(duplicates):
        raise ValueError("Cliente não encontrado. Atualize a busca e tente de novo.")
    if is_anonymized(keep.name) or any(is_anonymized(item.name) for item in found):
        raise ValueError("Cadastros anonimizados não podem ser unidos.")
    _ensure_nothing_in_progress(session, [keep.id, *duplicates], "unir os cadastros")
    session.execute(update(Order).where(Order.customer_id.in_(duplicates)).values(customer_id=keep.id))
    session.execute(update(Comanda).where(Comanda.customer_id.in_(duplicates)).values(customer_id=keep.id))
    for item in found:
        if not keep.phone and item.phone:
            keep.phone = item.phone
        session.delete(item)
    audit(session, "Clientes unificados",
          f"Cadastros {', '.join(f'#{value}' for value in duplicates)} unidos ao #{keep.id}", responsible)
    session.commit()
    return len(found)
