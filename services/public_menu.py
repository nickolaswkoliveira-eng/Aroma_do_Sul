"""Base do cardápio por QR Code para o cliente (EM STANDBY — ainda sem tela pública).

Este módulo só prepara os dados que uma futura página pública poderá exibir. Ele é
propositalmente somente-leitura e expõe apenas o que o cliente pode ver: nome, descrição curta
e preço. Custo, estoque e códigos internos nunca saem daqui.

Pendências antes de abrir ao público (por isso a flag MODULO_CARDAPIO_QR nasce desligada):
  1. Rota pública sem login (hoje todo acesso passa pela autenticação em app.py).
  2. Limitação de requisições e validação do número da mesa.
  3. Envio de pedido como "pendente de confirmação" para o atendente aprovar, em vez de
     entrar direto na cozinha.
  4. Decidir se o cliente vê disponibilidade (estoque zerado) — hoje não é exposta.
"""
from dataclasses import dataclass
from urllib.parse import urlencode

from sqlalchemy import select
from sqlalchemy.orm import Session

from models.entities import Category, Product
from services.domain import TABLE_MAX

UNCATEGORIZED = "Outros"


@dataclass(frozen=True)
class PublicMenuItem:
    product_id: int
    name: str
    price: float
    unit: str


def build_public_menu(session: Session) -> dict[str, list[PublicMenuItem]]:
    """Cardápio agrupado por categoria, só com itens ativos e com preço de venda."""
    rows = session.execute(
        select(Product, Category.name)
        .outerjoin(Category, Category.id == Product.category_id)
        .where(Product.active.is_(True), Product.sale_price > 0)
        .where((Category.id.is_(None)) | (Category.active.is_(True)))
        .order_by(Category.name, Product.name)
    ).all()
    menu: dict[str, list[PublicMenuItem]] = {}
    for product, category_name in rows:
        menu.setdefault(category_name or UNCATEGORIZED, []).append(
            PublicMenuItem(product.id, product.name, float(product.sale_price), product.unit)
        )
    return menu


def table_menu_url(base_url: str, table_number: int) -> str:
    """Endereço que o QR da mesa abrirá quando o cardápio público existir."""
    if not 1 <= table_number <= TABLE_MAX:
        raise ValueError(f"Mesa deve estar entre 1 e {TABLE_MAX}.")
    query = urlencode({"cardapio": "1", "mesa": f"{table_number:02d}"})
    return f"{base_url.rstrip('/')}/?{query}"
