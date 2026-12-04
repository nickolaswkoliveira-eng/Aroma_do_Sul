from collections.abc import Iterator
from collections.abc import Callable
from contextlib import nullcontext
from datetime import date, timedelta
from decimal import Decimal
from functools import wraps
from math import ceil
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from typing import Concatenate, ParamSpec, TypeVar

from config import MODO_DEMONSTRACAO
from models.entities import (
    Addon, Audit, CashMovement, CashSession, Comanda, ComandaOrder, ComandaPayment, Customer, Order,
    OrderItem, OrderItemAddon, OwnConsumption, Payable, Product, Purchase, Receivable, RecipeItem, Stock,
    StockMovement,
)
from services.demo_environment import track_demo_records
from services.manager_pin import verify_manager_pin
from services.tables import DEFAULT_TABLE_COUNT, table_count
from utils.clock import local_now, local_today
from utils.money import CENT, money, money_float, money_sum


STATUSES = ("Recebido", "Em preparo", "Pronto", "Entregue", "Finalizado", "Cancelado")
TABLE_MIN = 1
TABLE_MAX = DEFAULT_TABLE_COUNT  # padrão; a quantidade real é configurável (services.tables.table_count)
_P = ParamSpec("_P")
_R = TypeVar("_R")


def _track_demo_mutations(
    function: Callable[Concatenate[Session, _P], _R],
) -> Callable[Concatenate[Session, _P], _R]:
    @wraps(function)
    def wrapper(session: Session, *args: _P.args, **kwargs: _P.kwargs) -> _R:
        tracking = track_demo_records(session) if MODO_DEMONSTRACAO else nullcontext()
        try:
            with tracking:
                return function(session, *args, **kwargs)
        except (ValueError, SQLAlchemyError, KeyError, TypeError):
            if session.in_transaction():
                session.rollback()
            raise

    return wrapper


def audit(session: Session, action: str, details: str = "", responsible: str = "SISTEMA_HOMOLOGACAO") -> None:
    session.add(Audit(responsible=responsible, action=action, details=details))


def stock_level(quantity: float, minimum: float) -> str:
    if quantity <= 0:
        return "Zerado"
    if minimum > 0:
        ratio = quantity / minimum
        if ratio <= .2:
            return "Crítico"
        if ratio < .5:
            return "Atenção"
    return "Adequado"


def _stock_requirements(session: Session, product_quantities: dict[int, int]) -> dict[int, float]:
    required: dict[int, float] = {}
    for product_id, quantity in product_quantities.items():
        recipes = session.scalars(select(RecipeItem).where(RecipeItem.product_id == product_id)).all()
        if recipes:
            for recipe in recipes:
                required[recipe.ingredient_id] = required.get(recipe.ingredient_id, 0) + recipe.quantity * quantity
        else:
            required[product_id] = required.get(product_id, 0) + quantity
    return required


KIND_READY, KIND_PREPARED, KIND_SUPPLY = "Pronto", "Preparado", "Insumo"


def product_requires_preparation(session: Session, product: Product) -> bool:
    """Produto preparado passa pela cozinha; produto pronto (água, refrigerante) sai direto do estoque.

    O campo explícito manda. Quando está vazio (produtos antigos), vale a regra anterior:
    ter ficha técnica significa que é preparado.
    """
    if product.requires_preparation is not None:
        return bool(product.requires_preparation)
    return session.scalar(select(RecipeItem.id).where(
        RecipeItem.product_id == product.id, RecipeItem.ingredient_id != RecipeItem.product_id).limit(1)) is not None


def classify_products(session: Session, products: list[Product]) -> dict[int, str]:
    """Insumo (não é vendido), Pronto ou Preparado, para exibição e filtros."""
    with_recipe = set(session.scalars(select(RecipeItem.product_id).where(
        RecipeItem.ingredient_id != RecipeItem.product_id)).all())
    kinds = {}
    for product in products:
        if float(product.sale_price or 0) <= 0:
            kinds[product.id] = KIND_SUPPLY
        elif product.requires_preparation is None:
            kinds[product.id] = KIND_PREPARED if product.id in with_recipe else KIND_READY
        else:
            kinds[product.id] = KIND_PREPARED if product.requires_preparation else KIND_READY
    return kinds


def _addon_requirements(session: Session, addon_quantities: dict[int, int]) -> dict[int, float]:
    """Insumo que os adicionais consomem (quantidade por unidade vendida do item)."""
    required: dict[int, float] = {}
    if not addon_quantities:
        return required
    for addon in session.scalars(select(Addon).where(Addon.id.in_(addon_quantities))).all():
        if addon.ingredient_id and addon.ingredient_quantity > 0:
            required[addon.ingredient_id] = required.get(addon.ingredient_id, 0) + (
                addon.ingredient_quantity * addon_quantities[addon.id])
    return required


def _merge_requirements(*parts: dict[int, float]) -> dict[int, float]:
    merged: dict[int, float] = {}
    for part in parts:
        for product_id, quantity in part.items():
            merged[product_id] = merged.get(product_id, 0) + quantity
    return merged


def _order_addon_quantities(session: Session, order_id: int, prepared: bool) -> dict[int, int]:
    """Adicionais do pedido (por unidade de item) separados entre itens preparados e prontos."""
    rows = session.execute(
        select(OrderItemAddon.addon_id, func.sum(OrderItem.quantity))
        .join(OrderItem, OrderItem.id == OrderItemAddon.order_item_id)
        .where(OrderItem.order_id == order_id, OrderItem.requires_preparation.is_(prepared),
               OrderItemAddon.addon_id.is_not(None))
        .group_by(OrderItemAddon.addon_id)
    ).all()
    return {addon_id: int(quantity) for addon_id, quantity in rows}


def _merge_counts(first: dict[int, int], second: dict[int, int]) -> dict[int, int]:
    merged = dict(first)
    for key, value in second.items():
        merged[key] = merged.get(key, 0) + value
    return merged


def _consume_order_stock(
    session: Session,
    required_stock: dict[int, float],
    order_id: int,
    responsible: str,
    reason_prefix: str,
) -> None:
    for ingredient_id, required in required_stock.items():
        stock = session.scalar(select(Stock).where(Stock.product_id == ingredient_id))
        stock.quantity -= required
        stock.updated_at = local_now()
        session.add(StockMovement(
            product_id=ingredient_id,
            movement_type="Saída",
            quantity=required,
            reason=f"{reason_prefix} #{order_id}",
            responsible=responsible,
        ))


def _validate_stock(session: Session, required: dict[int, float]) -> None:
    for product_id, quantity in required.items():
        stock = session.scalar(select(Stock).where(Stock.product_id == product_id))
        product = session.get(Product, product_id)
        if stock is None or stock.quantity < quantity:
            raise ValueError(f"Estoque insuficiente: {product.name if product else 'produto/ingrediente'}.")


def _is_postgres(session: Session) -> bool:
    bind = session.get_bind()
    return bool(bind and bind.dialect.name == "postgresql")


def _lock_stocks(session: Session, product_ids: set[int]) -> dict[int, Stock]:
    if not product_ids:
        return {}
    query = select(Stock).where(Stock.product_id.in_(product_ids))
    if _is_postgres(session):
        query = query.with_for_update()
    locked = session.scalars(query).all()
    return {row.product_id: row for row in locked}


def _lock_order(session: Session, order_id: int) -> Order:
    query = select(Order).where(Order.id == order_id)
    if _is_postgres(session):
        query = query.with_for_update()
    locked = session.scalar(query)
    if locked is None:
        raise ValueError("Pedido não encontrado.")
    return locked


def _lock_comanda(session: Session, comanda_id: int) -> Comanda:
    query = select(Comanda).where(Comanda.id == comanda_id)
    if _is_postgres(session):
        query = query.with_for_update()
    locked = session.scalar(query)
    if locked is None:
        raise ValueError("Comanda não encontrada.")
    return locked


def _lock_open_cash(session: Session) -> CashSession | None:
    query = select(CashSession).where(CashSession.is_open.is_(True)).order_by(CashSession.id)
    if _is_postgres(session):
        query = query.with_for_update()
    return session.scalar(query)


def normalize_table_number(table_number: int | None, limit: int = TABLE_MAX) -> int | None:
    if table_number is None:
        return None
    if isinstance(table_number, bool):
        raise ValueError("Mesa inválida.")
    normalized = int(table_number)
    if normalized < TABLE_MIN or normalized > limit:
        raise ValueError(f"Mesa inválida. Use um número entre {TABLE_MIN:02d} e {limit:02d}.")
    return normalized


def _validate_open_table_conflict(
    session: Session,
    table_number: int | None,
    *,
    ignore_comanda_id: int | None = None,
) -> None:
    if table_number is None:
        return
    query = select(Comanda.id).where(
        Comanda.status == "Aberta",
        Comanda.table_number == table_number,
    )
    if ignore_comanda_id is not None:
        query = query.where(Comanda.id != ignore_comanda_id)
    conflict = session.scalar(query.limit(1))
    if conflict is not None:
        raise ValueError(f"A mesa {table_number:02d} já possui uma comanda aberta.")


@_track_demo_mutations
def create_order(session: Session, items: list[dict], customer_name: str = "", phone: str = "", notes: str = "",
                 responsible: str = "SISTEMA_HOMOLOGACAO",
                 comanda_id: int | None = None,
                 table_number: int | None = None) -> Order:
    if not items:
        raise ValueError("Adicione ao menos um item ao pedido.")
    normalized_table = normalize_table_number(table_number, table_count(session))
    comanda = _lock_comanda(session, comanda_id) if comanda_id is not None else None
    if comanda_id is not None and (comanda is None or comanda.status != "Aberta"):
        raise ValueError("A comanda selecionada não está aberta.")
    if comanda is not None and (customer_name.strip() or phone.strip()):
        raise ValueError("Pedidos vinculados herdam o cliente da comanda.")
    if comanda is not None and normalized_table is not None and comanda.table_number != normalized_table:
        raise ValueError("Pedidos vinculados herdam a mesa da comanda.")
    if comanda is None:
        _validate_open_table_conflict(session, normalized_table)
    cash = _lock_open_cash(session)
    if cash is None:
        raise ValueError("Caixa fechado. Abra um turno para registrar novos pedidos.")
    requested: dict[int, int] = {}
    needs_prep: dict[int, bool] = {}
    total_parts: list[float] = []
    entry_addons: list[list[Addon]] = []
    prepared_addons: dict[int, int] = {}
    ready_addons: dict[int, int] = {}
    wanted_addon_ids = {int(addon_id) for entry in items for addon_id in entry.get("addons", [])}
    addons_by_id = {addon.id: addon for addon in session.scalars(
        select(Addon).where(Addon.id.in_(wanted_addon_ids))).all()} if wanted_addon_ids else {}
    for entry in items:
        product = session.get(Product, int(entry["product_id"]))
        quantity = int(entry["quantity"])
        if product is None or not product.active or quantity < 1:
            raise ValueError("Produto ou quantidade inválida.")
        chosen = []
        for addon_id in dict.fromkeys(int(value) for value in entry.get("addons", [])):
            addon = addons_by_id.get(addon_id)
            if addon is None or not addon.active:
                raise ValueError("Adicional indisponível. Atualize o pedido.")
            chosen.append(addon)
        entry_addons.append(chosen)
        requested[product.id] = requested.get(product.id, 0) + quantity
        needs_prep[product.id] = product_requires_preparation(session, product)
        if needs_prep[product.id] and session.scalar(select(RecipeItem.id).where(
                RecipeItem.product_id == product.id).limit(1)) is None and session.scalar(
                select(Stock.id).where(Stock.product_id == product.id)) is None:
            raise ValueError(f"{product.name} ainda não tem ficha técnica. "
                             "Monte os ingredientes em Estoque > Ficha técnica antes de vender.")
        extras = money_sum([money(addon.price) for addon in chosen]) if chosen else Decimal("0.00")
        total_parts.append(money_float((money(product.sale_price) + extras) * quantity))
        bucket = prepared_addons if needs_prep[product.id] else ready_addons
        for addon in chosen:
            bucket[addon.id] = bucket.get(addon.id, 0) + quantity
    total = money_float(money_sum(total_parts))
    required_stock = _merge_requirements(
        _stock_requirements(session, requested),
        _addon_requirements(session, _merge_counts(prepared_addons, ready_addons)),
    )
    locked_stocks = _lock_stocks(session, set(required_stock))
    for product_id, quantity in required_stock.items():
        stock = locked_stocks.get(product_id)
        product = session.get(Product, product_id)
        if stock is None or stock.quantity < quantity:
            raise ValueError(f"Estoque insuficiente: {product.name if product else 'produto/ingrediente'}.")
    requires_preparation = any(needs_prep.values())
    customer = session.get(Customer, comanda.customer_id) if comanda and comanda.customer_id else None
    if comanda is None and (customer_name.strip() or phone.strip()):
        customer = Customer(name=customer_name.strip() or "Cliente", phone=phone.strip())
        session.add(customer)
        session.flush()
    order = Order(
        customer_id=customer.id if customer else None,
        table_number=comanda.table_number if comanda is not None else normalized_table,
        notes=notes.strip(),
        status="Recebido",
    )
    session.add(order)
    session.flush()
    for entry, chosen in zip(items, entry_addons):
        product = session.get(Product, int(entry["product_id"]))
        quantity = int(entry["quantity"])
        extras = money_sum([money(addon.price) for addon in chosen]) if chosen else Decimal("0.00")
        item = OrderItem(order_id=order.id, product_id=product.id, quantity=quantity,
                         unit_price=money_float(money(product.sale_price) + extras), notes=entry.get("notes", ""),
                         requires_preparation=needs_prep[product.id])
        session.add(item)
        session.flush()
        for addon in chosen:
            session.add(OrderItemAddon(order_item_id=item.id, addon_id=addon.id, name=addon.name, price=addon.price))
    order.total = total
    if comanda is not None:
        session.add(ComandaOrder(comanda_id=comanda.id, order_id=order.id))
        comanda.total += total
    if not requires_preparation:
        now = local_now()
        _consume_order_stock(session, required_stock, order.id, responsible, "Baixa imediata do pedido")
        order.status = "Finalizado"
        order.started_at = now
        order.ready_at = now
        order.delivered_at = now
        order.finished_at = now
        if comanda is None:
            comanda = Comanda(customer_id=order.customer_id, table_number=order.table_number, total=order.total)
            session.add(comanda)
            session.flush()
            session.add(ComandaOrder(comanda_id=comanda.id, order_id=order.id))
    else:
        # Pedido misto: o que é pronto (água, refrigerante) não espera a cozinha e já baixa o estoque agora.
        ready_quantities = {pid: qty for pid, qty in requested.items() if not needs_prep[pid]}
        ready_required = _merge_requirements(
            _stock_requirements(session, ready_quantities), _addon_requirements(session, ready_addons))
        if ready_required:
            _consume_order_stock(session, ready_required, order.id, responsible,
                                 "Baixa imediata de itens prontos do pedido")
    audit(session, "Pedido criado", f"Pedido #{order.id} | Total R$ {total:.2f}", responsible)
    session.commit()
    return order


@_track_demo_mutations
def update_order_status(session: Session, order: Order, new_status: str,
                        responsible: str = "SISTEMA_HOMOLOGACAO") -> None:
    locked_order = _lock_order(session, order.id)
    if new_status not in STATUSES:
        raise ValueError("Status de pedido inválido.")
    next_status = {"Recebido": "Em preparo", "Em preparo": "Pronto",
                   "Pronto": "Entregue", "Entregue": "Finalizado"}.get(locked_order.status)
    if new_status != next_status:
        raise ValueError(f"O próximo status permitido é {next_status or 'nenhum'}.")
    if new_status == "Em preparo" and locked_order.started_at is None:
        order_items = session.scalars(select(OrderItem).where(
            OrderItem.order_id == locked_order.id, OrderItem.requires_preparation.is_(True))).all()
        product_quantities: dict[int, int] = {}
        for item in order_items:
            product_quantities[item.product_id] = product_quantities.get(item.product_id, 0) + item.quantity
        required_stock = _merge_requirements(
            _stock_requirements(session, product_quantities),
            _addon_requirements(session, _order_addon_quantities(session, locked_order.id, prepared=True)))
        _lock_stocks(session, set(required_stock))
        _validate_stock(session, required_stock)
        locked_order.started_at = local_now()
        _consume_order_stock(session, required_stock, locked_order.id, responsible, "Baixa do pedido")
    if new_status == "Pronto" and locked_order.ready_at is None:
        locked_order.ready_at = local_now()
    if new_status == "Entregue" and locked_order.delivered_at is None:
        locked_order.delivered_at = local_now()
    if new_status == "Finalizado" and locked_order.finished_at is None:
        locked_order.finished_at = local_now()
        comanda_order = session.scalar(
            select(ComandaOrder).where(ComandaOrder.order_id == locked_order.id)
        )
        if comanda_order is None:
            # Outro pedido da mesma mesa já pode ter aberto a comanda: soma nela em vez de travar a cozinha.
            comanda = session.scalar(select(Comanda).where(
                Comanda.status == "Aberta", Comanda.table_number == locked_order.table_number,
            ).order_by(Comanda.id).limit(1)) if locked_order.table_number is not None else None
            if comanda is not None:
                comanda.total += locked_order.total
            else:
                comanda = Comanda(
                    customer_id=locked_order.customer_id,
                    table_number=locked_order.table_number,
                    total=locked_order.total,
                )
                session.add(comanda)
                session.flush()
            session.add(ComandaOrder(comanda_id=comanda.id, order_id=locked_order.id))
    locked_order.status = new_status
    audit(session, "Status do pedido alterado", f"Pedido #{locked_order.id}: {new_status}", responsible)
    session.commit()


@_track_demo_mutations
def cancel_order(session: Session, order: Order, reason: str,
                responsible: str = "SISTEMA_HOMOLOGACAO") -> None:
    locked_order = _lock_order(session, order.id)
    reason = reason.strip()
    if len(reason) < 5:
        raise ValueError("Informe um motivo com ao menos 5 caracteres.")
    if locked_order.status == "Cancelado":
        raise ValueError("Este pedido já foi cancelado.")
    if locked_order.status == "Finalizado":
        raise ValueError("Pedidos finalizados não podem ser cancelados; registre um estorno.")

    items = session.scalars(select(OrderItem).where(OrderItem.order_id == locked_order.id)).all()
    returned: dict[int, int] = {}
    for item in items:
        # Itens prontos baixaram no pedido; os preparados só baixam quando o preparo começa.
        if not item.requires_preparation or locked_order.started_at is not None:
            returned[item.product_id] = returned.get(item.product_id, 0) + item.quantity
    returned_addons = _order_addon_quantities(session, locked_order.id, prepared=False)
    if locked_order.started_at is not None:
        returned_addons = _merge_counts(returned_addons, _order_addon_quantities(session, locked_order.id, prepared=True))
    if returned or returned_addons:
        product_quantities = returned
        required_stock = _merge_requirements(
            _stock_requirements(session, product_quantities), _addon_requirements(session, returned_addons))
        _lock_stocks(session, set(required_stock))
        for product_id, quantity in required_stock.items():
            stock = session.scalar(select(Stock).where(Stock.product_id == product_id))
            if stock is None:
                stock = Stock(product_id=product_id, quantity=0, minimum_quantity=0)
                session.add(stock)
                session.flush()
            stock.quantity += quantity
            stock.updated_at = local_now()
            session.add(StockMovement(
                product_id=product_id,
                movement_type="Entrada",
                quantity=quantity,
                reason=f"Estorno do pedido #{locked_order.id}: {reason}",
                responsible=responsible,
            ))

    comanda_order = session.scalar(select(ComandaOrder).where(ComandaOrder.order_id == locked_order.id))
    if comanda_order is not None:
        comanda = _lock_comanda(session, comanda_order.comanda_id)
        if comanda and comanda.status == "Aberta":
            comanda.total -= locked_order.total

    locked_order.status = "Cancelado"
    audit(session, "Pedido cancelado", f"Pedido #{locked_order.id} | {reason}", responsible)
    session.commit()


PAYMENT_METHODS = ("Dinheiro", "Pix", "Crédito", "Débito")


def _paid_total(session: Session, comanda_id: int) -> Decimal:
    return money(session.scalar(
        select(func.coalesce(func.sum(ComandaPayment.amount), 0)).where(ComandaPayment.comanda_id == comanda_id)
    ))


def comanda_balance(session: Session, comanda: Comanda) -> dict[str, float]:
    """Subtotal, desconto, valor a pagar, já pago e saldo restante da comanda."""
    subtotal = money(comanda.total)
    discount = min(money(comanda.discount), subtotal)
    due = subtotal - discount
    paid = _paid_total(session, comanda.id)
    return {
        "subtotal": float(subtotal),
        "discount": float(discount),
        "due": float(due),
        "paid": float(paid),
        "remaining": float(max(due - paid, Decimal("0.00"))),
    }


def equal_share(remaining: float, people: int) -> float:
    """Parcela por pessoa; os centavos que sobram ficam para a última a pagar."""
    if people < 1:
        raise ValueError("Informe ao menos uma pessoa.")
    if people == 1:
        return money_float(remaining)
    cents = int(money(remaining) * 100)
    return money_float(Decimal(cents // people) / 100)


def discount_from_percent(subtotal: float, percent: float) -> float:
    if percent <= 0 or percent >= 100:
        raise ValueError("O percentual deve estar entre 0 e 100.")
    return money_float(money(subtotal) * money(percent) / 100)


@_track_demo_mutations
def receive_comanda_payment(
    session: Session,
    comanda: Comanda,
    method: str,
    amount: float,
    responsible: str = "SISTEMA_HOMOLOGACAO",
) -> dict[str, float | bool]:
    locked_comanda = _lock_comanda(session, comanda.id)
    if locked_comanda.status != "Aberta":
        raise ValueError("Esta comanda já foi fechada.")
    if method not in PAYMENT_METHODS:
        raise ValueError("Forma de pagamento inválida.")
    pending_order = session.scalar(
        select(Order.id)
        .join(ComandaOrder, ComandaOrder.order_id == Order.id)
        .where(
            ComandaOrder.comanda_id == locked_comanda.id,
            Order.status.not_in(("Finalizado", "Cancelado")),  # cancelado não bloqueia a conta
        )
        .limit(1)
    )
    if pending_order is not None:
        raise ValueError("Finalize os pedidos vinculados à comanda antes de fechar a conta.")
    cash = _lock_open_cash(session)
    if cash is None:
        raise ValueError("Abra o caixa antes de receber o pagamento da comanda.")
    if locked_comanda.total <= 0:
        raise ValueError("Não é possível fechar uma comanda sem valor.")
    received = money(amount)
    if received <= 0:
        raise ValueError("O valor recebido deve ser maior que zero.")
    remaining = money(comanda_balance(session, locked_comanda)["remaining"])
    if remaining <= 0:
        raise ValueError("Não há saldo a receber nesta comanda.")
    if received > remaining:
        raise ValueError(f"O valor excede o saldo da comanda (falta R$ {remaining:.2f}).")

    session.add(ComandaPayment(
        comanda_id=locked_comanda.id, method=method, amount=float(received), received_by=responsible,
    ))
    session.add(CashMovement(
        cash_session_id=cash.id,
        movement_type="Entrada",
        method=method,
        amount=float(received),
        description=f"Comanda #{locked_comanda.id}",
    ))
    new_remaining = remaining - received
    closed = new_remaining <= 0
    if closed:
        locked_comanda.status = "Fechada"
        locked_comanda.closed_at = local_now()
        locked_comanda.total = money_float(locked_comanda.total)
    audit(
        session,
        "Comanda fechada" if closed else "Pagamento parcial de comanda",
        f"Comanda #{locked_comanda.id} | {method} | R$ {received:.2f}"
        + ("" if closed else f" | falta R$ {new_remaining:.2f}"),
        responsible,
    )
    session.commit()
    return {"amount": float(received), "remaining": float(new_remaining), "closed": closed}


def close_comanda(
    session: Session,
    comanda: Comanda,
    method: str,
    responsible: str = "SISTEMA_HOMOLOGACAO",
) -> float:
    """Recebe todo o saldo restante em uma única forma de pagamento e fecha a comanda."""
    remaining = comanda_balance(session, comanda)["remaining"]
    return float(receive_comanda_payment(session, comanda, method, remaining, responsible)["amount"])


@_track_demo_mutations
def apply_comanda_discount(
    session: Session,
    comanda: Comanda,
    amount: float,
    reason: str,
    manager_pin: str,
    responsible: str = "SISTEMA_HOMOLOGACAO",
) -> float:
    verify_manager_pin(session, manager_pin, responsible)
    locked_comanda = _lock_comanda(session, comanda.id)
    if locked_comanda.status != "Aberta":
        raise ValueError("Só é possível dar desconto em comandas abertas.")
    discount = money(amount)
    if discount <= 0:
        raise ValueError("Informe um desconto maior que zero.")
    limit = money(locked_comanda.total) - _paid_total(session, locked_comanda.id) - CENT
    if limit <= 0 or discount > limit:
        raise ValueError(
            "O desconto deve deixar ao menos R$ 0,01 a pagar"
            + (f" (máximo R$ {limit:.2f})." if limit > 0 else ".")
        )
    locked_comanda.discount = float(discount)
    locked_comanda.discount_reason = (reason or "").strip()[:160]
    locked_comanda.discount_by = responsible[:80]
    audit(
        session,
        "Desconto aplicado em comanda",
        f"Comanda #{locked_comanda.id} | R$ {discount:.2f} | motivo: {locked_comanda.discount_reason or '-'}"
        " | autorizado com PIN do gerente",
        responsible,
    )
    session.commit()
    return float(discount)


@_track_demo_mutations
def remove_comanda_discount(
    session: Session,
    comanda: Comanda,
    responsible: str = "SISTEMA_HOMOLOGACAO",
) -> None:
    locked_comanda = _lock_comanda(session, comanda.id)
    if locked_comanda.status != "Aberta":
        raise ValueError("Só é possível alterar o desconto de comandas abertas.")
    previous = money(locked_comanda.discount)
    locked_comanda.discount = 0
    locked_comanda.discount_reason = ""
    locked_comanda.discount_by = ""
    audit(session, "Desconto removido de comanda", f"Comanda #{locked_comanda.id} | R$ {previous:.2f}", responsible)
    session.commit()


@_track_demo_mutations
def assign_comanda_table(
    session: Session,
    comanda: Comanda,
    table_number: int | None,
    responsible: str = "SISTEMA_HOMOLOGACAO",
) -> None:
    locked_comanda = _lock_comanda(session, comanda.id)
    if locked_comanda.status != "Aberta":
        raise ValueError("Só é possível alterar mesa de comandas abertas.")
    normalized_table = normalize_table_number(table_number, table_count(session))
    _validate_open_table_conflict(session, normalized_table, ignore_comanda_id=locked_comanda.id)
    locked_comanda.table_number = normalized_table
    linked_order_ids = session.scalars(
        select(ComandaOrder.order_id).where(ComandaOrder.comanda_id == locked_comanda.id)
    ).all()
    if linked_order_ids:
        linked_orders = session.scalars(select(Order).where(Order.id.in_(linked_order_ids))).all()
        for linked_order in linked_orders:
            linked_order.table_number = normalized_table
    table_label = f"Mesa {normalized_table:02d}" if normalized_table is not None else "Sem mesa"
    audit(
        session,
        "Mesa da comanda alterada",
        f"Comanda #{locked_comanda.id} · {table_label}",
        responsible,
    )
    session.commit()


@_track_demo_mutations
def move_stock(session: Session, product_id: int, movement_type: str, quantity: float, reason: str = "",
               responsible: str = "SISTEMA_HOMOLOGACAO") -> None:
    if quantity <= 0:
        raise ValueError("A quantidade deve ser maior que zero.")
    stock_query = select(Stock).where(Stock.product_id == product_id)
    if _is_postgres(session):
        stock_query = stock_query.with_for_update()
    stock = session.scalar(stock_query)
    if stock is None:
        stock = Stock(product_id=product_id, quantity=0, minimum_quantity=0)
        session.add(stock)
        session.flush()
    if movement_type in ("Saída", "Perda"):
        if stock.quantity < quantity:
            raise ValueError("Estoque insuficiente para essa movimentação.")
        stock.quantity -= quantity
    elif movement_type == "Entrada":
        stock.quantity += quantity
    elif movement_type == "Ajuste":
        stock.quantity = quantity
    else:
        raise ValueError("Tipo de movimentação inválido.")
    stock.updated_at = local_now()
    session.add(StockMovement(product_id=product_id, movement_type=movement_type, quantity=quantity, reason=reason,
                              responsible=responsible))
    audit(session, "Movimentação de estoque", f"Produto #{product_id} | {movement_type} {quantity:g} | {reason}", responsible)
    session.commit()


def weighted_average_cost(current_quantity: float, current_cost: float, bought_quantity: float, unit_cost: float) -> float:
    """Custo médio ponderado após uma compra. Saldo zerado ou negativo não pesa: vale o custo da compra."""
    on_hand = max(current_quantity, 0.0)
    total_quantity = on_hand + bought_quantity
    if total_quantity <= 0:
        return money_float(unit_cost)
    return money_float((Decimal(str(on_hand)) * money(current_cost) + Decimal(str(bought_quantity)) * money(unit_cost))
                       / Decimal(str(total_quantity)))


@_track_demo_mutations
def register_purchase(
    session: Session,
    product_id: int,
    quantity: float,
    unit_cost: float,
    supplier: str = "",
    due_date: date | None = None,
    responsible: str = "SISTEMA_HOMOLOGACAO",
) -> dict[str, float]:
    """Entrada de estoque por compra: soma ao saldo, recalcula o custo médio e, se houver vencimento, lança a conta a pagar."""
    if quantity <= 0:
        raise ValueError("A quantidade comprada deve ser maior que zero.")
    if unit_cost <= 0:
        raise ValueError("Informe o custo unitário da compra (maior que zero).")
    product = session.get(Product, product_id)
    if product is None:
        raise ValueError("Produto não encontrado.")
    if product_requires_preparation(session, product):
        raise ValueError(
            f"{product.name} é preparado na hora e não tem estoque próprio. Registre a compra dos insumos da ficha técnica.")
    stock = _lock_stocks(session, {product_id}).get(product_id)
    if stock is None:
        stock = Stock(product_id=product_id, quantity=0, minimum_quantity=0)
        session.add(stock)
        session.flush()
    previous_cost = money_float(product.cost_price)
    new_cost = weighted_average_cost(stock.quantity, previous_cost, quantity, unit_cost)
    total = money_float(money(unit_cost) * Decimal(str(quantity)))
    supplier = (supplier or "").strip()[:120]

    stock.quantity += quantity
    stock.updated_at = local_now()
    product.cost_price = new_cost
    payable = None
    if due_date is not None:
        payable = Payable(
            description=f"Compra: {product.name}" + (f" · {supplier}" if supplier else ""),
            category="Insumos", amount=total, competence=local_today(), due_date=due_date,
        )
        session.add(payable)
        session.flush()
    session.add(Purchase(
        product_id=product_id, quantity=quantity, unit_cost=money_float(unit_cost), total=total,
        previous_cost=previous_cost, new_cost=new_cost, supplier=supplier,
        payable_id=payable.id if payable is not None else None, responsible=responsible[:80],
    ))
    session.add(StockMovement(
        product_id=product_id, movement_type="Entrada", quantity=quantity,
        reason=f"Compra{f' · {supplier}' if supplier else ''} · R$ {money_float(unit_cost):.2f}/{product.unit}",
        responsible=responsible,
    ))
    audit(session, "Compra registrada",
          f"{product.name} | {quantity:g} {product.unit} a R$ {money_float(unit_cost):.2f} | custo médio "
          f"R$ {previous_cost:.2f} → R$ {new_cost:.2f}", responsible)
    session.commit()
    return {"total": total, "previous_cost": previous_cost, "new_cost": new_cost}


@_track_demo_mutations
def register_own_consumption(
    session: Session,
    product_id: int,
    quantity: int,
    consumed_by: str = "",
    reason: str = "",
    responsible: str = "SISTEMA_HOMOLOGACAO",
) -> float:
    """Baixa o estoque de um consumo interno e registra o custo como perda, sem mexer no caixa."""
    if isinstance(quantity, bool) or int(quantity) != quantity or quantity <= 0:
        raise ValueError("A quantidade deve ser um número inteiro maior que zero.")
    product = session.get(Product, product_id)
    if product is None:
        raise ValueError("Produto não encontrado.")
    required = _stock_requirements(session, {product_id: int(quantity)})
    _lock_stocks(session, set(required))
    _validate_stock(session, required)
    unit_cost = money(product_unit_costs(session, {product_id}).get(product_id, 0))
    total_cost = unit_cost * int(quantity)
    consumption = OwnConsumption(
        product_id=product_id,
        quantity=int(quantity),
        unit_cost=float(unit_cost),
        total_cost=float(total_cost),
        consumed_by=(consumed_by or "").strip()[:80],
        reason=(reason or "").strip()[:160],
        responsible=responsible[:80],
    )
    session.add(consumption)
    session.flush()
    _consume_order_stock(session, required, consumption.id, responsible, "Consumo próprio")
    audit(
        session,
        "Consumo próprio registrado",
        f"{int(quantity)}× {product.name} | custo R$ {total_cost:.2f}"
        + (f" | {consumption.consumed_by}" if consumption.consumed_by else ""),
        responsible,
    )
    session.commit()
    return float(total_cost)


def own_consumption_total(session: Session, start: date, end: date) -> float:
    return money_float(session.scalar(
        select(func.coalesce(func.sum(OwnConsumption.total_cost), 0)).where(
            func.date(OwnConsumption.created_at) >= start,
            func.date(OwnConsumption.created_at) <= end,
        )
    ))


@_track_demo_mutations
def open_cash(session: Session, opening_balance: float, operator: str = "SISTEMA_HOMOLOGACAO") -> CashSession:
    opening_balance = money_float(opening_balance)
    if opening_balance < 0:
        raise ValueError("O saldo inicial não pode ser negativo.")
    if not operator.strip():
        raise ValueError("Informe o operador responsável pelo caixa.")
    if _lock_open_cash(session):
        raise ValueError("Já existe um caixa aberto.")
    cash = CashSession(opening_balance=opening_balance, operator=operator)
    session.add(cash)
    audit(session, "Abertura de caixa", f"Saldo inicial R$ {opening_balance:.2f}", operator)
    session.commit()
    return cash


def cash_balance(session: Session, cash: CashSession) -> float:
    movements = session.scalars(select(CashMovement).where(CashMovement.cash_session_id == cash.id)).all()
    balance = money(cash.opening_balance)
    for movement in movements:
        amount = money(movement.amount)
        balance += amount if movement.movement_type == "Entrada" else -amount
    return money_float(balance)


CASH_SALE_METHODS = ("Dinheiro", "Pix", "Crédito", "Débito")
CASH_METHODS = (*CASH_SALE_METHODS, "Despesa", "Sangria", "Suprimento")
# O que mexe no dinheiro físico da gaveta: vendas em dinheiro e suprimento entram; sangria, despesa e saída em dinheiro saem.
DRAWER_IN = ("Dinheiro", "Suprimento")
DRAWER_OUT = ("Dinheiro", "Sangria", "Despesa")


def _drawer_cash(opening: Decimal, rows: list[tuple[str, str, float]]) -> Decimal:
    total = opening
    for movement_type, method, amount in rows:
        if movement_type == "Entrada" and method in DRAWER_IN:
            total += money(amount)
        elif movement_type == "Saída" and method in DRAWER_OUT:
            total -= money(amount)
    return total


def cash_summary(session: Session, cash: CashSession) -> dict:
    """Resumo do turno: vendas por forma, sangrias, despesas e o dinheiro que deveria estar na gaveta."""
    rows = [(row.movement_type, row.method, row.amount) for row in session.scalars(
        select(CashMovement).where(CashMovement.cash_session_id == cash.id))]
    sales = {method: Decimal("0.00") for method in CASH_SALE_METHODS}
    counts = {method: 0 for method in CASH_SALE_METHODS}
    supplements = sangrias = expenses = Decimal("0.00")
    for movement_type, method, amount in rows:
        value = money(amount)
        if movement_type == "Entrada" and method in sales:
            sales[method] += value
            counts[method] += 1
        elif movement_type == "Entrada" and method == "Suprimento":
            supplements += value
        elif movement_type == "Saída" and method == "Sangria":
            sangrias += value
        elif movement_type == "Saída" and method == "Despesa":
            expenses += value
    return {
        "opening": money_float(cash.opening_balance),
        "sales": {method: money_float(value) for method, value in sales.items()},
        "sales_count": counts,
        "sales_total": money_float(sum(sales.values(), Decimal("0.00"))),
        "supplements": money_float(supplements),
        "sangrias": money_float(sangrias),
        "expenses": money_float(expenses),
        "expected_cash": money_float(_drawer_cash(money(cash.opening_balance), rows)),
        "movements": len(rows),
    }


@_track_demo_mutations
def add_cash_movement(session: Session, cash: CashSession, movement_type: str, method: str,
                      amount: float, description: str = "",
                      responsible: str = "SISTEMA_HOMOLOGACAO") -> None:
    locked_cash_query = select(CashSession).where(CashSession.id == cash.id)
    if _is_postgres(session):
        locked_cash_query = locked_cash_query.with_for_update()
    locked_cash = session.scalar(locked_cash_query)
    if locked_cash is None:
        raise ValueError("Caixa não encontrado.")
    if not locked_cash.is_open:
        raise ValueError("Não é possível movimentar um caixa fechado.")
    if movement_type not in ("Entrada", "Saída"):
        raise ValueError("Tipo de movimento de caixa inválido.")
    if method not in CASH_METHODS:
        raise ValueError("Forma de movimento de caixa inválida.")
    if amount <= 0:
        raise ValueError("O valor deve ser maior que zero.")
    if (method == "Suprimento" and movement_type != "Entrada") or (
            method in ("Sangria", "Despesa") and movement_type != "Saída"):
        raise ValueError("Suprimento é uma entrada; sangria e despesa são saídas.")
    amount = money_float(amount)
    if movement_type == "Saída" and method in DRAWER_OUT:
        available = cash_summary(session, locked_cash)["expected_cash"]
        if amount > available + 0.005:
            raise ValueError(f"Só há R$ {available:.2f} em dinheiro na gaveta. "
                             "Registre um suprimento antes ou reduza o valor.")
    session.add(CashMovement(cash_session_id=locked_cash.id, movement_type=movement_type,
                             method=method, amount=amount, description=description))
    audit(session, f"Movimento de caixa: {movement_type}", f"{method} R$ {amount:.2f} | {description}", responsible)
    session.commit()


@_track_demo_mutations
def close_cash(session: Session, cash: CashSession, counted_cash: float | None = None, notes: str = "") -> float:
    """Fecha o turno. Com `counted_cash` (dinheiro contado na gaveta) grava a diferença para o esperado (quebra)."""
    locked_cash_query = select(CashSession).where(CashSession.id == cash.id)
    if _is_postgres(session):
        locked_cash_query = locked_cash_query.with_for_update()
    locked_cash = session.scalar(locked_cash_query)
    if locked_cash is None:
        raise ValueError("Caixa não encontrado.")
    if not locked_cash.is_open:
        raise ValueError("Este caixa já foi fechado.")
    if session.scalar(select(CashSession.id).where(
        CashSession.id != locked_cash.id,
        CashSession.is_open.is_(True),
    ).limit(1)) is not None:
        raise ValueError("Existe outro caixa aberto. Fechamentos simultâneos são inválidos.")
    if counted_cash is not None and (isinstance(counted_cash, bool) or counted_cash < 0):
        raise ValueError("O dinheiro contado não pode ser negativo.")
    balance = cash_balance(session, locked_cash)
    expected = cash_summary(session, locked_cash)["expected_cash"]
    locked_cash.closing_balance = balance
    locked_cash.expected_cash = expected
    detail = f"Saldo final R$ {balance:.2f}"
    if counted_cash is not None:
        counted = money_float(counted_cash)
        locked_cash.counted_cash = counted
        locked_cash.difference = money_float(money(counted) - money(expected))
        locked_cash.close_notes = (notes or "").strip()[:200]
        detail += (f" | gaveta esperada R$ {expected:.2f}, contada R$ {counted:.2f}, "
                   f"diferença R$ {locked_cash.difference:+.2f}" + (f" | {locked_cash.close_notes}" if locked_cash.close_notes else ""))
    locked_cash.closed_at = local_now()
    locked_cash.is_open = False
    audit(session, "Fechamento de caixa", detail, locked_cash.operator)
    session.commit()
    return balance


@_track_demo_mutations
def add_payable(session: Session, description: str, category: str, amount: float,
                competence: date, due_date: date,
                responsible: str = "SISTEMA_HOMOLOGACAO") -> Payable:
    if not description.strip():
        raise ValueError("Informe a descrição da conta.")
    if amount <= 0:
        raise ValueError("O valor da conta deve ser maior que zero.")
    amount = money_float(amount)
    row = Payable(
        description=description.strip(), category=category,
        amount=amount, competence=competence, due_date=due_date,
    )
    session.add(row)
    audit(session, "Conta a pagar cadastrada", f"{row.description} · R$ {amount:.2f}", responsible)
    session.commit()
    return row


@_track_demo_mutations
def mark_payable_paid(session: Session, payable: Payable,
                      responsible: str = "SISTEMA_HOMOLOGACAO") -> None:
    payable_query = select(Payable).where(Payable.id == payable.id)
    if _is_postgres(session):
        payable_query = payable_query.with_for_update()
    locked_payable = session.scalar(payable_query)
    if locked_payable is None:
        raise ValueError("Conta não encontrada.")
    if locked_payable.status == "Pago":
        raise ValueError("Esta conta já está paga.")
    locked_payable.status = "Pago"
    locked_payable.paid_at = local_now()
    audit(session, "Conta a pagar quitada", locked_payable.description, responsible)
    session.commit()


@_track_demo_mutations
def add_receivable(session: Session, description: str, amount: float, due_date: date,
                   responsible: str = "SISTEMA_HOMOLOGACAO") -> Receivable:
    if not description.strip():
        raise ValueError("Informe a origem da receita.")
    if amount <= 0:
        raise ValueError("O valor previsto deve ser maior que zero.")
    amount = money_float(amount)
    row = Receivable(description=description.strip(), amount=amount, due_date=due_date)
    session.add(row)
    audit(session, "Receita prevista cadastrada", f"{row.description} · R$ {amount:.2f}", responsible)
    session.commit()
    return row


@_track_demo_mutations
def mark_receivable_received(session: Session, receivable: Receivable,
                             responsible: str = "SISTEMA_HOMOLOGACAO") -> None:
    receivable_query = select(Receivable).where(Receivable.id == receivable.id)
    if _is_postgres(session):
        receivable_query = receivable_query.with_for_update()
    locked_receivable = session.scalar(receivable_query)
    if locked_receivable is None:
        raise ValueError("Receita não encontrada.")
    if locked_receivable.status == "Recebido":
        raise ValueError("Esta receita já está recebida.")
    locked_receivable.status = "Recebido"
    locked_receivable.received_at = local_now()
    audit(session, "Receita recebida", locked_receivable.description, responsible)
    session.commit()


def update_overdue_payables(session: Session) -> None:
    today = local_today()
    entries = session.scalars(select(Payable).where(Payable.status == "Aberto", Payable.due_date < today)).all()
    for entry in entries:
        entry.status = "Vencido"
    if entries:
        session.commit()


def purchase_recommendations(session: Session, coverage_days: int = 14) -> list[dict]:
    today = local_today()
    current_start = today - timedelta(days=6)
    previous_start = today - timedelta(days=13)
    previous_end = current_start
    rows = session.execute(select(Product, Stock).join(Stock, Stock.product_id == Product.id)
                           .where(Product.active.is_(True)).order_by(Product.name)).all()
    current_usage = dict(session.execute(select(StockMovement.product_id,
                                                func.sum(StockMovement.quantity))
                                         .where(StockMovement.movement_type.in_(("Saída", "Perda")),
                                                func.date(StockMovement.created_at) >= current_start)
                                         .group_by(StockMovement.product_id)).all())
    previous_usage = dict(session.execute(select(StockMovement.product_id,
                                                 func.sum(StockMovement.quantity))
                                          .where(StockMovement.movement_type.in_(("Saída", "Perda")),
                                                 func.date(StockMovement.created_at) >= previous_start,
                                                 func.date(StockMovement.created_at) < previous_end)
                                          .group_by(StockMovement.product_id)).all())
    recommendations = []
    for product, stock in rows:
        recent_quantity = current_usage.get(product.id, 0) or 0
        previous_quantity = previous_usage.get(product.id, 0) or 0
        current_average = float(recent_quantity) / 7
        previous_average = float(previous_quantity) / 7
        if current_average and previous_average:
            daily_average = current_average * .7 + previous_average * .3
            change = (current_average - previous_average) / previous_average
            trend = "consumo acelerou" if change >= .1 else "consumo reduziu" if change <= -.1 else "consumo estável"
        else:
            daily_average = current_average or previous_average
            trend = "consumo dos últimos 7 dias" if current_average else "histórico recente de 14 dias"
        days_remaining = stock.quantity / daily_average if daily_average else None
        minimum = stock.minimum_quantity
        needs_action = stock.quantity <= 0 or (minimum > 0 and stock.quantity < minimum) or (
            days_remaining is not None and days_remaining <= coverage_days)
        target_quantity = max(minimum * 2, daily_average * coverage_days)
        suggested_quantity = max(0, ceil(target_quantity - stock.quantity))
        if needs_action and suggested_quantity == 0:
            suggested_quantity = 1
        if not daily_average:
            reason = "Sem saídas recentes; recomendação baseada em duas vezes o estoque mínimo."
        elif previous_average:
            reason = f"Média ponderada dos últimos 14 dias; {trend} na semana atual."
        else:
            reason = "Consumo observado nos últimos 7 dias."
        recommendations.append({
            "product": product,
            "stock": stock,
            "daily_average": daily_average,
            "days_remaining": days_remaining,
            "suggested_quantity": suggested_quantity,
            "reason": reason,
            "needs_action": needs_action,
        })
    recommendations.sort(key=lambda item: (
        not item["needs_action"],
        item["days_remaining"] if item["days_remaining"] is not None else float("inf"),
        item["product"].name.casefold(),
    ))
    return recommendations


def cmv_for_period(session: Session, start: date, end: date) -> dict[str, float]:
    items = session.scalars(select(OrderItem).join(Order, Order.id == OrderItem.order_id).where(
        func.date(Order.created_at) >= start, func.date(Order.created_at) <= end,
        Order.status != "Cancelado")).all()
    if not items:
        return {"revenue": 0.0, "cost": 0.0, "ratio": 0.0}
    product_ids = {item.product_id for item in items}
    unit_costs = product_unit_costs(session, product_ids)
    revenue = sum(item.quantity * item.unit_price for item in items)
    cost = sum(item.quantity * unit_costs.get(item.product_id, 0) for item in items)
    return {"revenue": revenue, "cost": cost, "ratio": cost / revenue if revenue else 0.0}


def product_unit_costs(session: Session, product_ids: set[int]) -> dict[int, float]:
    if not product_ids:
        return {}
    products = {product.id: product for product in session.scalars(
        select(Product).where(Product.id.in_(product_ids))).all()}
    recipes = session.scalars(select(RecipeItem).where(RecipeItem.product_id.in_(product_ids))).all()
    recipes_by_product: dict[int, list[RecipeItem]] = {}
    ingredient_ids = set()
    for recipe in recipes:
        recipes_by_product.setdefault(recipe.product_id, []).append(recipe)
        ingredient_ids.add(recipe.ingredient_id)
    ingredient_costs = {product.id: product.cost_price for product in session.scalars(
        select(Product).where(Product.id.in_(ingredient_ids))).all()} if ingredient_ids else {}
    unit_costs = {product_id: product.cost_price for product_id, product in products.items()}
    for product_id, product_recipes in recipes_by_product.items():
        unit_costs[product_id] = sum(recipe.quantity * ingredient_costs.get(recipe.ingredient_id, 0)
                                     for recipe in product_recipes)
    return unit_costs


def projected_cash(session: Session, days: int) -> Iterator[dict[str, date | float]]:
    today = local_today()
    latest_cash = session.scalar(select(CashSession).order_by(CashSession.opened_at.desc()).limit(1))
    start_balance = cash_balance(session, latest_cash) if latest_cash and latest_cash.is_open else (latest_cash.closing_balance or 0 if latest_cash else 0)
    balance = float(start_balance)
    payable_rows = session.scalars(select(Payable).where(Payable.status.in_(("Aberto", "Vencido")),
                                                          Payable.due_date <= today + timedelta(days=days))).all()
    due_by_date: dict[date, float] = {}
    for payable in payable_rows:
        due_by_date[payable.due_date] = due_by_date.get(payable.due_date, 0) - payable.amount
    receivables = session.scalars(select(Receivable).where(Receivable.status == "Aberto",
                                                           Receivable.due_date <= today + timedelta(days=days))).all()
    for receivable in receivables:
        due_by_date[receivable.due_date] = due_by_date.get(receivable.due_date, 0) + receivable.amount
    for offset in range(1, days + 1):
        current = today + timedelta(days=offset)
        balance += due_by_date.get(current, 0)
        yield {"Data": current, "Saldo projetado": balance}
