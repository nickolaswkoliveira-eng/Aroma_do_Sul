"""Fecha o banco à API automática do Supabase (PostgREST), que o app não usa.

No Supabase, o schema `public` é exposto pela Data API, e os papéis `anon`/`authenticated` recebem permissões nas
tabelas novas. Sem RLS, quem tivesse a URL do projeto e a chave pública leria e alteraria tudo sem passar pelo app.

O que este SQL faz, de forma idempotente:
- liga RLS nas tabelas do `public` que pertencem ao papel conectado (sem políticas = ninguém de fora lê nada);
- revoga de `anon` e `authenticated` o acesso a tabelas, sequências e funções, inclusive nas que forem criadas depois.

O app não é afetado: ele conecta como dono das tabelas, e o dono ignora RLS (não usamos FORCE ROW LEVEL SECURITY).
Só liga RLS em tabelas do próprio papel conectado, justamente para nunca esconder dados do próprio app.
Em PostgreSQL fora do Supabase (sem os papéis anon/authenticated), só a parte de RLS é aplicada.
"""
from sqlalchemy import text
from sqlalchemy.engine import Connection

HARDEN_PUBLIC_SCHEMA_SQL = """
DO $harden$
DECLARE
    item record;
    api_role text;
BEGIN
    FOR item IN
        SELECT schemaname, tablename FROM pg_tables
        WHERE schemaname = 'public' AND NOT rowsecurity AND tableowner = current_user
    LOOP
        EXECUTE format('ALTER TABLE %I.%I ENABLE ROW LEVEL SECURITY', item.schemaname, item.tablename);
    END LOOP;
    FOREACH api_role IN ARRAY ARRAY['anon', 'authenticated'] LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = api_role) THEN
            EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA public FROM %I', api_role);
            EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM %I', api_role);
            EXECUTE format('REVOKE ALL ON ALL FUNCTIONS IN SCHEMA public FROM %I', api_role);
            EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM %I', api_role);
            EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON SEQUENCES FROM %I', api_role);
            EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON FUNCTIONS FROM %I', api_role);
        END IF;
    END LOOP;
END
$harden$;
"""

UNPROTECTED_TABLES_SQL = """
SELECT tablename FROM pg_tables
WHERE schemaname = 'public' AND NOT rowsecurity AND tableowner = current_user
"""


def harden_public_schema(connection: Connection) -> None:
    """Aplica o endurecimento (só PostgreSQL). Seguro para rodar várias vezes."""
    if connection.dialect.name != "postgresql":
        return
    connection.execute(text(HARDEN_PUBLIC_SCHEMA_SQL))


def unprotected_tables(connection: Connection) -> list[str]:
    """Tabelas do app ainda sem RLS (para o painel de saúde e para a checagem na inicialização)."""
    if connection.dialect.name != "postgresql":
        return []
    return list(connection.scalars(text(UNPROTECTED_TABLES_SQL)))
