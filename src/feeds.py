#!/usr/bin/env python3
"""Coleta de notícias a partir de feeds RSS/Atom e arquivos OPML (Semana 2).

Usado tanto para a seção Notícias quanto para a seção da DW (Deutsch üben).
"""
import collections
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import xml.etree.ElementTree as ET

from urllib.parse import urlsplit, urlunsplit
import html
import json
import re
import feedparser
from bs4 import BeautifulSoup
from readability import Document
from .config import resolver_caminho

TAGS_PERMITIDAS = {"p", "h2", "h3", "h4", "ul", "ol", "li", "blockquote", "b", "i", "em", "strong", "sup", "sub", "br"}
BLOCOS = ["p", "h2", "h3", "h4", "ul", "ol", "blockquote"]
UTC = dt.timezone.utc

PADRAO = {
    "feeds": [], "opml": [],
    "por_feed": 2,          # máx. de itens por feed
    "max_total": 12,        # máx. de itens na seção (revezando entre os feeds)
    "dias": 7,              # só entradas publicadas nos últimos N dias (0 = sem limite)
    "max_caracteres": 8000,
    "min_caracteres": 500,  # abaixo disso tenta o resumo do feed e usa o mais longo
    "lang": "pt",
    "sufixo_url": None,     # ex.: "lm" -> tenta primeiro <url-do-item>/lm/ (DW: manuscrito)
    "extrator": None,       # "dw" = lê o manuscrito do JSON embutido em vez de usar o readability
}


# ---------------------------------------------------------------- fontes (RSS + OPML)

def ler_opml(sessao, fonte):
    """Lê um .opml (caminho local ou URL). Devolve [(nome, url_do_feed)], incluindo pastas aninhadas."""
    if fonte.startswith(("http://", "https://")):
        r = sessao.get(fonte, timeout=30)
        r.raise_for_status()
        dados = r.content
    else:
        dados = resolver_caminho(fonte).read_bytes()
    raiz = ET.fromstring(dados)
    return [(o.get("title") or o.get("text"), o.get("xmlUrl"))
            for o in raiz.iter("outline") if o.get("xmlUrl")]


def carregar_feeds(sessao, cfg):
    """Une feeds listados diretamente e feeds vindos de OPML, sem duplicatas. [(nome|None, url)]"""
    brutos = []
    for f in cfg["feeds"]:
        brutos.append((None, f) if isinstance(f, str) else (f.get("nome"), f["url"]))
    for fonte in cfg["opml"]:
        try:
            achados = ler_opml(sessao, fonte)
            print(f"  OPML {fonte}: {len(achados)} feed(s)")
            brutos += achados
        except Exception as e:  # noqa: BLE001
            print(f"  OPML {fonte}: ERRO ({e})")
    vistos, saida = set(), []
    for nome, url in brutos:
        if url not in vistos:
            vistos.add(url)
            saida.append((nome, url))
    return saida


def ler_feed(sessao, url):
    r = sessao.get(url, timeout=30)
    r.raise_for_status()
    return feedparser.parse(r.content)


# ---------------------------------------------------------------- texto

def data_entrada(e):
    t = e.get("published_parsed") or e.get("updated_parsed")
    return dt.datetime(*t[:6], tzinfo=UTC) if t else None


def texto_da_entrada(e):
    """HTML que o próprio feed traz (conteúdo completo, se houver; senão o resumo)."""
    if e.get("content"):
        return e["content"][0].get("value", "")
    return e.get("summary", "")


def limpar_generico(fragmento, max_chars):
    """HTML qualquer (saída do readability ou resumo de feed) -> blocos simples para e-ink."""
    if not fragmento:
        return "", 0
    # Converte múltiplos <br> consecutivos de feeds em parágrafos semânticos reais
    fragmento = re.sub(r'(?:<br\s*/?>[\s\r\n]*){2,}', '</p><p>', fragmento)
    soup = BeautifulSoup(fragmento, "lxml")
    saida, total = [], 0
    for no in soup.find_all(BLOCOS):
        if no.find_parent(["p", "ul", "ol", "blockquote"]):
            continue  # já vai dentro do bloco pai
        for t in no.find_all(True):
            if t.name not in TAGS_PERMITIDAS:
                t.unwrap()
            else:
                t.attrs = {}
        no.attrs = {}

        # Remove <br> consecutivos residuais dentro do nó
        for br in list(no.find_all("br")):
            prox = br.next_sibling
            while prox and isinstance(prox, str) and not prox.strip():
                prox = prox.next_sibling
            if prox and getattr(prox, "name", None) == "br":
                br.extract()

        # Remove quebras <br> e espaços vazios nas extremidades do bloco
        while no.contents:
            primeiro = no.contents[0]
            if getattr(primeiro, "name", None) == "br":
                primeiro.extract()
            elif isinstance(primeiro, str) and not primeiro.strip():
                primeiro.extract()
            else:
                break
        while no.contents:
            ultimo = no.contents[-1]
            if getattr(ultimo, "name", None) == "br":
                ultimo.extract()
            elif isinstance(ultimo, str) and not ultimo.strip():
                ultimo.extract()
            else:
                break

        texto = no.get_text(strip=True).replace("\xa0", " ").strip()
        if len(texto) < 2:
            continue
        total += len(texto)
        saida.append((no.name, str(no)))
        if total >= max_chars and no.name == "p":
            break
    while saida and saida[-1][0] in ("h2", "h3", "h4"):
        saida.pop()
    return "\n".join(h for _, h in saida), total


def url_com_sufixo(url, sufixo):
    """'.../l-123' + 'lm' -> '.../l-123/lm' (sem barra final; ignora query/fragmento; não duplica)."""
    p = urlsplit(url)
    sufixo = sufixo.strip("/")
    caminho = p.path.rstrip("/")
    if not caminho.endswith("/" + sufixo):
        caminho += "/" + sufixo
    return urlunsplit((p.scheme, p.netloc, caminho, "", ""))


_APOLLO = "window.__APOLLO_STATE__="
_JSON_LD_RE = re.compile(
    r"<script[^>]*\btype\s*=\s*[\"']application/ld\+json[\"'][^>]*>(.*?)</script>",
    re.I | re.S,
)
_TIPOS_ARTIGO_LD = {
    "article", "newsarticle", "blogposting", "reportagenewsarticle",
    "analysisnewsarticle", "opinionnewsarticle", "scholarlyarticle", "techarticle",
}


def _coletar_corpos_json_ld(nodo, saida):
    """Percorre recursivamente estruturas JSON-LD (incluindo listas e @graph) buscando articleBody."""
    if isinstance(nodo, list):
        for item in nodo:
            _coletar_corpos_json_ld(item, saida)
        return
    if not isinstance(nodo, dict):
        return

    corpo = nodo.get("articleBody")
    if isinstance(corpo, str) and corpo.strip():
        saida.append(corpo.strip())
    else:
        tipos = nodo.get("@type")
        if isinstance(tipos, str):
            tipos = [tipos]
        elif not isinstance(tipos, list):
            tipos = []
        if any(str(t).rsplit("/", 1)[-1].casefold() in _TIPOS_ARTIGO_LD for t in tipos):
            texto_alt = nodo.get("text")
            if isinstance(texto_alt, str) and texto_alt.strip():
                saida.append(texto_alt.strip())

    for chave, valor in nodo.items():
        if chave != "articleBody" and isinstance(valor, (dict, list)):
            _coletar_corpos_json_ld(valor, saida)


def _extrair_json_ld(html_bruto, max_chars):
    """Extrai o maior articleBody presente em blocos <script type='application/ld+json'>."""
    if not html_bruto or "application/ld+json" not in html_bruto.lower():
        return "", 0

    corpos = []
    for m in _JSON_LD_RE.finditer(html_bruto):
        trecho = m.group(1).strip()
        if not trecho:
            continue
        try:
            dados = json.loads(trecho, strict=False)
        except ValueError:
            try:
                dados = json.loads(html.unescape(trecho), strict=False)
            except ValueError:
                continue
        _coletar_corpos_json_ld(dados, corpos)

    if not corpos:
        return "", 0

    melhor = max(corpos, key=len)
    melhor_unescaped = html.unescape(melhor).strip()
    if "<p" in melhor_unescaped.lower():
        fragmento = melhor_unescaped
    else:
        paragrafos = [p.strip() for p in re.split(r"\r?\n+", melhor_unescaped) if p.strip()]
        fragmento = "".join(f"<p>{html.escape(p)}</p>" for p in paragrafos)
    return limpar_generico(fragmento, max_chars)


def extrair_html_artigo(html_bruto, max_chars, url=None, retornar_doc=False):
    """Combina Readability e fallback JSON-LD (articleBody) contra truncamento por soft-paywall."""
    doc = Document(html_bruto, url=url) if url else Document(html_bruto)
    corpo_rd, chars_rd = limpar_generico(doc.summary(html_partial=True), max_chars)
    corpo_ld, chars_ld = _extrair_json_ld(html_bruto, max_chars)

    if chars_ld >= 300 and (chars_rd < 500 or chars_ld > chars_rd * 1.3):
        corpo, total = corpo_ld, chars_ld
    else:
        corpo, total = corpo_rd, chars_rd

    if retornar_doc:
        return corpo, total, doc
    return corpo, total


def _extrair_pagina(sessao, url, max_chars):
    r = sessao.get(url, timeout=30)
    r.raise_for_status()
    if not r.encoding or r.encoding.lower() == "iso-8859-1":
        r.encoding = r.apparent_encoding
    return extrair_html_artigo(r.text, max_chars, url=url)


def _vocabulario_dw(estado, licao, manuscrito):
    """Glossário da lição: [(palavra, definição)]. A palavra vem do próprio registro `Knowledge`
    (campo name/title) ou, se não houver, do `data-title` marcado no manuscrito."""
    marcadas = []
    for s in BeautifulSoup(manuscrito, "lxml").select("span[data-title]"):
        t = s["data-title"].strip()
        if t and t not in marcadas:
            marcadas.append(t)

    refs = [r["__ref"] for r in licao.get("knowledges") or [] if isinstance(r, dict) and "__ref" in r]
    if not refs:   # plano B: todos os Knowledge do estado
        refs = [k for k in estado if k.startswith("Knowledge:")]

    itens = []
    for chave in refs:
        k = estado.get(chave) or {}
        definicao = " ".join(BeautifulSoup(k.get("text") or "", "lxml").get_text(" ").split())
        palavra = (k.get("name") or k.get("title") or "").strip()
        if definicao or palavra:
            itens.append([palavra, definicao])

    # sem nome no registro: usa os data-title, só se a contagem bater (senão o pareamento seria chute)
    if itens and not any(p for p, _ in itens) and len(itens) == len(marcadas):
        for item, titulo in zip(itens, marcadas):
            item[0] = titulo
    return itens


def _html_vocabulario(itens):
    if not itens:
        return ""
    li = "".join(
        "<li>" + (f"<b>{html.escape(p)}</b>" if p else "")
        + (" — " if p and d else "") + html.escape(d) + "</li>"
        for p, d in itens)
    return f"<h2>Vokabeln</h2><ul>{li}</ul>"


def _manuscrito_dw(sessao, url, max_chars):
    """learngerman.dw.com é um app React: o texto vem no JSON embutido (__APOLLO_STATE__)."""
    m = re.search(r"/l-(\d+)", url)
    if not m:
        return "", 0
    r = sessao.get(url, timeout=30)
    r.raise_for_status()
    i = r.text.find(_APOLLO)
    if i < 0:
        return "", 0
    estado, _ = json.JSONDecoder().raw_decode(r.text[i + len(_APOLLO):])
    licao = estado.get(f"Lesson:{m.group(1)}") or {}
    manuscrito = licao.get("manuscript") or ""
    corpo, total = limpar_generico(manuscrito, max_chars)
    if total:
        vocab = _vocabulario_dw(estado, licao, manuscrito)
        print(f"    vocabulário: {len(vocab)} entrada(s)")
        corpo += "\n" + _html_vocabulario(vocab)
    return corpo, total

def obter_item(sessao, entrada, nome, cfg):
    """Baixa a página da entrada e extrai o texto; se falhar/curto, usa o que o feed trouxe."""
    url = entrada.get("link")
    titulo = (entrada.get("title") or "").strip()
    if not url or not titulo:
        return None

    # Candidatas em ordem de preferência: versão com sufixo (manuscrito), depois a página original.
    candidatas = []
    if cfg.get("sufixo_url"):
        candidatas.append(url_com_sufixo(url, cfg["sufixo_url"]))
    candidatas.append(url)

    extrair = _manuscrito_dw if cfg.get("extrator") == "dw" else _extrair_pagina

    corpo, total = "", 0
    for u in candidatas:
        try:
            c, t = extrair(sessao, u, cfg["max_caracteres"])
            print(f"    tentou {u} -> {t} chars")
        except Exception as e:  # noqa: BLE001 — tenta a próxima
            print(f"    tentou {u} -> falhou ({e})")
            continue
        if t > total:
            corpo, total = c, t
        if total >= cfg["min_caracteres"]:
            break

    if cfg.get("extrator") == "dw":
        if total < cfg["min_caracteres"]:
            c2, t2 = limpar_generico(texto_da_entrada(entrada), cfg["max_caracteres"])
            if t2 > total:
                corpo, total = c2, t2
    else:
        # Compara também com o HTML do próprio feed (content:encoded) para não perder texto completo para teaser de paywall
        c_feed, t_feed = limpar_generico(texto_da_entrada(entrada), cfg["max_caracteres"])
        if (total < cfg["min_caracteres"] or t_feed > total * 1.2) and t_feed > total:
            corpo, total = c_feed, t_feed
    if total < 150:
        return None
    d = data_entrada(entrada)
    return {"fonte": nome, "titulo": titulo, "url": url, "html": corpo, "chars": total,
            "data": d.strftime("%d/%m/%Y") if d else "", "lang": cfg["lang"]}


# ---------------------------------------------------------------- coleta

def coletar_noticias(sessao, cfg_usuario, usados_urls, agora):
    """Devolve lista de itens, revezando entre os feeds até `max_total`. Atualiza `usados_urls`."""
    cfg = {**PADRAO, **cfg_usuario}
    limite = agora - dt.timedelta(days=cfg["dias"]) if cfg["dias"] else None
    minimo = dt.datetime.min.replace(tzinfo=UTC)

    fontes = carregar_feeds(sessao, cfg)
    if not fontes:
        return []

    def _carregar_um_feed(par):
        nome_cfg, url = par
        try:
            return nome_cfg, url, ler_feed(sessao, url), None
        except Exception as e:  # noqa: BLE001
            return nome_cfg, url, None, e

    if len(fontes) > 1:
        with ThreadPoolExecutor(max_workers=min(6, len(fontes))) as pool:
            resultados_feeds = list(pool.map(_carregar_um_feed, fontes))
    else:
        resultados_feeds = [_carregar_um_feed(fontes[0])]

    filas = []
    for nome_cfg, url, feed, erro in resultados_feeds:
        if erro is not None:
            print(f"  {nome_cfg or url}: falha ao ler feed ({erro})")
            continue
        nome = nome_cfg or feed.feed.get("title") or url
        entradas = [(data_entrada(e), e) for e in feed.entries
                    if e.get("link") not in usados_urls]
        entradas = [(d, e) for d, e in entradas if not (limite and d and d < limite)]
        entradas.sort(key=lambda x: x[0] or minimo, reverse=True)
        print(f"  {nome}: {len(entradas)} entrada(s) na janela")
        filas.append({"nome": nome, "fila": collections.deque(e for _, e in entradas), "n": 0})

    itens = []
    while len(itens) < cfg["max_total"]:
        ativos = [f for f in filas if f["fila"] and f["n"] < cfg["por_feed"]]
        if not ativos:
            break
        vagas = cfg["max_total"] - len(itens)
        lote = [(f, f["fila"].popleft()) for f in ativos[:vagas]]
        if len(lote) > 1:
            with ThreadPoolExecutor(max_workers=min(6, len(lote))) as pool:
                obtidos = list(pool.map(lambda par: (par[0], obter_item(sessao, par[1], par[0]["nome"], cfg)), lote))
        else:
            f0, ent0 = lote[0]
            obtidos = [(f0, obter_item(sessao, ent0, f0["nome"], cfg))]

        for f, item in obtidos:
            if len(itens) >= cfg["max_total"]:
                break
            if item and item["url"] not in usados_urls:
                itens.append(item)
                usados_urls.add(item["url"])
                f["n"] += 1
                print(f'  + [{f["nome"]}] {item["titulo"]}  ({item["chars"]} chars)')
    return itens


def validar_feeds(sessao, cfgs):
    """`cfgs`: lista de configs (notícias, DW). Mostra, por feed, se abre e qual a entrada mais recente."""
    fontes = []
    for cfg_usuario in cfgs:
        cfg = {**PADRAO, **cfg_usuario}
        fontes.extend(carregar_feeds(sessao, cfg))
    if not fontes:
        return

    def _checar(par):
        nome, url = par
        try:
            feed = ler_feed(sessao, url)
            datas = [d for d in map(data_entrada, feed.entries) if d]
            recente = max(datas).strftime("%d/%m/%Y") if datas else "sem data"
            marca = "OK  " if feed.entries else "VAZIO"
            return f"  {marca} {nome or feed.feed.get('title') or url}: {len(feed.entries)} entradas, mais recente {recente}"
        except Exception as e:  # noqa: BLE001
            return f"  ERRO {nome or url}: {e}"

    with ThreadPoolExecutor(max_workers=min(6, len(fontes))) as pool:
        for linha in pool.map(_checar, fontes):
            print(linha)
