# Privacidade e proteção de dados — Café Aroma do Sul

Documento interno da loja para cumprir a LGPD (Lei 13.709/2018) no uso do sistema de gestão.
Mantenha-o atualizado sempre que o sistema passar a coletar um dado novo.

> Este texto é um ponto de partida técnico. Não substitui orientação jurídica.

## 1. Canal do titular

O canal de contato para assuntos de dados pessoais fica em **Configurações → Privacidade (LGPD)**. Ele aparece em dois avisos:
- no aviso de privacidade da tela de login;
- no aviso para clientes, que deve ficar impresso e visível no balcão ou no cardápio. O texto é baixado na mesma tela.

Agentes de pequeno porte podem dispensar a nomeação de um encarregado (Res. CD/ANPD 2/2022, art. 11). Mesmo assim, o canal precisa existir e alguém precisa responder por ele.

## 2. Registro das operações de tratamento (art. 37, forma simplificada)

| Dado | De quem | Para quê | Base legal | Quem acessa | Por quanto tempo |
|---|---|---|---|---|---|
| Nome no pedido (opcional) | Cliente | Chamar o cliente e entregar o pedido | Execução do contrato (art. 7º, V) | Atendimento, cozinha, caixa e gerência | Anonimizado automaticamente após 24 meses sem pedido, ou antes, a pedido |
| Observações do pedido e dos itens (podem ter alergias) | Cliente | Preparo seguro | Proteção da saúde (art. 11, II, "e") | Atendimento e cozinha | Idem; apagadas junto com a anonimização |
| Pedidos, comandas, pagamentos, caixa e contas | Cliente e loja | Registros contábeis e fiscais | Obrigação legal (art. 7º, II) | Caixa e gerência | 5 anos (confirmar com o contador) |
| Usuário, nome, perfil e senha (hash) | Funcionário | Controle de acesso | Legítimo interesse (art. 7º, IX) | Administrador | Enquanto houver vínculo; depois, bloquear |
| Sessões, navegador e tentativas de login | Funcionário | Segurança do acesso | Legítimo interesse (art. 7º, IX) | Sistema | Sessões: apagadas 90 dias após encerradas; tentativas de login: 180 dias. Não entram nos backups baixados |
| Auditoria de ações e operador do caixa | Funcionário | Conferência de valores e apuração de incidentes | Exercício regular de direitos (art. 7º, VI) | Administrador e gerente | Mesmo prazo dos registros financeiros |

O sistema **não coleta** CPF, e-mail, endereço nem telefone de clientes. O campo de telefone está desligado até que haja uma finalidade definida.

**Operadores (quem guarda os dados para a loja):** o provedor do banco de dados (Supabase) e o de hospedagem do aplicativo (Streamlit Community Cloud).

Os prazos de retenção são aplicados sozinhos, uma vez por dia, e aparecem em **Configurações → Privacidade (LGPD) → Retenção automática de dados**. Para mudá-los, use as variáveis `RETENCAO_SESSOES_DIAS`, `RETENCAO_LOGIN_DIAS`, `RETENCAO_CLIENTES_MESES` e `AUTH_IDLE_TIMEOUT_HOURS`.

## 3. Como atender um pedido do titular (cliente)

Tudo é feito em **Mais → Clientes** (Administrador ou Gerente):

1. **Confirme a identidade** de quem pede. Por exemplo, a pessoa está no balcão e cita pedidos recentes.
2. **Busque pelo nome.** Se a mesma pessoa aparecer em mais de um cadastro, use **Unificar cadastros repetidos** antes de prosseguir.
3. Conforme o pedido:
   - **Ver ou receber uma cópia:** "Exportar dados" gera um CSV com o cadastro e o histórico de pedidos.
   - **Corrigir:** "Corrigir nome".
   - **Apagar:** "Anonimizar". O nome vira "Cliente anonimizado #N", e o telefone e as observações são apagados. Pedidos e valores continuam, porque são obrigação fiscal.
4. Responda ao titular em até **15 dias** (art. 19, II). Avise que cópias de backup antigas expiram pelo prazo de retenção dos backups.

Cada ação fica na auditoria (Configurações → Auditoria recente) com o número do cadastro, sem o nome.

## 4. Regras para quem usa o sistema

- Use os dados de clientes só para o atendimento. Não copie para cadernos, planilhas ou conversas pessoais.
- Em observações, escreva só o necessário para o preparo (ex.: "sem amendoim — alergia"), sem diagnósticos.
- Não compartilhe sua senha. Saia do sistema ao terminar o turno em aparelho compartilhado. Mesmo sem sair, a sessão é encerrada após 12 horas sem uso.
- Senha criada ou redefinida pelo administrador é temporária: no primeiro acesso, o sistema pede uma senha pessoal. Para trocar depois, use o menu do perfil → "Trocar minha senha".
- Ao fim do vínculo de um funcionário, o administrador usa **Usuários → Registrar desligamento**. O acesso é bloqueado na hora, e o cadastro e o histórico ficam para conferência.
- Backups baixados do sistema contêm todos os dados: guarde em local protegido e apague quando não precisar mais.

## 5. Incidente de segurança (art. 48)

Exemplos: vazamento do banco, aparelho perdido com sessão aberta, acesso indevido.

1. **Contenha:** bloqueie usuários envolvidos (Usuários → Bloquear, que derruba as sessões), troque senhas e, se for o banco, troque a senha do banco no provedor.
2. **Registre:** o que aconteceu, quando, quais dados e quantas pessoas. Em **Configurações → Auditoria recente**, filtre por responsável e período e baixe o CSV do trecho investigado. Use o modelo abaixo.
3. **Comunique** à ANPD e aos titulares afetados em até **3 dias úteis** quando houver risco ou dano relevante (Res. CD/ANPD 15/2024).
4. **Responsável pela comunicação:** a gerência da loja.

### Modelo de registro de incidente

Guarde um registro por incidente, mesmo quando não houver comunicação à ANPD (Res. CD/ANPD 15/2024, art. 10). O prazo de guarda é de 5 anos.

| Campo | Preencher |
|---|---|
| Data e hora em que foi percebido | |
| Como foi percebido | |
| O que aconteceu | |
| Dados envolvidos (clientes, funcionários, quais campos) | |
| Quantas pessoas, aproximadamente | |
| Medidas de contenção tomadas e quando | |
| Houve risco ou dano relevante? Por quê? | |
| Comunicado à ANPD e aos titulares? Data e meio | |
| Responsável pelo registro | |

## 6. Pedido de acesso de funcionário

Quando um funcionário pedir os registros sobre ele, use **Configurações → Auditoria recente**:
1. Filtre pelo nome dele em "Responsável" e escolha o período.
2. Baixe o CSV.

O cadastro dele aparece em Usuários. Responda em até 15 dias.
