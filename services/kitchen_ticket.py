from html import escape

from sqlalchemy import select
from sqlalchemy.orm import Session

from models.entities import Customer, Order, OrderItem, OrderItemAddon, Product
from services.stations import resolve_station_name, station_names
from utils.formatting import date_time


def _station_groups(session: Session, order: Order) -> tuple[dict[str, list[tuple]], list[tuple], str]:
    """Itens a preparar agrupados por estação (na ordem de cadastro), itens prontos e o nome da estação padrão."""
    rows = session.execute(
        select(OrderItem.quantity, OrderItem.notes, Product.name, OrderItem.requires_preparation, Product.station_id,
               OrderItem.id)
        .join(Product, Product.id == OrderItem.product_id)
        .where(OrderItem.order_id == order.id)
        .order_by(OrderItem.id)
    ).all()
    addons: dict[int, list[str]] = {}
    for item_id, addon_name in session.execute(
            select(OrderItemAddon.order_item_id, OrderItemAddon.name)
            .where(OrderItemAddon.order_item_id.in_([row.id for row in rows])).order_by(OrderItemAddon.id)):
        addons.setdefault(item_id, []).append(addon_name)
    names, default = station_names(session)
    order_of_stations = list(names.values()) or [default]
    groups: dict[str, list[tuple]] = {}
    ready: list[tuple] = []
    for quantity, note, name, prepared, station_id, item_id in rows:
        entry = (quantity, note, name, tuple(addons.get(item_id, ())))
        if prepared:
            groups.setdefault(resolve_station_name(station_id, names, default), []).append(entry)
        else:
            ready.append(entry)
    ordered = {station: groups[station] for station in order_of_stations if station in groups}
    ordered.update({station: items for station, items in groups.items() if station not in ordered})
    return ordered, ready, default


def _ticket_section(order: Order, customer: Customer | None, title: str, items: list[tuple],
                    ready: list[tuple]) -> str:
    table = f"MESA {order.table_number:02d}" if order.table_number is not None else "BALCÃO / VIAGEM"
    lines = "".join(
        f'<div class="item"><b>{quantity}x</b> {escape(name)}'
        + "".join(f'<div class="obs">+ {escape(addon)}</div>' for addon in addons)
        + (f'<div class="obs">Obs: {escape(note)}</div>' if note else "")
        + "</div>"
        for quantity, note, name, addons in items
    )
    extras = (f'<div>Cliente: {escape(customer.name)}</div>' if customer and customer.name else "") + (
        f'<div class="obs">Obs. pedido: {escape(order.notes)}</div>' if order.notes else ""
    )
    ready_block = ""
    if ready:
        ready_lines = ", ".join(f"{quantity}x {escape(name)}" for quantity, _, name, _ in ready)
        ready_block = f'<hr><div class="obs">Itens prontos (não preparar): {ready_lines}</div>'
    return f"""<section class="ticket">
<h1>{escape(title.upper())}</h1>
<div class="big">PEDIDO #{order.id}</div>
<div class="big">{table}</div>
<div class="center">{escape(date_time(order.created_at))}</div>
{extras}
<hr>{lines}{ready_block}<hr>
<div class="center">*** fim do pedido ***</div>
</section>"""


def build_kitchen_ticket_html(session: Session, order: Order, auto_print: bool = False) -> str:
    """Comanda para impressora térmica de 80 mm (imprime pelo navegador).

    Sai uma via por estação de preparo, cada uma só com os itens dela; itens prontos (água,
    refrigerante) não são preparados e aparecem apenas como aviso na primeira via.
    """
    groups, ready, default_station = _station_groups(session, order)
    if not groups:  # pedido só com itens prontos: uma via informativa, com o nome atual da estação padrão
        groups = {default_station: []}
    customer = session.get(Customer, order.customer_id) if order.customer_id else None
    sections = "".join(
        _ticket_section(order, customer, title, items, ready if index == 0 else [])
        for index, (title, items) in enumerate(groups.items())
    )
    script = "<script>window.onload=function(){window.focus();window.print();};</script>" if auto_print else ""
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
@page {{ size: 80mm auto; margin: 0; }}
html, body {{ margin: 0; padding: 0; background: #fff; }}
body {{ width: 72mm; margin: 0 auto; padding: 3mm 0; font: 14px/1.3 "Courier New", monospace; color: #000; }}
.ticket {{ page-break-after: always; }}
.ticket:last-child {{ page-break-after: auto; }}
h1 {{ font-size: 18px; text-align: center; margin: 0 0 2mm; }}
.center {{ text-align: center; }}
.big {{ font-size: 20px; font-weight: bold; text-align: center; margin: 2mm 0; }}
.item {{ font-size: 16px; margin: 2mm 0; }}
.obs {{ font-size: 13px; margin-left: 5mm; }}
hr {{ border: 0; border-top: 1px dashed #000; margin: 2mm 0; }}
</style></head><body>
{sections}
{script}</body></html>"""
