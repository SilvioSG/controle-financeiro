"""
tabs/dashboard.py — Aba principal do Dashboard (v3.0 — Executive).

Otimizações:
  • Camada de dados única e cacheada (_carregar_dados): ~10 consultas por carga
    em vez de ~30 (menos round-trips ao Supabase = carregamento muito mais rápido).
  • Recorrentes deduplicadas (antes cada cópia mensal era descontada de novo na projeção).
  • "Quanto posso gastar hoje" sem dupla contagem das contas fixas já lançadas.
  • Projeção de 30 dias parte do saldo consolidado real das contas.
  • Atalhos de 1 clique em fragmento (não recarregam o dashboard inteiro).
"""
import calendar
import datetime as dt
import html

import plotly.graph_objects as go
import streamlit as st

from components.cards import (
    activity_item, alert_card, badge_card, calendar_day_cell,
    metric_card, sec, streak_bar,
)
from components.tooltip_helper import get_tooltip, render_tooltip_inline
from core.models import clear_cache_transacoes, get_agrupamento_diario_mes
from core.utils import MESES_PT, PLOTLY_LAYOUT, fmt, fmt_data_pt, get_pref, get_taxa_simples
from intelligence.rules import calcular_50_30_20

# ─── Paleta ───────────────────────────────────────────────────────────────────
VERDE, VERMELHO, AZUL, ROXO, AMBAR = "#00d4aa", "#ff4b6e", "#4e8cff", "#a855f7", "#f59e0b"
CORES_CAT = [VERMELHO, AMBAR, AZUL, ROXO, VERDE, "#06b6d4", "#ec4899", "#84cc16"]
GRID = "rgba(255,255,255,0.04)"
PLOTLY_CONFIG = {"displayModeBar": False, "locale": "pt-BR"}
TIPO_RESERVA = "Reserva de Emergência"


# ══════════════════════════════════════════════════════════════════════════════
# HELPERS
# ══════════════════════════════════════════════════════════════════════════════
def _layout(**overrides):
    """Mescla o layout padrão do app com overrides (sem conflito de chaves)."""
    base = dict(PLOTLY_LAYOUT)
    base.update(
        separators=",.",
        hoverlabel=dict(bgcolor="#121620", bordercolor="rgba(255,255,255,0.1)",
                        font=dict(family="Inter", size=12, color="#f0f2f5")),
        legend=dict(orientation="h", y=-0.18, x=0.5, xanchor="center",
                    bgcolor="rgba(0,0,0,0)", font=dict(color="#8b95a5", size=11)),
        margin=dict(l=10, r=10, t=20, b=10),
    )
    base.update(overrides)
    return base


def _chart(fig, key):
    st.plotly_chart(fig, key=key, config=PLOTLY_CONFIG, width="stretch")


def _var_pct(atual, anterior):
    """Variação percentual segura (None quando não há base de comparação)."""
    if not anterior:
        return None
    return (atual - anterior) / abs(anterior) * 100


def _trend(atual, anterior, maior_e_melhor=True):
    """Retorna (texto, direção visual) para o metric_card."""
    v = _var_pct(atual, anterior)
    if v is None:
        return None, "neutral"
    bom = (v >= 0) == maior_e_melhor
    return f"{abs(v):.0f}% vs mês ant.", ("up" if bom else "down")


def _dia_seguro(ano, mes, dia):
    """Ajusta o dia ao tamanho do mês (ex.: dia 31 em fevereiro → 28/29)."""
    return min(dia, calendar.monthrange(ano, mes)[1])


def _sparkline(valores, cor=VERDE, w=200, h=46):
    """Sparkline SVG inline (área + linha)."""
    if not valores or not any(valores):
        return ""
    vmin, vmax = min(valores), max(valores)
    amp = (vmax - vmin) or 1
    n = len(valores)
    pts = [
        (i * (w - 8) / max(n - 1, 1) + 4, h - 6 - ((v - vmin) / amp) * (h - 12))
        for i, v in enumerate(valores)
    ]
    pts_str = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    lx, ly = pts[-1]
    return (
        f'<svg width="{w}" height="{h}" viewBox="0 0 {w} {h}" xmlns="http://www.w3.org/2000/svg">'
        f'<defs><linearGradient id="spk" x1="0" y1="0" x2="0" y2="1">'
        f'<stop offset="0%" stop-color="{cor}" stop-opacity="0.35"/>'
        f'<stop offset="100%" stop-color="{cor}" stop-opacity="0"/></linearGradient></defs>'
        f'<polygon points="4,{h} {pts_str} {w-4},{h}" fill="url(#spk)"/>'
        f'<polyline points="{pts_str}" fill="none" stroke="{cor}" stroke-width="2" '
        f'stroke-linecap="round" stroke-linejoin="round"/>'
        f'<circle cx="{lx:.1f}" cy="{ly:.1f}" r="3.5" fill="{cor}" stroke="#0b0e14" stroke-width="1.5"/>'
        f'</svg>'
    )


def _css():
    st.html("""
    <style>
    .dash-hero-grid{display:grid;grid-template-columns:minmax(0,1.6fr) minmax(0,1fr);gap:1rem;margin-bottom:1rem;}
    @media(max-width:900px){.dash-hero-grid{grid-template-columns:1fr;}}
    .dash-hero-grid .hero-card,.dash-hero-grid .glass-card{height:100%;margin:0;box-sizing:border-box;}
    .dash-stats{display:flex;gap:1.6rem;flex-wrap:wrap;margin-top:1rem;padding-top:.9rem;border-top:1px solid var(--border);}
    .dash-stat-l{font-size:.6rem;color:var(--text3);text-transform:uppercase;letter-spacing:.8px;font-weight:600;}
    .dash-stat-v{font-size:.95rem;font-weight:700;color:var(--text);margin-top:.1rem;}
    .dash-kicker{font-size:.66rem;color:var(--text2);text-transform:uppercase;letter-spacing:.9px;font-weight:600;}
    .dash-pill{display:inline-flex;align-items:center;gap:.3rem;padding:.18rem .6rem;border-radius:999px;font-size:.66rem;font-weight:700;}
    .dash-kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:.8rem;margin-bottom:1.1rem;}
    .dash-row{display:flex;justify-content:space-between;align-items:center;gap:.8rem;padding:.6rem .2rem;border-bottom:1px solid var(--border);}
    .dash-row:last-child{border-bottom:none;}
    .dash-row-t{font-size:.84rem;font-weight:600;color:var(--text);}
    .dash-row-s{font-size:.66rem;color:var(--text3);margin-top:.1rem;}
    .dash-date{min-width:42px;text-align:center;border-radius:10px;padding:.25rem 0;border:1px solid var(--border);}
    .dash-date b{display:block;font-size:.95rem;line-height:1.1;}
    .dash-date span{font-size:.55rem;text-transform:uppercase;color:var(--text3);}
    .dash-progress{height:6px;border-radius:6px;background:rgba(255,255,255,.06);overflow:hidden;margin-top:.7rem;}
    .dash-progress>div{height:100%;border-radius:6px;}
    .dash-mini-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(120px,1fr));gap:.6rem;}
    .dash-mini{background:var(--card);border:1px solid var(--border);border-radius:12px;padding:.7rem;text-align:center;}
    </style>
    """)


# ══════════════════════════════════════════════════════════════════════════════
# CAMADA DE DADOS (cacheada; invalidada por clear_cache_transacoes)
# ══════════════════════════════════════════════════════════════════════════════
@st.cache_data(ttl=60, show_spinner=False)
def _carregar_dados(_conn, ano_sel, mes_sel, hoje_iso):
    hoje = dt.date.fromisoformat(hoje_iso)
    prefixo = f"{ano_sel}-{mes_sel:02d}"
    q = lambda sql, p=(): [tuple(r) for r in _conn.execute(sql, p).fetchall()]

    # 1) Patrimônio total e saldo consolidado até hoje (1 consulta)
    patr = q(
        "SELECT "
        " (SELECT COALESCE(SUM(saldo_inicial),0) FROM contas), "
        " COALESCE(SUM(CASE WHEN tipo='receita' THEN valor WHEN tipo='despesa' THEN -valor ELSE 0 END),0), "
        " COALESCE(SUM(CASE WHEN data <= ? THEN (CASE WHEN tipo='receita' THEN valor WHEN tipo='despesa' THEN -valor ELSE 0 END) ELSE 0 END),0) "
        "FROM transacoes WHERE conta_id IN (SELECT id FROM contas)",
        (hoje_iso,),
    )[0]
    saldo_ini = float(patr[0] or 0)
    patrimonio = saldo_ini + float(patr[1] or 0)
    saldo_hoje = saldo_ini + float(patr[2] or 0)

    # 2) Série mensal (cobre 12 meses para trás + ano selecionado inteiro)
    p_ini, _, _ = get_pref(mes_sel - 11, ano_sel)
    inicio = min(f"{p_ini}-01", f"{ano_sel}-01-01")
    mensal = {
        r[0]: (float(r[1] or 0), float(r[2] or 0))
        for r in q(
            "SELECT substr(data,1,7), "
            " SUM(CASE WHEN tipo='receita' THEN valor ELSE 0 END), "
            " SUM(CASE WHEN tipo='despesa' THEN valor ELSE 0 END) "
            "FROM transacoes WHERE COALESCE(is_transferencia,0)=0 AND data >= ? AND data < ? "
            "GROUP BY substr(data,1,7)",
            (inicio, f"{ano_sel + 1}-01-01"),
        )
    }

    # 3) Despesas por categoria no mês
    categorias = [
        (r[0] or "📌", r[1] or "Sem categoria", float(r[2] or 0))
        for r in q(
            "SELECT c.icone, c.nome, SUM(t.valor) FROM transacoes t "
            "LEFT JOIN categorias c ON t.categoria_id=c.id "
            "WHERE t.tipo='despesa' AND COALESCE(t.is_transferencia,0)=0 AND t.data LIKE ? "
            "GROUP BY c.icone, c.nome ORDER BY 3 DESC",
            (f"{prefixo}%",),
        )
    ]

    # 4) Transações do mês (feed, top 5 e contagem) — 1 consulta
    tx_mes = q(
        "SELECT t.id, t.descricao, t.valor, t.tipo, t.data, c.icone, c.nome, COALESCE(t.is_transferencia,0) "
        "FROM transacoes t LEFT JOIN categorias c ON t.categoria_id=c.id "
        "WHERE t.data LIKE ? ORDER BY t.data DESC, t.id DESC",
        (f"{prefixo}%",),
    )

    # 5) Recorrentes (todas as cópias) → templates deduplicados por descrição
    rec_rows = q(
        "SELECT t.descricao, t.valor, t.data, c.icone FROM transacoes t "
        "LEFT JOIN categorias c ON t.categoria_id=c.id "
        "WHERE t.recorrente=1 AND t.tipo='despesa' ORDER BY t.data DESC"
    )
    templates, lancadas = {}, set()
    for desc, valor, data, icone in rec_rows:
        lancadas.add((desc, str(data)[:7]))
        if desc not in templates:
            try:
                dia = int(str(data)[8:10])
            except ValueError:
                dia = 1
            templates[desc] = {"desc": desc, "valor": float(valor or 0), "dia": dia, "icone": icone or "📌"}

    # 6) Lançamentos futuros (próximos 30 dias) para projeção
    fim_proj = (hoje + dt.timedelta(days=30)).isoformat()
    futuras = q(
        "SELECT data, SUM(CASE WHEN tipo='receita' THEN valor WHEN tipo='despesa' THEN -valor ELSE 0 END) "
        "FROM transacoes WHERE data > ? AND data <= ? AND conta_id IN (SELECT id FROM contas) GROUP BY data",
        (hoje_iso, fim_proj),
    )

    # 7) Datas com registro (streak) — só último ano
    datas_reg = [str(r[0]) for r in q(
        "SELECT DISTINCT data FROM transacoes WHERE data >= ? AND data <= ? ORDER BY data DESC",
        ((hoje - dt.timedelta(days=366)).isoformat(), hoje_iso),
    )]

    return {
        "patrimonio": patrimonio,
        "saldo_hoje": saldo_hoje,
        "mensal": mensal,
        "categorias": categorias,
        "tx_mes": tx_mes,
        "templates": list(templates.values()),
        "lancadas": lancadas,
        "futuras": {str(d): float(v or 0) for d, v in futuras},
        "datas_reg": datas_reg,
    }


def _streak(datas, hoje):
    if not datas:
        return 0
    try:
        ultimo = dt.date.fromisoformat(datas[0])
    except ValueError:
        return 0
    if (hoje - ultimo).days > 1:
        return 0
    streak, atual = 1, ultimo
    for d in datas[1:]:
        try:
            dd = dt.date.fromisoformat(d)
        except ValueError:
            break
        if (atual - dd).days == 1:
            streak, atual = streak + 1, dd
        else:
            break
    return streak


# ══════════════════════════════════════════════════════════════════════════════
# RENDER
# ══════════════════════════════════════════════════════════════════════════════
def render(ctx):
    conn = ctx["conn"]
    prefixo_mes = ctx["prefixo_mes"]
    mes_sel, ano_sel = ctx["mes_sel"], ctx["ano_sel"]
    rec_mes, desp_mes = float(ctx["rec_mes"]), float(ctx["desp_mes"])
    simples_mes = float(ctx["simples_mes"])
    taxa_simples = ctx.get("taxa_simples", get_taxa_simples())
    balanco_mes = float(ctx["balanco_mes"])
    score, score_cor, score_label = ctx["score"], ctx["score_cor"], ctx["score_label"]
    dias_mes, hoje = ctx["dias_mes"], ctx["hoje"]
    saldo_reserva = float(ctx.get("saldo_reserva", 0) or 0)
    mes_corrente = hoje.month == mes_sel and hoje.year == ano_sel

    _css()
    with st.spinner("Carregando painel..."):
        D = _carregar_dados(conn, ano_sel, mes_sel, hoje.isoformat())

    # ── Séries derivadas ──────────────────────────────────────────────────
    def mes_info(offset):
        p, m, a = get_pref(mes_sel - offset, ano_sel)
        r, d = D["mensal"].get(p, (0.0, 0.0))
        return p, m, a, r, d

    _, m_ant, _, rec_ant, desp_ant = mes_info(1)
    simples_ant = rec_ant * taxa_simples
    balanco_ant = rec_ant - desp_ant - simples_ant

    ult6 = [mes_info(i) for i in range(5, -1, -1)]
    labels6 = [f"{MESES_PT[m][:3]}/{str(a)[2:]}" for _, m, a, _, _ in ult6]
    rec6 = [r for *_, r, _ in ult6]
    desp6 = [d for *_, d in ult6]
    liq6 = [r - d - r * taxa_simples for r, d in zip(rec6, desp6)]

    desp_media_3m = sum(mes_info(i)[4] for i in (1, 2, 3)) / 3
    cobertura = (saldo_reserva / desp_media_3m) if desp_media_3m > 0 else 0
    taxa_poup = (balanco_mes / rec_mes * 100) if rec_mes > 0 else 0
    taxa_poup_ant = (balanco_ant / rec_ant * 100) if rec_ant > 0 else 0

    # Contas fixas do mês selecionado (templates deduplicados)
    fixas_mes = []
    for t in D["templates"]:
        dia = _dia_seguro(ano_sel, mes_sel, t["dia"])
        lancada = (t["desc"], prefixo_mes) in D["lancadas"]
        fixas_mes.append({**t, "dia": dia, "lancada": lancada})
    fixas_mes.sort(key=lambda x: x["dia"])
    dia_ref = hoje.day if mes_corrente else 0
    fixas_pendentes = [f for f in fixas_mes if f["dia"] > dia_ref] if (mes_corrente or (ano_sel, mes_sel) > (hoje.year, hoje.month)) else []
    # Só desconta do "livre" o que AINDA não está lançado (o resto já está em desp_mes)
    fixas_nao_lancadas = sum(f["valor"] for f in fixas_pendentes if not f["lancada"])
    total_fixas_pend = sum(f["valor"] for f in fixas_pendentes)

    # ══════════════════════════════════════════════════════════════════════
    # 1. HERO — Patrimônio + Quanto posso gastar
    # ══════════════════════════════════════════════════════════════════════
    patrimonio = D["patrimonio"]
    var_patr = _var_pct(patrimonio, patrimonio - balanco_mes)
    if var_patr is None:
        change_html = ""
    else:
        cls = "positive" if var_patr >= 0 else "negative"
        seta = "▲" if var_patr >= 0 else "▼"
        change_html = f'<div class="hero-change {cls}">{seta} {abs(var_patr):.1f}% no mês · {fmt(balanco_mes)}</div>'

    spark = _sparkline(liq6, VERDE if liq6[-1] >= 0 else VERMELHO)
    cob_cor = VERDE if cobertura >= 6 else (AMBAR if cobertura >= 3 else VERMELHO)
    hero_html = f"""
    <div class="hero-card">
      <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:1rem;flex-wrap:wrap;">
        <div style="flex:1;min-width:220px;">
          <div class="hero-label">{render_tooltip_inline('Patrimônio Líquido', 'patrimonio')}
            <span style="margin-left:auto;font-size:.6rem;color:var(--text3);display:flex;align-items:center;gap:.3rem;">
              <span class="live-dot"></span> Atualizado</span>
          </div>
          <div class="hero-value">{fmt(patrimonio)}</div>
          {change_html}
        </div>
        <div style="text-align:right;">
          {spark}
          <div style="font-size:.58rem;color:var(--text3);">Resultado líquido · 6 meses</div>
        </div>
      </div>
      <div class="dash-stats">
        <div><div class="dash-stat-l">Saldo em contas hoje</div><div class="dash-stat-v">{fmt(D['saldo_hoje'])}</div></div>
        <div><div class="dash-stat-l">Reserva de emergência</div><div class="dash-stat-v" style="color:{AZUL}">{fmt(saldo_reserva)}</div></div>
        <div><div class="dash-stat-l">Cobertura da reserva</div><div class="dash-stat-v" style="color:{cob_cor}">{cobertura:.1f} meses</div></div>
        <div><div class="dash-stat-l">Taxa de poupança</div><div class="dash-stat-v" style="color:{VERDE if taxa_poup >= 0 else VERMELHO}">{taxa_poup:.1f}%</div></div>
      </div>
    </div>"""

    if mes_corrente and rec_mes > 0:
        dias_rest = max(dias_mes - hoje.day + 1, 1)
        livre = rec_mes - desp_mes - simples_mes - fixas_nao_lancadas
        valor_hoje = max(0.0, livre / dias_rest)
        pct_uso = min(desp_mes / rec_mes * 100, 100)
        cor = VERDE if valor_hoje > 50 else (AMBAR if valor_hoje > 20 else VERMELHO)
        nivel = "Confortável" if valor_hoje > 50 else ("Atenção" if valor_hoje > 20 else "Apertado")
        side_html = f"""
        <div class="glass-card" style="border-left:3px solid {cor};display:flex;flex-direction:column;justify-content:space-between;">
          <div>
            <div style="display:flex;justify-content:space-between;align-items:center;">
              <span class="dash-kicker">Disponível por dia</span>
              <span class="dash-pill" style="background:{cor}22;color:{cor};">● {nivel}</span>
            </div>
            <div style="font-size:2.1rem;font-weight:900;color:{cor};margin:.35rem 0 .1rem;letter-spacing:-.02em;">{fmt(valor_hoje)}</div>
            <div style="font-size:.7rem;color:var(--text3);">para os próximos {dias_rest} dia(s) do mês</div>
          </div>
          <div>
            <div style="display:flex;justify-content:space-between;font-size:.66rem;color:var(--text2);margin-top:.9rem;">
              <span>Receita comprometida</span><b style="color:var(--text)">{pct_uso:.0f}%</b>
            </div>
            <div class="dash-progress"><div style="width:{pct_uso:.0f}%;background:linear-gradient(90deg,{VERDE},{cor});"></div></div>
            <div style="display:flex;justify-content:space-between;font-size:.64rem;color:var(--text3);margin-top:.6rem;">
              <span>Livre no mês: <b style="color:var(--text2)">{fmt(max(livre, 0))}</b></span>
              <span>Fixas a vencer: <b style="color:var(--text2)">{fmt(total_fixas_pend)}</b></span>
            </div>
          </div>
        </div>"""
    else:
        status = "Superávit" if balanco_mes >= 0 else "Déficit"
        cor = VERDE if balanco_mes >= 0 else VERMELHO
        side_html = f"""
        <div class="glass-card" style="border-left:3px solid {cor};">
          <span class="dash-kicker">Fechamento de {MESES_PT[mes_sel]}</span>
          <div style="font-size:2.1rem;font-weight:900;color:{cor};margin:.35rem 0 .1rem;">{fmt(balanco_mes)}</div>
          <span class="dash-pill" style="background:{cor}22;color:{cor};">● {status}</span>
          <div style="font-size:.7rem;color:var(--text3);margin-top:.8rem;">
            Taxa de poupança de <b style="color:var(--text2)">{taxa_poup:.1f}%</b> sobre {fmt(rec_mes)} de receitas.
          </div>
        </div>"""

    st.html(f'<div class="dash-hero-grid">{hero_html}{side_html}</div>')

    # ══════════════════════════════════════════════════════════════════════
    # 2. ALERTAS INTELIGENTES
    # ══════════════════════════════════════════════════════════════════════
    alertas = []
    if rec_mes > 0 and desp_mes / rec_mes > 0.8:
        alertas.append(("🚨", f"Despesas já consomem <b>{desp_mes / rec_mes * 100:.0f}%</b> da receita do mês.", "critical"))
    elif rec_mes == 0 and desp_mes > 0:
        alertas.append(("⚠️", "Há despesas no mês, mas nenhuma receita registrada ainda.", "warning"))
    if desp_ant > 0 and desp_mes > desp_ant * 1.15 and not mes_corrente:
        alertas.append(("📈", f"Despesas {(_var_pct(desp_mes, desp_ant)):.0f}% acima de {MESES_PT[m_ant]}.", "warning"))
    if mes_corrente and fixas_pendentes:
        prox = fixas_pendentes[0]
        alertas.append(("⏰", f"{len(fixas_pendentes)} conta(s) fixa(s) a vencer · próxima: <b>{html.escape(prox['desc'])}</b> "
                              f"dia {prox['dia']:02d} ({fmt(prox['valor'])}).", "warning"))
    if desp_media_3m > 0 and cobertura < 3:
        alertas.append(("🛡️", f"Sua reserva cobre só {cobertura:.1f} meses de gastos (ideal: 6).", "warning"))
    if balanco_mes > 500:
        alertas.append(("💡", f"Sobra de <b>{fmt(balanco_mes)}</b> no mês — considere aportar na reserva ou investimentos.", "positive"))
    if alertas:
        st.html("".join(alert_card(i, m, l) for i, m, l in alertas[:4]))

    # ══════════════════════════════════════════════════════════════════════
    # 3. KPIs
    # ══════════════════════════════════════════════════════════════════════
    sec("📊", f"Indicadores de {MESES_PT[mes_sel]} {ano_sel}")
    t_rec, d_rec = _trend(rec_mes, rec_ant, True)
    t_desp, d_desp = _trend(desp_mes, desp_ant, False)
    t_bal, d_bal = _trend(balanco_mes, balanco_ant, True)
    delta_poup = taxa_poup - taxa_poup_ant
    t_poup = f"{abs(delta_poup):.1f} p.p. vs mês ant." if rec_ant > 0 else None
    d_poup = "up" if delta_poup >= 0 else "down"
    badge_imp = f"{taxa_simples * 100:.1f}% s/ receita" if taxa_simples > 0 else "Isento"
    st.html(f"""
    <div class="dash-kpis">
      {metric_card("💵", "green", "Receitas", fmt(rec_mes), "mv-green", "Entradas", "mb-green", t_rec, d_rec)}
      {metric_card("💳", "red", "Despesas", fmt(desp_mes), "mv-red", "Saídas", "mb-red", t_desp, d_desp)}
      {metric_card("📋", "amber", "Impostos" + get_tooltip("simples"), fmt(simples_mes), "mv-amber", badge_imp, "mb-amber")}
      {metric_card("📊", "purple", "Resultado Líquido" + get_tooltip("balanco"), fmt(balanco_mes),
                   "mv-green" if balanco_mes >= 0 else "mv-red",
                   "Superávit" if balanco_mes >= 0 else "Déficit",
                   "mb-green" if balanco_mes >= 0 else "mb-red", t_bal, d_bal)}
      {metric_card("🎯", "blue", "Taxa de Poupança", f"{taxa_poup:.1f}%", "mv-blue", "Meta: 20%", "mb-blue", t_poup, d_poup)}
    </div>""")

    # ══════════════════════════════════════════════════════════════════════
    # 4. FLUXO DE CAIXA  |  CATEGORIAS
    # ══════════════════════════════════════════════════════════════════════
    col_fluxo, col_cat = st.columns([3, 2], gap="medium")

    with col_fluxo:
        sec("📈", "Fluxo de Caixa")
        abas = ["Evolução do mês", "Projeção 30 dias"] if mes_corrente else ["Evolução do mês"]
        tabs = st.tabs(abas)

        with tabs[0]:
            diario = {int(r[0]): (float(r[1] or 0), float(r[2] or 0)) for r in get_agrupamento_diario_mes(conn, prefixo_mes)}
            dias = list(range(1, dias_mes + 1))
            desp_dia = [diario.get(d, (0, 0))[1] for d in dias]
            acum, s = [], 0.0
            for d in dias:
                r, de = diario.get(d, (0, 0))
                s += r - de
                acum.append(s)
            if mes_corrente:  # não desenha o futuro como se fosse realizado
                acum = [v if d <= hoje.day else None for d, v in zip(dias, acum)]

            fig = go.Figure()
            fig.add_trace(go.Bar(
                x=dias, y=desp_dia, name="Despesa do dia", yaxis="y2",
                marker=dict(color="rgba(255,75,110,0.35)", cornerradius=3),
                hovertemplate="Dia %{x}<br>Gasto: R$ %{y:,.2f}<extra></extra>",
            ))
            fig.add_trace(go.Scatter(
                x=dias, y=acum, name="Saldo acumulado", mode="lines",
                line=dict(color=AZUL, width=2.6, shape="spline"),
                fill="tozeroy", fillcolor="rgba(78,140,255,0.08)", connectgaps=False,
                hovertemplate="Dia %{x}<br>Saldo: R$ %{y:,.2f}<extra></extra>",
            ))
            if mes_corrente:
                fig.add_vline(x=hoje.day, line=dict(color="rgba(255,255,255,0.25)", dash="dot", width=1))
            fig.update_layout(**_layout(
                height=300, bargap=0.35,
                xaxis=dict(showgrid=False, dtick=5, title=None),
                yaxis=dict(showgrid=True, gridcolor=GRID, zeroline=True, zerolinecolor="rgba(255,75,110,0.35)", tickprefix="R$ "),
                yaxis2=dict(overlaying="y", side="right", showgrid=False, showticklabels=False, rangemode="tozero"),
            ))
            _chart(fig, "dash_evolucao")

        if mes_corrente:
            with tabs[1]:
                datas_f = [hoje + dt.timedelta(days=i) for i in range(31)]
                saldo, serie = D["saldo_hoje"], []
                for i, dia in enumerate(datas_f):
                    if i > 0:
                        saldo += D["futuras"].get(dia.isoformat(), 0.0)
                        ym = dia.strftime("%Y-%m")
                        for t in D["templates"]:
                            if dia.day == _dia_seguro(dia.year, dia.month, t["dia"]) and (t["desc"], ym) not in D["lancadas"]:
                                saldo -= t["valor"]
                    serie.append(saldo)
                minimo = min(serie)
                cor_p = VERDE if minimo >= 0 else VERMELHO
                fig = go.Figure(go.Scatter(
                    x=datas_f, y=serie, mode="lines", name="Saldo projetado",
                    line=dict(color=cor_p, width=2.6, shape="spline"),
                    fill="tozeroy", fillcolor="rgba(0,212,170,0.08)" if minimo >= 0 else "rgba(255,75,110,0.08)",
                    hovertemplate="%{x|%d/%m}<br>R$ %{y:,.2f}<extra></extra>",
                ))
                fig.update_layout(**_layout(
                    height=300, showlegend=False,
                    xaxis=dict(showgrid=False, tickformat="%d/%m"),
                    yaxis=dict(showgrid=True, gridcolor=GRID, zeroline=True, zerolinecolor="rgba(255,255,255,0.15)", tickprefix="R$ "),
                ))
                _chart(fig, "dash_projecao")
                c1, c2, c3 = st.columns(3)
                c1.metric("Hoje", fmt(serie[0]))
                c2.metric("Em 30 dias", fmt(serie[-1]), delta=fmt(serie[-1] - serie[0]))
                c3.metric("Menor saldo", fmt(minimo))
                st.caption("Saldo consolidado das contas + lançamentos futuros + contas fixas ainda não lançadas.")

    with col_cat:
        sec("🍩", "Despesas por Categoria")
        cats = D["categorias"]
        if cats:
            top = cats[:6]
            outros = sum(c[2] for c in cats[6:])
            labels = [f"{i} {n}" for i, n, _ in top] + (["• Outros"] if outros > 0 else [])
            valores = [v for *_, v in top] + ([outros] if outros > 0 else [])
            fig = go.Figure(go.Pie(
                labels=labels, values=valores, hole=0.68, sort=False,
                marker=dict(colors=CORES_CAT[:len(valores)], line=dict(color="#0b0e14", width=2)),
                textinfo="none",
                hovertemplate="<b>%{label}</b><br>R$ %{value:,.2f} · %{percent}<extra></extra>",
            ))
            fig.update_layout(**_layout(
                height=300, showlegend=False, margin=dict(l=10, r=10, t=10, b=10),
                annotations=[dict(text=f"<span style='font-size:11px;color:#8b95a5'>Total</span><br><b>{fmt(desp_mes)}</b>",
                                  x=0.5, y=0.5, showarrow=False, font=dict(size=15, color="#f0f2f5"))],
            ))
            _chart(fig, "dash_categorias")
            total_cat = sum(valores) or 1
            linhas = "".join(
                f'<div style="display:flex;align-items:center;gap:.5rem;font-size:.74rem;padding:.22rem 0;">'
                f'<span style="width:8px;height:8px;border-radius:2px;background:{CORES_CAT[i]};flex-shrink:0;"></span>'
                f'<span style="flex:1;color:var(--text2);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">{html.escape(lb)}</span>'
                f'<span style="color:var(--text3);">{v / total_cat * 100:.0f}%</span>'
                f'<b style="min-width:92px;text-align:right;color:var(--text);">{fmt(v)}</b></div>'
                for i, (lb, v) in enumerate(zip(labels, valores))
            )
            st.html(f'<div style="margin-top:-.4rem;">{linhas}</div>')
        else:
            st.info("Sem despesas neste mês.")

    # ══════════════════════════════════════════════════════════════════════
    # 5. HISTÓRICO 6 MESES  |  AGENDA + ATIVIDADE
    # ══════════════════════════════════════════════════════════════════════
    col_hist, col_agenda = st.columns([3, 2], gap="medium")

    with col_hist:
        sec("📊", "Receitas vs Despesas · 6 meses")
        fig = go.Figure()
        fig.add_trace(go.Bar(x=labels6, y=rec6, name="Receitas", marker=dict(color=VERDE, cornerradius=5),
                             hovertemplate="%{x}<br>Receitas: R$ %{y:,.2f}<extra></extra>"))
        fig.add_trace(go.Bar(x=labels6, y=desp6, name="Despesas", marker=dict(color=VERMELHO, cornerradius=5),
                             hovertemplate="%{x}<br>Despesas: R$ %{y:,.2f}<extra></extra>"))
        fig.add_trace(go.Scatter(x=labels6, y=liq6, name="Resultado líquido", mode="lines+markers",
                                 line=dict(color=AMBAR, width=2.2), marker=dict(size=7, line=dict(width=1.5, color="#0b0e14")),
                                 hovertemplate="%{x}<br>Resultado: R$ %{y:,.2f}<extra></extra>"))
        fig.update_layout(**_layout(
            height=320, barmode="group", bargap=0.3, bargroupgap=0.08,
            xaxis=dict(showgrid=False),
            yaxis=dict(showgrid=True, gridcolor=GRID, tickprefix="R$ ", zeroline=True, zerolinecolor="rgba(255,255,255,0.12)"),
        ))
        _chart(fig, "dash_6m")
        meses_validos = [(r, d) for r, d in zip(rec6, desp6) if r or d]
        if meses_validos:
            media_rec = sum(r for r, _ in meses_validos) / len(meses_validos)
            media_desp = sum(d for _, d in meses_validos) / len(meses_validos)
            st.html(f"""
            <div class="dash-mini-grid">
              <div class="dash-mini"><div class="dash-stat-l">Receita média</div><div class="dash-stat-v" style="color:{VERDE}">{fmt(media_rec)}</div></div>
              <div class="dash-mini"><div class="dash-stat-l">Despesa média</div><div class="dash-stat-v" style="color:{VERMELHO}">{fmt(media_desp)}</div></div>
              <div class="dash-mini"><div class="dash-stat-l">Sobra média</div><div class="dash-stat-v" style="color:{AMBAR}">{fmt(sum(liq6) / len(meses_validos))}</div></div>
            </div>""")

    with col_agenda:
        sec("🗓️", "Agenda e Atividade")
        t_venc, t_ativ = st.tabs(["Próximos vencimentos", "Atividade recente"])
        with t_venc:
            if fixas_pendentes:
                rows = ""
                for f in fixas_pendentes[:6]:
                    falta = f["dia"] - dia_ref if mes_corrente else None
                    if falta is None:
                        quando = f"Dia {f['dia']:02d}"
                    else:
                        quando = "Hoje" if falta == 0 else ("Amanhã" if falta == 1 else f"Em {falta} dias")
                    cor = VERMELHO if (falta is not None and falta <= 3) else (AMBAR if (falta is not None and falta <= 7) else VERDE)
                    status = "Lançada" if f["lancada"] else "A lançar"
                    rows += f"""
                    <div class="dash-row">
                      <div style="display:flex;align-items:center;gap:.7rem;">
                        <div class="dash-date" style="border-color:{cor}55;"><b style="color:{cor}">{f['dia']:02d}</b><span>{MESES_PT[mes_sel][:3]}</span></div>
                        <div><div class="dash-row-t">{f['icone']} {html.escape(f['desc'])}</div>
                             <div class="dash-row-s">{quando} · {status}</div></div>
                      </div>
                      <b style="color:{VERMELHO};font-size:.85rem;white-space:nowrap;">- {fmt(f['valor'])}</b>
                    </div>"""
                extra = f'<div class="dash-row-s" style="text-align:center;padding-top:.4rem;">+ {len(fixas_pendentes) - 6} outras</div>' if len(fixas_pendentes) > 6 else ""
                st.html(f'<div class="glass-card" style="padding:.5rem 1rem;">{rows}{extra}</div>')
            else:
                st.html('<div class="empty-state" style="padding:1.5rem;"><div class="empty-icon">🎉</div>'
                        '<div class="empty-title">Nada a vencer</div>'
                        '<div class="empty-desc">Nenhuma conta fixa pendente neste mês.</div></div>')
        with t_ativ:
            ultimas = D["tx_mes"][:6]
            if ultimas:
                feed = "".join(
                    activity_item(
                        ic or "📌", str(desc),
                        f"{cat or 'Sem categoria'} · {fmt_data_pt(str(data))}" + (" · transferência" if transf else ""),
                        fmt(float(valor or 0)), tipo == "receita",
                    )
                    for _id, desc, valor, tipo, data, ic, cat, transf in ultimas
                )
                st.html(f'<div class="activity-feed">{feed}</div>')
            else:
                st.html('<div class="empty-state" style="padding:1.5rem;"><div class="empty-icon">📝</div>'
                        '<div class="empty-title">Sem atividade</div>'
                        '<div class="empty-desc">Use “➕ Novo Lançamento” para registrar.</div></div>')

    # ══════════════════════════════════════════════════════════════════════
    # 6. CALENDÁRIO  |  TOP 5
    # ══════════════════════════════════════════════════════════════════════
    col_cal, col_top = st.columns([3, 2], gap="medium")

    with col_cal:
        sec("📅", "Mapa de Gastos Diários")
        gastos = {int(r[0]): float(r[2] or 0) for r in get_agrupamento_diario_mes(conn, prefixo_mes)}
        dias_conta = {f["dia"] for f in fixas_mes}
        max_g = max(gastos.values()) if gastos else 1
        offset = dt.date(ano_sel, mes_sel, 1).weekday()
        cal = '<div class="cal-grid">' + "".join(f'<div class="cal-header">{d}</div>' for d in ["Seg", "Ter", "Qua", "Qui", "Sex", "Sáb", "Dom"])
        cal += calendar_day_cell(0, is_empty=True) * offset
        for d in range(1, dias_mes + 1):
            is_today = mes_corrente and d == hoje.day
            has_bill = d in dias_conta and (d >= hoje.day if mes_corrente else True)
            cal += calendar_day_cell(d, gastos.get(d, 0), max_g, is_today, has_bill)
        cal += "</div>"
        cal += """
        <div style="display:flex;gap:1rem;margin-top:.6rem;justify-content:center;font-size:.6rem;color:var(--text3);">
          <span style="display:flex;align-items:center;gap:.3rem;"><i style="width:10px;height:10px;border-radius:3px;background:rgba(11,14,20,.5);border:1px solid var(--border);display:inline-block;"></i>Sem gasto</span>
          <span style="display:flex;align-items:center;gap:.3rem;"><i style="width:10px;height:10px;border-radius:3px;background:rgba(255,75,110,.5);display:inline-block;"></i>Gasto alto</span>
          <span style="display:flex;align-items:center;gap:.3rem;"><i style="width:6px;height:6px;border-radius:50%;background:var(--red);display:inline-block;"></i>Conta fixa</span>
        </div>"""
        st.html(cal)

    with col_top:
        sec("🏆", "Maiores Gastos do Mês")
        despesas = sorted(
            (t for t in D["tx_mes"] if t[3] == "despesa" and not t[7]),
            key=lambda t: float(t[2] or 0), reverse=True,
        )[:5]
        if despesas:
            maior = float(despesas[0][2] or 1)
            rows = ""
            for i, (_id, desc, valor, _tipo, data, ic, cat, _t) in enumerate(despesas, 1):
                valor = float(valor or 0)
                pct_rec = (valor / rec_mes * 100) if rec_mes > 0 else 0
                rows += f"""
                <div style="padding:.55rem 0;border-bottom:1px solid var(--border);">
                  <div style="display:flex;justify-content:space-between;gap:.6rem;align-items:baseline;">
                    <div style="min-width:0;">
                      <span style="color:var(--text3);font-weight:700;font-size:.72rem;margin-right:.35rem;">#{i}</span>
                      <span class="dash-row-t">{ic or '📌'} {html.escape(str(desc))}</span>
                      <div class="dash-row-s">{html.escape(str(cat or 'Sem categoria'))} · {fmt_data_pt(str(data))}</div>
                    </div>
                    <div style="text-align:right;white-space:nowrap;">
                      <b style="color:{VERMELHO};font-size:.85rem;">{fmt(valor)}</b>
                      <div class="dash-row-s">{pct_rec:.1f}% da receita</div>
                    </div>
                  </div>
                  <div class="dash-progress" style="height:4px;margin-top:.4rem;"><div style="width:{valor / maior * 100:.0f}%;background:{VERMELHO}aa;"></div></div>
                </div>"""
            st.html(f'<div class="glass-card" style="padding:.4rem 1rem;">{rows}</div>')
        else:
            st.info("Sem gastos neste mês.")

    st.html("<div style='height:.6rem'></div>")

    # ══════════════════════════════════════════════════════════════════════
    # 7. SEÇÕES DETALHADAS (colapsáveis)
    # ══════════════════════════════════════════════════════════════════════
    with st.expander("💚 Saúde Financeira e Regra 50-30-20", expanded=False):
        col_sc, col_rule = st.columns(2, gap="large")
        with col_sc:
            fig = go.Figure(go.Indicator(
                mode="gauge+number", value=score,
                number=dict(font=dict(size=46, color="#f0f2f5")),
                gauge=dict(
                    axis=dict(range=[0, 100], tickcolor="#5a6478", tickfont=dict(color="#5a6478", size=10)),
                    bar=dict(color=score_cor, thickness=0.28), bgcolor="rgba(255,255,255,0.04)", borderwidth=0,
                    steps=[dict(range=[0, 40], color="rgba(255,75,110,0.08)"),
                           dict(range=[40, 70], color="rgba(245,158,11,0.08)"),
                           dict(range=[70, 100], color="rgba(0,212,170,0.08)")],
                ),
                title=dict(text=f"<b>{score_label}</b>", font=dict(size=14, color=score_cor)),
            ))
            fig.update_layout(paper_bgcolor="rgba(0,0,0,0)", font=dict(family="Inter"), height=250,
                              margin=dict(l=30, r=30, t=50, b=10))
            _chart(fig, "dash_score")

        with col_rule:
            sec("📐", "Regra 50-30-20" + get_tooltip("regra503020"))
            regra = calcular_50_30_20(conn, prefixo_mes, rec_mes)
            for nome, chave, cor in [("🏠 Necessidades", "necessidades", AZUL),
                                     ("🎮 Desejos", "desejos", ROXO),
                                     ("💰 Prioridades", "prioridades", VERDE)]:
                d = regra[chave]
                ok = d["pct"] <= d["ideal"] + 5 if chave != "prioridades" else d["pct"] >= d["ideal"] - 5
                st.html(
                    f'<div class="rule-bar-wrap"><div class="rule-bar-label">'
                    f'<span class="rule-bar-name">{nome} {"✅" if ok else "⚠️"}</span>'
                    f'<span class="rule-bar-vals">{d["pct"]:.0f}% real · {d["ideal"]}% ideal · {fmt(d["valor"])}</span>'
                    f'</div><div class="rule-bar-bg"><div class="rule-bar-fill" style="width:{min(d["pct"], 100)}%;background:{cor};"></div>'
                    f'<div class="rule-bar-ideal" style="left:{d["ideal"]}%;"></div></div></div>'
                )
            if rec_mes > 0:
                pct_livre = max(0, 100 - regra["necessidades"]["pct"] - regra["desejos"]["pct"])
                valor_livre = max(0, rec_mes * pct_livre / 100 - simples_mes)
                st.html(f"""
                <div style="background:rgba(0,212,170,.06);border:1px solid rgba(0,212,170,.15);border-radius:10px;
                            padding:.7rem 1rem;margin-top:.5rem;display:flex;justify-content:space-between;">
                  <span style="font-size:.78rem;color:#8b95a5;">Disponível para investir/guardar</span>
                  <b style="font-size:.92rem;color:{VERDE};">{fmt(valor_livre)}</b>
                </div>""")

    with st.expander(f"📅 Visão Anual {ano_sel}", expanded=False):
        meses = [MESES_PT[m][:3] for m in range(1, 13)]
        r_ano = [D["mensal"].get(f"{ano_sel}-{m:02d}", (0, 0))[0] for m in range(1, 13)]
        d_ano = [D["mensal"].get(f"{ano_sel}-{m:02d}", (0, 0))[1] for m in range(1, 13)]
        saldos = [r - d - r * taxa_simples for r, d in zip(r_ano, d_ano)]
        acum, s = [], 0.0
        for v in saldos:
            s += v
            acum.append(s)
        ativos = [(meses[i], saldos[i]) for i in range(12) if r_ano[i] or d_ano[i]]

        fig = go.Figure()
        fig.add_trace(go.Bar(x=meses, y=r_ano, name="Receitas", marker=dict(color=VERDE, cornerradius=4)))
        fig.add_trace(go.Bar(x=meses, y=d_ano, name="Despesas", marker=dict(color=VERMELHO, cornerradius=4)))
        fig.add_trace(go.Scatter(x=meses, y=acum, name="Resultado acumulado", mode="lines+markers",
                                 line=dict(color=AZUL, width=2.2)))
        fig.update_layout(**_layout(height=300, barmode="group",
                                    xaxis=dict(showgrid=False),
                                    yaxis=dict(showgrid=True, gridcolor=GRID, tickprefix="R$ ")))
        fig.update_traces(hovertemplate="%{x}: R$ %{y:,.2f}<extra>%{fullData.name}</extra>")
        _chart(fig, "dash_anual")

        if ativos:
            melhor = max(ativos, key=lambda x: x[1])
            pior = min(ativos, key=lambda x: x[1])
            st.html(f"""
            <div class="dash-mini-grid">
              <div class="dash-mini"><div class="dash-stat-l">Receita anual</div><div class="dash-stat-v" style="color:{VERDE}">{fmt(sum(r_ano))}</div></div>
              <div class="dash-mini"><div class="dash-stat-l">Despesa anual</div><div class="dash-stat-v" style="color:{VERMELHO}">{fmt(sum(d_ano))}</div></div>
              <div class="dash-mini"><div class="dash-stat-l">Despesa média/mês</div><div class="dash-stat-v" style="color:{AMBAR}">{fmt(sum(d_ano) / len(ativos))}</div></div>
              <div class="dash-mini"><div class="dash-stat-l">Melhor mês</div><div class="dash-stat-v" style="color:{VERDE}">{melhor[0]} · {fmt(melhor[1])}</div></div>
              <div class="dash-mini"><div class="dash-stat-l">Pior mês</div><div class="dash-stat-v" style="color:{VERMELHO}">{pior[0]} · {fmt(pior[1])}</div></div>
            </div>""")

    with st.expander("🏅 Conquistas e ⚡ Lançamento Rápido", expanded=False):
        streak = _streak(D["datas_reg"], hoje)
        if streak > 0:
            st.html(streak_bar(streak, "dias seguidos registrando!"))

        badges = []
        if balanco_mes > 0 and desp_mes > 0:
            badges.append(("💰", "Poupador", "Fechando o mês no azul", AZUL))
        if cobertura >= 3:
            badges.append(("🛡️", "Blindado", f"{cobertura:.1f} meses de reserva", ROXO))
        if taxa_poup >= 20:
            badges.append(("🎯", "Meta 20%", f"Poupando {taxa_poup:.0f}% da receita", VERDE))
        if score >= 80:
            badges.append(("🌟", "Finanças de Elite", f"Score {score}/100", AMBAR))
        if len(D["tx_mes"]) >= 20:
            badges.append(("📋", "Detalhista", f"{len(D['tx_mes'])} registros no mês", "#06b6d4"))
        if badges:
            st.html('<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:.6rem;margin:.6rem 0;">'
                    + "".join(badge_card(*b) for b in badges) + "</div>")

        _atalhos(conn, hoje)


# ══════════════════════════════════════════════════════════════════════════════
# ATALHOS (fragmento: interações não recarregam o dashboard inteiro)
# ══════════════════════════════════════════════════════════════════════════════
def _form_atalho(conn, key):
    cats = {f"{r[1]} {r[2]}": r[0] for r in conn.execute("SELECT id, icone, nome FROM categorias ORDER BY nome").fetchall()}
    conts = {f"{r[1]} {r[2]}": r[0] for r in conn.execute("SELECT id, icone, nome FROM contas ORDER BY nome").fetchall()}
    if not cats or not conts:
        st.info("Cadastre ao menos uma categoria e uma conta para criar atalhos.")
        return
    with st.form(key, clear_on_submit=True):
        c1, c2 = st.columns([3, 1])
        desc = c1.text_input("Descrição", placeholder="Ex: Cafezinho")
        ic = c2.selectbox("Ícone", ["☕", "🚗", "🍔", "💊", "📱", "🍺", "🎫", "⛽", "🛒"])
        val = st.number_input("Valor padrão (R$)", min_value=0.01, step=1.0, value=10.0, format="%.2f")
        cat = st.selectbox("Categoria", list(cats))
        conta = st.selectbox("Conta", list(conts))
        if st.form_submit_button("Salvar atalho", type="primary", width="stretch"):
            if not desc.strip():
                st.warning("Informe uma descrição.")
                return
            conn.execute(
                "INSERT INTO atalhos (descricao,valor,categoria_id,conta_id,icone,tipo) VALUES (?,?,?,?,?,?)",
                (desc.strip(), val, cats[cat], conts[conta], ic, "despesa"),
            )
            conn.commit()
            st.rerun(scope="fragment")


@st.fragment
def _atalhos(conn, hoje):
    sec("⚡", "Lançamento Rápido (1 clique)")
    atalhos = conn.execute(
        "SELECT a.id, a.descricao, a.valor, a.icone, a.tipo, co.nome, a.categoria_id, a.conta_id "
        "FROM atalhos a LEFT JOIN contas co ON a.conta_id = co.id ORDER BY a.id"
    ).fetchall()

    if not atalhos:
        st.caption("Crie atalhos para gastos frequentes e registre-os com um único clique.")
        _form_atalho(conn, "form_primeiro_atalho")
        return

    n_cols = min(len(atalhos) + 1, 6)
    cols = st.columns(n_cols)
    for i, a in enumerate(atalhos):
        with cols[i % n_cols]:
            if st.button(f"{a[3]} {a[1]}\n\n{fmt(a[2])}", key=f"btn_at_{a[0]}", help=f"Lançar em {a[5] or 'conta'}", width="stretch"):
                conn.execute(
                    "INSERT INTO transacoes (tipo,descricao,valor,data,categoria_id,conta_id,is_transferencia) VALUES (?,?,?,?,?,?,0)",
                    (a[4], a[1], a[2], hoje.isoformat(), a[6], a[7]),
                )
                conn.commit()
                clear_cache_transacoes()
                _carregar_dados.clear()
                st.toast(f"⚡ {a[1]} · {fmt(a[2])} lançado!")
                st.rerun(scope="app")
    with cols[len(atalhos) % n_cols]:
        with st.popover("⚙️ Gerenciar", width="stretch"):
            st.markdown("**Novo atalho**")
            _form_atalho(conn, "form_novo_atalho")
            st.divider()
            st.markdown("**Atalhos existentes**")
            for a in atalhos:
                c1, c2 = st.columns([5, 1], vertical_alignment="center")
                c1.write(f"{a[3]} {a[1]} — {fmt(a[2])}")
                if c2.button("🗑️", key=f"del_at_{a[0]}"):
                    conn.execute("DELETE FROM atalhos WHERE id=?", (a[0],))
                    conn.commit()
                    st.rerun(scope="fragment")
