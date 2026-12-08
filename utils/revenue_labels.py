"""Nomes das duas bases de "faturamento", iguais em todas as telas.

- Recebido: o que entrou no caixa por pagamento de comandas (Início e Visão geral).
- Vendido: a soma dos pedidos lançados e não cancelados (Relatórios e Financeiro).

Os dois números diferem no mesmo dia (conta aberta ainda não paga, desconto na comanda etc.); por isso cada
cartão diz qual é a sua base, em vez de chamar ambos de "Faturamento".
"""

RECEIVED_LABEL = "Recebido hoje"
RECEIVED_HELP = ("Pagamentos de comandas recebidos no caixa hoje. "
                 "Difere de \"Vendido\" (Relatórios), que soma os pedidos lançados, pagos ou não.")
SOLD_LABEL = "Vendido"
SOLD_HELP = ("Soma dos pedidos lançados no período, exceto cancelados, antes dos descontos de comanda. "
             "Difere de \"Recebido\" (Início e Visão geral), que é o dinheiro que entrou no caixa.")
