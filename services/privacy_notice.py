"""Avisos de privacidade (LGPD, art. 9º) e canal de contato com o titular (art. 41).

O texto descreve só o que o app faz hoje. Se a coleta mudar (ex.: telefone para WhatsApp), atualize aqui junto.
"""
from sqlalchemy.orm import Session

from models.entities import AppSetting
from services.domain import audit

PRIVACY_CONTACT_SETTING = "privacidade_contato"
CONTACT_MAX_LENGTH = 160
DEFAULT_CONTACT = "a gerência da loja, pessoalmente no balcão"


def privacy_contact(session: Session) -> str:
    setting = session.get(AppSetting, PRIVACY_CONTACT_SETTING)
    return (setting.value.strip() if setting and setting.value else "") or ""


def set_privacy_contact(session: Session, contact: str, responsible: str) -> None:
    cleaned = " ".join(contact.split())
    if len(cleaned) > CONTACT_MAX_LENGTH:
        raise ValueError(f"O contato pode ter no máximo {CONTACT_MAX_LENGTH} caracteres.")
    setting = session.get(AppSetting, PRIVACY_CONTACT_SETTING)
    if setting is None:
        session.add(AppSetting(key=PRIVACY_CONTACT_SETTING, value=cleaned))
    else:
        setting.value = cleaned
    audit(session, "Canal de privacidade atualizado", cleaned or "(removido)", responsible)
    session.commit()


def customer_notice(store_name: str, contact: str) -> str:
    """Aviso curto para clientes: imprimir e deixar visível no balcão ou no cardápio."""
    channel = contact or DEFAULT_CONTACT
    return f"""# Aviso de privacidade — {store_name}

**Quais dados usamos:** o seu nome, se você quiser informar, para chamar você quando o pedido ficar pronto; e as \
observações do pedido (por exemplo, alergias), só para o preparo. Não pedimos CPF, e-mail, endereço nem telefone.

**Para quê:** preparar e entregar o seu pedido e manter os registros de venda exigidos por lei.

**Base legal (LGPD):** execução do pedido (art. 7º, V), cumprimento de obrigação legal (art. 7º, II) e, no caso \
de alergias, proteção da sua saúde (art. 11, II, "e").

**Compartilhamento:** não vendemos nem compartilhamos seus dados. Eles ficam guardados nos serviços de \
hospedagem e banco de dados que contratamos para operar o sistema.

**Por quanto tempo:** os registros de venda são mantidos pelo prazo fiscal (5 anos). O seu nome e as observações \
podem ser apagados a qualquer momento, a seu pedido, sem afetar esses registros.

**Seus direitos:** você pode confirmar se temos dados seus, acessá-los, corrigi-los, receber uma cópia ou pedir \
que sejam apagados. Fale com: **{channel}**.
"""


def staff_notice(store_name: str, contact: str) -> str:
    """Aviso para quem usa o sistema (funcionários), exibido na tela de login."""
    channel = contact or DEFAULT_CONTACT
    return f"""**Como o {store_name} trata os dados de quem usa este sistema**

- **O que é registrado:** usuário, nome, perfil de acesso, data e hora de entrada, o navegador usado e as ações \
feitas no sistema (pedidos, caixa, descontos, cancelamentos).
- **Para quê:** segurança do acesso, conferência do caixa e apuração de erros ou incidentes.
- **Base legal (LGPD):** legítimo interesse e exercício regular de direitos (art. 7º, IX e VI).
- **Senha:** guardada só em formato cifrado (hash); ninguém da loja consegue lê-la.
- **Dados de clientes:** use apenas para o atendimento. Não anote nem compartilhe fora do sistema.
- **Dúvidas ou pedidos sobre os seus dados:** {channel}.
"""
