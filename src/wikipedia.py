"""Wikipedia: sorteio de artigos por categoria, limpeza de HTML e imagem de destaque."""
from concurrent.futures import ThreadPoolExecutor
import io
import logging
import re

from bs4 import BeautifulSoup
from PIL import Image, ImageOps

from .formulas import converter_formulas
from .historico import id_wiki_usado

logger = logging.getLogger(__name__)
CLASSES_QUALIDADE = {"STUB": 1, "START": 2, "C": 3, "B": 4, "GA": 5, "FA": 6}

SECOES_IGNORADAS = {
    "referências", "ver também", "ligações externas", "notas", "bibliografia",
    "leitura adicional", "fontes", "links externos",
    "references", "see also", "external links", "notes", "further reading", "bibliography", "sources",
    "einzelnachweise", "weblinks", "literatur", "siehe auch", "anmerkungen",
}
TAGS_PERMITIDAS = {"p", "h2", "h3", "h4", "ul", "ol", "li", "blockquote", "b", "i", "em", "strong", "sup", "sub", "br"}
_TEX_COM_ESTILO = re.compile(r"^\{\s*\\(?:displaystyle|textstyle|scriptstyle)\b")

PREFIXOS_LISTA_PADRAO = (
    "lista de", "listas de", "anexo:", "predefinição:", "predefinicao:",
    "cronologia d", "discografia d", "filmografia d", "bibliografia d", "videografia d",
    "prêmios e indicações", "prémios e indicações", "índice d", "indice d", "glossário d", "glossario d",
    "list of", "lists of", "timeline of", "outline of", "index of", "glossary of",
)
SUFIXOS_LISTA_PADRAO = (
    " discography", " filmography", " bibliography", " videography",
    " awards and nominations",
)
PREFIXOS_SUBCAT_LISTA = (
    "listas ", "lista de", "cronologias", "discografias", "filmografias",
    "bibliografias", "videografias", "índices", "glossários",
    "lists ", "timelines", "discographies", "filmographies",
)
PADROES_CATEGORIA_LISTA = (
    "listas ", "listas de", "lista de", "cronologias", "discografias", "filmografias",
    "bibliografias", "videografias",
    "lists of", "lists by", "timelines", "discographies", "filmographies", "bibliographies",
)


def titulo_eh_lista(titulo, prefixos_extras=()):
    """Detecta se o título indica página de lista, cronologia, discografia ou índice (PT/EN)."""
    t = str(titulo or "").replace("_", " ").strip().casefold()
    if not t:
        return False
    extras = tuple(str(p).casefold() for p in (prefixos_extras or ()) if p)
    if t.startswith(PREFIXOS_LISTA_PADRAO) or (extras and t.startswith(extras)):
        return True
    return t.endswith(SUFIXOS_LISTA_PADRAO)


def subcategoria_eh_lista(subcategoria):
    """Detecta subcategorias dedicadas a listas para evitar descer nelas durante o sorteio."""
    s = str(subcategoria or "").replace("_", " ").strip().casefold()
    return s.startswith(PREFIXOS_SUBCAT_LISTA) or s in {"listas", "lists", "cronologias", "discografias", "filmografias"}


def categorias_indicam_lista(categorias):
    """Verifica se alguma categoria da página a classifica como lista/discografia/filmografia."""
    for cat in categorias or ():
        limpa = str(cat or "").split(":", 1)[-1].replace("_", " ").strip().casefold()
        if limpa in {"listas", "lists", "discografias", "filmografias", "cronologias", "discographies", "filmographies"}:
            return True
        if limpa.startswith(PADROES_CATEGORIA_LISTA):
            return True
    return False


def eh_artigo_lista(art, cfg=None):
    """Triagem anti-listas em 3 camadas: título, categorias da Wikipédia e proporção estrutural <li> vs <p>."""
    if not art:
        return False
    cfg = cfg or {}
    if titulo_eh_lista(art.get("titulo", ""), cfg.get("titulos_ignorados_prefixos", ())):
        return True
    if categorias_indicam_lista(art.get("categorias") or ()):
        return True

    html_art = art.get("html") or ""
    if "<ul" not in html_art and "<ol" not in html_art:
        return False

    soup = BeautifulSoup(html_art, "lxml")
    chars_lista = sum(len(el.get_text(strip=True)) for el in soup.find_all(["ul", "ol"]))
    chars_prosa = sum(len(el.get_text(strip=True)) for el in soup.find_all(["p", "blockquote"]))
    total_blocos = chars_lista + chars_prosa
    if total_blocos <= 0:
        return False

    max_prop = float(cfg.get("max_proporcao_lista", 0.55))
    min_chars = int(cfg.get("min_caracteres", 2000))
    return (chars_lista / total_blocos) > max_prop and chars_prosa < min_chars


# ---------------------------------------------------------------- API

def api(sessao, cfg, **params):
    params.update(format="json", formatversion=2)
    r = sessao.get(cfg["api"], params=params, timeout=30)
    r.raise_for_status()
    return r.json()


def membros(sessao, cfg, categoria, max_paginas_api=2):
    """Devolve (artigos, subcategorias) de uma categoria."""
    artigos, subs, cont = [], [], {}
    for _ in range(max_paginas_api):
        d = api(sessao, cfg, action="query", list="categorymembers",
                cmtitle=f"Categoria:{categoria}", cmtype="page|subcat",
                cmnamespace="0|14", cmlimit=500, **cont)
        for m in d.get("query", {}).get("categorymembers", []):
            if m["ns"] == 14:
                subs.append(m["title"].split(":", 1)[1])
            else:
                artigos.append(m["title"])
        if "continue" not in d:
            break
        cont = d["continue"]
    return artigos, subs


# ---------------------------------------------------------------- Conteúdo

def _normalizar_formulas(no):
    """Substitui cada fórmula da Wikipédia por um marcador e devolve suas fontes LaTeX."""
    formulas = {}
    contadores = []
    for el in no.find_all(lambda tag: tag.name == "math" or "mwe-math-element" in (tag.get("class") or [])):
        ancestral = None
        for p in el.parents:
            if p is no:
                break
            if p.name == "math" or "mwe-math-element" in (p.get("class") or []):
                ancestral = p
                break
        if ancestral is None:
            contadores.append(el)

    if not contadores:
        return formulas
    texto_existente = no.get_text()
    prefixo = "WIKIPEDIA_MATH_"
    while prefixo in texto_existente:
        prefixo += "_"

    for indice, formula in enumerate(contadores):
        if formula.parent is None:
            continue
        anotacao = formula.find("annotation", attrs={"encoding": "application/x-tex"})
        imagem = formula.find("img", alt=True)
        latex = (anotacao.get_text() if anotacao else
                 imagem.get("alt", "") if imagem else "")
        if not latex:
            latex = formula.get_text(" ", strip=True)
        latex = latex.strip()
        if not latex:
            continue
        marcador = f"{prefixo}{indice}_PLACEHOLDER"
        formulas[marcador] = latex
        formula.replace_with(marcador)
    return formulas


def limpar_html(extrato, max_chars, mathml=True):
    """Limpa o HTML devolvido por prop=extracts para algo adequado a e-ink."""
    soup = BeautifulSoup(extrato, "lxml")
    corpo = soup.body or soup
    saida, pulando, total = [], False, 0
    for no in list(corpo.children):
        nome = getattr(no, "name", None)
        if nome is None:
            continue
        if nome in ("h2", "h3"):
            pulando = no.get_text(strip=True).lower() in SECOES_IGNORADAS
        if pulando or nome not in TAGS_PERMITIDAS:
            continue
        formulas = _normalizar_formulas(no)
        for t in no.find_all(True):
            if t.name not in TAGS_PERMITIDAS:
                t.unwrap()
            else:
                t.attrs = {}
        no.attrs = {}
        texto = no.get_text(strip=True)
        if not texto:
            continue
        for marcador, latex in formulas.items():
            texto = texto.replace(marcador, latex)
        total += len(texto)
        html_no = converter_formulas(str(no), mathml)
        for marcador, latex in formulas.items():
            if not _TEX_COM_ESTILO.match(latex):
                latex = r"{\displaystyle " + latex + "}"
            html_no = html_no.replace(marcador, converter_formulas(latex, mathml))
        saida.append((nome, html_no))
        if total >= max_chars and nome == "p":
            break
    # cabeçalho sem conteúdo depois dele é removido
    while saida and saida[-1][0] in ("h2", "h3", "h4"):
        saida.pop()
    return "\n".join(h for _, h in saida), total


def preparar_imagem(dados, icfg):
    """Tons de cinza + contraste + redimensionamento + JPEG, pensado para e-ink."""
    img = Image.open(io.BytesIO(dados))
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        fundo = Image.new("RGBA", img.size, (255, 255, 255, 255))
        img = Image.alpha_composite(fundo, img)
    img = ImageOps.autocontrast(img.convert("L"), cutoff=1)
    img.thumbnail((icfg["largura_max"], icfg["altura_max"]), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=icfg["qualidade_jpeg"], optimize=True)
    return buf.getvalue()


def baixar_imagem(sessao, pag, icfg):
    """Baixa e prepara a imagem de destaque do artigo. Devolve None se não houver/der erro."""
    thumb = pag.get("thumbnail")
    if not icfg.get("ativar") or not thumb:
        return None
    if min(thumb.get("width", 0), thumb.get("height", 0)) < icfg["tamanho_min"]:
        return None
    try:
        r = sessao.get(thumb["source"], timeout=30)
        r.raise_for_status()
        return {"bytes": preparar_imagem(r.content, icfg), "arquivo": pag.get("pageimage", "")}
    except Exception:  # noqa: BLE001 — imagem é opcional, nunca derruba o artigo
        return None


def garantir_imagem(sessao, art, icfg):
    """Baixa sob demanda a miniatura adiada de um artigo já aprovado."""
    if not art:
        return art
    pag_img = art.pop("_pag_imagem", None)
    if pag_img is not None and art.get("imagem") is None:
        art["imagem"] = baixar_imagem(sessao, pag_img, icfg)
    return art


def buscar_artigo(sessao, cfg, titulo):
    icfg = cfg.get("imagens", {"ativar": False})
    adiar_imagem = bool(cfg.get("adiar_imagem"))
    d = api(sessao, cfg, action="query", prop="extracts|info|pageimages|revisions|categories", inprop="url",
            titles=titulo, exlimit=1, redirects=1,
            piprop="thumbnail|name", pithumbsize=icfg.get("thumb", 800), pilicense="free",
            rvprop="ids", rvlimit=1, cllimit=50, clshow="!hidden")
    pag = d["query"]["pages"][0]
    if pag.get("missing") or not pag.get("extract"):
        return None
    corpo, total = limpar_html(pag["extract"], cfg["max_caracteres"], cfg.get("mathml", True))
    revisoes = pag.get("revisions", [])
    categorias = [c.get("title", "") for c in pag.get("categories", []) if isinstance(c, dict) and c.get("title")]
    lang = cfg.get("lang") or ("en" if "en.wikipedia.org" in cfg.get("api", "") else "pt")
    res = {"pageid": pag["pageid"], "titulo": pag["title"], "url": pag["fullurl"],
           "html": corpo, "chars": total, "lang": lang,
           "revid": revisoes[0].get("revid") if revisoes else None,
           "categorias": categorias,
           "imagem": None if adiar_imagem else baixar_imagem(sessao, pag, icfg)}
    if adiar_imagem:
        res["_pag_imagem"] = {"thumbnail": pag.get("thumbnail"), "pageimage": pag.get("pageimage", "")}
    return res


def artigo_aceitavel(sessao, cfg, art, filtro=None):
    """Aplica tamanho mínimo, bloqueio de listas e filtro de qualidade a um candidato já carregado."""
    if art["chars"] < cfg["min_caracteres"]:
        return False
    if eh_artigo_lista(art, cfg):
        return False
    if filtro is None:
        from .qualidade import FiltroQualidade
        filtro = FiltroQualidade(cfg)
    return filtro.aceitavel(sessao, art)


def avaliar_qualidade_liftwing(sessao, revid, timeout, modelo="ptwiki-articlequality"):
    """Compatibilidade para chamadas diretas ao avaliador Lift Wing."""
    from .qualidade import avaliar_qualidade
    return avaliar_qualidade(sessao, revid, {
        "modelo": modelo,
        "timeout": timeout,
    })


# ---------------------------------------------------------------- Sorteio

def sortear_artigo(sessao, cfg, categorias, usados, usados_ids, rng, filtro=None,
                   cache_membros=None, diagnostico=None):
    """Escolhe uma raiz, desce aleatoriamente por subcategorias até achar um artigo aceitável."""
    ignorados = tuple(cfg["titulos_ignorados_prefixos"])
    if filtro is None:
        from .qualidade import FiltroQualidade
        filtro = FiltroQualidade(cfg)
    cache = cache_membros if cache_membros is not None else {}
    icfg = cfg.get("imagens", {"ativar": False})
    cfg_triagem = {**cfg, "adiar_imagem": True}
    amostras_folha = max(1, int(cfg.get("amostras_por_categoria", 3)))
    lang_padrao = cfg.get("lang") or ("en" if "en.wikipedia.org" in cfg.get("api", "") else "pt")

    for _ in range(cfg["tentativas"]):
        cat = rng.choice(categorias)
        caminho = [cat]
        for nivel in range(cfg["profundidade_max"] + 1):
            chave_cat = (cfg.get("api"), cat)
            if chave_cat in cache:
                artigos_brutos, subs = cache[chave_cat]
            else:
                artigos_brutos, subs = membros(sessao, cfg, cat)
                cache[chave_cat] = (artigos_brutos, subs)
            artigos = [a for a in artigos_brutos if not titulo_eh_lista(a, ignorados) and a not in usados]
            subs_filtradas = [s for s in subs if not subcategoria_eh_lista(s)]
            if nivel == cfg["profundidade_max"] or not subs_filtradas:
                opcoes = [("a", a) for a in artigos]
            else:
                opcoes = [("a", a) for a in artigos] + [("s", s) for s in subs_filtradas]
            if not opcoes:
                if diagnostico is not None:
                    diagnostico["vazias"] = diagnostico.get("vazias", 0) + 1
                break
            tipo, escolha = rng.choice(opcoes)
            if tipo == "s":
                cat = escolha
                caminho.append(cat)
                continue

            # Testa a escolha inicial e, se reprovada, até mais (amostras_folha - 1) artigos já listados na categoria
            candidatos_folha = [escolha]
            restantes = [a for a in artigos if a != escolha]
            if restantes and amostras_folha > 1:
                extras = rng.sample(restantes, min(len(restantes), amostras_folha - 1))
                candidatos_folha.extend(extras)

            for titulo_cand in candidatos_folha:
                try:
                    art = buscar_artigo(sessao, cfg_triagem, titulo_cand)
                except Exception as e:  # noqa: BLE001
                    logger.warning("Falha ao processar artigo '%s': %s", titulo_cand, e)
                    continue
                if not art:
                    continue
                if id_wiki_usado(usados_ids, art["pageid"], art.get("lang", lang_padrao)):
                    continue  # redirecionou para um artigo já publicado
                if art["chars"] < cfg["min_caracteres"]:
                    if diagnostico is not None:
                        diagnostico["curtos"] = diagnostico.get("curtos", 0) + 1
                    continue
                if eh_artigo_lista(art, cfg_triagem):
                    if diagnostico is not None:
                        diagnostico["listas"] = diagnostico.get("listas", 0) + 1
                    continue
                if not filtro.aceitavel(sessao, art):
                    if diagnostico is not None:
                        diagnostico["reprovados_qualidade"] = diagnostico.get("reprovados_qualidade", 0) + 1
                    continue
                garantir_imagem(sessao, art, icfg)
                art["caminho"] = " › ".join(caminho)
                return art
            break  # nenhum candidato da folha passou: nova tentativa de caminhada
    return None


def validar_categorias(sessao, cfg):
    """Confere se cada categoria existe e mostra quantos artigos/subcategorias tem."""
    todas_cats = [cat for cats in cfg["temas"].values() for cat in cats]
    unicas = list(dict.fromkeys(todas_cats))

    def _checar(cat):
        try:
            a, s = membros(sessao, cfg["wikipedia"], cat, max_paginas_api=1)
            return cat, a, s, None
        except Exception as e:  # noqa: BLE001
            return cat, None, None, e

    resultados = {}
    if unicas:
        with ThreadPoolExecutor(max_workers=min(6, len(unicas))) as pool:
            for cat, a, s, erro in pool.map(_checar, unicas):
                resultados[cat] = (a, s, erro)

    ruins = 0
    for tema, cats in cfg["temas"].items():
        print(f"\n{tema}")
        for cat in cats:
            a, s, erro = resultados[cat]
            if erro is not None:
                print(f"  ERRO  {cat}: {erro}")
                ruins += 1
                continue
            marca = "OK   " if (a or s) else "VAZIA"
            if not (a or s):
                ruins += 1
            print(f"  {marca} {cat}: {len(a)} artigos, {len(s)} subcategorias")
    print(f"\n{ruins} categoria(s) com problema.")
