from collections import defaultdict
from collections.abc import Iterator
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from functools import wraps
from math import ceil
from sqlalchemy import func, select, update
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
from utils.clock import day_range, local_now, local_today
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
        except Exception:
            # Qualquer falha (inclusive AttributeError/InvalidOperation) não pode deixar a sessão suja.
            if session.in_transaction():
                session.rollback()
            raise

    return wrapper


def _positive_money(value: float, message: str) -> float:
    """Arredonda para centavos ANTES de validar: 0.001 vira 0.00 e é recusado. Recusa NaN e infinito."""
    try:
        amount = money(value)
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError(message) from None
    if not amount.is_finite() or amount <= 0:
        raise ValueError(message)
    return float(amount)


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
    """Insumo necessário: ficha técnica quando existe, senão o próprio produto. Uma única consulta."""
    if not product_quantities:
        return {}
    recipe_rows = session.execute(
        select(RecipeItem.product_id, RecipeItem.ingredient_id, RecipeItem.quantity)
        .where(RecipeItem.product_id.in_(product_quantities)).order_by(RecipeItem.id)
    ).all()
    required: dict[int, float] = defaultdict(float)
    with_recipe: set[int] = set()
    for product_id, ingredient_id, quantity in recipe_rows:
        with_recipe.add(product_id)
        required[ingredient_id] += quantity * product_quantities[product_id]
    for product_id, quantity in product_quantities.items():
        if product_id not in with_recipe:
            required[product_id] += quantity
    return dict(required)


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
    locked_stocks: dict[int, Stock],
    required_stock: dict[int, float],
    order_id: int,
    responsible: str,
    reason_prefix: str,
) -> None:
    """Baixa sobre as linhas JÁ travadas: nenhum SELECT extra por ingrediente."""
    now = local_now()
    for ingredient_id, required in required_stock.items():
        stock = locked_stocks[ingredient_id]
        stock.quantity -= required
        stock.updated_at = now
        session.add(StockMovement(
            product_id=ingredient_id,
            movement_type="Saída",
            quantity=required,
            reason=f"{reason_prefix} #{order_id}",
            responsible=responsible,
        ))


def _validate_stock(session: Session, locked_stocks: dict[int, Stock], required: dict[int, float]) -> None:
    short = [product_id for product_id, quantity in required.items()
             if product_id not in locked_stocks or locked_stocks[product_id].quantity < quantity]
    if short:
        product = session.get(Product, short[0])  # só consulta o nome quando vai falhar
        raise ValueError(f"Estoque insuficiente: {product.name if product else 'produto/ingrediente'}.")


def _lock_and_validate_stock(session: Session, required: dict[int, float]) -> dict[int, Stock]:
    locked = _lock_stocks(session, set(required))
    _validate_stock(session, locked, required)
    return locked


def _is_postgres(session: Session) -> bool:
    bind = session.get_bind()
    return bool(bind and bind.dialect.name == "postgresql")


def _for_update(session: Session, query):
    """SELECT ... FOR UPDATE no PostgreSQL; no SQLite (testes) a query segue igual."""
    return query.with_for_update() if _is_postgres(session) else query


def _lock_by_id(session: Session, model, row_id: int, not_found: str):
    locked = session.scalar(_for_update(session, select(model).where(model.id == row_id)))
    if locked is None:
        raise ValueError(not_found)
    return locked


def _lock_stocks(session: Session, product_ids: set[int]) -> dict[int, Stock]:
    if not product_ids:
        return {}
    locked = session.scalars(_for_update(session, select(Stock).where(Stock.product_id.in_(product_ids)))).all()
    return {row.product_id: row for row in locked}


def _lock_order(session: Session, order_id: int) -> Order:
    return _lock_by_id(session, Order, order_id, "Pedido não encontrado.")


def _lock_comanda(session: Session, comanda_id: int) -> Comanda:
    return _lock_by_id(session, Comanda, comanda_id, "Comanda não encontrada.")


def _lock_open_cash(session: Session) -> CashSession | None:
    return session.scalar(_for_update(
        session, select(CashSession).where(CashSession.is_open.is_(True)).order_by(CashSession.id)))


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
    comanda = _resolve_order_comanda(session, comanda_id, customer_name, phone, normalized_table)
    if _lock_open_cash(session) is None:
        raise ValueError("Caixa fechado. Abra um turno para registrar novos pedidos.")

    lines = _build_order_lines(session, items)
    requested: dict[int, int] = defaultdict(int)
    prepared_addons: dict[int, int] = defaultdict(int)
    ready_addons: dict[int, int] = defaultdict(int)
    for line in lines:
        requested[line.product.id] += line.quantity
        bucket = prepared_addons if line.requires_preparation else ready_addons
        for addon in line.addons:
            bucket[addon.id] += line.quantity
    total = money_float(money_sum(line.unit_price * line.quantity for line in lines))
    required_stock = _merge_requirements(
        _stock_requirements(session, requested),
        _addon_requirements(session, _merge_counts(prepared_addons, ready_addons)),
    )
    locked_stocks = _lock_and_validate_stock(session, required_stock)

    order = Order(
        customer_id=_order_customer_id(session, comanda, customer_name, phone),
        table_number=comanda.table_number if comanda is not None else normalized_table,
        notes=notes.strip(),
        status="Recebido",
        total=total,
    )
    session.add(order)
    session.flush()
    for line in lines:
        item = OrderItem(order_id=order.id, product_id=line.product.id, quantity=line.quantity,
                         unit_price=money_float(line.unit_price), notes=line.notes,
                         requires_preparation=line.requires_preparation)
        session.add(item)  # só precisa de flush (para obter o id) quando há adicionais
        if line.addons:
            session.flush()
            session.add_all(OrderItemAddon(order_item_id=item.id, addon_id=addon.id, name=addon.name,
                                           price=addon.price) for addon in line.addons)
    if comanda is not None:
        session.add(ComandaOrder(comanda_id=comanda.id, order_id=order.id))
        comanda.total = money_float(money(comanda.total) + money(total))

    if not any(line.requires_preparation for line in lines):
        _consume_order_stock(session, locked_stocks, required_stock, order.id, responsible, "Baixa imediata do pedido")
        _mark_order_finished_now(order)
        if comanda is None:
            comanda = Comanda(customer_id=order.customer_id, table_number=order.table_number, total=order.total)
            session.add(comanda)
            session.flush()
            session.add(ComandaOrder(comanda_id=comanda.id, order_id=order.id))
    else:
        # Pedido misto: o que é pronto (água, refrigerante) não espera a cozinha e já baixa o estoque agora.
        ready_quantities = {line.product.id: requested[line.product.id]
                            for line in lines if not line.requires_preparation}
        ready_required = _merge_requirements(
            _stock_requirements(session, ready_quantities), _addon_requirements(session, ready_addons))
        if ready_required:
            _consume_order_stock(session, locked_stocks, ready_required, order.id, responsible,
                                 "Baixa imediata de itens prontos do pedido")
    audit(session, "Pedido criado", f"Pedido #{order.id} | Total R$ {total:.2f}", responsible)
    session.commit()
    return order


@dataclass(frozen=True)
class _OrderLine:
    product: Product
    quantity: int
    addons: tuple[Addon, ...]
    unit_price: Decimal          # preço do produto + adicionais, já em centavos
    requires_preparation: bool
    notes: str


def _resolve_order_comanda(session: Session, comanda_id: int | None, customer_name: str, phone: str,
                           normalized_table: int | None) -> Comanda | None:
    if comanda_id is None:
        _validate_open_table_conflict(session, normalized_table)
        return None
    comanda = _lock_comanda(session, comanda_id)  # levanta se não existir
    if comanda.status != "Aberta":
        raise ValueError("A comanda selecionada não está aberta.")
    if customer_name.strip() or phone.strip():
        raise ValueError("Pedidos vinculados herdam o cliente da comanda.")
    if normalized_table is not None and comanda.table_number != normalized_table:
        raise ValueError("Pedidos vinculados herdam a mesa da comanda.")
    return comanda


def _build_order_lines(session: Session, items: list[dict]) -> list[_OrderLine]:
    """Valida os itens com 4 consultas no total, qualquer que seja o tamanho do pedido."""
    try:
        parsed = [(int(entry["product_id"]), int(entry["quantity"]),
                   tuple(dict.fromkeys(int(value) for value in entry.get("addons", []))),
                   str(entry.get("notes", "") or ""))
                  for entry in items]
    except (KeyError, TypeError, ValueError):
        raise ValueError("Produto ou quantidade inválida.") from None
    product_ids = {product_id for product_id, *_ in parsed}
    addon_ids = {addon_id for _, _, addons, _ in parsed for addon_id in addons}
    products = {p.id: p for p in session.scalars(select(Product).where(Product.id.in_(product_ids)))}
    addons_by_id = {a.id: a for a in session.scalars(select(Addon).where(Addon.id.in_(addon_ids)))} if addon_ids else {}
    recipe_rows = session.execute(select(RecipeItem.product_id, RecipeItem.ingredient_id)
                                  .where(RecipeItem.product_id.in_(product_ids))).all()
    has_any_recipe = {product_id for product_id, _ in recipe_rows}
    has_real_recipe = {product_id for product_id, ingredient_id in recipe_rows if ingredient_id != product_id}
    has_stock = set(session.scalars(select(Stock.product_id).where(Stock.product_id.in_(product_ids))))

    lines = []
    for product_id, quantity, addon_ids_of_entry, entry_notes in parsed:
        product = products.get(product_id)
        if product is None or not product.active or quantity < 1:
            raise ValueError("Produto ou quantidade inválida.")
        chosen = tuple(addons_by_id.get(addon_id) for addon_id in addon_ids_of_entry)
        if any(addon is None or not addon.active for addon in chosen):
            raise ValueError("Adicional indisponível. Atualize o pedido.")
        # Mesma regra de product_requires_preparation, sem consulta por produto.
        needs_prep = (bool(product.requires_preparation) if product.requires_preparation is not None
                      else product.id in has_real_recipe)
        if needs_prep and product.id not in has_any_recipe and product.id not in has_stock:
            raise ValueError(f"{product.name} ainda não tem ficha técnica. "
                             "Monte os ingredientes em Estoque > Ficha técnica antes de vender.")
        unit_price = money(product.sale_price) + money_sum(addon.price for addon in chosen)
        lines.append(_OrderLine(product, quantity, chosen, unit_price, needs_prep, entry_notes))
    return lines


def _order_customer_id(session: Session, comanda: Comanda | None, customer_name: str, phone: str) -> int | None:
    if comanda is not None:
        return comanda.customer_id
    if not (customer_name.strip() or phone.strip()):
        return None
    customer = Customer(name=customer_name.strip() or "Cliente", phone=phone.strip())
    session.add(customer)
    session.flush()
    return customer.id


def _mark_order_finished_now(order: Order) -> None:
    now = local_now()
    order.status = "Finalizado"
    order.started_at = order.ready_at = order.delivered_at = order.finished_at = now


@_track_demo_mutations
def update_order_status(session: Session, order: Order, new_status: str,
                        responsible: str = "SISTEMA_HOMOLOGACAO") -> None:
    locked_order = _lock_order(session, order.id)
    next_status = _NEXT_STATUS.get(locked_order.status)
    if new_status != next_status:
        raise ValueError(f"O próximo status permitido é {next_status or 'nenhum'}.")
    now = local_now()
    if new_status == "Em preparo" and locked_order.started_at is None:
        _consume_prepared_items(session, locked_order, responsible)
        locked_order.started_at = now
    elif new_status == "Pronto" and locked_order.ready_at is None:
        locked_order.ready_at = now
    elif new_status == "Entregue" and locked_order.delivered_at is None:
        locked_order.delivered_at = now
    elif new_status == "Finalizado" and locked_order.finished_at is None:
        locked_order.finished_at = now
        _attach_order_to_comanda(session, locked_order)
    locked_order.status = new_status
    audit(session, "Status do pedido alterado", f"Pedido #{locked_order.id}: {new_status}", responsible)
    session.commit()


_NEXT_STATUS = {"Recebido": "Em preparo", "Em preparo": "Pronto", "Pronto": "Entregue", "Entregue": "Finalizado"}
# Desfazer só vale para etapas sem efeito fora do pedido. "Finalizado" já entrou na comanda: não volta.
_PREVIOUS_STATUS = {"Em preparo": "Recebido", "Pronto": "Em preparo", "Entregue": "Pronto"}
_STATUS_TIMESTAMP = {"Em preparo": "started_at", "Pronto": "ready_at", "Entregue": "delivered_at"}
UNDO_WINDOW_SECONDS = 10


@_track_demo_mutations
def undo_order_status(session: Session, order: Order, expected_status: str,
                      responsible: str = "SISTEMA_HOMOLOGACAO", window_seconds: int = UNDO_WINDOW_SECONDS) -> str:
    """Volta o pedido uma etapa, se ele ainda está em expected_status e o avanço foi há até window_seconds.

    Voltar de "Em preparo" devolve ao estoque o que a baixa do preparo consumiu; o próximo avanço baixa de novo.
    """
    locked_order = _lock_order(session, order.id)
    previous = _PREVIOUS_STATUS.get(locked_order.status)
    if locked_order.status != expected_status or previous is None:
        raise ValueError("O pedido já mudou de etapa; não dá mais para desfazer.")
    moment = getattr(locked_order, _STATUS_TIMESTAMP[locked_order.status])
    if moment is None or (local_now() - moment).total_seconds() > window_seconds:
        raise ValueError("O prazo para desfazer terminou.")
    if locked_order.status == "Em preparo":
        _return_prepared_items(session, locked_order, responsible)
    setattr(locked_order, _STATUS_TIMESTAMP[locked_order.status], None)
    locked_order.status = previous
    audit(session, "Status do pedido desfeito", f"Pedido #{locked_order.id}: voltou para {previous}", responsible)
    session.commit()
    return previous


def _prepared_requirements(session: Session, order: Order) -> dict[int, float]:
    rows = session.execute(
        select(OrderItem.product_id, func.sum(OrderItem.quantity))
        .where(OrderItem.order_id == order.id, OrderItem.requires_preparation.is_(True))
        .group_by(OrderItem.product_id)
    ).all()
    return _merge_requirements(
        _stock_requirements(session, {product_id: int(quantity) for product_id, quantity in rows}),
        _addon_requirements(session, _order_addon_quantities(session, order.id, prepared=True)))


def _return_prepared_items(session: Session, order: Order, responsible: str) -> None:
    _return_stock(session, _prepared_requirements(session, order),
                  f"Preparo desfeito do pedido #{order.id}", responsible)


def _consume_prepared_items(session: Session, order: Order, responsible: str) -> None:
    required_stock = _prepared_requirements(session, order)
    locked = _lock_and_validate_stock(session, required_stock)
    _consume_order_stock(session, locked, required_stock, order.id, responsible, "Baixa do pedido")


def _attach_order_to_comanda(session: Session, order: Order) -> None:
    """Pedido finalizado sem comanda entra na comanda aberta da mesa (travada) ou abre uma nova."""
    if session.scalar(select(ComandaOrder.id).where(ComandaOrder.order_id == order.id)) is not None:
        return
    comanda = None
    if order.table_number is not None:
        # FOR UPDATE: create_order/receive_comanda_payment também travam a comanda; sem isso há lost update no total.
        comanda = session.scalar(_for_update(session, select(Comanda).where(
            Comanda.status == "Aberta", Comanda.table_number == order.table_number,
        ).order_by(Comanda.id).limit(1)))
    if comanda is not None:
        comanda.total = money_float(money(comanda.total) + money(order.total))
    else:
        comanda = Comanda(customer_id=order.customer_id, table_number=order.table_number, total=order.total)
        session.add(comanda)
        session.flush()
    session.add(ComandaOrder(comanda_id=comanda.id, order_id=order.id))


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

    started = locked_order.started_at is not None
    # Itens prontos baixaram no pedido; os preparados só baixam quando o preparo começa.
    item_filter = [OrderItem.order_id == locked_order.id]
    if not started:
        item_filter.append(OrderItem.requires_preparation.is_(False))
    returned = {product_id: int(quantity) for product_id, quantity in session.execute(
        select(OrderItem.product_id, func.sum(OrderItem.quantity)).where(*item_filter).group_by(OrderItem.product_id))}
    returned_addons = _order_addon_quantities(session, locked_order.id, prepared=False)
    if started:
        returned_addons = _merge_counts(returned_addons, _order_addon_quantities(session, locked_order.id, prepared=True))
    required_stock = _merge_requirements(
        _stock_requirements(session, returned), _addon_requirements(session, returned_addons))
    _return_stock(session, required_stock, f"Estorno do pedido #{locked_order.id}: {reason}"[:220], responsible)

    comanda_id = session.scalar(select(ComandaOrder.comanda_id).where(ComandaOrder.order_id == locked_order.id))
    if comanda_id is not None:
        # Uma comanda fechada só tem pedidos Finalizado/Cancelado, e Finalizado não cancela: aqui ela está aberta.
        comanda = _lock_comanda(session, comanda_id)
        comanda.total = money_float(money(comanda.total) - money(locked_order.total))
        _clamp_comanda_discount(session, comanda, responsible)

    locked_order.status = "Cancelado"
    audit(session, "Pedido cancelado", f"Pedido #{locked_order.id} | {reason}", responsible)
    session.commit()


def _return_stock(session: Session, required_stock: dict[int, float], reason: str, responsible: str) -> None:
    if not required_stock:
        return
    locked = _lock_stocks(session, set(required_stock))
    now = local_now()
    for product_id, quantity in required_stock.items():
        stock = locked.get(product_id)
        if stock is None:
            stock = Stock(product_id=product_id, quantity=0, minimum_quantity=0)
            session.add(stock)
        stock.quantity += quantity
        stock.updated_at = now
        session.add(StockMovement(product_id=product_id, movement_type="Entrada", quantity=quantity,
                                  reason=reason, responsible=responsible))


def _clamp_comanda_discount(session: Session, comanda: Comanda, responsible: str) -> None:
    """Depois de o total cair, o desconto não pode zerar o saldo: a comanda ficaria aberta e sem como fechar."""
    discount = money(comanda.discount)
    if discount <= 0:
        return
    ceiling = max(money(comanda.total) - _paid_total(session, comanda.id) - CENT, Decimal("0.00"))
    if discount > ceiling:
        comanda.discount = float(ceiling)
        audit(session, "Desconto de comanda reduzido",
              f"Comanda #{comanda.id} | R$ {discount:.2f} → R$ {ceiling:.2f} (pedido cancelado)", responsible)


PAYMENT_METHODS = ("Dinheiro", "Pix", "Crédito", "Débito")


def _paid_total(session: Session, comanda_id: int) -> Decimal:
    return money(session.scalar(
        select(func.coalesce(func.sum(ComandaPayment.amount), 0)).where(ComandaPayment.comanda_id == comanda_id)
    ))


def comanda_balance(session: Session, comanda: Comanda) -> dict[str, float]:
    """Subtotal, desconto, valor a pagar, já pago e saldo restante da comanda."""
    return _balance(comanda, _paid_total(session, comanda.id))


def comanda_balances(session: Session, comandas: list[Comanda]) -> dict[int, dict[str, float]]:
    """`comanda_balance` de várias comandas com UMA consulta (a tela de comandas fazia uma por comanda)."""
    ids = [comanda.id for comanda in comandas]
    paid = {comanda_id: money(total) for comanda_id, total in session.execute(
        select(ComandaPayment.comanda_id, func.sum(ComandaPayment.amount))
        .where(ComandaPayment.comanda_id.in_(ids)).group_by(ComandaPayment.comanda_id))} if ids else {}
    return {comanda.id: _balance(comanda, paid.get(comanda.id, Decimal("0.00"))) for comanda in comandas}


def _balance(comanda: Comanda, paid: Decimal) -> dict[str, float]:
    subtotal = money(comanda.total)
    discount = min(money(comanda.discount), subtotal)
    due = subtotal - discount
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


STOCK_MOVEMENT_TYPES = ("Entrada", "Saída", "Ajuste", "Perda")


@_track_demo_mutations
def move_stock(session: Session, product_id: int, movement_type: str, quantity: float, reason: str = "",
               responsible: str = "SISTEMA_HOMOLOGACAO") -> None:
    if movement_type not in STOCK_MOVEMENT_TYPES:
        raise ValueError("Tipo de movimentação inválido.")
    # Ajuste grava o saldo contado, que pode ser zero; as demais movimentações exigem quantidade positiva.
    if quantity < 0 or (quantity == 0 and movement_type != "Ajuste"):
        raise ValueError("A quantidade deve ser maior que zero.")
    if session.get(Product, product_id) is None:
        raise ValueError("Produto não encontrado.")
    stock = _lock_stocks(session, {product_id}).get(product_id)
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
    else:  # "Ajuste"
        stock.quantity = quantity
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
    locked = _lock_and_validate_stock(session, required)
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
    _consume_order_stock(session, locked, required, consumption.id, responsible, "Consumo próprio")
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
        select(func.coalesce(func.sum(OwnConsumption.total_cost), 0))
        .where(*day_range(OwnConsumption.created_at, start, end))
    ))


@_track_demo_mutations
def open_cash(session: Session, opening_balance: float, operator: str = "SISTEMA_HOMOLOGACAO") -> CashSession:
    opening = money(opening_balance)
    if not opening.is_finite() or opening < 0:
        raise ValueError("O saldo inicial não pode ser negativo.")
    opening_balance = float(opening)
    operator = operator.strip()
    if not operator:
        raise ValueError("Informe o operador responsável pelo caixa.")
    # Sem linha aberta não há o que travar: dois open_cash simultâneos passam por aqui.
    # A garantia real é o índice único parcial (ver relatório: caixa_um_aberto).
    if _lock_open_cash(session):
        raise ValueError("Já existe um caixa aberto.")
    cash = CashSession(opening_balance=opening_balance, operator=operator[:80])
    session.add(cash)
    audit(session, "Abertura de caixa", f"Saldo inicial R$ {opening_balance:.2f}", operator)
    session.commit()
    return cash


def _cash_rows(session: Session, cash_id: int) -> list[tuple[str, str, float]]:
    """Só as 3 colunas usadas, sem materializar objetos ORM."""
    return [tuple(row) for row in session.execute(
        select(CashMovement.movement_type, CashMovement.method, CashMovement.amount)
        .where(CashMovement.cash_session_id == cash_id))]


def _net_balance(opening: Decimal, rows: list[tuple[str, str, float]]) -> Decimal:
    return opening + sum((money(amount) if movement_type == "Entrada" else -money(amount)
                          for movement_type, _, amount in rows), Decimal("0.00"))


def cash_balance(session: Session, cash: CashSession) -> float:
    return money_float(_net_balance(money(cash.opening_balance), _cash_rows(session, cash.id)))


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


def cash_summary(session: Session, cash: CashSession, rows: list[tuple[str, str, float]] | None = None) -> dict:
    """Resumo do turno: vendas por forma, sangrias, despesas e o dinheiro que deveria estar na gaveta."""
    rows = _cash_rows(session, cash.id) if rows is None else rows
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
    locked_cash = _lock_by_id(session, CashSession, cash.id, "Caixa não encontrado.")
    if not locked_cash.is_open:
        raise ValueError("Não é possível movimentar um caixa fechado.")
    if movement_type not in ("Entrada", "Saída"):
        raise ValueError("Tipo de movimento de caixa inválido.")
    if method not in CASH_METHODS:
        raise ValueError("Forma de movimento de caixa inválida.")
    amount = _positive_money(amount, "O valor deve ser maior que zero.")
    if (method == "Suprimento" and movement_type != "Entrada") or (
            method in ("Sangria", "Despesa") and movement_type != "Saída"):
        raise ValueError("Suprimento é uma entrada; sangria e despesa são saídas.")
    if movement_type == "Saída" and method in DRAWER_OUT:
        available = _drawer_cash(money(locked_cash.opening_balance), _cash_rows(session, locked_cash.id))
        if money(amount) > available:
            raise ValueError(f"Só há R$ {available:.2f} em dinheiro na gaveta. "
                             "Registre um suprimento antes ou reduza o valor.")
    description = (description or "").strip()[:220]
    session.add(CashMovement(cash_session_id=locked_cash.id, movement_type=movement_type,
                             method=method, amount=amount, description=description))
    audit(session, f"Movimento de caixa: {movement_type}", f"{method} R$ {amount:.2f} | {description}", responsible)
    session.commit()


@_track_demo_mutations
def close_cash(session: Session, cash: CashSession, counted_cash: float | None = None, notes: str = "",
               responsible: str | None = None) -> float:
    """Fecha o turno. Com `counted_cash` (dinheiro contado na gaveta) grava a diferença para o esperado (quebra).

    Não recusa o fechamento quando há outro caixa aberto: recusar deixaria os dois presos para sempre.
    """
    locked_cash = _lock_by_id(session, CashSession, cash.id, "Caixa não encontrado.")
    if not locked_cash.is_open:
        raise ValueError("Este caixa já foi fechado.")
    if counted_cash is not None and (isinstance(counted_cash, bool) or not money(counted_cash).is_finite()
                                     or counted_cash < 0):
        raise ValueError("O dinheiro contado não pode ser negativo.")
    rows = _cash_rows(session, locked_cash.id)  # uma leitura alimenta saldo e gaveta
    balance = money_float(_net_balance(money(locked_cash.opening_balance), rows))
    expected = cash_summary(session, locked_cash, rows)["expected_cash"]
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
    audit(session, "Fechamento de caixa", detail, responsible or locked_cash.operator)
    session.commit()
    return balance


@_track_demo_mutations
def add_payable(session: Session, description: str, category: str, amount: float,
                competence: date, due_date: date,
                responsible: str = "SISTEMA_HOMOLOGACAO") -> Payable:
    if not description.strip():
        raise ValueError("Informe a descrição da conta.")
    amount = _positive_money(amount, "O valor da conta deve ser maior que zero.")
    row = Payable(
        description=description.strip()[:180], category=(category or "Diversos")[:80],
        amount=amount, competence=competence, due_date=due_date,
    )
    session.add(row)
    audit(session, "Conta a pagar cadastrada", f"{row.description} · R$ {amount:.2f}", responsible)
    session.commit()
    return row


@_track_demo_mutations
def mark_payable_paid(session: Session, payable: Payable,
                      responsible: str = "SISTEMA_HOMOLOGACAO") -> None:
    locked_payable = _lock_by_id(session, Payable, payable.id, "Conta não encontrada.")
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
    amount = _positive_money(amount, "O valor previsto deve ser maior que zero.")
    row = Receivable(description=description.strip()[:180], amount=amount, due_date=due_date)
    session.add(row)
    audit(session, "Receita prevista cadastrada", f"{row.description} · R$ {amount:.2f}", responsible)
    session.commit()
    return row


@_track_demo_mutations
def mark_receivable_received(session: Session, receivable: Receivable,
                             responsible: str = "SISTEMA_HOMOLOGACAO") -> None:
    locked_receivable = _lock_by_id(session, Receivable, receivable.id, "Receita não encontrada.")
    if locked_receivable.status == "Recebido":
        raise ValueError("Esta receita já está recebida.")
    locked_receivable.status = "Recebido"
    locked_receivable.received_at = local_now()
    audit(session, "Receita recebida", locked_receivable.description, responsible)
    session.commit()


def update_overdue_payables(session: Session) -> None:
    """Um único UPDATE em vez de carregar cada conta; só faz commit quando algo mudou."""
    result = session.execute(
        update(Payable).where(Payable.status == "Aberto", Payable.due_date < local_today())
        .values(status="Vencido").execution_options(synchronize_session="fetch")
    )
    if result.rowcount:
        session.commit()


def purchase_recommendations(session: Session, coverage_days: int = 14, today: date | None = None) -> list[dict]:
    today = today or local_today()
    current_start = today - timedelta(days=6)    # últimos 7 dias, incluindo hoje
    previous_start = today - timedelta(days=13)  # os 7 dias anteriores
    rows = session.execute(select(Product, Stock).join(Stock, Stock.product_id == Product.id)
                           .where(Product.active.is_(True)).order_by(Product.name)).all()
    current_usage = _usage_by_product(session, current_start, today)
    previous_usage = _usage_by_product(session, previous_start, current_start - timedelta(days=1))
    recommendations = []
    for product, stock in rows:
        current_average = current_usage.get(product.id, 0.0) / 7
        previous_average = previous_usage.get(product.id, 0.0) / 7
        daily_average, reason = _daily_usage(current_average, previous_average)
        days_remaining = stock.quantity / daily_average if daily_average else None
        minimum = stock.minimum_quantity
        needs_action = stock.quantity <= 0 or (minimum > 0 and stock.quantity < minimum) or (
            days_remaining is not None and days_remaining <= coverage_days)
        target_quantity = max(minimum * 2, daily_average * coverage_days)
        # round(.., 6) evita que 10.000000001 vire 11 no ceil por ruído de float
        suggested_quantity = max(0, ceil(round(target_quantity - stock.quantity, 6)))
        if needs_action and suggested_quantity == 0:
            suggested_quantity = 1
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


def _usage_by_product(session: Session, start: date, end: date) -> dict[int, float]:
    return {product_id: float(quantity or 0) for product_id, quantity in session.execute(
        select(StockMovement.product_id, func.sum(StockMovement.quantity))
        .where(StockMovement.movement_type.in_(("Saída", "Perda")), *day_range(StockMovement.created_at, start, end))
        .group_by(StockMovement.product_id))}


def _daily_usage(current_average: float, previous_average: float) -> tuple[float, str]:
    """Média diária usada na recomendação e a frase que a explica (cada caso com a sua frase)."""
    if current_average and previous_average:
        change = (current_average - previous_average) / previous_average
        trend = "consumo acelerou" if change >= .1 else "consumo reduziu" if change <= -.1 else "consumo estável"
        return (current_average * .7 + previous_average * .3,
                f"Média ponderada dos últimos 14 dias; {trend} na semana atual.")
    if current_average:
        return current_average, "Consumo observado nos últimos 7 dias."
    if previous_average:
        return previous_average, "Sem saídas nesta semana; média da semana anterior."
    return 0.0, "Sem saídas recentes; recomendação baseada em duas vezes o estoque mínimo."


def cmv_for_period(session: Session, start: date, end: date) -> dict[str, float]:
    # Agrega no banco: uma linha por produto em vez de um objeto por item vendido.
    sold = session.execute(
        select(OrderItem.product_id, func.sum(OrderItem.quantity), func.sum(OrderItem.quantity * OrderItem.unit_price))
        .join(Order, Order.id == OrderItem.order_id)
        .where(*day_range(Order.created_at, start, end), Order.status != "Cancelado")
        .group_by(OrderItem.product_id)
    ).all()
    if not sold:
        return {"revenue": 0.0, "cost": 0.0, "ratio": 0.0}
    unit_costs = product_unit_costs(session, {product_id for product_id, _, _ in sold})
    revenue = sum(float(amount or 0) for _, _, amount in sold)
    cost = sum(float(quantity) * unit_costs.get(product_id, 0) for product_id, quantity, _ in sold)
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
    """Saldo dia a dia. Contas vencidas ou de hoje ainda em aberto entram no primeiro dia projetado:
    elas continuam devidas (antes eram filtradas e depois descartadas pelo laço, que começa amanhã)."""
    today = local_today()
    first_day, horizon = today + timedelta(days=1), today + timedelta(days=days)
    latest_cash = session.scalar(select(CashSession).order_by(CashSession.opened_at.desc()).limit(1))
    if latest_cash is None:
        balance = Decimal("0.00")
    elif latest_cash.is_open:
        balance = money(cash_balance(session, latest_cash))
    else:
        balance = money(latest_cash.closing_balance)
    deltas: dict[date, Decimal] = defaultdict(Decimal)
    for due_date, amount in session.execute(select(Payable.due_date, Payable.amount).where(
            Payable.status.in_(("Aberto", "Vencido")), Payable.due_date <= horizon)):
        deltas[max(due_date, first_day)] -= money(amount)
    for due_date, amount in session.execute(select(Receivable.due_date, Receivable.amount).where(
            Receivable.status == "Aberto", Receivable.due_date <= horizon)):
        deltas[max(due_date, first_day)] += money(amount)
    projection = []
    for offset in range(1, days + 1):
        current = today + timedelta(days=offset)
        balance += deltas.get(current, Decimal("0.00"))
        projection.append({"Data": current, "Saldo projetado": money_float(balance)})
    return iter(projection)
