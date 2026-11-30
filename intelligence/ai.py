"""
intelligence/ai.py — Módulo central de Inteligência Artificial (Google Gemini).

Concentra em um só lugar:
  • Cliente Gemini (cacheado) + leitura da chave (secrets.toml ou sessão)
  • Geração com retry/backoff e mensagens de erro amigáveis
  • Streaming para o chat
  • Snapshot financeiro completo (contexto enviado à IA)
  • Cache persistente de análises no banco (tabela ia_cache)
  • Histórico persistente do chat (tabela ia_chat)
  • Categorização de transações em lote via IA (JSON estruturado)
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import time

import streamlit as st

from core.utils import MESES_PT, fmt, get_gemini_api_key, get_pref, get_taxas_bcb

MODELO = "gemini-2.5-flash"

PERSONA = (
    "Você é o assistente financeiro pessoal do usuário dentro do app 'Financeiro'. "
    "Atue como um planejador financeiro CFP brasileiro sênior: direto, didático e prático. "
    "Regras:\n"
    "- Responda SEMPRE em português do Brasil, usando valores em R$ (formato 1.234,56).\n"
    "- Baseie-se nos DADOS FINANCEIROS fornecidos. Nunca invente números; se faltar informação, diga o que falta.\n"
    "- Seja objetivo: use títulos curtos, listas e no máximo ~350 palavras, salvo se o usuário pedir mais detalhes.\n"
    "- Quando sugerir economia ou investimento, estime valores em R$ e prazos.\n"
    "- Considere produtos do mercado brasileiro (Tesouro Direto, CDB, LCI/LCA, fundos, FIIs) e a tributação brasileira.\n"
    "- 'Receitas/Despesas do mês' já excluem transferências entre contas e resgates da reserva.\n"
    "- Termine recomendações de investimento lembrando, em uma linha, que é uma orientação educativa."
)


# ══════════════════════════════════════════════════════════════════════════════
# CLIENTE E CHAVE
# ══════════════════════════════════════════════════════════════════════════════
def ia_disponivel() -> bool:
    return bool(get_gemini_api_key())


@st.cache_resource(show_spinner=False)
def _client(api_key: str, api_version: str = "v1beta"):
    from google import genai
    from google.genai import types
    return genai.Client(api_key=api_key, http_options=types.HttpOptions(api_version=api_version))


def _get_client():
    key = get_gemini_api_key()
    if not key:
        raise RuntimeError("SEM_CHAVE")
    return _client(key, "v1beta")


def render_config_chave(key: str = "ia_key_input") -> bool:
    """Mostra o campo de chave quando ela não está configurada. Retorna True se há chave."""
    if ia_disponivel():
        return True
    st.html("""
    <div class="glass-card" style="border-left:3px solid var(--amber);">
      <div style="font-weight:700;margin-bottom:.3rem;">🔑 Configure sua chave do Google Gemini</div>
      <div style="font-size:.8rem;color:var(--text2);line-height:1.5;">
        Gere uma chave gratuita em <b>aistudio.google.com/apikey</b> e salve no arquivo
        <code>.streamlit/secrets.toml</code> para carregar automaticamente:<br>
        <code>[gemini]</code><br><code>api_key = "SUA_CHAVE"</code><br>
        Ou cole abaixo para usar apenas nesta sessão.
      </div>
    </div>""")
    chave = st.text_input("Chave da API Gemini", type="password", key=key, placeholder="AIza...")
    if chave:
        st.session_state["gemini_api_key_shared"] = chave.strip()
        st.rerun()
    return False


def erro_amigavel(e: Exception) -> str:
    msg = str(e)
    m = msg.upper()
    if "SEM_CHAVE" in m:
        return "Chave da API Gemini não configurada."
    if "API_KEY_INVALID" in m or "API KEY NOT VALID" in m or "PERMISSION_DENIED" in m or " 401" in m or " 403" in m:
        return "Chave da API Gemini inválida ou sem permissão. Gere uma nova em aistudio.google.com/apikey."
    if "RESOURCE_EXHAUSTED" in m or "429" in m or "QUOTA" in m:
        return "Limite de uso da API Gemini atingido. Aguarde alguns minutos e tente novamente."
    if "UNAVAILABLE" in m or "503" in m or "OVERLOADED" in m or "DEADLINE" in m or "TIMEOUT" in m:
        return "O serviço do Gemini está instável no momento. Tente novamente em instantes."
    if "SAFETY" in m or "BLOCKED" in m:
        return "A resposta foi bloqueada pelos filtros de segurança do Gemini. Reformule a pergunta."
    return f"Falha ao consultar a IA: {msg[:300]}"


def _retentavel(e: Exception) -> bool:
    m = str(e).upper()
    return any(x in m for x in ("UNAVAILABLE", "503", "429", "RESOURCE_EXHAUSTED", "OVERLOADED", "DEADLINE", "500", "INTERNAL"))


def _config(system: str | None, temperature: float, json_mode: bool = False, sem_raciocinio: bool = False):
    from google.genai import types
    return types.GenerateContentConfig(
        temperature=temperature,
        system_instruction=system or None,
        response_mime_type="application/json" if json_mode else None,
        thinking_config=types.ThinkingConfig(thinking_budget=0) if sem_raciocinio else None,
    )


def _texto_resposta(resp) -> str:
    texto = (getattr(resp, "text", None) or "").strip()
    candidates = getattr(resp, "candidates", None) or []
    motivo = str(getattr(candidates[0], "finish_reason", "") or "") if candidates else ""
    if "MAX_TOKENS" in motivo:
        texto += "\n\n> ⚠️ *Resposta interrompida pelo limite de tamanho. Peça para continuar.*"
    if not texto:
        raise RuntimeError("BLOCKED: resposta vazia")
    return texto


def gerar(prompt, system: str | None = PERSONA, temperature: float = 0.4,
          json_mode: bool = False, sem_raciocinio: bool = False, tentativas: int = 3) -> str:
    """Gera uma resposta completa com retry exponencial."""
    client = _get_client()
    for i in range(tentativas):
        try:
            resp = client.models.generate_content(
                model=MODELO, contents=prompt,
                config=_config(system, temperature, json_mode, sem_raciocinio),
            )
            return _texto_resposta(resp)
        except Exception as e:  # noqa: BLE001
            if not _retentavel(e) or i == tentativas - 1:
                raise
            time.sleep(1.5 * (2 ** i))
    raise RuntimeError("Falha ao consultar a IA.")


def gerar_stream(historico: list[dict], system: str | None = PERSONA, temperature: float = 0.5):
    """Gera resposta em streaming para o chat. historico = [{'role': 'user'|'assistant', 'content': str}]"""
    from google.genai import types
    client = _get_client()
    contents = [
        types.Content(role="model" if m["role"] == "assistant" else "user", parts=[types.Part(text=m["content"])])
        for m in historico
    ]
    for i in range(3):
        try:
            stream = client.models.generate_content_stream(
                model=MODELO, contents=contents, config=_config(system, temperature),
            )
            recebeu = False
            for chunk in stream:
                txt = getattr(chunk, "text", None)
                if txt:
                    recebeu = True
                    yield txt
                candidates = getattr(chunk, "candidates", None) or []
                if candidates and "MAX_TOKENS" in str(getattr(candidates[0], "finish_reason", "") or ""):
                    yield "\n\n> ⚠️ *Resposta interrompida pelo limite de tamanho. Peça para continuar.*"
            if not recebeu:
                raise RuntimeError("BLOCKED: resposta vazia")
            return
        except Exception as e:  # noqa: BLE001
            if not _retentavel(e) or i == 2:
                raise
            time.sleep(1.5 * (2 ** i))
    raise RuntimeError("Falha ao consultar a IA.")


# ══════════════════════════════════════════════════════════════════════════════
# TABELAS DE APOIO (criadas sob demanda, uma vez por sessão)
# ══════════════════════════════════════════════════════════════════════════════
def _garantir_tabelas(conn):
    if st.session_state.get("_ia_tabelas_ok"):
        return
    pk = "SERIAL PRIMARY KEY" if getattr(conn, "is_postgres", False) else "INTEGER PRIMARY KEY AUTOINCREMENT"
    conn.execute(f"CREATE TABLE IF NOT EXISTS ia_chat (id {pk}, role TEXT NOT NULL, content TEXT NOT NULL, criado_em TEXT)")
    conn.execute("CREATE TABLE IF NOT EXISTS ia_cache (chave TEXT PRIMARY KEY, conteudo TEXT NOT NULL, assinatura TEXT, criado_em TEXT)")
    if getattr(conn, "is_postgres", False):
        # Supabase expõe tabelas públicas via API: RLS sem políticas bloqueia acesso externo
        # (a conexão direta do app, como dona das tabelas, continua com acesso normal).
        for tabela in ("ia_chat", "ia_cache"):
            try:
                conn.execute(f"ALTER TABLE {tabela} ENABLE ROW LEVEL SECURITY")
            except Exception:  # noqa: BLE001
                pass
    conn.commit()
    st.session_state["_ia_tabelas_ok"] = True


def cache_ler(conn, chave: str):
    _garantir_tabelas(conn)
    row = conn.execute("SELECT conteudo, assinatura, criado_em FROM ia_cache WHERE chave=?", (chave,)).fetchone()
    return {"conteudo": row[0], "assinatura": row[1], "criado_em": row[2]} if row else None


def cache_salvar(conn, chave: str, conteudo: str, assinatura: str = ""):
    _garantir_tabelas(conn)
    agora = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    conn.execute("DELETE FROM ia_cache WHERE chave=?", (chave,))
    conn.execute("INSERT INTO ia_cache (chave, conteudo, assinatura, criado_em) VALUES (?,?,?,?)",
                 (chave, conteudo, assinatura, agora))
    conn.commit()


def chat_carregar(conn, limite: int = 60) -> list[dict]:
    _garantir_tabelas(conn)
    rows = conn.execute("SELECT role, content FROM ia_chat ORDER BY id DESC LIMIT ?", (limite,)).fetchall()
    return [{"role": r[0], "content": r[1]} for r in reversed(rows)]


def chat_salvar(conn, role: str, content: str):
    _garantir_tabelas(conn)
    conn.execute("INSERT INTO ia_chat (role, content, criado_em) VALUES (?,?,?)",
                 (role, content, dt.datetime.now().strftime("%Y-%m-%d %H:%M")))
    conn.commit()


def chat_limpar(conn):
    _garantir_tabelas(conn)
    conn.execute("DELETE FROM ia_chat")
    conn.commit()


# ══════════════════════════════════════════════════════════════════════════════
# SNAPSHOT FINANCEIRO (contexto enviado à IA)
# ══════════════════════════════════════════════════════════════════════════════
@st.cache_data(ttl=120, show_spinner=False)
def _snapshot(_conn, ano: int, mes: int, hoje_iso: str, taxa_simples: float, saldo_reserva: float, score: int) -> dict:
    q = lambda sql, p=(): [tuple(r) for r in _conn.execute(sql, p).fetchall()]
    prefixo = f"{ano}-{mes:02d}"
    f = lambda v: float(v or 0)

    contas = [
        (r[0], r[1] or "", f(r[2]))
        for r in q(
            "SELECT c.nome, c.tipo, COALESCE(c.saldo_inicial,0) + COALESCE(SUM(CASE WHEN t.tipo='receita' THEN t.valor "
            "WHEN t.tipo='despesa' THEN -t.valor ELSE 0 END),0) "
            "FROM contas c LEFT JOIN transacoes t ON t.conta_id=c.id AND t.data <= ? "
            "GROUP BY c.id, c.nome, c.tipo, c.saldo_inicial ORDER BY c.nome",
            (hoje_iso,),
        )
    ]

    p_ini, _, _ = get_pref(mes - 5, ano)
    mensal = {
        r[0]: (f(r[1]), f(r[2]))
        for r in q(
            "SELECT substr(data,1,7), SUM(CASE WHEN tipo='receita' THEN valor ELSE 0 END), "
            "SUM(CASE WHEN tipo='despesa' THEN valor ELSE 0 END) FROM transacoes "
            "WHERE COALESCE(is_transferencia,0)=0 AND data >= ? AND data <= ? GROUP BY substr(data,1,7)",
            (f"{p_ini}-01", f"{prefixo}-31"),
        )
    }
    historico = []
    for i in range(5, -1, -1):
        p, m, a = get_pref(mes - i, ano)
        r, d = mensal.get(p, (0.0, 0.0))
        historico.append((f"{MESES_PT[m][:3]}/{a}", r, d))

    categorias = [
        (r[0] or "Sem categoria", f(r[1]), (f(r[2]) if r[2] is not None else None))
        for r in q(
            "SELECT c.nome, SUM(t.valor), MAX(o.valor_limite) FROM transacoes t "
            "LEFT JOIN categorias c ON t.categoria_id=c.id "
            "LEFT JOIN orcamentos o ON o.categoria_id=t.categoria_id AND o.mes=? AND o.ano=? "
            "WHERE t.tipo='despesa' AND COALESCE(t.is_transferencia,0)=0 AND t.data LIKE ? "
            "GROUP BY c.nome ORDER BY 2 DESC",
            (mes, ano, f"{prefixo}%"),
        )
    ]

    maiores = [
        (str(r[0]), f(r[1]), str(r[2]), r[3] or "")
        for r in q(
            "SELECT t.descricao, t.valor, t.data, c.nome FROM transacoes t LEFT JOIN categorias c ON t.categoria_id=c.id "
            "WHERE t.tipo='despesa' AND COALESCE(t.is_transferencia,0)=0 AND t.data LIKE ? ORDER BY t.valor DESC LIMIT 12",
            (f"{prefixo}%",),
        )
    ]
    receitas = [
        (str(r[0]), f(r[1]))
        for r in q(
            "SELECT descricao, SUM(valor) FROM transacoes WHERE tipo='receita' AND COALESCE(is_transferencia,0)=0 "
            "AND data LIKE ? GROUP BY descricao ORDER BY 2 DESC LIMIT 8",
            (f"{prefixo}%",),
        )
    ]

    fixas, vistos = [], set()
    for desc, valor, data in q(
        "SELECT descricao, valor, data FROM transacoes WHERE recorrente=1 AND tipo='despesa' ORDER BY data DESC"
    ):
        if desc not in vistos:
            vistos.add(desc)
            fixas.append((str(desc), f(valor), str(data)[8:10]))

    metas = [(str(r[0]), f(r[1]), f(r[2])) for r in q("SELECT nome, valor_meta, valor_atual FROM metas")]

    return {
        "contas": contas, "historico": historico, "categorias": categorias, "maiores": maiores,
        "receitas": receitas, "fixas": fixas, "metas": metas,
    }


def contexto_financeiro(conn, ctx: dict) -> str:
    """Monta um resumo textual completo e compacto da situação financeira do usuário."""
    ano, mes = ctx["ano_sel"], ctx["mes_sel"]
    hoje = ctx["hoje"]
    taxa = float(ctx.get("taxa_simples", 0) or 0)
    reserva = float(ctx.get("saldo_reserva", 0) or 0)
    S = _snapshot(conn, ano, mes, hoje.isoformat(), taxa, reserva, int(ctx.get("score", 0) or 0))
    rec, desp = float(ctx["rec_mes"]), float(ctx["desp_mes"])
    imp, bal = float(ctx["simples_mes"]), float(ctx["balanco_mes"])
    bcb = get_taxas_bcb()

    desp_media = sum(d for _, _, d in S["historico"][:-1]) / max(1, sum(1 for _, r, d in S["historico"][:-1] if r or d))
    patrimonio = sum(s for _, _, s in S["contas"])
    L = []
    L.append(f"DATA DE HOJE: {hoje.strftime('%d/%m/%Y')} | MÊS ANALISADO: {MESES_PT[mes]}/{ano}"
             + (" (mês em andamento)" if (hoje.year, hoje.month) == (ano, mes) else ""))
    L.append("\n## Resumo do mês")
    L.append(f"- Receitas: {fmt(rec)} | Despesas: {fmt(desp)} | Imposto ({taxa*100:.1f}%): {fmt(imp)}")
    L.append(f"- Resultado líquido: {fmt(bal)} | Taxa de poupança: {(bal / rec * 100) if rec else 0:.1f}%")
    L.append(f"- Score de saúde financeira do app: {ctx.get('score', '-')}/100 ({ctx.get('score_label', '')})")

    L.append("\n## Patrimônio e contas (saldo até hoje)")
    L.append(f"- Patrimônio total: {fmt(patrimonio)} | Reserva de emergência: {fmt(reserva)}"
             + (f" (cobre {reserva / desp_media:.1f} meses de despesa média)" if desp_media > 0 else ""))
    for nome, tipo, saldo in S["contas"]:
        L.append(f"- {nome} [{tipo}]: {fmt(saldo)}")

    L.append("\n## Histórico (últimos 6 meses): receitas / despesas / resultado")
    for lab, r, d in S["historico"]:
        L.append(f"- {lab}: {fmt(r)} / {fmt(d)} / {fmt(r - d - r * taxa)}")

    if S["receitas"]:
        L.append("\n## Fontes de receita do mês")
        L += [f"- {d}: {fmt(v)}" for d, v in S["receitas"]]

    if S["categorias"]:
        L.append("\n## Despesas por categoria no mês (gasto | orçamento)")
        for nome, v, lim in S["categorias"]:
            orc = f" | orçamento {fmt(lim)} ({v / lim * 100:.0f}% usado)" if lim else ""
            L.append(f"- {nome}: {fmt(v)} ({(v / desp * 100) if desp else 0:.0f}% das despesas){orc}")

    if S["maiores"]:
        L.append("\n## Maiores despesas do mês")
        L += [f"- {d[8:10]}/{d[5:7]} {desc} ({cat}): {fmt(v)}" for desc, v, d, cat in S["maiores"]]

    if S["fixas"]:
        L.append(f"\n## Contas fixas recorrentes (total {fmt(sum(v for _, v, _ in S['fixas']))}/mês)")
        L += [f"- {desc}: {fmt(v)} (dia {dia})" for desc, v, dia in S["fixas"][:20]]

    L.append("\n## Metas")
    if S["metas"]:
        L += [f"- {n}: {fmt(a)} de {fmt(alvo)} ({(a / alvo * 100) if alvo else 0:.0f}%)" for n, alvo, a in S["metas"]]
    else:
        L.append("- Nenhuma meta cadastrada")

    L.append(f"\n## Cenário econômico (Banco Central)\n- Selic {bcb['selic']:.2f}% a.a. | CDI {bcb['cdi']:.2f}% a.a. | IPCA 12m {bcb['ipca']:.2f}%")
    return "\n".join(L)


def assinatura(texto: str) -> str:
    return hashlib.sha1(texto.encode("utf-8")).hexdigest()[:12]


def system_com_contexto(conn, ctx) -> str:
    return f"{PERSONA}\n\n=== DADOS FINANCEIROS DO USUÁRIO ===\n{contexto_financeiro(conn, ctx)}"


# ══════════════════════════════════════════════════════════════════════════════
# COMPONENTE: análise cacheada (não some ao clicar e não paga duas vezes)
# ══════════════════════════════════════════════════════════════════════════════
def render_analise(conn, ctx, chave: str, titulo: str, rotulo_botao: str, instrucao: str, auto: bool = False):
    """
    Renderiza uma análise de IA persistida no banco.
    - chave: identificador único (ex.: 'custos:2026-11')
    - instrucao: tarefa para a IA (o contexto financeiro é anexado automaticamente)
    - auto: gera automaticamente se ainda não houver cache
    """
    if not render_config_chave(key=f"key_{chave}"):
        return
    contexto = contexto_financeiro(conn, ctx)
    sig = assinatura(contexto + instrucao)
    salvo = cache_ler(conn, chave)

    c1, c2 = st.columns([3, 1.2], vertical_alignment="center")
    gerar_agora = False
    with c2:
        if salvo:
            gerar_agora = st.button("🔄 Refazer", key=f"btn_re_{chave}", width="stretch")
        else:
            gerar_agora = st.button(rotulo_botao, key=f"btn_{chave}", type="primary", width="stretch")
    with c1:
        if salvo:
            desatualizado = salvo["assinatura"] != sig
            st.caption(f"Gerado em {salvo['criado_em']}"
                       + (" · ⚠️ seus dados mudaram desde então — clique em Refazer" if desatualizado else " · ✅ atualizado"))

    if (gerar_agora or (auto and not salvo)):
        with st.spinner("A IA está analisando seus dados..."):
            try:
                texto = gerar(f"{instrucao}\n\n=== DADOS FINANCEIROS ===\n{contexto}")
                cache_salvar(conn, chave, texto, sig)
                salvo = {"conteudo": texto, "assinatura": sig, "criado_em": dt.datetime.now().strftime("%Y-%m-%d %H:%M")}
            except Exception as e:  # noqa: BLE001
                st.error(erro_amigavel(e))

    if salvo:
        with st.container(border=True):
            st.markdown(f"#### {titulo}")
            st.markdown(salvo["conteudo"])


# ══════════════════════════════════════════════════════════════════════════════
# CATEGORIZAÇÃO EM LOTE
# ══════════════════════════════════════════════════════════════════════════════
def categorizar_lote_ia(itens: list[tuple[str, str]], categorias: list[tuple[int, str, str]]) -> dict[str, int]:
    """
    itens: [(descricao, tipo)] ; categorias: [(id, nome, tipo)]
    Retorna {descricao: categoria_id}. Silencioso em caso de falha (retorna {}).
    """
    if not itens or not categorias or not ia_disponivel():
        return {}
    nomes = {c[1].strip().lower(): c[0] for c in categorias}
    cats_txt = "\n".join(f"- {c[1]} (tipo: {c[2]})" for c in categorias)
    resultado: dict[str, int] = {}
    unicos = list(dict.fromkeys(itens))
    for i in range(0, len(unicos), 80):
        lote = unicos[i:i + 80]
        lista = "\n".join(f"{n}. [{tp}] {desc}" for n, (desc, tp) in enumerate(lote))
        prompt = (
            "Classifique cada transação bancária brasileira em UMA das categorias abaixo. "
            "Respeite o tipo (receita/despesa; 'ambos' serve para os dois). "
            "Use exatamente o nome da categoria. Se não tiver certeza, use a categoria mais genérica (ex.: 'Outros').\n\n"
            f"CATEGORIAS:\n{cats_txt}\n\nTRANSAÇÕES:\n{lista}\n\n"
            'Responda APENAS um JSON no formato: [{"i": 0, "categoria": "Nome"}, ...]'
        )
        try:
            bruto = gerar(prompt, system=None, temperature=0.0, json_mode=True, sem_raciocinio=True, tentativas=2)
            dados = json.loads(bruto)
            if isinstance(dados, dict):
                dados = dados.get("resultado") or dados.get("items") or next(iter(dados.values()), [])
            if not isinstance(dados, list):
                continue
            for item in dados:
                if not isinstance(item, dict):
                    continue
                idx = int(item.get("i", -1))
                cat_id = nomes.get(str(item.get("categoria", "")).strip().lower())
                if 0 <= idx < len(lote) and cat_id:
                    resultado[lote[idx][0]] = cat_id
        except Exception:  # noqa: BLE001
            continue
    return resultado
