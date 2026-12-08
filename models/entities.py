from datetime import datetime
from sqlalchemy import (
    Boolean, Date, DateTime, Float, ForeignKey, Integer, Numeric, String, Text, UniqueConstraint, false, true,
)
from sqlalchemy.orm import Mapped, mapped_column

from database.connection import Base
from utils.clock import local_now

# Valores monetários exatos no banco (centavos); o Python continua recebendo float.
Money = Numeric(12, 2, asdecimal=False)


class Role(Base):
    __tablename__ = "perfis"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(40), unique=True)
    description: Mapped[str] = mapped_column(String(180), default="")


class Permission(Base):
    __tablename__ = "permissoes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(80), unique=True)
    description: Mapped[str] = mapped_column(String(180), default="")


class RolePermission(Base):
    __tablename__ = "perfil_permissoes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    role_id: Mapped[int] = mapped_column(ForeignKey("perfis.id"), index=True)
    permission_id: Mapped[int] = mapped_column(ForeignKey("permissoes.id"), index=True)


class User(Base):
    __tablename__ = "usuarios"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(120))
    password_hash: Mapped[str] = mapped_column(String(255), default="")
    role_id: Mapped[int | None] = mapped_column(ForeignKey("perfis.id"), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=local_now)
    # Senha definida por outra pessoa (cadastro ou reset): o app exige a troca no próximo acesso.
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())


class Category(Base):
    __tablename__ = "categorias"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Station(Base):
    """Onde o item é preparado (ex.: Cozinha, Café). O nome é livre e editável em Configurações."""
    __tablename__ = "estacoes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(60), unique=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Product(Base):
    __tablename__ = "produtos"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(40), unique=True)
    name: Mapped[str] = mapped_column(String(140), index=True)
    category_id: Mapped[int | None] = mapped_column(ForeignKey("categorias.id"), nullable=True)
    unit: Mapped[str] = mapped_column(String(20), default="un")
    cost_price: Mapped[float] = mapped_column(Money, default=0)
    sale_price: Mapped[float] = mapped_column(Money, default=0)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    # True = preparado na hora (passa pela cozinha); False = pronto para venda (sai direto do estoque);
    # None = automático (legado): tem ficha técnica => preparado, senão => pronto.
    requires_preparation: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=None)
    # Estação que prepara o item; vazio = a primeira estação ativa (padrão).
    station_id: Mapped[int | None] = mapped_column(ForeignKey("estacoes.id"), nullable=True)


class Ingredient(Base):
    __tablename__ = "ingredientes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("produtos.id"), unique=True)
    name: Mapped[str] = mapped_column(String(140))
    unit: Mapped[str] = mapped_column(String(20), default="un")


class Stock(Base):
    __tablename__ = "estoque"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("produtos.id"), unique=True)
    quantity: Mapped[float] = mapped_column(Float, default=0)
    minimum_quantity: Mapped[float] = mapped_column(Float, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=local_now, onupdate=local_now)


class RecipeItem(Base):
    __tablename__ = "ficha_tecnica"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("produtos.id"), index=True)
    ingredient_id: Mapped[int] = mapped_column(ForeignKey("produtos.id"), index=True)
    quantity: Mapped[float] = mapped_column(Float, default=1)


class Addon(Base):
    """Extra cobrado à parte (ex.: shot extra, leite vegetal). Sem tamanhos: só nome, preço e baixa opcional de insumo."""
    __tablename__ = "adicionais"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    price: Mapped[float] = mapped_column(Money, default=0)
    ingredient_id: Mapped[int | None] = mapped_column(ForeignKey("produtos.id"), nullable=True)
    ingredient_quantity: Mapped[float] = mapped_column(Float, default=0)  # por unidade vendida do item
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class StockMovement(Base):
    __tablename__ = "movimentacoes_estoque"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("produtos.id"), index=True)
    movement_type: Mapped[str] = mapped_column(String(20))
    quantity: Mapped[float] = mapped_column(Float)
    reason: Mapped[str] = mapped_column(String(220), default="")
    responsible: Mapped[str] = mapped_column(String(80), default="SISTEMA_HOMOLOGACAO")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=local_now, index=True)


class Purchase(Base):
    """Compra de mercadoria/insumo: entrada de estoque com custo, que atualiza o custo médio do produto."""
    __tablename__ = "compras"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("produtos.id"), index=True)
    quantity: Mapped[float] = mapped_column(Float)
    unit_cost: Mapped[float] = mapped_column(Money)
    total: Mapped[float] = mapped_column(Money)
    previous_cost: Mapped[float] = mapped_column(Money, default=0)
    new_cost: Mapped[float] = mapped_column(Money, default=0)
    supplier: Mapped[str] = mapped_column(String(120), default="")
    payable_id: Mapped[int | None] = mapped_column(ForeignKey("contas_pagar.id"), nullable=True)
    responsible: Mapped[str] = mapped_column(String(80), default="SISTEMA_HOMOLOGACAO")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=local_now, index=True)


class OwnConsumption(Base):
    __tablename__ = "consumo_proprio"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("produtos.id"), index=True)
    quantity: Mapped[float] = mapped_column(Float)
    unit_cost: Mapped[float] = mapped_column(Money, default=0)
    total_cost: Mapped[float] = mapped_column(Money, default=0)
    consumed_by: Mapped[str] = mapped_column(String(80), default="")
    reason: Mapped[str] = mapped_column(String(160), default="")
    responsible: Mapped[str] = mapped_column(String(80), default="SISTEMA_HOMOLOGACAO")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=local_now, index=True)


class Customer(Base):
    __tablename__ = "clientes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    phone: Mapped[str] = mapped_column(String(30), default="")
    # "notes" (anotações livres sobre o cliente) foi removida: não tinha uso e convidava a guardar dado
    # desnecessário (LGPD, B4). O app apaga a coluna sozinho (database/connection.py) e a migração 0015 também.


class Order(Base):
    __tablename__ = "pedidos"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("clientes.id"), nullable=True)
    table_number: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(30), default="Recebido", index=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    total: Mapped[float] = mapped_column(Money, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=local_now, index=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    ready_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Comanda(Base):
    __tablename__ = "comandas"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("clientes.id"), nullable=True)
    table_number: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(20), default="Aberta", index=True)
    total: Mapped[float] = mapped_column(Money, default=0)
    discount: Mapped[float] = mapped_column(Money, default=0, server_default="0")
    discount_reason: Mapped[str] = mapped_column(String(160), default="", server_default="")
    discount_by: Mapped[str] = mapped_column(String(80), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=local_now, index=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class ComandaPayment(Base):
    __tablename__ = "comanda_pagamentos"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    comanda_id: Mapped[int] = mapped_column(ForeignKey("comandas.id"), index=True)
    method: Mapped[str] = mapped_column(String(30))
    amount: Mapped[float] = mapped_column(Money)
    received_by: Mapped[str] = mapped_column(String(80), default="SISTEMA_HOMOLOGACAO")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=local_now)


class AppSetting(Base):
    __tablename__ = "configuracoes"
    key: Mapped[str] = mapped_column(String(60), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


class ComandaOrder(Base):
    __tablename__ = "comanda_pedidos"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    comanda_id: Mapped[int] = mapped_column(ForeignKey("comandas.id"), index=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("pedidos.id"), unique=True, index=True)


class OrderItem(Base):
    __tablename__ = "itens_pedido"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("pedidos.id"), index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("produtos.id"))
    quantity: Mapped[int] = mapped_column(Integer, default=1)
    unit_price: Mapped[float] = mapped_column(Money)
    notes: Mapped[str] = mapped_column(Text, default="")
    # Foto do momento da venda: itens prontos não vão para a cozinha e já baixam o estoque no pedido.
    requires_preparation: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())


class OrderItemAddon(Base):
    """Adicional escolhido num item do pedido (nome e preço gravados no momento da venda)."""
    __tablename__ = "itens_pedido_adicionais"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_item_id: Mapped[int] = mapped_column(ForeignKey("itens_pedido.id"), index=True)
    addon_id: Mapped[int | None] = mapped_column(ForeignKey("adicionais.id"), nullable=True)
    name: Mapped[str] = mapped_column(String(80))
    price: Mapped[float] = mapped_column(Money, default=0)


class CashSession(Base):
    __tablename__ = "caixa"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    operator: Mapped[str] = mapped_column(String(80), default="SISTEMA_HOMOLOGACAO")
    opening_balance: Mapped[float] = mapped_column(Money, default=0)
    closing_balance: Mapped[float | None] = mapped_column(Money, nullable=True)
    opened_at: Mapped[datetime] = mapped_column(DateTime, default=local_now)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    is_open: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    # Conferência no fechamento: dinheiro que deveria estar na gaveta, o contado e a diferença (quebra).
    expected_cash: Mapped[float | None] = mapped_column(Money, nullable=True)
    counted_cash: Mapped[float | None] = mapped_column(Money, nullable=True)
    difference: Mapped[float | None] = mapped_column(Money, nullable=True)
    close_notes: Mapped[str] = mapped_column(String(200), default="", server_default="")


class CashMovement(Base):
    __tablename__ = "movimentacoes_caixa"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    cash_session_id: Mapped[int] = mapped_column(ForeignKey("caixa.id"), index=True)
    movement_type: Mapped[str] = mapped_column(String(20))
    method: Mapped[str] = mapped_column(String(30), default="Dinheiro")
    amount: Mapped[float] = mapped_column(Money)
    description: Mapped[str] = mapped_column(String(220), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=local_now)


class Payable(Base):
    __tablename__ = "contas_pagar"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    description: Mapped[str] = mapped_column(String(180))
    category: Mapped[str] = mapped_column(String(80), default="Diversos")
    amount: Mapped[float] = mapped_column(Money)
    competence: Mapped[Date] = mapped_column(Date)
    due_date: Mapped[Date] = mapped_column(Date, index=True)
    status: Mapped[str] = mapped_column(String(20), default="Aberto", index=True)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Receivable(Base):
    __tablename__ = "contas_receber"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    description: Mapped[str] = mapped_column(String(180))
    amount: Mapped[float] = mapped_column(Money)
    due_date: Mapped[Date] = mapped_column(Date, index=True)
    status: Mapped[str] = mapped_column(String(20), default="Aberto", index=True)
    received_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class CashFlow(Base):
    __tablename__ = "fluxo_caixa"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    reference_date: Mapped[Date] = mapped_column(Date, index=True)
    entry_type: Mapped[str] = mapped_column(String(20))
    amount: Mapped[float] = mapped_column(Money)
    description: Mapped[str] = mapped_column(String(180), default="")


class Audit(Base):
    __tablename__ = "auditoria"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    responsible: Mapped[str] = mapped_column(String(80), default="SISTEMA_HOMOLOGACAO")
    action: Mapped[str] = mapped_column(String(220))
    details: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=local_now, index=True)


class LoginAudit(Base):
    __tablename__ = "auditoria_login"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(80))
    success: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=local_now)
    # Impressão com sal da origem (IP) da tentativa: permite bloquear por origem sem guardar o IP (B2).
    origin: Mapped[str] = mapped_column(String(16), default="", server_default="")


class BackupRun(Base):
    __tablename__ = "backup_execucoes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    location: Mapped[str] = mapped_column(String(300))
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(20), default="Sucesso")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=local_now, index=True)


class UserSession(Base):
    __tablename__ = "sessoes_usuario"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id"), index=True)
    token_hash: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    user_agent: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=local_now, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=local_now)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class DemoRecord(Base):
    __tablename__ = "registros_demo"
    __table_args__ = (UniqueConstraint("entity", "record_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    entity: Mapped[str] = mapped_column(String(80), index=True)
    record_id: Mapped[int] = mapped_column(Integer)
    demo: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
