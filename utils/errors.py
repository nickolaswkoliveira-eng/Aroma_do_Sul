"""Mensagens de erro seguras para a tela (LGPD/AppSec, achados L2–L4).

Regra: `ValueError` carrega mensagens escritas para o usuário (validação de negócio) e pode aparecer.
Qualquer outro erro (banco, disco, rede, biblioteca) pode conter host, usuário do banco, caminhos, SQL ou dados
de clientes: vai só para o log do servidor, e a tela mostra um código para localizar o registro.
"""
import logging
import secrets

_logger = logging.getLogger("aroma.errors")


def failure_reference(action: str, error: BaseException) -> str:
    """Registra o erro técnico no log e devolve o código de referência (8 caracteres)."""
    reference = secrets.token_hex(4).upper()
    _logger.error("%s [ref %s]: %s: %s", action, reference, type(error).__name__, error, exc_info=error)
    return reference


def safe_error_message(action: str, error: BaseException) -> str:
    """Texto para st.error: a mensagem de validação, ou "<ação>. Código de referência: XXXX"."""
    if type(error) is ValueError:                  # subclasses (ex.: erros de bibliotecas) podem vazar detalhes
        return str(error)
    reference = failure_reference(action, error)
    return f"{action}. Código de referência para o suporte: {reference} (detalhes no log do servidor)."
