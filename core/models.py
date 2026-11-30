"""
core/models.py — Funções CRUD organizadas para acesso ao banco de dados.
"""
import pandas as pd
import streamlit as st
from core.database import read_sql


# ─── Transações ───────────────────────────────────────────────────────────────

def get_receita_mes(conn, prefixo):
    """Retorna total de receitas do mês (prefixo = 'YYYY-MM'), sem transferências."""
    return conn.execute(
        "SELECT COALESCE(SUM(valor),0) FROM transacoes WHERE tipo='receita' AND COALESCE(is_transferencia,0)=0 AND data LIKE ?",
        (f"{prefixo}%",),
    ).fetchone()[0]


def get_despesa_mes(conn, prefixo):
    """Retorna total de despesas do mês, sem transferências."""
    return conn.execute(
        "SELECT COALESCE(SUM(valor),0) FROM transacoes WHERE tipo='despesa' AND COALESCE(is_transferencia,0)=0 AND data LIKE ?",
        (f"{prefixo}%",),
    ).fetchone()[0]


def get_transacoes_mes(conn, prefixo, busca=""):
    """Retorna DataFrame de transações do mês com join de categoria e conta."""
    busca_sql = f"%{busca}%" if busca else "%"

    # GROUP_CONCAT (SQLite) vs STRING_AGG (PostgreSQL)
    if getattr(conn, 'is_postgres', False):
        agg_fn = "STRING_AGG(tg.nome, ', ')"
    else:
        agg_fn = "GROUP_CONCAT(tg.nome, ', ')"

    sql = f"""
        SELECT t.id, t.tipo, t.descricao, t.valor, t.data, t.recorrente, t.observacao,
               t.categoria_id, t.conta_id, COALESCE(t.is_transferencia, 0) as is_transferencia,
               c.nome as cat, c.icone as ci, co.nome as conta,
               (SELECT {agg_fn} FROM tags tg JOIN transacao_tags tt ON tg.id = tt.tag_id WHERE tt.transacao_id = t.id) as tags_str
        FROM transacoes t
        LEFT JOIN categorias c ON t.categoria_id = c.id
        LEFT JOIN contas co ON t.conta_id = co.id
        WHERE t.data LIKE ? AND t.descricao LIKE ?
        ORDER BY t.data DESC, t.id DESC
        """

    return read_sql(
        sql,
        conn,
        params=(f"{prefixo}%", busca_sql),
    )


def add_transacao(conn, tipo, descricao, valor, data, categoria_id, conta_id, recorrente=0, observacao=""):
    """Insere uma nova transação."""
    conn.execute(
        "INSERT INTO transacoes (tipo, descricao, valor, data, categoria_id, conta_id, recorrente, observacao) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (tipo, descricao, valor, data, categoria_id, conta_id, recorrente, observacao),
    )
    conn.commit()


def update_transacao(conn, tx_id, descricao, valor, data, categoria_id, conta_id, observacao=""):
    """Atualiza uma transação existente."""
    conn.execute(
        "UPDATE transacoes SET descricao=?, valor=?, data=?, categoria_id=?, conta_id=?, observacao=? WHERE id=?",
        (descricao, valor, data, categoria_id, conta_id, observacao, tx_id),
    )
    conn.commit()


def delete_transacao(conn, tx_id):
    """Remove uma transação."""
    conn.execute("DELETE FROM transacoes WHERE id=?", (tx_id,))
    conn.commit()


# ─── Contas ───────────────────────────────────────────────────────────────────

def get_contas(conn):
    """Retorna DataFrame de todas as contas."""
    return read_sql("SELECT * FROM contas", conn)


def get_categorias(conn):
    """Retorna DataFrame de todas as categorias."""
    return read_sql("SELECT id, nome, icone, tipo FROM categorias", conn)


def get_categorias_despesa(conn):
    """Retorna categorias de despesa/ambos."""
    return read_sql(
        "SELECT id, nome, icone FROM categorias WHERE tipo IN ('despesa','ambos') ORDER BY nome",
        conn,
    )


# ─── Orçamento ────────────────────────────────────────────────────────────────

def get_orcamentos_mes(conn, mes, ano):
    """Retorna orçamentos do mês com info da categoria."""
    sql = ("SELECT o.id, o.categoria_id, o.valor_limite, c.nome, c.icone "
           "FROM orcamentos o JOIN categorias c ON o.categoria_id = c.id "
           "WHERE o.mes=? AND o.ano=? ORDER BY c.nome")
    return read_sql(sql, conn, params=(mes, ano))


# ─── Metas ────────────────────────────────────────────────────────────────────

def get_metas(conn):
    """Retorna DataFrame de todas as metas.

    Metas vinculadas a uma conta (conta_id) usam o saldo atual da conta como
    valor_atual, calculado na leitura (nada é gravado no banco).
    """
    sql = """
        SELECT m.id, m.nome, m.valor_meta, m.conta_id,
               CASE WHEN m.conta_id IS NULL THEN m.valor_atual ELSE
                   COALESCE(c.saldo_inicial, 0)
                   + COALESCE((SELECT SUM(valor) FROM transacoes WHERE conta_id = c.id AND tipo='receita'), 0)
                   - COALESCE((SELECT SUM(valor) FROM transacoes WHERE conta_id = c.id AND tipo='despesa'), 0)
               END AS valor_atual
        FROM metas m
        LEFT JOIN contas c ON c.id = m.conta_id
        ORDER BY m.id
    """
    return read_sql(sql, conn)


# ─── Consultas Agregadas de Alta Performance ─────────────────────────────────

@st.cache_data(ttl=60, show_spinner=False)
def get_agrupamento_diario_mes(_conn, prefixo):
    """Retorna saldo diário agregado do mês em 1 única consulta."""
    return _conn.execute(
        "SELECT substr(data, 9, 2) as dia, "
        "SUM(CASE WHEN tipo = 'receita' THEN valor ELSE 0 END) as rec, "
        "SUM(CASE WHEN tipo = 'despesa' THEN valor ELSE 0 END) as desp "
        "FROM transacoes WHERE data LIKE ? AND COALESCE(is_transferencia,0)=0 "
        "GROUP BY substr(data, 9, 2)",
        (f"{prefixo}%",)
    ).fetchall()


@st.cache_data(ttl=60, show_spinner=False)
def get_agrupamento_mensal_ano(_conn, ano):
    """Retorna o saldo mensal agregado do ano em 1 única consulta."""
    return _conn.execute(
        "SELECT substr(data, 6, 2) as mes, "
        "SUM(CASE WHEN tipo = 'receita' THEN valor ELSE 0 END) as rec, "
        "SUM(CASE WHEN tipo = 'despesa' THEN valor ELSE 0 END) as desp "
        "FROM transacoes WHERE data LIKE ? AND COALESCE(is_transferencia,0)=0 "
        "GROUP BY substr(data, 6, 2)",
        (f"{ano}-%",)
    ).fetchall()


def get_gastos_categorias_mes(conn, prefixo):
    """Retorna gastos agrupados por categoria no mês em 1 única consulta (sem transferências)."""
    rows = conn.execute(
        "SELECT categoria_id, SUM(valor) FROM transacoes "
        "WHERE tipo='despesa' AND COALESCE(is_transferencia,0)=0 AND data LIKE ? GROUP BY categoria_id",
        (f"{prefixo}%",)
    ).fetchall()
    return {row[0]: row[1] for row in rows}


def clear_cache_transacoes():
    """Limpa o cache das funções cacheadas relacionadas a transações."""
    get_agrupamento_diario_mes.clear()
    get_agrupamento_mensal_ano.clear()
    try:  # import tardio evita dependência circular com tabs.dashboard
        from tabs.dashboard import _carregar_dados
        _carregar_dados.clear()
    except Exception:
        pass
    try:
        from intelligence.ai import _snapshot
        _snapshot.clear()
    except Exception:
        pass
