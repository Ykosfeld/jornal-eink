"""Feature 'Clima da Sessão' — Leitura de ambientação para o Desafio de 52 Filmes."""
import datetime as dt
import logging
import re
import unicodedata
from urllib.parse import quote, unquote, urlsplit

import yaml
from bs4 import BeautifulSoup

from .config import resolver_caminho
from .feeds import extrair_html_artigo, limpar_generico
from .historico import chave_id_wiki, id_wiki_usado
from .itens import item_cinema_clima
from .wikipedia import (
    api,
    buscar_artigo,
    eh_artigo_lista,
    garantir_imagem,
    titulo_eh_lista,
)

logger = logging.getLogger(__name__)

PADRAO = {
    "ativo": False,
    "manifesto": "dados/cinema_semanal.yaml",
    "titulo_secao": "Sessão da Semana",
    "idiomas_fallback": ["pt", "en"],
    "min_palavras": 350,
    "max_palavras": 3500,
    "exibir_angulo": False,
    "exibir_card_sem_texto": True,
}

_WIKI_URL_RE = re.compile(r"^([\w-]+)(?:\.m)?\.(wikipedia|wikisource)\.org$", re.I)
_LANG_HTML_RE = re.compile(r"<html[^>]*?\blang\s*=\s*[\"']?([A-Za-z]{2,3})", re.I)
_QUALIF_FILME_RE = re.compile(
    r"\((?:[^()]*\b)?(?:filme|filmes|film|films|movie|cinema|pelicula|curta-metragem|short film)\b[^()]*\)"
)
_IDIOMAS_LIFTWING = {"pt", "en"}


def validar_config(cfg):
    """Valida configurações de cinema_clima e aplica valores padrão."""
    if cfg is not None and not isinstance(cfg, dict):
        raise ValueError("cinema_clima deve ser um mapa de configurações")
    resultado = {**PADRAO, **(cfg or {})}
    for chave in ("ativo", "exibir_angulo", "exibir_card_sem_texto"):
        if not isinstance(resultado[chave], bool):
            raise ValueError(f"cinema_clima.{chave} deve ser booleano")

    manifesto = resultado.get("manifesto")
    if not isinstance(manifesto, str) or not manifesto.strip():
        raise ValueError("cinema_clima.manifesto deve ser um caminho de arquivo válido")
    resultado["manifesto"] = manifesto.strip()

    titulo_secao = resultado.get("titulo_secao")
    if not isinstance(titulo_secao, str) or not titulo_secao.strip():
        raise ValueError("cinema_clima.titulo_secao deve ser texto não vazio")
    resultado["titulo_secao"] = titulo_secao.strip()

    for chave in ("min_palavras", "max_palavras"):
        val = resultado.get(chave)
        if isinstance(val, bool) or not isinstance(val, int) or val <= 0:
            raise ValueError(f"cinema_clima.{chave} deve ser um inteiro positivo")
    if resultado["min_palavras"] > resultado["max_palavras"]:
        raise ValueError("cinema_clima.min_palavras não pode ser maior que max_palavras")

    idiomas = resultado.get("idiomas_fallback")
    if not isinstance(idiomas, list) or not all(isinstance(i, str) and i.strip() for i in idiomas):
        raise ValueError("cinema_clima.idiomas_fallback deve ser uma lista de códigos de idioma")
    resultado["idiomas_fallback"] = [i.strip().lower() for i in idiomas]

    if "semana" in resultado and resultado["semana"] is not None:
        sem = resultado["semana"]
        if isinstance(sem, bool) or not isinstance(sem, int) or not (1 <= sem <= 52):
            raise ValueError("cinema_clima.semana deve ser um inteiro entre 1 e 52")

    if "data_inicio" in resultado and resultado["data_inicio"] is not None:
        if _parse_data_iso(resultado["data_inicio"]) is None:
            raise ValueError("cinema_clima.data_inicio deve ser uma data ISO válida (AAAA-MM-DD)")

    return resultado


def carregar_manifesto(caminho):
    """Carrega e valida o manifesto YAML de cinema."""
    arq = resolver_caminho(caminho)
    if not arq.is_file():
        logger.warning("Manifesto de cinema não encontrado: %s", arq)
        return None
    try:
        dados = yaml.safe_load(arq.read_text(encoding="utf-8"))
    except Exception as e:
        logger.warning("Erro ao carregar manifesto YAML de cinema (%s): %s", arq, e)
        return None

    if not isinstance(dados, dict):
        logger.warning("Manifesto YAML inválido: raiz deve ser um mapa")
        return None

    ano = dados.get("ano")
    if isinstance(ano, bool) or not isinstance(ano, int):
        logger.warning("Manifesto YAML inválido: 'ano' deve ser um inteiro")
        return None

    semanas = dados.get("semanas")
    if not isinstance(semanas, list):
        logger.warning("Manifesto YAML inválido: 'semanas' deve ser uma lista")
        return None

    return dados


def obter_entrada_semana(manifesto, semana_num):
    """Obtém a entrada de uma semana específica no manifesto."""
    if not manifesto or not isinstance(manifesto.get("semanas"), list):
        return None
    for item in manifesto["semanas"]:
        if isinstance(item, dict) and item.get("semana") == semana_num:
            return item
    return None


def _parse_data_iso(valor):
    if isinstance(valor, dt.datetime):
        return valor.date()
    if isinstance(valor, dt.date):
        return valor
    if isinstance(valor, str) and valor.strip():
        try:
            return dt.date.fromisoformat(valor.strip())
        except ValueError:
            return None
    return None


def resolver_semana(cfg_cinema, manifesto, hoje=None, semana_forcada=None):
    """Resolve a semana ativa (1 a 52) ou None se fora da temporada."""
    if semana_forcada is not None:
        try:
            num = int(semana_forcada)
            return num if 1 <= num <= 52 else None
        except (ValueError, TypeError):
            return None

    if cfg_cinema.get("semana") is not None:
        try:
            num = int(cfg_cinema["semana"])
            return num if 1 <= num <= 52 else None
        except (ValueError, TypeError):
            return None

    if hoje is None:
        hoje = dt.date.today()

    ano_alvo = manifesto.get("ano", 2027) if manifesto else 2027
    raw_inicio = cfg_cinema.get("data_inicio")
    if raw_inicio is None and manifesto:
        raw_inicio = manifesto.get("data_inicio")
    data_inicio_custom = _parse_data_iso(raw_inicio)

    if data_inicio_custom is not None:
        if hoje < data_inicio_custom:
            logger.info(
                "Temporada de cinema %d ainda não iniciada (início em %s; data atual: %s).",
                ano_alvo, data_inicio_custom.isoformat(), hoje.isoformat(),
            )
            return None
        data_inicio = data_inicio_custom
    else:
        if hoje.year < ano_alvo:
            logger.info(
                "Temporada de cinema %d ainda não iniciada (data atual: %s).",
                ano_alvo, hoje.isoformat(),
            )
            return None
        data_inicio = dt.date(ano_alvo, 1, 1)

    if hoje.year > ano_alvo:
        logger.info(
            "Temporada de cinema %d já finalizada (data atual: %s).",
            ano_alvo, hoje.isoformat(),
        )
        return None

    semana = (hoje - data_inicio).days // 7 + 1
    return semana if 1 <= semana <= 52 else None


def _extrair_texto_limpo(texto_ou_html):
    if not texto_ou_html:
        return ""
    s = str(texto_ou_html)
    if "<" in s and ">" in s:
        return BeautifulSoup(s, "lxml").get_text(" ", strip=True)
    return s


def _normalizar_texto(texto):
    if not texto:
        return ""
    limpo_html = _extrair_texto_limpo(texto)
    sem_acentos = unicodedata.normalize("NFKD", limpo_html.casefold())
    limpo = "".join(c for c in sem_acentos if not unicodedata.combining(c))
    return " ".join(limpo.split())


def contar_palavras(texto_ou_html):
    """Conta palavras em fragmento de texto ou HTML."""
    if not texto_ou_html:
        return 0
    texto = _extrair_texto_limpo(texto_ou_html)
    return len(re.findall(r"\b\w+\b", texto, re.UNICODE))


def _extrair_intro(html_ou_texto, max_chars=1500):
    """Extrai a introdução (antes da primeira seção h2/h3 ou até `max_chars` de texto)."""
    if not html_ou_texto:
        return ""
    bruto = str(html_ou_texto)
    if "<" in bruto and ">" in bruto:
        soup = BeautifulSoup(bruto, "lxml")
        corpo = soup.body or soup
        partes = []
        total = 0
        for no in corpo.find_all(["p", "h2", "h3", "blockquote"]):
            if no.name == "p" and no.find_parent("blockquote"):
                continue
            if no.name in ("h2", "h3"):
                if partes:
                    break
                continue
            txt = no.get_text(" ", strip=True)
            if not txt:
                continue
            partes.append(txt)
            total += len(txt)
            if total >= max_chars:
                break
        texto = " ".join(partes) if partes else corpo.get_text(" ", strip=True)
    else:
        texto = bruto
    return texto[:max_chars]


def _truncar_html_por_palavras(html_texto, max_palavras):
    """Trunca HTML limpo em limite de bloco para não ultrapassar `max_palavras`."""
    if not html_texto:
        return "", 0
    total_inicial = contar_palavras(html_texto)
    if total_inicial <= max_palavras:
        return html_texto, total_inicial

    soup = BeautifulSoup(html_texto, "lxml")
    corpo = soup.body or soup
    blocos = []
    for no in list(corpo.children):
        nome = getattr(no, "name", None)
        if nome is None:
            continue
        blocos.append((nome, str(no), contar_palavras(str(no))))

    if not blocos:
        palavras = _extrair_texto_limpo(html_texto).split()[:max_palavras]
        texto = " ".join(palavras)
        return (f"<p>{texto}</p>" if texto else ""), len(palavras)

    selecionados = []
    acumulado = 0
    for nome, html_bloco, qtd in blocos:
        if acumulado > 0 and acumulado + qtd > max_palavras and nome not in ("h2", "h3", "h4"):
            break
        if acumulado == 0 and qtd > max_palavras:
            palavras = _extrair_texto_limpo(html_bloco).split()[:max_palavras]
            if palavras:
                selecionados.append(("p", "<p>" + " ".join(palavras) + "</p>"))
                acumulado = len(palavras)
            break
        selecionados.append((nome, html_bloco))
        acumulado += qtd
        if acumulado >= max_palavras and nome in ("p", "ul", "ol", "blockquote"):
            break

    while selecionados and selecionados[-1][0] in ("h2", "h3", "h4"):
        selecionados.pop()

    resultado = "\n".join(h for _, h in selecionados)
    return resultado, contar_palavras(resultado)


def _contem_termo(texto_norm, termo_norm):
    if not texto_norm or not termo_norm:
        return False
    return re.search(r"(?<!\w)" + re.escape(termo_norm) + r"(?!\w)", texto_norm) is not None


def _titulos_filme_norm(entrada_semana):
    filme = (entrada_semana or {}).get("filme") or {}
    titulos = []
    for chave in ("titulo", "titulo_original"):
        val = filme.get(chave)
        if val:
            norm = _normalizar_texto(val)
            if norm and norm not in titulos:
                titulos.append(norm)
    return titulos


def _termos_bloqueados_norm(entrada_semana):
    brutos = (entrada_semana or {}).get("termos_bloqueados") or []
    termos = []
    for t in brutos:
        if t is None:
            continue
        norm = _normalizar_texto(t)
        if norm and norm not in termos:
            termos.append(norm)
    return termos


def _titulo_seguro(titulo, entrada_semana):
    """Valida o título contra listas, página do próprio filme e termos bloqueados."""
    if not titulo or not str(titulo).strip():
        return False
    if titulo_eh_lista(titulo):
        return False

    t_norm = _normalizar_texto(titulo)
    if not t_norm:
        return False
    titulo_base = re.sub(r"\s*\([^()]*\)\s*$", "", t_norm).strip()
    titulos_filme = _titulos_filme_norm(entrada_semana)

    tem_qualif_filme = _QUALIF_FILME_RE.search(t_norm) is not None
    for tf in titulos_filme:
        if titulo_base == tf or t_norm == tf:
            return False
        if tem_qualif_filme and _contem_termo(t_norm, tf):
            return False
        if len(tf) >= 4 and _contem_termo(t_norm, tf):
            return False

    for tb in _termos_bloqueados_norm(entrada_semana):
        if _contem_termo(t_norm, tb):
            return False

    return True


def _parece_resenha_ou_sinopse(texto_norm, titulos_filme, incluir_creditos=True):
    """Detecta sinopses, fichas técnicas ou resenhas explícitas do próprio filme."""
    if not texto_norm or not titulos_filme:
        return False
    for tf in titulos_filme:
        padroes = [
            rf"(?<!\w){re.escape(tf)}(?!\w)\s+(?:is an?|é um|e um)\s+(?:\d{{4}}\s+)?[^.!?\n]{{0,40}}(?<!\w)(?:film|filme|movie|pelicula)(?!\w)",
            rf"(?<!\w){re.escape(tf)}(?!\w)[^.!?\n]{{0,120}}(?<!\w)(?:sinopse|enredo|ficha tecnica|resenha|critica do filme)(?!\w)",
        ]
        if incluir_creditos:
            padroes.extend([
                rf"(?<!\w){re.escape(tf)}(?!\w)[^.!?\n]{{0,120}}(?<!\w)(?:dirigido por|realizado por|directed by|estrelado por|estrelando|elenco|plot|resenha|critica)(?!\w)",
                rf"(?<!\w)(?:filme|film|movie|pelicula)(?!\w)[^.!?\n]{{0,80}}(?<!\w){re.escape(tf)}(?!\w)[^.!?\n]{{0,80}}(?<!\w)(?:dirigido|directed|lancado|released)(?!\w)",
            ])
        for p in padroes:
            if re.search(p, texto_norm):
                return True
    return False


def eh_candidato_seguro(titulo, texto, entrada_semana):
    """Filtro anti-spoiler obrigatório: rejeita correspondências ao filme e termos bloqueados."""
    if not _titulo_seguro(titulo, entrada_semana):
        return False

    txt_norm = _normalizar_texto(texto or "")
    for tb in _termos_bloqueados_norm(entrada_semana):
        if _contem_termo(txt_norm, tb):
            return False

    if _parece_resenha_ou_sinopse(txt_norm, _titulos_filme_norm(entrada_semana), incluir_creditos=True):
        return False

    return True


def _candidato_curado_seguro(titulo, corpo_html, entrada_semana, tipo):
    """Validação anti-spoiler para Nível 1: bloqueia o próprio filme/resenha e preserva bios curadas."""
    if not _titulo_seguro(titulo, entrada_semana):
        return False
    intro = _extrair_intro(corpo_html)
    if tipo == "url":
        return eh_candidato_seguro(titulo, intro, entrada_semana)
    return not _parece_resenha_ou_sinopse(
        _normalizar_texto(intro), _titulos_filme_norm(entrada_semana), incluir_creditos=False,
    )


def _parse_alvo_wikimedia(alvo, idioma_padrao, tipo):
    idioma = (idioma_padrao or "pt").strip().lower() or "pt"
    projeto = "wikisource" if tipo == "wikisource" else "wikipedia"
    titulo = (alvo or "").strip()

    if titulo.startswith(("http://", "https://")):
        p = urlsplit(titulo)
        m = _WIKI_URL_RE.match(p.netloc.lower())
        if m:
            idioma = m.group(1).lower()
            projeto = m.group(2).lower()
        elif p.netloc:
            idioma = p.netloc.split(".")[0].lower()
        if "/wiki/" in p.path:
            titulo = unquote(p.path.split("/wiki/", 1)[1]).replace("_", " ").strip()

    api_url = f"https://{idioma}.{projeto}.org/w/api.php"
    return titulo, idioma, projeto, api_url


def _buscar_wikisource_fallback(sessao, wcfg, alvo, idioma):
    """Fallback para páginas do Wikisource onde prop=extracts vem vazio (ex.: ProofreadPage)."""
    d = api(sessao, wcfg, action="parse", page=alvo, prop="text", redirects=1)
    bloco = d.get("parse")
    if not isinstance(bloco, dict):
        return None
    html_bruto = bloco.get("text")
    if isinstance(html_bruto, dict):
        html_bruto = html_bruto.get("*")
    if not isinstance(html_bruto, str) or not html_bruto.strip():
        return None
    soup = BeautifulSoup(html_bruto, "lxml")
    for ruido in soup.select(".mw-editsection, .ws-noexport, .noprint, .navbox, .infobox, .reference, style, script"):
        ruido.decompose()
    corpo, total = limpar_generico(str(soup), wcfg["max_caracteres"])
    if not corpo:
        return None
    titulo_real = bloco.get("title") or alvo
    slug = quote(titulo_real.replace(" ", "_"), safe="()_:,")
    return {
        "pageid": bloco.get("pageid"),
        "titulo": titulo_real,
        "url": f"https://{idioma}.wikisource.org/wiki/{slug}",
        "html": corpo,
        "chars": total,
        "lang": idioma,
        "categorias": [],
        "imagem": None,
        "eh_wikisource": True,
    }


_CATS_DESAMBIG = {
    "desambiguacao", "desambiguacoes", "disambiguation",
    "disambiguation pages", "all disambiguation pages",
    "begriffsklarung",
}


def _eh_desambiguacao(art):
    for cat in (art or {}).get("categorias") or ():
        limpa = _normalizar_texto(str(cat).split(":", 1)[-1].replace("_", " "))
        if limpa in _CATS_DESAMBIG or "disambiguation" in limpa or "desambiguacao" in limpa or "begriffsklarung" in limpa:
            return True
    return False


def _eh_historico_usado(art, idioma, eh_wikisource, usados_titulos, usados_ids, usados_urls):
    if art["titulo"] in usados_titulos or _normalizar_texto(art["titulo"]) in usados_titulos:
        return True
    if not eh_wikisource and id_wiki_usado(usados_ids, art.get("pageid"), idioma):
        return True
    if art.get("url") and art["url"] in usados_urls:
        return True
    return False


def _avaliar_qualidade_se_aplicavel(sessao, filtro_qualidade, art, tipo, idioma):
    if not filtro_qualidade or tipo != "wikipedia" or idioma not in _IDIOMAS_LIFTWING:
        return True
    try:
        return bool(filtro_qualidade.aceitavel(sessao, art))
    except Exception as e:
        logger.warning("Filtro de qualidade falhou para '%s': %s", art["titulo"], e)
        return True


def _obter_candidato_curado_wikimedia(sessao, wbase, icfg, candidato, cfg_cinema,
                                      usados_titulos, usados_ids, usados_urls,
                                      filtro_qualidade, entrada_semana, tipo):
    alvo_bruto = str(candidato.get("alvo") or "").strip()
    if not alvo_bruto:
        return None, "alvo vazio"

    alvo, idioma, projeto, api_url = _parse_alvo_wikimedia(
        alvo_bruto, candidato.get("idioma") or "pt", tipo,
    )
    eh_wikisource = (projeto == "wikisource")

    if _normalizar_texto(alvo) in usados_titulos:
        return None, "já presente no histórico (título)"

    wcfg = {
        **wbase,
        "api": api_url,
        "lang": idioma,
        "max_caracteres": cfg_cinema["max_palavras"] * 12,
        "min_caracteres": wbase.get("min_caracteres", 2000),
        "imagens": icfg,
        "adiar_imagem": True,
    }

    try:
        art = buscar_artigo(sessao, wcfg, alvo)
        if not art and eh_wikisource:
            art = _buscar_wikisource_fallback(sessao, wcfg, alvo, idioma)
    except Exception as e:
        return None, f"falha ao buscar artigo em {projeto} ({e})"

    if not art:
        return None, f"artigo '{alvo}' não encontrado em {idioma}.{projeto}.org"

    if eh_wikisource:
        art["eh_wikisource"] = True

    if _eh_historico_usado(art, idioma, eh_wikisource, usados_titulos, usados_ids, usados_urls):
        return None, "já presente no histórico"

    if _eh_desambiguacao(art):
        return None, "página de desambiguação"

    if eh_artigo_lista(art, wcfg):
        return None, "artigo rejeitado por ser página de lista"

    if not _candidato_curado_seguro(art["titulo"], art["html"], entrada_semana, tipo):
        return None, "reprovado no filtro anti-spoiler"

    html_truncado, palavras = _truncar_html_por_palavras(art["html"], cfg_cinema["max_palavras"])
    if palavras < cfg_cinema["min_palavras"]:
        return None, f"texto curto demais ({palavras} palavras, mínimo {cfg_cinema['min_palavras']})"
    art["html"] = html_truncado
    art["chars"] = len(html_truncado)

    if not _avaliar_qualidade_se_aplicavel(sessao, filtro_qualidade, art, tipo, idioma):
        return None, "reprovado no filtro de qualidade"

    garantir_imagem(sessao, art, icfg)
    nome_base = "Wikisource" if eh_wikisource else "Wikipédia"
    art["fonte"] = nome_base if idioma == "pt" else f"{nome_base} ({idioma})"
    return art, ""


def _obter_candidato_curado_url(sessao, candidato, cfg_cinema,
                                usados_urls, entrada_semana):
    url = str(candidato.get("alvo") or "").strip()
    idioma_cfg = candidato.get("idioma")
    idioma = str(idioma_cfg).strip().lower() if idioma_cfg else ""

    partes = urlsplit(url)
    if partes.scheme not in ("http", "https") or not partes.netloc:
        return None, "URL vazia ou inválida"

    if url in usados_urls:
        return None, "URL já presente no histórico"

    try:
        r = sessao.get(url, timeout=30)
        r.raise_for_status()
        if not r.encoding or r.encoding.lower() == "iso-8859-1":
            r.encoding = r.apparent_encoding
        texto_html = r.text
    except Exception as e:
        return None, f"falha ao baixar URL ({e})"

    if not isinstance(texto_html, str) or not texto_html.strip():
        return None, "resposta da URL não é textual"

    max_chars = cfg_cinema["max_palavras"] * 12
    try:
        corpo, total, doc = extrair_html_artigo(texto_html, max_chars, url=url, retornar_doc=True)
        titulo = (doc.short_title() or "").strip() or url
    except Exception as e:
        return None, f"falha ao extrair texto da URL ({e})"

    if not _candidato_curado_seguro(titulo, corpo, entrada_semana, "url"):
        return None, "reprovado no filtro anti-spoiler"

    corpo_truncado, palavras = _truncar_html_por_palavras(corpo, cfg_cinema["max_palavras"])
    if palavras < cfg_cinema["min_palavras"]:
        return None, f"texto curto demais ({palavras} palavras, mínimo {cfg_cinema['min_palavras']})"

    if not idioma:
        m_lang = _LANG_HTML_RE.search(texto_html[:5000])
        idioma = m_lang.group(1).lower() if m_lang else "pt"

    fonte_nome = partes.netloc.removeprefix("www.")
    return {
        "titulo": titulo,
        "url": url,
        "html": corpo_truncado,
        "chars": len(corpo_truncado) if corpo_truncado else total,
        "lang": idioma,
        "fonte": fonte_nome,
        "imagem": None,
    }, ""


def _executar_fallback_wikipedia(sessao, wbase, icfg, entrada_semana, cfg_cinema,
                                 usados_titulos, usados_ids, usados_urls,
                                 filtro_qualidade):
    termos = [
        str(t).strip() for t in (entrada_semana.get("palavras_chave_fallback") or [])
        if t is not None and str(t).strip()
    ]
    if not termos and entrada_semana.get("tema"):
        termos = [str(entrada_semana["tema"]).strip()]

    idiomas = cfg_cinema.get("idiomas_fallback", ["pt", "en"])
    for idioma in idiomas:
        wcfg = {
            **wbase,
            "api": f"https://{idioma}.wikipedia.org/w/api.php",
            "lang": idioma,
            "max_caracteres": cfg_cinema["max_palavras"] * 12,
            "min_caracteres": wbase.get("min_caracteres", 2000),
            "imagens": icfg,
            "adiar_imagem": True,
        }
        for termo in termos:
            try:
                resposta = api(
                    sessao, wcfg, action="query", list="search",
                    srsearch=termo, srnamespace=0, srlimit=5,
                )
            except Exception as e:
                logger.warning("Falha na busca da Wikipédia para termo '%s' (%s): %s", termo, idioma, e)
                continue

            busca = resposta.get("query", {}).get("search", [])
            for res in busca:
                t_cand = res.get("title", "")
                snippet = res.get("snippet", "")
                if not eh_candidato_seguro(t_cand, snippet, entrada_semana):
                    continue
                if _normalizar_texto(t_cand) in usados_titulos or t_cand in usados_titulos:
                    continue

                try:
                    art = buscar_artigo(sessao, wcfg, t_cand)
                except Exception as e:
                    logger.warning("Falha ao carregar artigo de fallback '%s': %s", t_cand, e)
                    continue

                if not art:
                    continue

                if _eh_historico_usado(art, idioma, False, usados_titulos, usados_ids, usados_urls):
                    continue

                if _eh_desambiguacao(art) or eh_artigo_lista(art, wcfg):
                    continue

                intro = _extrair_intro(art["html"])
                if not eh_candidato_seguro(art["titulo"], intro, entrada_semana):
                    continue

                html_truncado, palavras = _truncar_html_por_palavras(art["html"], cfg_cinema["max_palavras"])
                if palavras < cfg_cinema["min_palavras"]:
                    continue
                art["html"] = html_truncado
                art["chars"] = len(html_truncado)

                if not _avaliar_qualidade_se_aplicavel(sessao, filtro_qualidade, art, "wikipedia", idioma):
                    continue

                garantir_imagem(sessao, art, icfg)
                art["fonte"] = "Wikipédia" if idioma == "pt" else f"Wikipédia ({idioma})"
                return art, termo, idioma

    return None, None, None


def coletar_cinema_clima(sessao, cfg, hoje, usados_titulos=None, usados_ids=None,
                         usados_urls=None, filtro_qualidade=None, semana=None):
    """Coleta a leitura de ambientação para a sessão de cinema semanal (Nível 1 -> 2 -> 3)."""
    c_cfg = validar_config(cfg.get("cinema_clima"))
    if not c_cfg["ativo"]:
        return None, "feature desativada", {}

    manifesto = carregar_manifesto(c_cfg["manifesto"])
    if not manifesto:
        return None, f"manifesto '{c_cfg['manifesto']}' não encontrado ou inválido", {}

    semana_ativa = resolver_semana(c_cfg, manifesto, hoje, semana_forcada=semana)
    if semana_ativa is None:
        motivo = f"temporada {manifesto.get('ano', 2027)} ainda não iniciada ou fora do período"
        return None, motivo, {}

    entrada = obter_entrada_semana(manifesto, semana_ativa)
    if not entrada:
        motivo = f"semana {semana_ativa} não cadastrada no manifesto"
        logger.warning("Sessão da Semana: %s", motivo)
        return None, motivo, {"semana": semana_ativa, "nivel": "vazio", "fonte": "Nenhuma", "motivo": motivo}

    tema = str(entrada.get("tema") or "Tema da Semana").strip()
    filme = entrada.get("filme") or {}
    if not isinstance(filme, dict):
        filme = {}
    filme_titulo = str(filme.get("titulo") or "Filme da Semana").strip()
    filme_norm = {**filme, "titulo": filme_titulo}
    filme_str = filme_titulo + (f" ({filme['ano']})" if filme.get("ano") else "")

    usados_titulos = {_normalizar_texto(t) for t in (usados_titulos or set()) if t}
    usados_ids = set(usados_ids or set())
    usados_urls = set(usados_urls or set())

    wbase = cfg.get("wikipedia") or {}
    icfg = cfg.get("imagens") or {"ativar": False}

    # Nível 1 — Pré-seleções Curadas
    for candidato in (entrada.get("fontes_curadas") or []):
        if not isinstance(candidato, dict):
            continue
        tipo = str(candidato.get("tipo") or "").strip().lower()
        art, motivo_falha = None, ""
        if tipo in ("wikipedia", "wikisource"):
            art, motivo_falha = _obter_candidato_curado_wikimedia(
                sessao, wbase, icfg, candidato, c_cfg, usados_titulos, usados_ids,
                usados_urls, filtro_qualidade, entrada, tipo,
            )
        elif tipo == "url":
            art, motivo_falha = _obter_candidato_curado_url(
                sessao, candidato, c_cfg, usados_urls, entrada,
            )
        else:
            motivo_falha = f"tipo desconhecido '{tipo}'"

        if art:
            info = {
                "semana": semana_ativa,
                "tema": tema,
                "filme": filme_str,
                "nivel": "curado",
                "fonte": art.get("fonte", "Curada"),
                "titulo_artigo": art["titulo"],
                "url": art.get("url", ""),
            }
            resultado = {
                "semana": semana_ativa,
                "tema": tema,
                "filme": filme_norm,
                "angulo": candidato.get("angulo"),
                "nivel": "curado",
                "artigo": art,
            }
            item = item_cinema_clima(resultado, c_cfg)
            return item, "", info
        logger.info("Candidato curado falhou (%s): %s", candidato.get("alvo"), motivo_falha)

    # Nível 2 — Fallback Automático Tangencial
    art_fb, termo_fb, _ = _executar_fallback_wikipedia(
        sessao, wbase, icfg, entrada, c_cfg, usados_titulos, usados_ids,
        usados_urls, filtro_qualidade,
    )
    if art_fb:
        info = {
            "semana": semana_ativa,
            "tema": tema,
            "filme": filme_str,
            "nivel": "fallback",
            "fonte": art_fb.get("fonte", "Wikipédia"),
            "titulo_artigo": art_fb["titulo"],
            "url": art_fb.get("url", ""),
            "termo_fallback": termo_fb,
        }
        resultado = {
            "semana": semana_ativa,
            "tema": tema,
            "filme": filme_norm,
            "angulo": None,
            "nivel": "fallback",
            "artigo": art_fb,
        }
        item = item_cinema_clima(resultado, c_cfg)
        return item, "", info

    # Nível 3 — Degradação Graciosa
    exibir_card = bool(c_cfg.get("exibir_card_sem_texto", True))
    motivo_n3 = (
        "card sem texto de ambientação"
        if exibir_card
        else "todas as fontes indisponíveis e card sem texto desativado"
    )
    logger.warning(
        "Sessão da Semana %d (%s): Nível 1 e Nível 2 falharam (%s).",
        semana_ativa, filme_str, motivo_n3,
    )
    info = {
        "semana": semana_ativa,
        "tema": tema,
        "filme": filme_str,
        "nivel": "vazio",
        "fonte": "Nenhuma",
        "motivo": motivo_n3,
    }
    if exibir_card:
        resultado = {
            "semana": semana_ativa,
            "tema": tema,
            "filme": filme_norm,
            "angulo": None,
            "nivel": "vazio",
            "artigo": None,
        }
        item = item_cinema_clima(resultado, c_cfg)
        return item, motivo_n3, info

    return None, motivo_n3, info
