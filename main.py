#!/usr/bin/env python3
"""Jornal Semanal (.epub) — seções configuráveis (config.yaml: `secoes`) com fontes: Escolha do Editor,
Notícias, temas da Wikipedia (Curiosidades), Deutsch üben (DW) + capa generativa.

Uso:
    python main.py                     # gera a edição da semana (lê também escolha_do_editor.txt)
    python main.py --validar           # testa as categorias da Wikipedia do config
    python main.py --validar-feeds     # testa os feeds (notícias e DW)
    python main.py --validar-layout    # testa só o layout de seções (sem rede)
    python main.py --semente 42 --sem-historico   # teste reprodutível, sem mexer no histórico

    # Escolha do editor avulsa (repetível); mesma sintaxe de uma linha do escolha_do_editor.txt:
    python main.py --escolha "https://pt.wikipedia.org/wiki/Fuga_(música)"
    python main.py --escolha "https://site.com/materia | li no ônibus | @materia_salva.html"
"""
import argparse
import sys
import time

from src.cinema_clima import carregar_manifesto, validar_config as validar_cinema_config
from src.config import carregar_config, criar_sessao
from src.feeds import validar_feeds
from src.layout import ErroLayout, imprimir_layout, resolver_layout
from src.painel import gerar_painel
from src.pipeline import gerar_edicao
from src.qualidade import FiltroQualidade, avaliar_qualidade
from src.wikipedia import buscar_artigo, validar_categorias


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--validar", action="store_true", help="só testa as categorias do config")
    ap.add_argument("--validar-feeds", action="store_true", help="só testa os feeds (notícias e DW)")
    ap.add_argument("--validar-layout", action="store_true",
                    help="só valida o layout de seções e imprime o resumo (sem rede)")
    ap.add_argument("--validar-qualidade", nargs="*", metavar="TÍTULO",
                    help="avalia títulos da Wikipédia com o backend de qualidade")
    ap.add_argument("--semente", type=int, help="semente do sorteio (reprodutível)")
    ap.add_argument("--sem-historico", action="store_true",
                    help="não lê nem grava o histórico, e não esvazia a fila de escolhas (use em testes)")
    ap.add_argument("--semana", type=int,
                    help="número da semana do cinema_clima (1 a 52) para teste ou override")
    ap.add_argument("--escolha", action="append", default=[], metavar="'URL [| nota] [| @arquivo.html]'",
                    help="Escolha do Editor: link extra além do escolha_do_editor.txt (pode repetir)")
    ap.add_argument("--painel", action="store_true",
                    help="gera o painel HTML com o histórico e relatórios existentes")
    ap.add_argument("--abrir", action="store_true",
                    help="abre o painel HTML gerado no navegador padrão (junto com --painel)")
    args = ap.parse_args()
    if args.semana is not None and not (1 <= args.semana <= 52):
        ap.error("--semana deve ser um inteiro entre 1 e 52")

    cfg = carregar_config(args.config)

    if args.painel:
        caminho = gerar_painel(cfg, abrir=args.abrir)
        print(f"Painel gerado com sucesso: {caminho}")
        if not args.abrir:
            print("Dica: use --abrir para abrir diretamente no seu navegador padrão.")
        return

    if args.validar_layout:
        try:
            imprimir_layout(resolver_layout(cfg))
            if "cinema_clima" in cfg and cfg["cinema_clima"] is not None:
                c_cfg = validar_cinema_config(cfg["cinema_clima"])
                if c_cfg["ativo"]:
                    manifesto = carregar_manifesto(c_cfg["manifesto"])
                    if manifesto:
                        print(
                            f"Cinema Clima: manifesto válido "
                            f"({manifesto['ano']}, {len(manifesto['semanas'])} semana(s) cadastrada(s))."
                        )
                    else:
                        print(f"Aviso Cinema Clima: manifesto '{c_cfg['manifesto']}' ausente ou inválido.")
        except (ErroLayout, ValueError) as e:
            sys.exit(str(e))
        return

    if args.validar_qualidade is not None:
        wcfg = {**cfg["wikipedia"], "imagens": {"ativar": False}}
        titulos = args.validar_qualidade or ["Brasil", "Esboço"]
        filtro = FiltroQualidade(cfg["wikipedia"])
        sessao = criar_sessao()
        for titulo in titulos:
            inicio = time.perf_counter()
            artigo = buscar_artigo(sessao, wcfg, titulo)
            if not artigo:
                print(f"{titulo}: artigo não encontrado")
                continue
            classe, erro = avaliar_qualidade(sessao, artigo.get("revid"), filtro.config)
            latencia = (time.perf_counter() - inicio) * 1000
            resultado = f"classe {classe}" if erro is None else f"erro: {erro}"
            print(f"{titulo}: {resultado} · backend {filtro.config['backend']} · {latencia:.0f} ms")
        return

    sessao = criar_sessao()
    if args.validar:
        validar_categorias(sessao, cfg)
    elif args.validar_feeds:
        ncfg, dcfg = cfg.get("noticias") or {}, cfg.get("dw") or {}
        validar_feeds(sessao, [ncfg, {"feeds": [dcfg["feed"]]} if dcfg.get("feed") else {}])
    else:
        gerar_edicao(sessao, cfg, semente=args.semente, usar_hist=not args.sem_historico,
                     escolhas=args.escolha, semana=args.semana)


if __name__ == "__main__":
    main()