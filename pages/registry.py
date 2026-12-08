"""Catálogo de módulos do app: o que existe, quem pode ver e onde aparece na navegação."""
from collections.abc import Callable
from dataclasses import dataclass

from pages import (
    cash, commands, customers, dashboard, finance, intelligence, inventory, kitchen, orders, reports, settings, users,
)

# Módulos operacionais: sempre visíveis na barra principal (na ordem do atendimento).
PRIMARY_MODULES = ("Pedidos", "Comandas", "Cozinha", "Caixa", "Estoque")
QUICK_ACCESS_MODULES = frozenset({"Pedidos", "Comandas", "Cozinha"})


@dataclass(frozen=True)
class Module:
    render: Callable
    permission: str | None
    icon: str
    description: str
    # Permissões alternativas que também liberam o módulo (ex.: atendente só com "orders:create").
    alt_permissions: tuple[str, ...] = ()


MODULES: dict[str, Module] = {
    "Pedidos": Module(orders.render, "orders", ":material/shopping_cart:", "Registre pedidos, clientes e observações.", ("orders:create",)),
    "Comandas": Module(commands.render, "orders", ":material/receipt_long:", "Acompanhe contas abertas e receba no caixa.",
                       ("orders:create", "cash")),
    "Cozinha": Module(kitchen.render, "kitchen:view", ":material/restaurant:", "Acompanhe preparo e andamento em tempo real."),
    "Estoque": Module(inventory.render, "inventory", ":material/inventory_2:", "Produtos, insumos e fichas técnicas."),
    "Caixa": Module(cash.render, "cash", ":material/payments:", "Abertura, movimentos e fechamento do turno."),
    "Relatórios": Module(reports.render, "reports", ":material/bar_chart:", "Vendas, produtos, DRE e fluxo de caixa."),
    "Central de Inteligência": Module(intelligence.render, "intelligence", ":material/psychology:", "Insights automáticos sobre a operação."),
    "Clientes": Module(customers.render, "customers", ":material/badge:",
                       "Consultar, corrigir, exportar ou anonimizar dados de clientes (LGPD)."),
    "Configurações": Module(settings.render, "settings", ":material/settings:", "Ambiente, módulos e preferências."),
}
FINANCE_MODULE = Module(finance.render, "finance", ":material/account_balance_wallet:", "Contas, compromissos e projeções financeiras.")
USERS_MODULE = Module(users.render, "*", ":material/person:", "Usuários, perfis e permissões.")
OVERVIEW_MODULE = Module(dashboard.render, "reports", ":material/monitoring:", "Indicadores gerenciais do negócio.")


def enabled_modules(*, intelligence_on: bool, finance_on: bool, users_on: bool) -> dict[str, Module]:
    modules = dict(MODULES)
    if not intelligence_on:
        modules.pop("Central de Inteligência", None)
    if finance_on:
        modules["Financeiro"] = FINANCE_MODULE
    if users_on:
        modules["Usuários"] = USERS_MODULE
    return modules


def visible_modules(modules: dict[str, Module], can_open: Callable[[str], bool], *,
                    unrestricted: bool, quick_access: bool) -> dict[str, Module]:
    """Filtra os módulos pelo perfil. `can_open(permissão)` consulta o controle de acesso."""
    visible = {
        name: module for name, module in modules.items()
        if unrestricted or module.permission is None
        or any(can_open(permission) for permission in (module.permission, *module.alt_permissions))
    }
    if quick_access:
        visible = {name: module for name, module in visible.items() if name in QUICK_ACCESS_MODULES}
    if "Relatórios" in visible:
        visible["Visão geral"] = OVERVIEW_MODULE
    return visible


def navigation_layout(visible: dict[str, Module]) -> tuple[list[str], dict[str, list[tuple[str, str]]]]:
    """Itens fixos da barra + grupos do menu "Mais"."""
    primary = [name for name in PRIMARY_MODULES if name in visible]

    def items(*names: str) -> list[tuple[str, str]]:
        return [(name, name) for name in names if name in visible]

    groups = {
        "Gestão": items("Visão geral", "Relatórios", "Financeiro", "Clientes"),
        "Inteligência": items("Central de Inteligência"),
        "Configurações": items("Configurações", "Usuários"),
    }
    return primary, groups
