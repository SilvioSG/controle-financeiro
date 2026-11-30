"""
tabs/assistente.py — Assistente Financeiro com IA (chat com Gemini).

• Conversa contínua com histórico persistido no banco (tabela ia_chat)
• Contexto financeiro completo do usuário anexado automaticamente
• Respostas em streaming
• Perguntas sugeridas para começar
"""
import streamlit as st

from components.cards import sec
from core.utils import MESES_PT
from intelligence import ai

SUGESTOES = [
    ("📊", "Faça um diagnóstico completo das minhas finanças deste mês."),
    ("✂️", "Onde consigo cortar gastos sem perder qualidade de vida? Estime a economia."),
    ("🛡️", "Minha reserva de emergência está adequada? Quanto falta e em quanto tempo chego lá?"),
    ("💹", "Como devo investir o que sobra todo mês considerando a Selic e o IPCA atuais?"),
    ("🎯", "Monte um plano mês a mês para eu atingir minhas metas mais rápido."),
    ("🚗", "Posso assumir uma parcela de R$ 1.000 por mês? Qual o impacto no meu orçamento?"),
]

MAX_HISTORICO_ENVIADO = 20


def _responder(conn, ctx, pergunta: str):
    """Salva a pergunta, gera a resposta em streaming e persiste."""
    msgs = st.session_state["chat_msgs"]
    msgs.append({"role": "user", "content": pergunta})
    ai.chat_salvar(conn, "user", pergunta)

    with st.chat_message("user", avatar="🧑"):
        st.markdown(pergunta)

    with st.chat_message("assistant", avatar="🤖"):
        try:
            system = ai.system_com_contexto(conn, ctx) if st.session_state.get("chat_usar_dados", True) else ai.PERSONA
            resposta = st.write_stream(ai.gerar_stream(msgs[-MAX_HISTORICO_ENVIADO:], system=system))
            resposta = resposta if isinstance(resposta, str) else "".join(map(str, resposta))
        except Exception as e:  # noqa: BLE001
            resposta = None
            st.error(ai.erro_amigavel(e))

    if resposta:
        msgs.append({"role": "assistant", "content": resposta})
        ai.chat_salvar(conn, "assistant", resposta)
    else:
        # Remove a pergunta sem resposta para não poluir o contexto futuro
        msgs.pop()


def render(ctx):
    conn = ctx["conn"]
    sec("🤖", "Assistente Financeiro IA")

    if not ai.render_config_chave(key="key_assistente"):
        return

    if "chat_msgs" not in st.session_state:
        try:
            st.session_state["chat_msgs"] = ai.chat_carregar(conn)
        except Exception:  # noqa: BLE001
            st.session_state["chat_msgs"] = []
    msgs = st.session_state["chat_msgs"]

    # ── Barra de controles ───────────────────────────────────────────
    c1, c2, c3 = st.columns([2.2, 1.4, 1], vertical_alignment="center")
    with c1:
        st.caption(f"Analisando **{MESES_PT[ctx['mes_sel']]}/{ctx['ano_sel']}** · modelo `{ai.MODELO}` · "
                   "seus dados são enviados ao Google Gemini apenas ao perguntar.")
    with c2:
        st.toggle("📎 Usar meus dados financeiros", value=True, key="chat_usar_dados",
                  help="Anexa automaticamente um resumo das suas finanças a cada pergunta.")
    with c3:
        if st.button("🗑️ Limpar conversa", width="stretch", disabled=not msgs):
            ai.chat_limpar(conn)
            st.session_state["chat_msgs"] = []
            st.rerun()

    with st.expander("🔍 Ver os dados que a IA recebe"):
        try:
            st.code(ai.contexto_financeiro(conn, ctx), language="markdown")
        except Exception as e:  # noqa: BLE001
            st.error(f"Não foi possível montar o contexto: {e}")

    # ── Histórico ─────────────────────────────────────────────────────
    pergunta_sugerida = None
    if not msgs:
        st.html("""
        <div class="glass-card" style="text-align:center;padding:1.6rem 1rem;margin:.6rem 0 1rem;">
          <div style="font-size:2rem;">🤖</div>
          <div style="font-weight:800;font-size:1.05rem;margin-top:.3rem;">Olá! Sou seu consultor financeiro pessoal.</div>
          <div style="font-size:.8rem;color:var(--text2);margin-top:.3rem;">
            Conheço suas receitas, despesas, contas, metas e o cenário econômico atual.
            Pergunte qualquer coisa ou escolha uma sugestão abaixo.
          </div>
        </div>""")
        cols = st.columns(2)
        for i, (ic, texto) in enumerate(SUGESTOES):
            if cols[i % 2].button(f"{ic} {texto}", key=f"sug_{i}", width="stretch"):
                pergunta_sugerida = texto
    else:
        for m in msgs:
            with st.chat_message(m["role"], avatar="🧑" if m["role"] == "user" else "🤖"):
                st.markdown(m["content"])

    pergunta = st.chat_input("Pergunte sobre suas finanças...")
    pergunta = pergunta or pergunta_sugerida
    if pergunta and pergunta.strip():
        _responder(conn, ctx, pergunta.strip())
