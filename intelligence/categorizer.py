"""
intelligence/categorizer.py — Categorização automática de transações.

Ordem de decisão:
  1. Mapeamentos aprendidos com o usuário (tabela mapeamento_categorias)
  2. Dicionário padrão de palavras-chave
  3. (opcional) IA Gemini — via sugerir_categoria(..., usar_ia=True) ou categorizar_lote()

Melhorias v2:
  • Comparação por PALAVRA INTEIRA e sem acentos ("bar" não casa mais com "barbearia",
    "99" não casa com qualquer valor que contenha 99).
  • Prefere o termo mais específico (mais longo) quando vários casam.
  • Respeita o tipo da transação (receita/despesa).
  • Aprendizado guarda a expressão significativa (até 2 palavras), ignorando ruído
    bancário (PIX, COMPRA, datas, códigos).
  • Carrega mapeamentos/categorias uma única vez por lote (sem N+1 consultas).
"""
from __future__ import annotations

import re
import unicodedata

# Mapeamento padrão de palavras-chave → nome da categoria
DEFAULT_MAPPINGS = {
    # Alimentação
    "supermercado": "Alimentação", "mercado": "Alimentação", "padaria": "Alimentação",
    "restaurante": "Alimentação", "lanchonete": "Alimentação", "ifood": "Alimentação",
    "rappi": "Alimentação", "uber eats": "Alimentação", "acougue": "Alimentação",
    "hortifruti": "Alimentação", "cafe": "Alimentação", "almoco": "Alimentação",
    "jantar": "Alimentação", "pizza": "Alimentação", "pizzaria": "Alimentação", "hamburguer": "Alimentação",
    "pao": "Alimentação", "feira": "Alimentação", "atacadao": "Alimentação", "assai": "Alimentação",
    "carrefour": "Alimentação", "pao de acucar": "Alimentação", "mcdonalds": "Alimentação", "burger king": "Alimentação",
    # Transporte
    "uber": "Transporte", "99app": "Transporte", "99 pop": "Transporte", "99pop": "Transporte", "99 taxi": "Transporte",
    "combustivel": "Transporte", "gasolina": "Transporte", "etanol": "Transporte", "posto": "Transporte",
    "estacionamento": "Transporte", "pedagio": "Transporte", "sem parar": "Transporte", "onibus": "Transporte",
    "metro": "Transporte", "passagem": "Transporte", "bilhete unico": "Transporte", "shell": "Transporte",
    "ipiranga": "Transporte", "petrobras": "Transporte",
    # Saúde
    "farmacia": "Saúde", "drogaria": "Saúde", "drogasil": "Saúde", "raia": "Saúde", "pague menos": "Saúde",
    "medico": "Saúde", "consulta": "Saúde", "exame": "Saúde", "hospital": "Saúde", "laboratorio": "Saúde",
    "dentista": "Saúde", "plano de saude": "Saúde", "unimed": "Saúde", "academia": "Saúde", "smartfit": "Saúde",
    # Assinaturas
    "netflix": "Assinaturas", "spotify": "Assinaturas", "disney": "Assinaturas", "amazon prime": "Assinaturas",
    "prime video": "Assinaturas", "hbo": "Assinaturas", "max": "Assinaturas", "youtube": "Assinaturas",
    "globoplay": "Assinaturas", "deezer": "Assinaturas", "icloud": "Assinaturas", "google one": "Assinaturas",
    "chatgpt": "Assinaturas", "internet": "Assinaturas", "celular": "Assinaturas", "vivo": "Assinaturas",
    "claro": "Assinaturas", "tim": "Assinaturas",
    # Moradia
    "aluguel": "Moradia", "condominio": "Moradia", "luz": "Moradia", "energia": "Moradia", "enel": "Moradia",
    "cemig": "Moradia", "copel": "Moradia", "agua": "Moradia", "sabesp": "Moradia", "gas": "Moradia",
    "iptu": "Moradia",
    # Educação
    "faculdade": "Educação", "curso": "Educação", "escola": "Educação", "livro": "Educação",
    "livraria": "Educação", "udemy": "Educação", "alura": "Educação", "mensalidade": "Educação",
    # Lazer
    "cinema": "Lazer", "show": "Lazer", "viagem": "Lazer", "hotel": "Lazer", "airbnb": "Lazer",
    "bar": "Lazer", "festa": "Lazer", "ingresso": "Lazer", "steam": "Lazer", "playstation": "Lazer",
    # Roupas
    "roupa": "Roupas", "calcado": "Roupas", "tenis": "Roupas", "camiseta": "Roupas",
    "renner": "Roupas", "c&a": "Roupas", "riachuelo": "Roupas", "zara": "Roupas", "shein": "Roupas",
    # Receitas
    "salario": "Salário", "pro labore": "Salário", "freelance": "Freelance", "dividendo": "Investimentos",
    "rendimento": "Investimentos", "juros": "Investimentos", "pix recebido": "Outros (Receita)",
}

# Palavras que não identificam o estabelecimento (ruído de extrato bancário)
STOPWORDS = {
    "pix", "ted", "doc", "compra", "pagamento", "pagto", "pgto", "debito", "credito", "cartao",
    "transferencia", "enviado", "enviada", "recebido", "recebida", "parcela", "parc", "loja", "ltda",
    "eireli", "com", "br", "www", "de", "da", "do", "das", "dos", "em", "no", "na", "para", "e", "a", "o",
    "sa", "me", "epp", "online", "app", "brasil", "sao", "paulo", "rio",
}


def normalizar(texto: str) -> str:
    """Minúsculas, sem acentos, só letras/números/&/espaço."""
    t = unicodedata.normalize("NFKD", str(texto or "")).encode("ascii", "ignore").decode("ascii").lower()
    t = re.sub(r"[^a-z0-9& ]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _posicao(termo_norm: str, desc_norm: str) -> int:
    """Posição do termo como palavra(s) inteira(s) na descrição, ou -1."""
    if not termo_norm:
        return -1
    m = re.search(rf"(?<![a-z0-9]){re.escape(termo_norm)}(?![a-z0-9])", desc_norm)
    return m.start() if m else -1


def _casa(termo_norm: str, desc_norm: str) -> bool:
    return _posicao(termo_norm, desc_norm) >= 0


class Categorizador:
    """Carrega categorias e mapeamentos uma vez e categoriza várias descrições rapidamente."""

    def __init__(self, conn):
        self.conn = conn
        cats = conn.execute("SELECT id, nome, COALESCE(tipo,'ambos') FROM categorias").fetchall()
        self.categorias = [(int(c[0]), str(c[1]), str(c[2])) for c in cats]
        self.tipo_cat = {c[0]: c[2] for c in self.categorias}
        self.nome_para_id = {normalizar(c[1]): c[0] for c in self.categorias}
        maps = conn.execute("SELECT palavra, categoria_id FROM mapeamento_categorias").fetchall()
        # Mais longos primeiro = mais específicos
        self.aprendidos = sorted(
            ((normalizar(p), int(cid)) for p, cid in maps if p and cid is not None),
            key=lambda x: -len(x[0]),
        )
        self.padrao = sorted(((normalizar(k), v) for k, v in DEFAULT_MAPPINGS.items()), key=lambda x: -len(x[0]))

    def _tipo_ok(self, cat_id, tipo):
        return tipo is None or self.tipo_cat.get(cat_id, "ambos") in (tipo, "ambos")

    def sugerir(self, descricao: str, tipo: str | None = None):
        d = normalizar(descricao)
        if not d:
            return None, None
        for termo, cat_id in self.aprendidos:
            if cat_id in self.tipo_cat and self._tipo_ok(cat_id, tipo) and _casa(termo, d):
                return cat_id, self._nome(cat_id)
        # Dicionário padrão: vence o termo que aparece PRIMEIRO (normalmente o estabelecimento);
        # empate → o mais longo (mais específico)
        melhor = None
        for termo, cat_nome in self.padrao:
            pos = _posicao(termo, d)
            if pos < 0:
                continue
            cat_id = self.nome_para_id.get(normalizar(cat_nome))
            if cat_id and self._tipo_ok(cat_id, tipo):
                chave = (pos, -len(termo))
                if melhor is None or chave < melhor[0]:
                    melhor = (chave, cat_id)
        if melhor:
            return melhor[1], self._nome(melhor[1])
        return None, None

    def _nome(self, cat_id):
        return next((c[1] for c in self.categorias if c[0] == cat_id), None)

    def categoria_padrao(self, tipo: str):
        """Categoria genérica de fallback ('Outros' do tipo, se existir)."""
        candidatos = [c for c in self.categorias if c[2] in (tipo, "ambos")] or self.categorias
        for c in candidatos:
            if "outro" in normalizar(c[1]):
                return c[0]
        return candidatos[0][0] if candidatos else None


def sugerir_categoria(conn, descricao, tipo=None, usar_ia=False):
    """
    Sugere uma categoria para a descrição.
    Retorna (categoria_id, nome_categoria) ou (None, None).
    usar_ia=True consulta o Gemini quando as regras locais não encontram nada.
    """
    cat = Categorizador(conn)
    cid, nome = cat.sugerir(descricao, tipo)
    if cid or not usar_ia:
        return cid, nome
    try:
        from intelligence.ai import categorizar_lote_ia
        res = categorizar_lote_ia([(str(descricao), tipo or "despesa")], cat.categorias)
        cid = res.get(str(descricao))
        return (cid, cat._nome(cid)) if cid else (None, None)
    except Exception:  # noqa: BLE001
        return None, None


def categorizar_lote(conn, itens, usar_ia=True):
    """
    itens: lista de (descricao, tipo). Retorna ({descricao: categoria_id}, n_por_ia).
    Regras locais primeiro; o que sobrar vai em lote único para a IA.
    """
    cat = Categorizador(conn)
    resultado, pendentes = {}, []
    for desc, tipo in itens:
        cid, _ = cat.sugerir(desc, tipo)
        if cid:
            resultado[desc] = cid
        else:
            pendentes.append((desc, tipo))
    n_ia = 0
    if usar_ia and pendentes:
        try:
            from intelligence.ai import categorizar_lote_ia
            via_ia = categorizar_lote_ia(pendentes, cat.categorias)
            for desc, tipo in pendentes:
                cid = via_ia.get(desc)
                if cid and cat._tipo_ok(cid, tipo):
                    resultado[desc] = cid
                    n_ia += 1
        except Exception:  # noqa: BLE001
            pass
    for desc, tipo in itens:
        resultado.setdefault(desc, cat.categoria_padrao(tipo))
    return resultado, n_ia


def _expressao_chave(descricao: str) -> str | None:
    """Extrai até 2 palavras significativas (ignora ruído bancário, números e códigos)."""
    palavras = [
        p for p in normalizar(descricao).split()
        if len(p) >= 3 and p not in STOPWORDS and not any(ch.isdigit() for ch in p)
    ]
    if not palavras:
        return None
    return " ".join(palavras[:2])


def aprender_categoria(conn, descricao, categoria_id):
    """Salva o mapeamento para aprender com o usuário."""
    chave = _expressao_chave(descricao)
    if not chave or categoria_id is None:
        return
    if getattr(conn, "is_postgres", False):
        conn.execute(
            "INSERT INTO mapeamento_categorias (palavra, categoria_id) VALUES (?,?) "
            "ON CONFLICT (palavra) DO UPDATE SET categoria_id = EXCLUDED.categoria_id",
            (chave, int(categoria_id)),
        )
    else:
        conn.execute(
            "INSERT OR REPLACE INTO mapeamento_categorias (palavra, categoria_id) VALUES (?,?)",
            (chave, int(categoria_id)),
        )
    conn.commit()
