"""Item uniforme: adaptadores na borda de cada coletor (Wikipédia, notícias/DW, Escolha do editor).

Contrato (campos que o builder usa):
    fonte_id   id da fonte de origem (tema, 'noticias', 'dw', 'editor', 'almanaque'): agrupa nas seções
    fonte      nome de exibição (feed, "Wikipédia", site)  [mantido: o histórico grava este campo]
    rotulo     texto do <p class="tema">
    titulo, titulo_toc, url, html, lang, data
    imagem     None ou {"bytes", "arquivo"}
    credito    HTML interno do rodapé (o builder envolve em <p class="fonte">)
    nota       comentário do editor ('' se não houver)
    pageid     só Wikipédia
Os coletores não mudam; cada função devolve um dict novo com os campos extras.
"""
import html
from urllib.parse import urlsplit

_DIAS = ("segunda-feira", "terça-feira", "quarta-feira", "quinta-feira",
         "sexta-feira", "sábado", "domingo")


def _rotulo(fonte, data):
    return fonte + (f" · {data}" if data else "")


def item_curiosidade(tema, art):
    """(tema, artigo de wikipedia.buscar_artigo) -> item uniforme."""
    u = html.escape(art["url"])
    img_credito = ""
    if art.get("imagem") and art["imagem"].get("arquivo"):
        wiki_prefix = (
            "https://commons.wikimedia.org/wiki/File:"
            if (art.get("lang") == "en" or "en.wikipedia.org" in art.get("url", ""))
            else "https://pt.wikipedia.org/wiki/Ficheiro:"
        )
        link = wiki_prefix + art["imagem"]["arquivo"].replace(" ", "_")
        img_credito = f' Imagem: <a href="{html.escape(link)}">página do arquivo</a> (Wikimedia).'
    return {"fonte_id": tema, "fonte": "Wikipédia", "rotulo": tema,
            "titulo": art["titulo"], "titulo_toc": f'{tema}: {art["titulo"]}',
            "url": art["url"], "html": art["html"], "chars": art["chars"],
            "lang": art.get("lang", "pt"), "data": "", "imagem": art.get("imagem"),
            "credito": f'Fonte: Wikipédia — <a href="{u}">{u}</a> (CC BY-SA 4.0).{img_credito}',
            "nota": art.get("nota", ""), "pageid": art["pageid"]}


def item_externo(fonte_id, it):
    """Item de feeds.coletar_noticias (notícias ou DW) -> item uniforme."""
    u = html.escape(it["url"])
    return {**it, "fonte_id": fonte_id, "rotulo": _rotulo(it["fonte"], it["data"]),
            "titulo_toc": f'{it["fonte"]}: {it["titulo"]}',
            "imagem": None, "credito": f'Fonte: <a href="{u}">{u}</a>', "nota": ""}


def item_editor(it):
    """Item de escolha.coletar_escolhas -> item uniforme (mantém pageid quando existir)."""
    u = html.escape(it["url"])
    img_credito = ""
    if it.get("imagem") and it["imagem"].get("arquivo"):
        link = f"https://{urlsplit(it['url']).netloc}/wiki/File:" + it["imagem"]["arquivo"].replace(" ", "_")
        img_credito = f' Imagem: <a href="{html.escape(link)}">página do arquivo</a> (Wikimedia).'
    licenca = " (CC BY-SA 4.0)." if it.get("wikipedia") else ""
    return {**it, "fonte_id": "editor", "rotulo": _rotulo(it["fonte"], it.get("data")),
            "titulo_toc": f'{it["fonte"]}: {it["titulo"]}',
            "imagem": it.get("imagem"), "nota": it.get("nota", ""),
            "credito": f'Fonte: {html.escape(it["fonte"])} — <a href="{u}">{u}</a>{licenca}{img_credito}'}


def item_almanaque(alm):
    """Transforma a estrutura do coletor em um único item uniforme do capítulo."""
    partes = []
    legenda = alm.get("legenda")
    if legenda and legenda.get("texto"):
        lang = str(legenda.get("lang") or "pt")
        texto = html.escape(legenda["texto"])
        if lang != "pt":
            texto = f'<span lang="{html.escape(lang, quote=True)}">{texto}</span>'
        partes.append(
            f'<p class="legenda">Imagem de {html.escape(legenda["dia"])}: '
            f'{texto}</p>'
        )

    surpresa = alm.get("surpresa")
    if surpresa:
        partes.append("<h2>Surpresa da semana</h2>")
        evento = f'{html.escape(surpresa["ano"])} — {html.escape(surpresa["texto"])}'
        if surpresa.get("url"):
            evento = f'<a href="{html.escape(surpresa["url"], quote=True)}">{evento}</a>'
        partes.append(f"<p>{evento}</p>")
        if surpresa.get("descricao"):
            partes.append(f"<p>{html.escape(surpresa['descricao'])}</p>")

    partes.append("<h2>Dia a dia</h2>")
    for dia in alm.get("dias", []):
        data = dia["data"]
        partes.append(
            f'<h3 class="dia">{html.escape(dia["nome"].capitalize())}, {data.day}</h3>'
        )
        linhas = []
        for categoria in ("evento", "birth", "death"):
            linha = dia["linhas"].get(categoria)
            if not linha:
                continue
            texto = f'{html.escape(linha["ano"])} — {html.escape(linha["texto"])}'
            if linha.get("url"):
                texto = f'<a href="{html.escape(linha["url"], quote=True)}">{texto}</a>'
            linhas.append(f"<li>{texto}</li>")
        if linhas:
            partes.append("<ul>" + "".join(linhas) + "</ul>")

    if alm.get("feriados"):
        partes.append("<h2>Feriados e datas</h2><ul>")
        for feriado in alm["feriados"]:
            data = feriado["data"]
            partes.append(
                f'<li>{data.day}/{data.month} · {html.escape(feriado["texto"])}</li>'
            )
        partes.append("</ul>")

    if alm.get("destaques"):
        partes.append("<h2>Em destaque na Wikipédia em inglês</h2>")
        for destaque in alm["destaques"]:
            chamada = html.escape(destaque.get("chamada", ""))
            temas = destaque.get("temas") or []
            estilo = "<b>" if temas else "<i>"
            chamada_html = f"{estilo}{chamada}{'</b>' if temas else '</i>'}"
            titulo = html.escape(destaque["titulo"])
            link = html.escape(destaque["url"], quote=True)
            titulo_html = f'<a href="{link}"><span lang="en">{titulo}</span></a>'
            if temas:
                titulo_html = f"<b>{titulo_html}</b>"
            descricao = html.escape(destaque.get("descricao", ""))
            trecho = (f" — <span lang=\"en\">{descricao}</span>" if descricao else "")
            data = destaque["data"]
            partes.append(
                f'<p class="destaque">{chamada_html} <small>[EN]</small><br/>{titulo_html}{trecho} '
                f'<small>{_DIAS[data.weekday()]}, {data.day}</small>'
            )
            if temas:
                partes.append(
                    f'<br/><i>Combina com {html.escape(", ".join(temas))}.</i>'
                )
            if destaque.get("url_pt"):
                url_pt = html.escape(destaque["url_pt"], quote=True)
                partes.append(f'<br/><small>Há <a href="{url_pt}">versão em português</a>.</small>')
            partes.append("</p>")

    if alm.get("dyk"):
        partes.append("<h2>Você sabia?</h2><ul>")
        partes.extend(f"<li>{html.escape(texto)}</li>" for texto in alm["dyk"])
        partes.append("</ul>")

    credito_imagem = ""
    if alm.get("credito_imagem"):
        url = html.escape(alm["credito_imagem"], quote=True)
        credito_imagem = f' Imagem: <a href="{url}">página do arquivo</a> (Wikimedia).'
    credito = ("Fonte: Wikipédia em português e inglês (CC BY-SA 4.0)." + credito_imagem)
    return {
        "fonte_id": "almanaque",
        "fonte": "Wikipédia",
        "rotulo": "Almanaque",
        "titulo": alm["titulo"],
        "titulo_toc": alm["titulo"],
        "url": "https://pt.wikipedia.org/",
        "html": "".join(partes),
        "lang": "pt",
        "data": "",
        "imagem": alm.get("imagem"),
        "credito": credito,
        "nota": "",
    }


def item_fofocas(secao):
    """Transforma a estrutura SecaoFofocas em um único item uniforme para o capítulo."""
    partes = []
    if secao.abertura_editorial_pt:
        partes.append(
            f'<p class="abertura-coluna"><em>{html.escape(secao.abertura_editorial_pt)}</em></p>'
        )

    for i, c in enumerate(secao.casos, 1):
        if i > 1 and secao.ponte_transicao_pt:
            partes.append(
                f'<p class="ponte-transicao"><em>{html.escape(secao.ponte_transicao_pt)}</em></p>'
            )

        num_str = f"{i:02d}"
        autor = html.escape(c.autor)
        titulo = html.escape(c.titulo)

        partes.append(
            f'<div class="caso-aita">'
            f'<h2>CASO Nº {num_str} · Depoimento de u/{autor}</h2>'
            f'<h3>&ldquo;{titulo}&rdquo;</h3>'
            f'<div lang="en">{c.corpo_html}</div>'
            f'<h4>SENTENÇA DO JÚRI POPULAR</h4>'
            f'<p><strong>Veredito:</strong> {html.escape(c.veredito_pt)}</p>'
            f'<p><em>{html.escape(c.subtitulo_veredito_pt)}</em></p>'
        )

        if c.comentario_autor and c.comentario_corpo_html:
            c_autor = html.escape(c.comentario_autor)
            c_score = c.comentario_score or 0
            corpo_comentario = c.comentario_corpo_html.strip()
            if corpo_comentario.startswith("<p>") and corpo_comentario.endswith("</p>"):
                corpo_comentario = f"<p>&ldquo;{corpo_comentario[3:-4]}&rdquo;</p>"
            else:
                corpo_comentario = f"<p>&ldquo;{corpo_comentario}&rdquo;</p>"
            partes.append(
                f'<p><strong>Voz do Júri (u/{c_autor} · {c_score} votos):</strong></p>'
                f'<blockquote lang="en">{corpo_comentario}</blockquote>'
            )

        partes.append(
            f'<p>&mdash; <strong>Martelo batido:</strong> {html.escape(c.frase_martelo_pt)}</p>'
            f'</div>'
        )

    credito = 'Fonte: <a href="https://www.reddit.com/r/AmItheAsshole/">Reddit · r/AmItheAsshole</a>'
    return {
        "fonte_id": "fofocas",
        "fonte": "Reddit · r/AmItheAsshole",
        "rotulo": "Coluna de Fofocas",
        "titulo": secao.titulo_coluna,
        "titulo_toc": secao.titulo_coluna,
        "url": "https://www.reddit.com/r/AmItheAsshole/",
        "html": "".join(partes),
        "lang": "pt",
        "data": "",
        "imagem": None,
        "credito": credito,
        "nota": "",
    }


def item_cinema_clima(resultado, cfg_cinema=None):
    """Transforma o resultado da feature cinema_clima em item uniforme para o capítulo."""
    semana = resultado["semana"]
    tema = resultado["tema"]
    filme = resultado.get("filme") or {}
    filme_titulo = filme.get("titulo") or "Filme da Semana"
    filme_str = f"{filme_titulo}" + (f" ({filme['ano']})" if filme.get("ano") else "")

    nivel = resultado.get("nivel", "vazio")
    art = resultado.get("artigo")

    cfg_cinema = cfg_cinema or {}
    exibir_angulo = cfg_cinema.get("exibir_angulo", False)
    angulo = resultado.get("angulo")

    cabecalho = [
        '<div class="cinema-clima-header" lang="pt">',
        f'<p class="cinema-clima-tag">SESSÃO DA SEMANA • SEMANA {semana}</p>',
        f'<p class="cinema-clima-tema"><strong>Tema:</strong> {html.escape(tema)}</p>',
        f'<p class="cinema-clima-filme"><strong>Filme:</strong> {html.escape(filme_str)}</p>',
    ]
    if exibir_angulo and angulo:
        cabecalho.append(f'<p class="cinema-clima-angulo"><em>Ângulo: {html.escape(str(angulo))}</em></p>')

    if nivel == "vazio" or not art:
        cabecalho.append('<hr class="cinema-clima-divisor"/>')
        cabecalho.append('<p class="cinema-clima-aviso"><em>Nenhum texto de ambientação disponível para esta sessão.</em></p>')
        cabecalho.append('</div>')
        html_final = "".join(cabecalho)
        return {
            "fonte_id": "cinema_clima",
            "fonte": f"Semana {semana} · {filme_str}",
            "fonte_origem": "Sessão da Semana",
            "rotulo": f"Sessão da Semana · Semana {semana}",
            "titulo": f"Sessão da Semana: {tema}",
            "titulo_artigo": "",
            "titulo_toc": f"Sessão {semana}: {filme_str}",
            "url": "",
            "html": html_final,
            "lang": "pt",
            "imagem": None,
            "credito": "Desafio de Cinema — 52 Filmes",
            "nota": "",
            "data": "",
            "chars": len(html_final),
            "cabecalho_proprio": True,
            "nivel_resolucao": "vazio",
            "semana": semana,
            "filme_titulo": filme_titulo,
        }

    cabecalho.append('</div>')
    cabecalho.append('<hr class="cinema-clima-divisor"/>')

    titulo_art = art["titulo"]
    url_art = art.get("url", "")
    corpo_art = art.get("html", "")
    u = html.escape(url_art, quote=True)

    eh_wikisource = bool(art.get("eh_wikisource"))
    eh_wikimedia = bool(art.get("pageid") or eh_wikisource)
    origem_fonte = art.get("fonte") or ("Wikisource" if eh_wikisource else ("Wikipédia" if art.get("pageid") else "Web"))
    img_credito = ""
    if art.get("imagem") and art["imagem"].get("arquivo"):
        wiki_prefix = (
            "https://commons.wikimedia.org/wiki/File:"
            if (art.get("lang") == "en" or "en.wikipedia.org" in url_art)
            else "https://pt.wikipedia.org/wiki/Ficheiro:"
        )
        link = wiki_prefix + art["imagem"]["arquivo"].replace(" ", "_")
        img_credito = f' Imagem: <a href="{html.escape(link, quote=True)}">página do arquivo</a> (Wikimedia).'

    if eh_wikimedia:
        credito = f'Fonte: {html.escape(origem_fonte)} — <a href="{u}">{u}</a> (CC BY-SA 4.0).{img_credito}'
    else:
        credito = f'Fonte: {html.escape(origem_fonte)} — <a href="{u}">{u}</a>'

    lang_art = art.get("lang", "pt")
    corpo_bloco = f'<h1>{html.escape(titulo_art)}</h1>\n' + corpo_art
    if lang_art and lang_art != "pt":
        corpo_bloco = f'<div lang="{html.escape(lang_art, quote=True)}">{corpo_bloco}</div>'
    html_final = "".join(cabecalho) + corpo_bloco

    item = {
        "fonte_id": "cinema_clima",
        "fonte": f"Semana {semana} · {filme_str} ({origem_fonte})",
        "fonte_origem": origem_fonte,
        "rotulo": f"Sessão da Semana · Semana {semana}",
        "titulo": titulo_art,
        "titulo_artigo": titulo_art,
        "titulo_toc": f"Sessão {semana}: {filme_str}",
        "url": url_art,
        "html": html_final,
        "lang": lang_art,
        "imagem": art.get("imagem"),
        "credito": credito,
        "nota": "",
        "data": "",
        "chars": len(corpo_art),
        "cabecalho_proprio": True,
        "nivel_resolucao": nivel,
        "semana": semana,
        "filme_titulo": filme_titulo,
    }
    if art.get("pageid") and not eh_wikisource:
        item["pageid"] = art["pageid"]
    return item
