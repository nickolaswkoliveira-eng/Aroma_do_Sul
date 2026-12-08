# Auditoria de UI/UX — Café Aroma do Sul

**Escopo:** `app.py`, `pages/*`, `components/*`, `components/assets/theme.css`, `theme-dark.css` e `.streamlit/config.toml`.
**Data:** 08/12/2026.
**Método:** leitura do código de cada tela e do CSS. O app **não** foi executado: os segredos locais apontam para o banco de produção. Os achados visuais vêm do código (estrutura, classes, regras de CSS). Antes de implementar, vale conferir cada item numa execução com o banco de demonstração (SQLite).
**Regra desta entrega:** nenhum arquivo de código foi alterado.

Legenda de esforço: **P** = pequeno (horas) · **M** = médio (1–2 dias) · **G** = grande (3+ dias).

---

## Sumário

1. [Visão Geral](#1-visão-geral)
2. [Login](#21-login-apppy)
3. [Início (home operacional)](#22-início-pagesdashboardpy--render_operational_home)
4. [Pedidos (balcão e modo rápido por QR)](#23-pedidos-pagesorderspy)
5. [Comandas e Mapa de mesas](#24-comandas-e-mapa-de-mesas-pagescommandspy)
6. [Cozinha](#25-cozinha-pageskitchenpy)
7. [Caixa](#26-caixa-pagescashpy)
8. [Estoque](#27-estoque-pagesinventorypy)
9. [Relatórios](#28-relatórios-pagesreportspy)
10. [Visão geral (indicadores gerenciais)](#29-visão-geral-pagesdashboardpy--render)
11. [Financeiro](#210-financeiro-pagesfinancepy)
12. [Central de Inteligência](#211-central-de-inteligência-pagesintelligencepy)
13. [Configurações](#212-configurações-pagessettingspy)
14. [Usuários](#213-usuários-pagesuserspy)
15. [Componentes compartilhados](#214-componentes-compartilhados-components)
16. [Plano de Ação Priorizado](#3-plano-de-ação-priorizado)

---

## 1. Visão Geral

### 1.1 O que já é forte

- **Identidade de marca coerente.** A paleta espresso, ouro e creme, a serifa Cormorant nos títulos e a foto do login com vapor formam uma atmosfera própria, rara em sistemas de PDV. O tema escuro ("vidro quente") prolonga o login no app inteiro.
- **Microinterações já presentes:**
  - barra de progresso no topo durante o processamento;
  - botões com efeito de mola e brilho no primário;
  - cartões que sobem no hover;
  - SLA visual nos cartões da cozinha;
  - pulso no cartão "Servir agora" do mapa de mesas;
  - som e toast quando chega pedido novo.
- **Acessibilidade de movimento.** Há `prefers-reduced-motion` para praticamente todas as animações, além de `:focus-visible` com contorno dourado.
- **Mobile pensado.** Há barra inferior no celular, grade 2×2 para métricas e alvos de toque maiores com `pointer: coarse`.
- **Feedback padronizado.** `flash()`/`show_flash()` resolveu o sumiço das mensagens depois do `st.rerun()`, e `confirm_action()` dá um diálogo padrão para ações irreversíveis.

### 1.2 Estrutura de navegação

```
Barra superior (desktop)                         Barra inferior (celular)
┌────────────────────────────────────────────┐   ┌──────────────────────────────┐
│ Logo │ Início │ Pedidos Comandas Cozinha    │   │ Início Pedidos Comandas      │
│      │ Caixa Estoque │ Mais ▾ │ 👤 Nome ▾    │   │ Cozinha  Mais ▾              │
└────────────────────────────────────────────┘   └──────────────────────────────┘
Mais ▾ → Gestão (Visão geral, Relatórios, Financeiro) · Inteligência · Configurações (Configurações, Usuários)
```

| Ponto | Situação | Impacto |
|---|---|---|
| Módulos operacionais sempre visíveis | Bom: segue a ordem real do atendimento | — |
| "Visão geral" só aparece para quem tem permissão de Relatórios ([registry.py:59](pages/registry.py#L59)) | Acoplamento implícito: um gerente sem Relatórios não vê indicadores | Médio |
| Início tem um único atalho ("Novo pedido") | O resto da home são KPIs com botões. A ação "Abrir caixa" só aparece como botão secundário dentro do cartão do Caixa | Médio |
| Sem busca global nem "ir para…" | Quem usa o sistema o dia todo navega sempre por clique | Médio |
| Sem breadcrumbs ou indicação de sub-seção | Relatórios, Estoque e Financeiro têm abas internas, mas a URL só guarda a página (`?pagina=`), não a aba | Baixo |

### 1.3 Consistência visual: problemas transversais

**1. CSS em camadas sobrepostas.** [theme.css](components/assets/theme.css) tem 738 linhas organizadas como um histórico de versões:
- "Identidade visual" (l. 300)
- "Refinamento v2" (l. 371)
- "Atmosfera v3" (l. 424)
- "Dados vivos v4" (l. 541)
- "Login: correções" (l. 592)
- "Continuidade v5" (l. 624)
- "v5.1" (l. 663)
- "Comum aos dois temas" (l. 689)

Cada camada sobrescreve a anterior:
- `.panel-value--hero` tem tamanho de fonte definido 4 vezes;
- o fundo da barra superior, 4 vezes;
- `.tmap-card` é redesenhado do zero na v2.

**Efeito:** qualquer ajuste visual vira caça ao seletor que "ganha", com alto risco de regressão. Vários `!important` acabam brigando com o tema nativo do Streamlit.

**2. Três sistemas de ícones misturados:**
- emoji: 🔴 🟡 💡 🚨 ⚠ 🥤 🏷️ 🪑 🔐 ➕;
- Material Symbols: `:material/...:`;
- SVG estilo Lucide ([icons.py](components/icons.py)).

O resultado é desigual: o emoji muda de desenho conforme o sistema operacional (Windows, Android, iOS) e não herda a cor do tema.

**3. Três jeitos de mostrar um número-chave:**
- `metric_card()`, HTML `.panel` ([layout.py:247](components/layout.py#L247)), usado em Pedidos, Caixa, Estoque, Financeiro e Relatórios;
- `st.metric` dentro de container `kpi_*`, usado no Início;
- `st.metric` solto, usado na Visão geral, sem cartão;
- uma "faixa" com CSS inline, **duplicada** em [cash.py:159](pages/cash.py#L159) (`_strip`) e [commands.py:23](pages/commands.py#L23) (`_summary_strip`).

**4. "Destaque" que perdeu o sentido.** `prominent=True` deixa o valor em serifa de 2,6 rem. Ele é aplicado a **todos** os 4 cartões do Caixa ([cash.py:327-335](pages/cash.py#L327)) e do Estoque ([inventory.py:482-485](pages/inventory.py#L482)). Assim nada se destaca, e no Caixa o *nome do operador* aparece em fonte gigante, como se fosse um valor.

**5. Estados vazios despadronizados.** Existe um componente bonito, `empty_state()` ([layout.py:118](components/layout.py#L118)), com logo e mensagem, mas só a Cozinha o usa. As outras telas usam `st.info`, `st.success` ou `st.caption` soltos, com tons diferentes ("Nenhum...", "Sem...", "Ainda não há...").

**6. Confirmação e feedback desiguais:**

| Situação | Exemplos |
|---|---|
| Têm confirmação | Fechar caixa, remover desconto |
| **Não têm** confirmação nem toast | "Marcar pago" e "Recebido" ([finance.py:97](pages/finance.py#L97), [finance.py:134](pages/finance.py#L134)); "Remover" ingrediente da ficha ([inventory.py:79](pages/inventory.py#L79)); "Bloquear" usuário ([users.py:48](pages/users.py#L48)) |
| Toast em excesso | Um toast a cada clique em "Adicionar" no catálogo ([orders.py:382](pages/orders.py#L382)) |

**7. A mesma palavra com três números diferentes.** "Faturamento" e "Receita" usam bases distintas:

| Onde | Base do cálculo |
|---|---|
| Início e Visão geral ([dashboard.py:20](pages/dashboard.py#L20)) | Recebimentos de comandas no caixa |
| Relatórios ([reports.py:341](pages/reports.py#L341)) | Soma dos pedidos do período |
| Gráfico do Financeiro ([finance.py:43](pages/finance.py#L43)) | Soma dos pedidos, sem descontos |

O dono abre duas telas e vê dois "faturamentos de hoje" diferentes, o que corrói a confiança no sistema. Não é bug de cálculo, é de **nomenclatura**: falta deixar claro "Recebido" × "Vendido".

### 1.4 Desempenho percebido

- **Partículas de vapor em todas as telas.** `configure_page()` injeta `home-ambient` com 14 partículas animadas em todas as páginas ([layout.py:53-54](components/layout.py#L53)), embora o CSS diga "só na home" ([theme.css:668](components/assets/theme.css#L668)). Some-se o fundo com marca d'água fixa e o `backdrop-filter: blur` nos cartões do tema escuro. Num tablet de cozinha ligado 12 h por dia, isso consome GPU e bateria sem agregar nada à operação.
- **Fonte externa.** `@import` do Google Fonts no topo do `<style>` ([layout.py:17](components/layout.py#L17)) bloqueia a renderização dos títulos no primeiro carregamento e depende de internet. O fallback (Georgia) é bom, mas há um "pulo" visual (FOUT) a cada sessão.
- **Atualização ao vivo bem feita.** Os fragmentos com `run_every="8s"` (Pedidos e Cozinha) atualizam só o bloco necessário.

### 1.5 Acessibilidade

- **Contraste:** `--muted` #5F5146 sobre #F7F4EF passa no AA, e os rótulos em `.72rem` (11,5 px) em caixa alta também, mas ficam no limite da legibilidade em tablet.
- **Cor como único sinal:** níveis de estoque e urgência da cozinha usam cor e texto (bom). Já a legenda do mapa de mesas usa só bolinhas coloridas; o card tem texto, então está aceitável.
- **Botões só com símbolo:** "−", "+", "×", "←", "→", "☆/★" têm `help` (tooltip), mas leitores de tela leem apenas o símbolo.

---

## 2. Auditoria por página

### 2.1 Login ([app.py](app.py))

**UI**
- É a tela mais forte do produto: foto com Ken Burns, rosa dos ventos girando, cartão de vidro e o efeito de *shake* no erro.
- O cartão mantém o tema escuro mesmo com o app claro, o que dá uma primeira impressão consistente.

**Atritos**
- O cadastro do primeiro administrador ([app.py:48](app.py#L48)) usa `except Exception` e mostra a mensagem crua do banco ao usuário.
- A regra "12 caracteres" só é revelada **depois** do erro: falta dica sob o campo de senha.
- Não há "mostrar senha" nem "Esqueci minha senha" (mesmo que a resposta seja "peça ao administrador"). O fluxo de recuperação não está explícito em lugar nenhum.

**Interações inteligentes**
- `Enter` no campo de senha deveria acionar "Entrar". Num `st.form` isso é nativo.
- Lembrar o último usuário do aparelho (já existe `persistent_text_input`, mas ele vale só para a sessão).

**Fator "Uau"**
- Saudação contextual no cartão ("Boa tarde · 14 pedidos hoje até agora") reaproveitando o `_sales_by_day`. O login vira uma vitrine viva do negócio.

---

### 2.2 Início ([pages/dashboard.py](pages/dashboard.py) · `render_operational_home`)

**UI**
- Banner com foto, saudação pelo primeiro nome e partículas: acolhedor.
- O cartão de destaque escuro com sparkline das vendas de 7 dias é um ótimo ponto focal.

**Atritos**
- A pergunta "O que você precisa fazer agora?" tem **uma só** resposta: "Novo pedido". Faltam as próximas ações mais comuns:
  - abrir o caixa, quando está fechado;
  - ver as mesas a servir;
  - ver os pedidos atrasados.
- Só **a primeira** sugestão de compra aparece ([dashboard.py:130](pages/dashboard.py#L130)); se houver 5, as outras 4 ficam invisíveis.
- Com o caixa fechado, o cartão "Caixa" mostra "Fechado" em alerta amarelo. Esse é o bloqueio nº 1 da operação (sem caixa não há pedido), e merecia um chamado de destaque no topo.

**Interações inteligentes**
- Ações contextuais por estado: caixa fechado gera o CTA primário "Abrir caixa"; mesas em "Servir agora" geram "3 mesas aguardando entrega →".
- Atualização ao vivo (fragmento de 15–30 s) para "Pedidos em andamento".

**Fator "Uau"**
- **Pulso do dia:** uma linha "hoje até agora × média do mesmo horário nos últimos 4 [dia da semana]", com o texto "você está 12% acima de uma terça típica". O dado já existe; falta só a comparação por horário.
- **Meta diária** configurável, com barra de progresso (o `meter_html` já existe).

---

### 2.3 Pedidos ([pages/orders.py](pages/orders.py))

É a tela mais usada e a que mais pesa na percepção de velocidade.

**UI**
- O topo da página empilha, **antes** do catálogo:
  1. o expander do QR Code ([app.py:269](app.py#L269));
  2. o título;
  3. o toggle "Atualizar em tempo real";
  4. três cartões de métricas;
  5. o expander "Atualização em tempo real";
  6. o expander "Impressão da cozinha";
  7. os filtros.

  O catálogo, que é a tarefa principal, começa mais ou menos na terceira dobra de um notebook.
- Cada cartão de produto tem `min-height: 258px` ([theme.css:152](components/assets/theme.css#L152)) mais dois botões, e são só 9 por página com paginação ← →. Para um cardápio de 40 itens são 5 páginas de clique.
- O mesmo dado aparece em dois lugares: "Pedidos ativos" (Início, Visão geral e Pedidos).

**Atritos**
- **Não existe cancelamento de pedido na interface.** `cancel_order()` existe e exige motivo ([services/domain.py:482](services/domain.py#L482)), mas nenhuma tela o chama. Um pedido lançado errado fica preso no fluxo da cozinha.
- **Adicionais só depois de adicionar:** o item entra no carrinho "puro", e o adicional é escolhido num popover da linha. São dois a três cliques a mais em itens como "Cappuccino + shot".
- **Favoritos** ficam em `st.session_state` ([orders.py:286](pages/orders.py#L286)): somem no logout e não valem em outro aparelho.
- **Estoque:** o cartão mostra "X em estoque", mas um produto zerado continua clicável. O erro só aparece ao "Finalizar Pedido".
- **Toast a cada clique** em "Adicionar" ([orders.py:382](pages/orders.py#L382)): em um pedido de 6 itens são 6 toasts empilhados. O próprio botão já muda para "· 2 no pedido", que é feedback suficiente.
- **Modo rápido (QR):** a categoria aparece duas vezes, como selectbox **e** como chips ([orders.py:290-311](pages/orders.py#L290)).
- **Cliente** é texto livre: não há autocomplete com os cadastrados nem histórico.
- **Texto fixo de hardware:** "escolha a I7 Plus" ([orders.py:245](pages/orders.py#L245)) quebra se a impressora mudar.

**Interações inteligentes**
- **Layout "catálogo à esquerda, carrinho fixo à direita"** já existe (`order_summary_panel` sticky). Falta:
  - colapsar o painel de acompanhamento num indicador compacto ("● 4 ativos · 2 na fila") no cabeçalho;
  - mover QR e impressão para um menu "⋯".
- **Busca com foco automático e teclado:** `/` foca a busca e `Enter` adiciona o primeiro resultado. O CSS já referencia `data-has-shortcut` ([theme.css:728](components/assets/theme.css#L728)); se a versão em uso do Streamlit suportar `shortcut=` em `st.button`, dá para ter atalhos sem JavaScript.
- **Adicionais no próprio cartão do produto:** um popover "＋ com…" que já adiciona a combinação.
- **Rolagem em vez de paginação:** grade compacta de cerca de 120 px por produto e "carregar mais".
- **Selo de estoque** no cartão ("últimas 3", "esgotado") e botão desabilitado quando não há saldo.

**Fator "Uau"**
- **"Repetir pedido"** do cliente identificado: "Ana costuma pedir Cappuccino + Pão de queijo — adicionar?".
- **Sugestão de venda adicional baseada em dados:** "62% de quem pede Cappuccino leva Pão de queijo". É uma consulta simples de coocorrência nos itens.
- **Cor ou foto por categoria** nos cartões, para leitura a 1 m de distância no balcão.

---

### 2.4 Comandas e Mapa de mesas ([pages/commands.py](pages/commands.py))

**UI**
- O mapa de mesas com faixa de status, ícone, texto e pulso no "Servir agora" é um diferencial visual real.
- Abaixo do mapa, porém, a lista de comandas é longa e linear. Cada comanda repete:
  - título;
  - "Aberta às";
  - total;
  - todos os pedidos e itens;
  - aviso de preparo;
  - selectbox de mesa com botão "Salvar mesa";
  - expander de pagamento;
  - divisor.

  Com 10 mesas abertas, a página vira um rolo de várias telas.
- Um único `metric_card("Comandas abertas")` ocupa a largura inteira ([commands.py:254](pages/commands.py#L254)), quando o número já está na legenda do mapa.

**Atritos**
- **Trocar a mesa** de uma comanda exige selectbox mais botão "Salvar mesa" **sempre visíveis** em toda comanda. É uma ação rara ocupando espaço nobre.
- **Sem busca ou filtro** por cliente, mesa ou status ("só as que podem fechar").
- **"Conta" no mapa** filtra a lista para aquela comanda, mas o usuário precisa rolar até ela; não há rolagem nem destaque.
- **Fechamento em lote** fica escondido num expander, sem prévia do total que será recebido.

**Interações inteligentes**
- Clicar na mesa abre um **painel ou diálogo** (`st.dialog`) com a conta, os itens e o pagamento. A lista some e o mapa vira a interface principal.
- Lista compacta em tabela (mesa, cliente, tempo, total, situação), com ação por linha.
- Mover "Trocar mesa" para o menu "⋯" da comanda.

**Fator "Uau"**
- **QR Code Pix com o valor exato** da conta (BR Code estático gerado localmente, sem integração bancária). O cliente aponta o celular e paga, o que reduz erro de digitação e tempo de fila.
- **Dividir por item** ("eu pago o meu"), além de "dividir igualmente".
- **Recibo por WhatsApp:** a flag `MODULO_WHATSAPP` já existe em Configurações.

---

### 2.5 Cozinha ([pages/kitchen.py](pages/kitchen.py))

**UI**
- Kanban em 3 colunas, cartões com barra de SLA, selo "NOVO", "ATRASADO" pulsando, adicionais em verde e observações em amarelo com borda. A tela é legível a 1–2 m: excelente.
- **Quatro toggles empilhados** no topo ([kitchen.py:324-329](pages/kitchen.py#L324)): Modo TV, Atualizar, Som, Tema escuro. Eles aparecem **inclusive no Modo TV**, porque são renderizados antes do título.

**Atritos**
- **Sem desfazer:** um toque acidental em "Pedido pronto" ou "Marcar entregue" ([kitchen.py:214](pages/kitchen.py#L214)) não tem volta. O serviço só permite avançar para o próximo status.
- **Sem cancelamento** (ver Pedidos).
- **Entregues** ficam num expander abaixo do kanban. Com muitos pedidos, o botão "Finalizar pedido" fica escondido.
- **Som:** o navegador só libera o áudio depois de um clique. Já existe o `help`, mas falta um botão "Ativar som" claro quando ele estiver bloqueado.

**Interações inteligentes**
- **Desfazer por 10 s** depois de cada avanço: um toast com botão ou um "↶ Voltar" no próprio cartão.
- Agrupar os toggles num popover "⚙ Preferências da tela", sumindo de vez no Modo TV.
- **Toque longo ou duplo** para confirmar avanços em tablets, para reduzir toques acidentais.

**Fator "Uau"**
- **Contagem "all-day":** uma faixa com o total de cada item em produção ("6× Cappuccino · 4× Pão de queijo · 2× X-Bacon"). É padrão de KDS profissional e ajuda a cozinha a produzir em lote.
- **Painel de retirada para o cliente** (TV no salão): "Pedido #128 pronto ✔", com som. Pode reaproveitar o fragmento ao vivo e a coluna "Pronto".

---

### 2.6 Caixa ([pages/cash.py](pages/cash.py))

**UI**
- O fluxo é claro:
  - abrir o caixa com o troco;
  - registrar o movimento por tipo (segmented control com explicação);
  - fechar com a contagem cega e o resultado "Confere / Sobra / Falta".
- **Quatro cartões "hero"** iguais, um deles com o nome do operador em fonte gigante (ver 1.3, item 4).
- **"Consumo próprio"** aparece com o caixa aberto **e** fechado, e "Turnos recentes" repete "Último turno".

**Atritos**
- **Movimento errado não tem estorno** na interface: uma sangria lançada a mais exige um lançamento manual de "Suprimento".
- **"Operador"** começa com "Administrador" fixo ([cash.py:215](pages/cash.py#L215)), quando já se sabe quem está logado (`acting_user`).
- Sem atalho de "Imprimir fechamento", só Excel.

**Interações inteligentes**
- Preencher o operador com o usuário logado.
- **Estornar** o último movimento, com confirmação.
- Destacar só "Dinheiro na gaveta" como hero e transformar os demais em faixa compacta.

**Fator "Uau"**
- **Calculadora de gaveta por cédulas e moedas** (quantidade de R$ 100, 50, 20… R$ 0,05): ela soma sozinha e preenche "Dinheiro contado". Elimina a calculadora de papel no fechamento.
- **Resumo do turno imprimível** em 80 mm (reaproveitando o layout do ticket da cozinha).

---

### 2.7 Estoque ([pages/inventory.py](pages/inventory.py))

**UI**
- Antes das abas há 4 KPIs mais "Ações recomendadas" em cartões. Depois vêm **7 abas**: Posição, Movimentar, Compras, Produtos, Ficha técnica, Adicionais e Sugestão de compra.
- "Ações recomendadas" e a aba "Sugestão de compra" mostram **o mesmo conteúdo** em formatos diferentes.
- A tabela "Posição" tem zebra e selo de nível, mas as cores são calculadas em Python e duplicam os tokens do CSS ([inventory.py:526-529](pages/inventory.py#L526)).

**Atritos**
- **Não existe uma lista de produtos.** A "Posição" mostra só quem tem saldo próprio, então produtos "Preparado na hora" não aparecem em lista nenhuma. Editar exige achar o item num selectbox dentro de um expander.
- **A recomendação não vira ação:** o cartão diz "Comprar 5 kg de Café", mas não há botão que abra a aba Compras já preenchida.
- **Movimentar:**
  - não mostra o saldo atual do item escolhido;
  - o tipo "Ajuste" muda o significado do campo Quantidade ("saldo contado"), explicado só no tooltip.
- **Ficha técnica:** "Remover" ingrediente sem confirmação, e o custo estimado aparece só em texto pequeno. A **margem** (preço × custo da ficha), que é o dado mais valioso, não aparece.
- **Padrões de formulário misturados:**
  - cadastro em `st.form` (limpa ao enviar);
  - edição com widgets persistentes (guarda o estado);
  - compras com *nonce*.

  O comportamento ao salvar muda de aba para aba.

**Interações inteligentes**
- Aba **"Catálogo"** com `st.data_editor`: nome, preço, custo, mínimo e ativo editáveis em linha, mais coluna de margem calculada.
- **Inventário por contagem em lote:** uma planilha "saldo do sistema × contado", que gera os ajustes de uma vez no fim do dia.
- Botão **"Registrar compra"** em cada recomendação, levando produto e quantidade sugeridos.
- Mostrar o "saldo atual → saldo após" ao movimentar, como já é feito em Compras.

**Fator "Uau"**
- **Lista de compras pronta para o fornecedor:** agrupar as recomendações e exportar como texto para WhatsApp ou PDF.
- **Semáforo de margem** na ficha técnica ("Cappuccino: custo R$ 2,02 · margem 83% ✓"), com alerta quando uma compra mais cara derruba a margem abaixo da meta.

---

### 2.8 Relatórios ([pages/reports.py](pages/reports.py))

**UI**
- Boa estrutura: seletor de relatório com ícone e descrição, período por chips com comparação ao período anterior, exportação em CSV, Excel e PDF.
- O seletor de período fica dentro de cada relatório, em posições ligeiramente diferentes.

**Atritos**
- O cartão "Faturamento" (soma dos pedidos) difere do "Faturamento" da Visão geral (recebimentos). Ver 1.3, item 7.
- "Tempos operacionais" fica escondido num expander no fim do relatório de Vendas.
- O período "Personalizado" exige escolher as duas datas; se o usuário escolhe só uma, cai silenciosamente nos últimos 30 dias ([reports.py:288](pages/reports.py#L288)).

**Interações inteligentes**
- Fixar o seletor de período no topo da página, valendo para todos os relatórios (o estado já é compartilhado via `reports.period`).
- Guardar o relatório e a aba na URL, para poder enviar o link a alguém.

**Fator "Uau"**
- **Mapa de calor hora × dia da semana** no relatório de Horários: mostra visualmente quando reforçar a equipe.
- **Resumo em linguagem natural** no topo ("Semana 9% melhor que a anterior, puxada por Cappuccino; terça foi o pior dia").

---

### 2.9 Visão geral ([pages/dashboard.py](pages/dashboard.py) · `render`)

**UI**
- Seis `st.metric` soltos, sem cartão: visualmente "pobre" perto do Início e de Relatórios, que têm cartões.
- **Nenhum gráfico** numa tela chamada "Indicadores gerenciais".
- As notas explicativas ("Hoje", "Itens em nível crítico") estão em `help=` ([dashboard.py:191](pages/dashboard.py#L191)), escondidas num ícone "?".

**Atritos**
- **Bug visual nas setas de tendência:** o `delta` do `st.metric` recebe "↓ 12% vs média de 7 dias". O Streamlit só considera negativo um delta que começa com "-", então uma **queda aparece em verde com seta para cima**, ao lado do texto "↓".
- "Atenção hoje" lista alertas sem botão de ação.
- Mostra quase o mesmo que o "Resumo rápido" do Início.

**Interações inteligentes**
- Usar `delta_color="inverse"` ou passar o delta como número negativo.
- Cada alerta de "Atenção hoje" ganha um botão que leva à tela certa.

**Fator "Uau"**
- Transformar a tela num **painel do dono**:
  - receita da semana × semana anterior (barras sobrepostas);
  - ticket médio;
  - CMV com faixa-meta;
  - top 5 produtos com tendência;
  - previsão de fechamento do mês ("no ritmo atual, R$ 48,2 mil").

  Ela deixa de duplicar o Início.

---

### 2.10 Financeiro ([pages/finance.py](pages/finance.py))

**UI**
- Os cartões e o gráfico da Visão geral são bons.
- As listas de contas a pagar e a receber são **linhas de `st.write` em colunas** ([finance.py:93-96](pages/finance.py#L93)): sem alinhamento de valores, sem ordenação, sem total, sem cor por status.
- A aba "Visão geral" repete a lista de contas que já existe em "Contas a pagar".

**Atritos**
- "Marcar pago" e "Recebido" agem sem confirmação nem toast. Um clique errado altera o financeiro sem aviso.
- **Não é possível editar nem excluir** uma conta lançada errada.
- **Sem contas recorrentes:** aluguel, folha e internet são relançados todo mês, à mão.
- O valor padrão do formulário é R$ 0,01; categorias fixas no código.
- O gráfico de "Receita" soma pedidos, enquanto o saldo usa o caixa (ver 1.3, item 7).

**Interações inteligentes**
- Tabela (`st.dataframe` com seleção, ou `st.data_editor`) com filtros por status, categoria e mês, mais ações em lote ("marcar selecionadas como pagas").
- "Pagar" abre um diálogo com data de pagamento editável (hoje como padrão) e forma de pagamento.

**Fator "Uau"**
- **Calendário de vencimentos** (visão mensal com pontos coloridos por dia) e alerta "3 contas vencem esta semana — R$ 4.320".
- **Contas recorrentes** com geração automática do mês seguinte.

---

### 2.11 Central de Inteligência ([pages/intelligence.py](pages/intelligence.py))

**UI**
- Cartões por severidade com cor, valor em destaque, "o que aconteceu" e "o que fazer". É um padrão moderno e claro.
- Mistura emoji (🔴🟡💡ℹ️) com ícones SVG no mesmo cartão.

**Atritos**
- **"Dispensar 7 dias"** vale só até o logout ([intelligence.py:93](pages/intelligence.py#L93)): o alerta volta no dia seguinte e a promessa do botão não se cumpre.
- Os botões de ação levam à **página** certa, mas não ao **item** (por exemplo, abre o Estoque, mas não filtra o produto citado).

**Interações inteligentes**
- Persistir os dispensados no banco (`configuracoes`, por usuário).
- Passar contexto na navegação (produto, conta) para a tela de destino já abrir filtrada.

**Fator "Uau"**
- **Resumo diário** ("3 coisas para hoje") no topo do Início, puxado daqui. Leva a inteligência para onde o usuário já está.

---

### 2.12 Configurações ([pages/settings.py](pages/settings.py))

**UI**
- É uma página longa, em rolagem única. A ordem atual:
  1. Ambiente;
  2. Módulos;
  3. aviso informativo;
  4. Proteção do banco;
  5. Demonstração;
  6. Estações;
  7. Mesas;
  8. PIN;
  9. Zona de perigo;
  10. Auditoria paginada.

  Informação técnica para TI (banco, fuso, flags) aparece no mesmo nível que ajustes do dia a dia (mesas, PIN).
- Os módulos aparecem como texto "Ativo · Financeiro", sem indicador visual.

**Atritos**
- A saúde do backup é texto corrido; um "backup atrasado" só se destaca porque vira `st.error`.
- **Auditoria** sem filtro por usuário, ação ou período, justamente quando se procura "quem deu esse desconto?".
- "Limpar todos os dados" mostra o sucesso com `st.success` sem recarregar: os outros números da página continuam velhos até a próxima interação.

**Interações inteligentes**
- Organizar em **abas**: Operação (mesas, estações, PIN), Segurança e backup, Sistema, Auditoria.
- Saúde do banco como **selos de status** (● Conexão OK · ● Backup há 3 h · ● Integridade OK).
- Filtros e busca na auditoria, com exportação.

**Fator "Uau"**
- **Linha do tempo de auditoria** com ícone por tipo de ação e filtro "o que mudou hoje".

---

### 2.13 Usuários ([pages/users.py](pages/users.py))

**UI**
- Cada usuário vira um cartão com selectbox de perfil, campo de senha e três botões **sempre visíveis**. Com 10 usuários, é uma página de formulários repetidos.
- Situação "Ativo/Bloqueado" em texto, sem selo.

**Atritos**
- **Campo "Resetar senha" exposto** em todos os cartões ([users.py:40](pages/users.py#L40)): risco de digitar no usuário errado.
- **"Bloquear" sem confirmação** (desconecta a pessoa na hora).
- Não mostra o último acesso nem o que cada perfil pode fazer.

**Interações inteligentes**
- Tabela (nome, usuário, perfil, situação, último acesso), com ações num menu "⋯" por linha e diálogos para resetar senha ou bloquear.
- Mostrar a **matriz de permissões** do perfil (somente leitura) ao escolher um perfil.

**Fator "Uau"**
- **Senha temporária gerada** pelo sistema, com botão "copiar", e troca obrigatória no primeiro acesso.

---

### 2.14 Componentes compartilhados ([components/](components/))

| Componente | Observação | Sugestão |
|---|---|---|
| `metric_card` ([layout.py:247](components/layout.py#L247)) | Bom, mas convive com `st.metric` e duas faixas com CSS inline | Tornar **o** componente de indicador, com variantes `hero`, `compact`, `alert` e, como irmão, um `stat_strip()` |
| `empty_state` ([layout.py:118](components/layout.py#L118)) | Bonito e subutilizado | Usar em todas as listas vazias, com CTA opcional (`action_label`, `on_click`) |
| `confirm_action` ([layout.py:140](components/layout.py#L140)) | Padrão correto | Aplicar em todas as ações destrutivas ou financeiras (ver 1.3, item 6) |
| `top_navigation` ([layout.py:183](components/layout.py#L183)) | Renderiza **duas** navegações (desktop e mobile) e esconde uma por CSS, ambas com botões e popovers | Aceitável no Streamlit; documentar o custo e evitar crescer |
| `configure_page` ([layout.py:49](components/layout.py#L49)) | Injeta partículas e fonte externa em todas as telas | Partículas só no Início e no Login; fonte local (`components/assets`) |
| `sparkline_svg` / `meter_html` ([charts.py](components/charts.py)) | Leves e elegantes | Reaproveitar em Estoque (cobertura) e Financeiro (vencimentos) |
| `render_qr` ([qr_code.py](components/qr_code.py)) | Funcional e com ZIP, mas aparece no topo da tela operacional de Pedidos | Mover para Configurações → Mesas (tarefa de configuração, feita uma vez) |
| CSS ([theme.css](components/assets/theme.css)) | Camadas v2…v5.1 sobrepostas (ver 1.3, item 1) | Consolidar em: tokens → base → componentes → telas → responsivo, sem "versões" |

---

## 3. Plano de Ação Priorizado

Os itens estão ordenados pelo impacto visual e funcional percebido pelo usuário final, ponderado pelo esforço.

### P0 — Corrigir já (atrito ou erro visível na operação)

| # | Ação | Onde | Por que | Esforço |
|---|---|---|---|---|
| 1 | **Cancelamento de pedido na interface**, com motivo obrigatório e confirmação (o serviço `cancel_order` já existe) | Cozinha (cartão), Comandas e Pedidos | Hoje não há como corrigir um pedido lançado errado | M |
| 2 | **Corrigir a cor das setas de tendência** (queda aparece verde) | [dashboard.py:191](pages/dashboard.py#L191) | Informação enganosa num painel gerencial | P |
| 3 | **Unificar a nomenclatura "Recebido" × "Vendido"** nos cartões e gráficos de Início, Visão geral, Relatórios e Financeiro, com tooltip da base de cálculo | dashboard, reports, finance | Dois "faturamentos" diferentes minam a confiança | P |
| 4 | **Confirmação e toast** em "Marcar pago", "Recebido", "Remover ingrediente" e "Bloquear usuário" | finance, inventory, users | Ações sem volta e sem aviso | P |
| 5 | **Desfazer por 10 s** no avanço de status da cozinha | kitchen + serviço | Toque acidental no tablet é comum | M |
| 6 | **Partículas e animações de fundo só no Início e no Login** | [layout.py:53](components/layout.py#L53), theme.css | Desempenho e bateria do tablet da cozinha | P |

### P1 — Alto impacto (velocidade do dia a dia e percepção de qualidade)

| # | Ação | Onde | Esforço |
|---|---|---|---|
| 7 | **Reorganizar Pedidos:** catálogo primeiro; métricas viram um selo compacto no cabeçalho; QR e impressão num menu "⋯"; tirar o toast por clique | orders, app.py | M |
| 8 | **Catálogo denso com rolagem** (cartões menores, sem paginação), selo de estoque ("últimas 3", "esgotado") e botão desabilitado sem saldo | orders, theme.css | M |
| 9 | **Adicionais direto no cartão do produto** (popover "＋ com…") | orders | M |
| 10 | **Comandas centradas no mapa:** clicar na mesa abre um diálogo com a conta e o pagamento; lista compacta em tabela; "Trocar mesa" no menu "⋯" | commands | G |
| 11 | **Componente único de indicador** (`metric_card` com variantes e `stat_strip`); remover CSS inline duplicado e o `prominent` generalizado | layout, cash, commands, inventory, dashboard | M |
| 12 | **Estoque com aba "Catálogo"** editável (`st.data_editor`), coluna de margem, e botão "Registrar compra" em cada recomendação; juntar "Ações recomendadas" com "Sugestão de compra" | inventory | M |
| 13 | **Cozinha: contagem "all-day"** por item e toggles agrupados em "⚙ Preferências" (ocultos no Modo TV) | kitchen | P |
| 14 | **Financeiro em tabela** com filtros, totais, edição e exclusão; "Pagar" com data e forma | finance | M |
| 15 | **Consolidar o CSS** (tokens → base → componentes → telas), eliminando as camadas v2…v5.1 e os `!important` conflitantes | theme.css, theme-dark.css | G |
| 16 | **Ícones de um só sistema** (Material Symbols no Streamlit e SVG no HTML), substituindo os emojis | todas | P |

### P2 — Diferenciais de mercado (fator "Uau")

| # | Ação | Onde | Esforço |
|---|---|---|---|
| 17 | **QR Code Pix com o valor da conta** (BR Code estático, sem integração bancária) | commands | M |
| 18 | **Painel de retirada para o cliente** (TV: "Pedido #128 pronto ✔", com som) | kitchen (nova visão) | M |
| 19 | **Calculadora de gaveta por cédulas e moedas** no fechamento | cash | P |
| 20 | **Sugestão de venda adicional e "repetir pedido"** com base no histórico do cliente e em coocorrência de itens | orders + serviço | M |
| 21 | **Pulso do dia e meta diária** no Início (hoje × mesmo horário em dias equivalentes) | dashboard | M |
| 22 | **Visão geral como painel do dono** (gráficos semana × semana, CMV com faixa-meta, previsão do mês) | dashboard | M |
| 23 | **Mapa de calor hora × dia** e resumo em linguagem natural nos Relatórios | reports | M |
| 24 | **Contas recorrentes e calendário de vencimentos** | finance + serviço | M |
| 25 | **Lista de compras para o fornecedor** (WhatsApp/PDF) a partir das recomendações | inventory | P |

### P3 — Refinamentos

| # | Ação | Onde | Esforço |
|---|---|---|---|
| 26 | Configurações em abas, saúde do banco como selos, auditoria com filtros | settings | M |
| 27 | Usuários em tabela com ações "⋯", último acesso, matriz de permissões e senha temporária gerada | users | M |
| 28 | "Dispensar" persistente na Central de Inteligência e navegação com contexto (abrir já filtrado) | intelligence | P |
| 29 | Favoritos de produto salvos por usuário no banco | orders | P |
| 30 | Operador do caixa preenchido com o usuário logado; estorno do último movimento | cash | P |
| 31 | Login: dica de senha, `Enter` para enviar (`st.form`) e mensagem amigável no primeiro administrador | app.py | P |
| 32 | Fonte Cormorant servida localmente (sem `@import` do Google Fonts) | layout, assets | P |
| 33 | Relatório e aba na URL (links compartilháveis); período fixo no topo dos Relatórios | reports, app.py | P |
| 34 | Remover o texto fixo "I7 Plus" da dica de impressão | orders | P |

### Sequência sugerida

1. **Primeiro bloco:** itens 1–6 e 13. São correções rápidas com ganho imediato na operação, cerca de 3–4 dias.
2. **Segundo bloco:** itens 7–9, 11 e 16, com Pedidos e o sistema visual unificado. Isso cria a base para o resto, cerca de 1 semana.
3. **Terceiro bloco:** itens 10, 12, 14 e 15, que reorganizam Comandas, Estoque, Financeiro e o CSS, cerca de 1,5–2 semanas.
4. **Diferenciais:** itens 17–25, escolhidos pelo que mais encanta o cliente. Pix na mesa, painel de retirada e calculadora de gaveta são os de maior efeito visível com menor esforço.
