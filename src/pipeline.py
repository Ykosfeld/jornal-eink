"""Orquestração: layout -> coleta das fontes usadas -> seções -> epub -> histórico/relatório."""
import datetime as dt
import random
import sys

import requests

from .almanaque import coletar_almanaque
from .arquivo import arquivar, validar_config as validar_arquivo_config
from .cinema_clima import coletar_cinema_clima, validar_config as validar_cinema_config
from .config import resolver_caminho
from .epub_builder import montar_epub
from .escolha import coletar_escolhas, consumir_fila
from .feeds import coletar_noticias
from .fofocas import obter_secao_fofocas_com_motivo, validar_config as validar_fofocas_config
from .historico import (
    caminho_historico,
    carregar_historico,
    chave_id_wiki,
    inferir_lang_registro,
    salvar_historico,
)
from .itens import item_almanaque, item_curiosidade, item_editor, item_externo, item_fofocas
from .layout import (
    ErroLayout,
    fontes_usadas,
    montar_secoes,
    remover_fonte_layout,
    resolver_layout,
)
from .lastfm import priorizar_artigos_musica, validar_config as validar_lastfm_config
from .letterboxd import priorizar_artigo, validar_config as validar_letterboxd_config
from .painel import gerar_painel
from .qualidade import FiltroQualidade
from .relatorio import dados_relatorio, gravar_relatorio, resumo_texto
from .wikipedia import sortear_artigo


def numero_da_edicao(cfg, hoje):
    """Nº da edição = semanas desde `primeira_edicao` (config) + 1. Sem estado; None se não configurado."""
    primeira = cfg.get("primeira_edicao")
    if isinstance(primeira, str):
        primeira = dt.date.fromisoformat(primeira)
    if not primeira or hoje < primeira:
        return None
    return (hoje - primeira).days // 7 + 1


def coletar_curiosidades(sessao, cfg, usados, usados_ids, rng, hoje, temas=None, priorizados=None,
                         filtro_qualidade=None):
    """Um artigo da Wikipedia por tema (`temas`: {tema: categorias}; padrão: todos de cfg["temas"]).

    Devolve (artigos, registros_novos, pulados), com `pulados` = {tema: motivo}.
    Os temas são sorteados na ordem de `cfg["temas"]` (não na das seções): --semente segue reprodutível.
    """
    wcfg = {**cfg["wikipedia"], "imagens": cfg.get("imagens", {"ativar": False})}
    temas = cfg["temas"] if temas is None else temas
    priorizados = priorizados or {}
    artigos, novos, pulados = [], [], {}
    cache_membros = {}
    for tema, cats in temas.items():
        art = priorizados.get(tema)
        diag = {}
        if art:
            origem = art.get("caminho", "").split(" · ")[0] if art.get("caminho") else "Personalização"
            print(f"[{tema}] priorizado por {origem}...", end=" ", flush=True)
        else:
            print(f"[{tema}] sorteando...", end=" ", flush=True)
        try:
            if art is None:
                art = sortear_artigo(
                    sessao, wcfg, cats, usados, usados_ids, rng, filtro_qualidade,
                    cache_membros=cache_membros, diagnostico=diag,
                )
        except requests.RequestException as e:
            print(f"falha de rede ({e})")
            pulados[tema] = "falha de rede"
            continue
        if art is None:
            if diag.get("reprovados_qualidade") or diag.get("curtos") or diag.get("listas"):
                motivo_pulo = "sem candidatos aprovados no filtro/tamanho"
                print(f"nenhum candidato passou no filtro/tamanho ({diag}) — tema pulado")
            else:
                motivo_pulo = "esgotada"
                print("nenhum artigo novo encontrado — tema pulado")
            pulados[tema] = motivo_pulo
            continue
        lang_art = art.get("lang") or "pt"
        usados.add(art["titulo"])
        usados_ids.add(chave_id_wiki(art["pageid"], lang_art))
        artigos.append((tema, art))
        reg_novo = {
            "pageid": art["pageid"],
            "titulo": art["titulo"],
            "tema": tema,
            "data": hoje.isoformat(),
        }
        if lang_art != "pt":
            reg_novo["lang"] = lang_art
        novos.append(reg_novo)
        extra = ", com imagem" if art.get("imagem") else ""
        print(f'{art["titulo"]}  ({art["caminho"]}, {art["chars"]} chars{extra})')
    return artigos, novos, pulados


def _noticias_ativas(cfg):
    ncfg = cfg.get("noticias") or {}
    return bool(ncfg.get("ativar") and (ncfg.get("feeds") or ncfg.get("opml")))


def _dw_ativa(cfg):
    dcfg = cfg.get("dw") or {}
    return bool(dcfg.get("ativar") and dcfg.get("feed"))


def coletar_secao_noticias(sessao, cfg, usados_urls, agora):
    if not _noticias_ativas(cfg):
        return []
    print("\n[Notícias] coletando...")
    return coletar_noticias(sessao, cfg.get("noticias") or {}, usados_urls, agora)


def coletar_secao_dw(sessao, cfg, usados_urls, agora):
    if not _dw_ativa(cfg):
        return []
    dcfg = cfg.get("dw") or {}
    print("\n[DW] coletando...")
    return coletar_noticias(sessao, {
        "feeds": [{"nome": "DW · Top-Thema mit Vokabeln", "url": dcfg["feed"]}],
        "por_feed": dcfg.get("quantidade", 3), "max_total": dcfg.get("quantidade", 3),
        "dias": dcfg.get("dias", 14), "max_caracteres": dcfg.get("max_caracteres", 12000),
        "min_caracteres": dcfg.get("min_caracteres", 800), "lang": "de",
        "sufixo_url": dcfg.get("sufixo_url"),
        "extrator": "dw",
    }, usados_urls, agora)


def gerar_edicao(sessao, cfg, semente=None, usar_hist=True, escolhas=(), semana=None, hoje=None):
    validar_arquivo_config(cfg.get("arquivo_morto"))
    validar_fofocas_config(cfg.get("fofocas"))
    if "cinema_clima" in cfg and cfg["cinema_clima"] is not None:
        validar_cinema_config(cfg["cinema_clima"])
    # Layout primeiro: qualquer erro de configuração falha antes de qualquer requisição de rede.
    try:
        layout = resolver_layout(cfg)
    except ErroLayout as e:
        sys.exit(str(e))
    usadas = fontes_usadas(layout)

    hoje = hoje or dt.date.today()
    agora = dt.datetime.now(dt.timezone.utc)

    hcfg = {"arquivo": "historico.json", "esquecer_apos_semanas": 0, **cfg.get("historico", {})}
    caminho_hist = caminho_historico(hcfg)
    registros = carregar_historico(caminho_hist, hcfg["esquecer_apos_semanas"], hoje) if usar_hist else []
    print(f"Histórico: {len(registros)} item(ns) já publicado(s)" if usar_hist
          else "Histórico desativado (--sem-historico)")
    # Registros da Wikipedia têm pageid (qualificados por idioma); os de notícias/DW/escolha têm url.
    usados = {r["titulo"] for r in registros if "pageid" in r}
    usados_ids = {chave_id_wiki(r["pageid"], inferir_lang_registro(r)) for r in registros if "pageid" in r}
    usados_urls = {r["url"] for r in registros if "url" in r}

    coletado, motivos = {}, {}
    filtro_qualidade = FiltroQualidade(cfg["wikipedia"])

    # Escolha do editor primeiro: o que foi escolhido à mão não pode ser sorteado de novo
    # (nem repetido nas notícias). Não consome o `rng`, então --semente continua reprodutível.
    escolha_itens, fila = [], {"publicados": set()}
    if "editor" in usadas:
        escolha_itens, fila = coletar_escolhas(sessao, cfg, escolhas, registros)
        for it in escolha_itens:
            usados_urls.add(it["url"])
            if "pageid" in it:                       # só artigos da wiki do sorteio automático
                usados.add(it["titulo"])
                usados_ids.add(chave_id_wiki(it["pageid"], it.get("lang", "pt")))
        coletado["editor"] = [item_editor(it) for it in escolha_itens]
        if not escolha_itens:
            motivos["editor"] = "fila vazia ou links com falha"
    elif escolhas:
        print("Aviso: --escolha ignorado, pois 'editor' não está em nenhuma seção do layout.")

    cinema_item = None
    info_cinema = None
    novos_cinema = []
    if "cinema_clima" in usadas:
        ccfg = cfg.get("cinema_clima") or {}
        if ccfg.get("ativo", False):
            print("\n[Sessão da Semana] coletando...")
            cinema_item, motivo_cinema, info_cinema = coletar_cinema_clima(
                sessao, cfg, hoje, usados, usados_ids, usados_urls,
                filtro_qualidade=filtro_qualidade, semana=semana,
            )
            if cinema_item:
                coletado["cinema_clima"] = [cinema_item]
                if cinema_item.get("nivel_resolucao") in ("curado", "fallback"):
                    titulo_art = cinema_item.get("titulo_artigo") or cinema_item["titulo"]
                    usados.add(titulo_art)
                    if cinema_item.get("url"):
                        usados_urls.add(cinema_item["url"])
                    if cinema_item.get("pageid"):
                        usados_ids.add(chave_id_wiki(cinema_item["pageid"], cinema_item.get("lang", "pt")))
                    novos_cinema.append({
                        "tipo": "cinema_clima",
                        "titulo": titulo_art,
                        "fonte": cinema_item.get("fonte_origem", "Sessão da Semana"),
                        "url": cinema_item["url"],
                        "data": hoje.isoformat(),
                        "semana": cinema_item["semana"],
                        "filme": cinema_item["filme_titulo"],
                        **({"pageid": cinema_item["pageid"]} if "pageid" in cinema_item else {}),
                        **({"lang": cinema_item["lang"]} if "lang" in cinema_item and cinema_item["lang"] != "pt" else {}),
                    })
            else:
                if info_cinema:
                    print(f"Aviso Sessão da Semana: {motivo_cinema}")
                elif motivo_cinema:
                    print(f"[Sessão da Semana] inativa para {hoje.isoformat()}: {motivo_cinema}")
                layout = remover_fonte_layout(layout, "cinema_clima")
        else:
            if semana is not None:
                print("Aviso: --semana ignorado, pois 'cinema_clima' está desativada.")
            layout = remover_fonte_layout(layout, "cinema_clima")
    elif semana is not None:
        print("Aviso: --semana ignorado, pois 'cinema_clima' não está ativa no layout.")

    rng = random.Random(semente)
    temas_usados = {t: c for t, c in (cfg.get("temas") or {}).items() if t in usadas}
    priorizados = {}
    pcfg = cfg.get("personalizacao_cultural") or {}
    lcfg = pcfg.get("letterboxd") or {}
    if pcfg.get("ativar") and lcfg.get("ativar") and "Cinema" in temas_usados:
        try:
            validar_letterboxd_config(lcfg)
            art, motivo = priorizar_artigo(
                sessao, cfg, usados, usados_ids, hoje, filtro_qualidade,
            )
        except ValueError as e:
            sys.exit(str(e))
        if art:
            priorizados["Cinema"] = art
            usados.add(art["titulo"])
            usados_ids.add(chave_id_wiki(art["pageid"], art.get("lang", "en")))
        elif motivo:
            print(f"Aviso Letterboxd: {motivo}; usando o sorteio normal de Cinema.")

    fmcfg = pcfg.get("lastfm") or {}
    temas_musica_config = fmcfg.get("temas") or ["Música", "Música clássica"]
    temas_musica = [t for t in temas_musica_config if t in temas_usados]
    if pcfg.get("ativar") and fmcfg.get("ativar") and temas_musica:
        try:
            validar_lastfm_config(fmcfg)
            arts_priorizados, motivo_fm = priorizar_artigos_musica(
                sessao, cfg, usados, usados_ids, hoje, filtro_qualidade, temas_alvo=temas_musica,
            )
        except ValueError as e:
            sys.exit(str(e))
        for tema_m, art_m in arts_priorizados.items():
            priorizados[tema_m] = art_m
            usados.add(art_m["titulo"])
            usados_ids.add(chave_id_wiki(art_m["pageid"], art_m.get("lang", "pt")))
        if not arts_priorizados and motivo_fm:
            print(f"Aviso Last.fm: {motivo_fm}; usando o sorteio normal para temas de música.")
    artigos, novos, pulados = coletar_curiosidades(
        sessao, cfg, usados, usados_ids, rng, hoje, temas_usados, priorizados,
        filtro_qualidade,
    )
    for tema, art in artigos:
        coletado[tema] = [item_curiosidade(tema, art)]
    motivos.update(pulados)

    noticias, dw = [], []
    if "noticias" in usadas:
        noticias = coletar_secao_noticias(sessao, cfg, usados_urls, agora)
        coletado["noticias"] = [item_externo("noticias", it) for it in noticias]
        if not noticias:
            motivos["noticias"] = "sem itens na janela" if _noticias_ativas(cfg) else "desativada"
    if "dw" in usadas:
        dw = coletar_secao_dw(sessao, cfg, usados_urls, agora)
        coletado["dw"] = [item_externo("dw", it) for it in dw]
        if not dw:
            motivos["dw"] = "sem itens na janela" if _dw_ativa(cfg) else "desativada"
    almanaque = None
    if "almanaque" in usadas:
        if (cfg.get("almanaque") or {}).get("ativar", True):
            print("\n[Almanaque] coletando...")
            almanaque = coletar_almanaque(sessao, cfg, hoje, semente)
        else:
            motivos["almanaque"] = "desativado"
        if almanaque:
            coletado["almanaque"] = [item_almanaque(almanaque)]
        else:
            motivos.setdefault("almanaque", "sem dados na janela")
    fofocas = None
    if "fofocas" in usadas:
        fcfg = cfg.get("fofocas") or {}
        if fcfg.get("habilitado", True):
            print("\n[Tribunal do Cotidiano] coletando...")
            fofocas, motivo_fofocas = obter_secao_fofocas_com_motivo(cfg, registros, sessao=sessao)
            if not fofocas and motivo_fofocas:
                motivos["fofocas"] = motivo_fofocas
        else:
            motivos["fofocas"] = "desativada"
        if fofocas and fofocas.casos:
            coletado["fofocas"] = [item_fofocas(fofocas)]
            novos += [{
                "tipo": "fofoca",
                "id": caso.id,
                "titulo": caso.titulo,
                "data": hoje.isoformat(),
                **({"url": caso.url} if getattr(caso, "url", "") else {}),
            } for caso in fofocas.casos]
        else:
            motivos.setdefault("fofocas", "sem casos elegíveis ou falha de rede")
    novos += novos_cinema
    novos += [{"tipo": "escolha", "url": it["url"], "titulo": it["titulo"], "fonte": it["fonte"],
               "data": hoje.isoformat(), **({"pageid": it["pageid"]} if "pageid" in it else {})}
              for it in escolha_itens]
    novos += [{"tipo": tipo, "url": it["url"], "titulo": it["titulo"],
               "fonte": it["fonte"], "data": hoje.isoformat()}
              for tipo, itens in (("noticia", noticias), ("dw", dw)) for it in itens]

    if not any(itens for fonte, itens in coletado.items() if fonte != "almanaque"):
        sys.exit("Nada obtido; epub não gerado.")

    secoes = montar_secoes(layout, coletado, motivos)
    # A semente da capa vem só dos artigos sorteados (não do editor/notícias/DW), como antes.
    curiosidades = [(tema, art["titulo"], art["pageid"]) for tema, art in artigos]

    destino = resolver_caminho(cfg["saida"]) / f"jornal_{hoje.isoformat()}.epub"
    numero = numero_da_edicao(cfg, hoje)
    info_capa = montar_epub(cfg, secoes, hoje, destino, numero, curiosidades)
    if usar_hist:
        salvar_historico(caminho_hist, registros + novos)   # só depois do epub gerado com sucesso
        consumir_fila(fila)                                 # idem: a fila só esvazia após publicar
    elif fila["publicados"]:
        print("(--sem-historico: a fila de escolhas foi mantida)")

    arquivados = []
    if usar_hist:
        arquivados = arquivar(destino.parent, destino, cfg.get("arquivo_morto"))
    elif (cfg.get("arquivo_morto") or {}).get("ativar"):
        print("(--sem-historico: arquivo morto não foi executado)")

    rcfg = {"ativar": True, "pasta": "relatorios", **(cfg.get("relatorio") or {})}
    rel = gravar_relatorio(
        rcfg,
        dados_relatorio(
            secoes, hoje, numero, destino.name,
            qualidade=filtro_qualidade.relatorio(), arquivados=arquivados,
            cinema_clima=info_cinema,
        ),
        destino.stem,
    )

    print(f"\nEpub gerado: {destino}  ({len(escolha_itens)} escolha(s) do editor, {len(noticias)} notícias, "
          f"{len(artigos)} curiosidades, {len(dw)} da DW, "
          f"{1 if almanaque else 0} Almanaque, "
          f"{len(fofocas.casos) if fofocas else 0} Fofocas, "
          f"{1 if cinema_item else 0} Sessão da Semana)")
    print(f"Capa: semente {info_capa['semente']}, {info_capa['niveis']} níveis, "
          f"{info_capa['faixas_cinza']} faixas de cinza")
    print(resumo_texto(secoes, filtro_qualidade.relatorio(), cinema_clima=info_cinema))
    if filtro_qualidade.sem_filtro:
        print("ATENÇÃO — itens aceitos sem filtro de qualidade: "
              + ", ".join(filtro_qualidade.sem_filtro))
    if rel:
        print(f"Relatório: {rel}")
    pcfg = {"ativar": True, **(cfg.get("painel") or {})}
    if pcfg.get("ativar", True):
        painel = gerar_painel(cfg)
        print(f"Painel: {painel}")
    if pulados:
        print("ATENÇÃO — temas sem artigo nesta edição: "
              + ", ".join(f"{t} ({m})" for t, m in pulados.items())
              + "\n  (categorias esgotadas ou falha de rede; considere adicionar mais raízes no config.yaml)")
    return destino