from datetime import datetime
from pathlib import Path
import tempfile

from sqlalchemy import create_engine, delete, func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from models.entities import Audit, Base
from services.database_backup import EXPORT_EXCLUDED_TABLES, export_sqlite_backup
from services.postgres_backup import BackupError, dump_database

RESET_CONFIRMATION_PHRASE = "APAGAR TUDO"
# Tokens de sessão não fazem parte de um backup de dados.
_EXCLUDED_BACKUP_TABLES = set(EXPORT_EXCLUDED_TABLES)   # sessões e tentativas de login não saem no backup (M7)


def export_portable_backup(engine: Engine) -> bytes:
    """Copia todas as tabelas para um SQLite; não depende de pg_dump."""
    tables = [table for table in Base.metadata.sorted_tables if table.name not in _EXCLUDED_BACKUP_TABLES]
    with tempfile.TemporaryDirectory(prefix="cafeteria-portable-") as directory:
        destination = Path(directory) / "backup.sqlite3"
        target = create_engine(f"sqlite:///{destination}")
        try:
            Base.metadata.create_all(target, tables=tables)
            with engine.connect() as source, target.begin() as sink:
                for table in tables:
                    rows = [dict(row) for row in source.execute(select(table)).mappings()]
                    for start in range(0, len(rows), 1000):
                        sink.execute(table.insert(), rows[start:start + 1000])
        finally:
            target.dispose()
        return destination.read_bytes()


def build_backup_download(engine: Engine, database_url: str, now: datetime) -> tuple[bytes, str, str]:
    """Gera o backup completo do banco ativo: (conteúdo, nome do arquivo, tipo MIME)."""
    stamp = f"{now:%Y%m%d-%H%M%S}"
    if engine.url.drivername.startswith("sqlite"):
        return export_sqlite_backup(engine), f"cafeteria-backup-{stamp}.sqlite3", "application/vnd.sqlite3"
    try:
        return dump_database(database_url), f"cafeteria-backup-{stamp}.dump", "application/octet-stream"
    except BackupError as error:
        if "não encontrada" not in str(error):
            raise
    return (export_portable_backup(engine), f"cafeteria-backup-portatil-{stamp}.sqlite3",
            "application/vnd.sqlite3")

# O que a limpeza PRESERVA: acesso (usuários, perfis, permissões, sessões e histórico de login),
# configurações (PIN do gerente, quantidade de mesas), estações de preparo e o registro de backups.
_PRESERVED_TABLES = frozenset({
    "usuarios", "perfis", "permissoes", "perfil_permissoes", "sessoes_usuario", "auditoria_login",
    "configuracoes", "estacoes", "backup_execucoes",
})
# Todo o resto é apagado, filhos antes dos pais (ordem inversa das dependências do modelo).
# Antes a lista era manual e ficou sem adicionais, itens com adicionais e compras: com qualquer um
# deles preenchido, o PostgreSQL recusava a limpeza por chave estrangeira.
_RESET_TABLES = tuple(
    table for table in reversed(Base.metadata.sorted_tables) if table.name not in _PRESERVED_TABLES
)
_MODEL_BY_TABLE = {mapper.local_table.name: mapper.class_ for mapper in Base.registry.mappers}


def count_resettable_records(session: Session) -> dict[str, int]:
    return {
        table.name: session.scalar(select(func.count()).select_from(table)) or 0
        for table in _RESET_TABLES
    }


def clear_all_data(session: Session, responsible: str) -> dict[str, int]:
    """Apaga dados operacionais, catálogo e auditoria; preserva o que está em `_PRESERVED_TABLES`."""
    removed: dict[str, int] = {}
    try:
        for table in _RESET_TABLES:
            # delete pela classe (não pela tabela) para a sessão também esquecer os objetos apagados
            removed[table.name] = session.execute(delete(_MODEL_BY_TABLE[table.name])).rowcount or 0
        session.add(Audit(
            responsible=responsible,
            action="Limpeza total de dados",
            details=f"{sum(removed.values())} registros removidos",
        ))
        session.commit()
    except Exception:
        session.rollback()
        raise
    return removed
