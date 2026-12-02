import datetime as dt
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from zipfile import ZipFile

import yaml

from src.cinema_clima import (
    _titulo_seguro,
    carregar_manifesto,
    coletar_cinema_clima,
    contar_palavras,
    eh_candidato_seguro,
    obter_entrada_semana,
    resolver_semana,
    validar_config,
)
from src.epub_builder import montar_epub
from src.layout import montar_secoes, resolver_layout


MANIFESTO_TESTE = {
    "ano": 2027,
    "semanas": [
        {
            "semana": 1,
            "tema": "Film Noir e Paranoia Urbana",
            "filme": {
                "titulo": "Chinatown",
                "titulo_original": "Chinatown",
                "ano": 1974,
                "diretor": "Roman Polanski",
            },
            "fontes_curadas": [
                {
                    "tipo": "wikipedia",
                    "alvo": "California water wars",
                    "idioma": "en",
                    "angulo": "Disputas históricas pela água na Califórnia",
                },
                {
                    "tipo": "wikipedia",
                    "alvo": "Guerra pela água na Califórnia",
                    "idioma": "pt",
                    "angulo": "Disputas históricas pela água",
                },
                {
                    "tipo": "url",
                    "alvo": "https://exemplo.com/ensaio-noir",
                    "idioma": "pt",
                    "angulo": "Ensaio sobre estética urbana",
                },
            ],
            "palavras_chave_fallback": [
                "História de Los Angeles",
                "Aqueduto de Los Angeles",
            ],
            "termos_bloqueados": [
                "Chinatown",
                "Jake Gittes",
                "Hollis Mulwray",
                "Noah Cross",
            ],
        },
        {
            "semana": 2,
            "tema": "Ficção Científica e Solidão Cósmica",
            "filme": {
                "titulo": "Solaris",
                "titulo_original": "Solyaris",
                "ano": 1972,
                "diretor": "Andrei Tarkovsky",
            },
            "fontes_curadas": [
                {
                    "tipo": "wikipedia",
                    "alvo": "Stanisław Lem",
                    "idioma": "pt",
                    "angulo": "O autor e a concepção filosófica",
                },
            ],
            "palavras_chave_fallback": [
                "Stanisław Lem",
            ],
            "termos_bloqueados": [
                "Solaris",
                "Solyaris",
                "Kris Kelvin",
            ],
        },
    ],
}


def criar_artigo_mock(titulo, palavras=400, pageid=101, lang="pt", url=None):
    texto = " ".join([f"palavra{i}" for i in range(palavras)])
    html = f"<p>{texto}</p>"
    return {
        "titulo": titulo,
        "pageid": pageid,
        "url": url or f"https://{lang}.wikipedia.org/wiki/{titulo.replace(' ', '_')}",
        "html": html,
        "chars": len(html),
        "lang": lang,
        "imagem": None,
    }


class CinemaClimaTests(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.manifesto_path = Path(self.tmp_dir.name) / "manifesto.yaml"
        self.manifesto_path.write_text(
            yaml.dump(MANIFESTO_TESTE, sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )
        self.cfg_base = {
            "cinema_clima": {
                "ativo": True,
                "manifesto": str(self.manifesto_path),
                "titulo_secao": "Sessão da Semana",
                "idiomas_fallback": ["pt", "en"],
                "min_palavras": 350,
                "max_palavras": 3500,
                "exibir_angulo": False,
                "exibir_card_sem_texto": True,
            },
            "wikipedia": {"api": "https://pt.wikipedia.org/w/api.php"},
        }

    def tearDown(self):
        self.tmp_dir.cleanup()

    def test_validar_config(self):
        cfg = validar_config({
            "ativo": True,
            "manifesto": "dados/cinema.yaml",
            "min_palavras": 300,
            "max_palavras": 1000,
            "idiomas_fallback": ["PT", "EN"],
        })
        self.assertTrue(cfg["ativo"])
        self.assertEqual(cfg["min_palavras"], 300)
        self.assertEqual(cfg["idiomas_fallback"], ["pt", "en"])

        with self.assertRaises(ValueError):
            validar_config({"min_palavras": 500, "max_palavras": 200})

        with self.assertRaises(ValueError):
            validar_config({"manifesto": ""})

        with self.assertRaises(ValueError):
            validar_config({"semana": 55})

    def test_carregar_manifesto_e_obter_semana(self):
        manifesto = carregar_manifesto(str(self.manifesto_path))
        self.assertIsNotNone(manifesto)
        self.assertEqual(manifesto["ano"], 2027)

        s1 = obter_entrada_semana(manifesto, 1)
        self.assertIsNotNone(s1)
        self.assertEqual(s1["filme"]["titulo"], "Chinatown")

        s99 = obter_entrada_semana(manifesto, 99)
        self.assertIsNone(s99)

        inexistente = carregar_manifesto("/caminho/que/nao/existe.yaml")
        self.assertIsNone(inexistente)

    def test_resolver_semana(self):
        manifesto = MANIFESTO_TESTE
        cfg = {"semana": 5}
        # Semana configurada tem prioridade
        self.assertEqual(resolver_semana(cfg, manifesto), 5)
        # Semana forçada por parâmetro sobrescreve tudo
        self.assertEqual(resolver_semana(cfg, manifesto, semana_forcada=3), 3)

        # Ano antes de 2027 (temporada não iniciada)
        hoje_2026 = dt.date(2026, 11, 22)
        self.assertIsNone(resolver_semana({}, manifesto, hoje=hoje_2026))

        # Ano depois de 2027 (temporada encerrada)
        hoje_2028 = dt.date(2028, 2, 1)
        self.assertIsNone(resolver_semana({}, manifesto, hoje=hoje_2028))

        # Primeira semana de 2027 (1 a 7 de janeiro de 2027)
        hoje_2027_w1 = dt.date(2027, 1, 3)
        self.assertEqual(resolver_semana({}, manifesto, hoje=hoje_2027_w1), 1)

        # Segunda semana de 2027 (8 a 14 de janeiro de 2027)
        hoje_2027_w2 = dt.date(2027, 1, 10)
        self.assertEqual(resolver_semana({}, manifesto, hoje=hoje_2027_w2), 2)

    def test_contar_palavras(self):
        html = "<p>Um dois três quatro cinco.</p><p>Seis sete oito nove dez.</p>"
        self.assertEqual(contar_palavras(html), 10)
        self.assertEqual(contar_palavras(""), 0)

    def test_guardrail_anti_spoiler_funcao_pura(self):
        entrada_s1 = MANIFESTO_TESTE["semanas"][0]

        # Rejeita próprio filme no título
        self.assertFalse(eh_candidato_seguro("Chinatown", "<p>Texto histórico</p>", entrada_s1))
        self.assertFalse(eh_candidato_seguro("Chinatown (filme)", "<p>Texto histórico</p>", entrada_s1))
        self.assertFalse(eh_candidato_seguro("Chinatown (1974 film)", "<p>Texto histórico</p>", entrada_s1))

        # Rejeita padrões de listas
        self.assertFalse(eh_candidato_seguro("Lista de filmes de 1974", "<p>Texto</p>", entrada_s1))
        self.assertFalse(eh_candidato_seguro("List of noir films", "<p>Texto</p>", entrada_s1))

        # Rejeita termos bloqueados no título ou no texto
        self.assertFalse(eh_candidato_seguro("Biografia de Jake Gittes", "<p>Texto</p>", entrada_s1))
        self.assertFalse(eh_candidato_seguro("Artigo Geral", "<p>O vilão é Noah Cross na trama.</p>", entrada_s1))

        # Rejeita sinopse ou análise explícita do próprio filme no texto
        self.assertFalse(eh_candidato_seguro(
            "Paranoia urbana em Hollywood",
            "<p>Chinatown dirigido por Roman Polanski é um clássico com enredo marcante.</p>",
            entrada_s1,
        ))

        # Aceita tema tangencial seguro
        self.assertTrue(eh_candidato_seguro(
            "California water wars",
            "<p>Disputas históricas e políticas pelo fornecimento de água no Vale de Owens na Califórnia.</p>",
            entrada_s1,
        ))

    @patch("src.cinema_clima.buscar_artigo")
    def test_caminho_feliz_nivel_1_wikipedia(self, mock_buscar):
        # 1. Caminho feliz (Nível 1 - Wikipédia): seleciona o primeiro candidato curado válido
        mock_buscar.return_value = criar_artigo_mock("California water wars", palavras=450, lang="en")
        sessao = MagicMock()

        item, motivo, info = coletar_cinema_clima(
            sessao, self.cfg_base, dt.date(2027, 1, 3), semana=1,
        )

        self.assertIsNotNone(item)
        self.assertEqual(motivo, "")
        self.assertEqual(info["nivel"], "curado")
        self.assertEqual(info["semana"], 1)
        self.assertEqual(item["fonte_id"], "cinema_clima")
        self.assertIn("SESSÃO DA SEMANA • SEMANA 1", item["html"])
        self.assertIn("Tema:</strong> Film Noir e Paranoia Urbana", item["html"])
        self.assertIn("Filme:</strong> Chinatown (1974)", item["html"])
        self.assertIn("California water wars", item["html"])
        mock_buscar.assert_called_once()

    @patch("src.cinema_clima.extrair_html_artigo")
    @patch("src.cinema_clima.buscar_artigo")
    def test_cascata_dentro_do_nivel_1_primeiro_falha_segundo_url(self, mock_buscar, mock_extrair):
        # 2. Cascata dentro do Nível 1: primeiro candidato falha (texto curto) -> seleciona o segundo (url)
        mock_buscar.return_value = criar_artigo_mock("California water wars", palavras=100)  # Curto demais (< 350)

        # Segundo candidato (url)
        corpo_valido = "<p>" + " ".join([f"palavra{i}" for i in range(400)]) + "</p>"
        mock_doc = MagicMock()
        mock_doc.short_title.return_value = "Ensaio sobre a Estética Urbana"
        mock_extrair.return_value = (corpo_valido, len(corpo_valido), mock_doc)

        sessao = MagicMock()
        mock_resp = MagicMock()
        mock_resp.text = "<html><body>" + corpo_valido + "</body></html>"
        mock_resp.encoding = "utf-8"
        sessao.get.return_value = mock_resp

        item, motivo, info = coletar_cinema_clima(
            sessao, self.cfg_base, dt.date(2027, 1, 3), semana=1,
        )

        self.assertIsNotNone(item)
        self.assertEqual(info["nivel"], "curado")
        self.assertEqual(info["titulo_artigo"], "Ensaio sobre a Estética Urbana")
        self.assertIn("Ensaio sobre a Estética Urbana", item["html"])
        self.assertIn("SESSÃO DA SEMANA • SEMANA 1", item["html"])

    @patch("src.cinema_clima.buscar_artigo")
    def test_deduplicacao_pula_curado_ja_no_historico(self, mock_buscar):
        # 3. Deduplicação: primeiro candidato já no histórico é pulado
        art1 = criar_artigo_mock("California water wars", palavras=400, pageid=101)
        art2 = criar_artigo_mock("Guerra pela água na Califórnia", palavras=400, pageid=102)

        def side_effect(sessao, cfg, titulo):
            if "California" in titulo:
                return art1
            return art2

        mock_buscar.side_effect = side_effect
        sessao = MagicMock()

        # Primeiro candidato já no histórico de títulos usados
        usados_titulos = {"california water wars"}
        item, motivo, info = coletar_cinema_clima(
            sessao, self.cfg_base, dt.date(2027, 1, 3),
            usados_titulos=usados_titulos, semana=1,
        )

        self.assertIsNotNone(item)
        self.assertEqual(info["nivel"], "curado")
        # Deve ter pulado o primeiro e selecionado o segundo candidato da Wikipédia
        self.assertEqual(info["titulo_artigo"], "Guerra pela água na Califórnia")

    @patch("src.cinema_clima.api")
    @patch("src.cinema_clima.buscar_artigo")
    def test_fallback_nivel_2_quando_curados_falham(self, mock_buscar, mock_api):
        # 4. Fallback (Nível 2): todos os curados falham -> busca por fallback retorna verbete válido
        def mock_buscar_fn(sessao, cfg, titulo):
            if titulo == "História de Los Angeles":
                return criar_artigo_mock("História de Los Angeles", palavras=500, pageid=555)
            return None
        mock_buscar.side_effect = mock_buscar_fn

        # Resposta da busca na API da Wikipédia
        mock_api.return_value = {
            "query": {
                "search": [
                    {"title": "História de Los Angeles", "snippet": "A história da fundação da metrópole."},
                ]
            }
        }
        sessao = MagicMock()
        # Mock do get caso tente a url curada
        sessao.get.side_effect = Exception("HTTP 404 Not Found")

        item, motivo, info = coletar_cinema_clima(
            sessao, self.cfg_base, dt.date(2027, 1, 3), semana=1,
        )

        self.assertIsNotNone(item)
        self.assertEqual(info["nivel"], "fallback")
        self.assertEqual(info["titulo_artigo"], "História de Los Angeles")
        self.assertIn("História de Los Angeles", item["html"])
        self.assertIn("SESSÃO DA SEMANA • SEMANA 1", item["html"])

    @patch("src.cinema_clima.api")
    @patch("src.cinema_clima.buscar_artigo")
    def test_guardrail_anti_spoiler_no_fallback(self, mock_buscar, mock_api):
        # 5. Guardrail Anti-Spoiler no fallback: candidatos com título do filme ou termos bloqueados são descartados
        mock_api.return_value = {
            "query": {
                "search": [
                    {"title": "Chinatown (filme)", "snippet": "Filme clássico com Jake Gittes."},  # Deve descartar!
                    {"title": "Noah Cross", "snippet": "Personagem fictício."},  # Bloqueado! Deve descartar!
                    {"title": "Aqueduto de Los Angeles", "snippet": "Obra de engenharia hídrica."},  # Seguro!
                ]
            }
        }

        art_aqueduto = criar_artigo_mock("Aqueduto de Los Angeles", palavras=400, pageid=777)
        def mock_buscar_anti_fn(sessao, cfg, titulo):
            if titulo == "Aqueduto de Los Angeles":
                return art_aqueduto
            return None
        mock_buscar.side_effect = mock_buscar_anti_fn
        sessao = MagicMock()
        sessao.get.side_effect = Exception("404")

        item, motivo, info = coletar_cinema_clima(
            sessao, self.cfg_base, dt.date(2027, 1, 3), semana=1,
        )

        self.assertIsNotNone(item)
        self.assertEqual(info["nivel"], "fallback")
        self.assertEqual(info["titulo_artigo"], "Aqueduto de Los Angeles")

    @patch("src.cinema_clima.api")
    @patch("src.cinema_clima.buscar_artigo")
    def test_degradacao_graciosa_nivel_3(self, mock_buscar, mock_api):
        # 6. Degradação graciosa (Nível 3): todas as fontes falham
        mock_buscar.return_value = None
        mock_api.return_value = {"query": {"search": []}}
        sessao = MagicMock()
        sessao.get.side_effect = Exception("Falha de rede total")

        # Com exibir_card_sem_texto = True
        self.cfg_base["cinema_clima"]["exibir_card_sem_texto"] = True
        item, motivo, info = coletar_cinema_clima(
            sessao, self.cfg_base, dt.date(2027, 1, 3), semana=1,
        )

        self.assertIsNotNone(item)
        self.assertEqual(info["nivel"], "vazio")
        self.assertIn("SESSÃO DA SEMANA • SEMANA 1", item["html"])
        self.assertIn("Nenhum texto de ambientação disponível", item["html"])

        # Com exibir_card_sem_texto = False
        self.cfg_base["cinema_clima"]["exibir_card_sem_texto"] = False
        item_none, motivo_none, info_none = coletar_cinema_clima(
            sessao, self.cfg_base, dt.date(2027, 1, 3), semana=1,
        )
        self.assertIsNone(item_none)
        self.assertIn("card sem texto desativado", motivo_none)

    def test_degradacao_graciosa_manifesto_ausente_ou_semana_inexistente(self):
        sessao = MagicMock()
        cfg_sem_manifesto = {
            "cinema_clima": {
                "ativo": True,
                "manifesto": "/caminho/inexistente.yaml",
                "titulo_secao": "Sessão da Semana",
                "min_palavras": 350,
                "max_palavras": 3500,
                "idiomas_fallback": ["pt"],
            }
        }
        item, motivo, info = coletar_cinema_clima(
            sessao, cfg_sem_manifesto, dt.date(2027, 1, 3), semana=1,
        )
        self.assertIsNone(item)
        self.assertIn("não encontrado", motivo)

        # Semana 10 não cadastrada no manifesto (manifesto tem semanas 1 e 2)
        item10, motivo10, _ = coletar_cinema_clima(
            sessao, self.cfg_base, dt.date(2027, 1, 3), semana=10,
        )
        self.assertIsNone(item10)
        self.assertIn("não cadastrada", motivo10)

        # Semana 99 fora do intervalo 1..52
        item99, motivo99, _ = coletar_cinema_clima(
            sessao, self.cfg_base, dt.date(2027, 1, 3), semana=99,
        )
        self.assertIsNone(item99)

    def test_exibir_angulo_editorial(self):
        art = criar_artigo_mock("California water wars", palavras=400)
        with patch("src.cinema_clima.buscar_artigo", return_value=art):
            sessao = MagicMock()
            # Com exibir_angulo = True
            self.cfg_base["cinema_clima"]["exibir_angulo"] = True
            item_com, _, _ = coletar_cinema_clima(
                sessao, self.cfg_base, dt.date(2027, 1, 3), semana=1,
            )
            self.assertIn("Disputas históricas pela água na Califórnia", item_com["html"])
            self.assertIn("cinema-clima-angulo", item_com["html"])

            # Com exibir_angulo = False
            self.cfg_base["cinema_clima"]["exibir_angulo"] = False
            item_sem, _, _ = coletar_cinema_clima(
                sessao, self.cfg_base, dt.date(2027, 1, 3), semana=1,
            )
            self.assertNotIn("cinema-clima-angulo", item_sem["html"])

    def test_renderizacao_epub(self):
        # 7. Renderização EPUB: HTML gerado contém cabeçalho minimalista e corpo limpo
        art = criar_artigo_mock("California water wars", palavras=400, lang="en")
        with patch("src.cinema_clima.buscar_artigo", return_value=art):
            item, _, _ = coletar_cinema_clima(
                MagicMock(), self.cfg_base, dt.date(2027, 1, 3), semana=1,
            )

        layout = resolver_layout(self.cfg_base)
        secoes = montar_secoes(layout, {"cinema_clima": [item]})

        with tempfile.TemporaryDirectory() as pasta:
            destino = Path(pasta) / "jornal_cinema.epub"
            montar_epub(
                {"titulo": "Jornal", "autor": "Autor", "idioma": "pt"},
                secoes, dt.date(2027, 1, 3), destino,
            )
            self.assertTrue(destino.exists())

            with ZipFile(destino) as epub:
                nomes = epub.namelist()
                item_xhtml = [n for n in nomes if n.endswith(".xhtml") and "item_" in n]
                self.assertTrue(len(item_xhtml) > 0)
                conteudo = epub.read(item_xhtml[0]).decode("utf-8")
                self.assertIn("SESSÃO DA SEMANA • SEMANA 1", conteudo)
                self.assertIn("Chinatown (1974)", conteudo)
                self.assertIn("California water wars", conteudo)
                self.assertIn("cinema-clima-header", conteudo)
                self.assertIn("cinema-clima-divisor", conteudo)
                self.assertIn('<div lang="en">', conteudo)
                # Sem cabeçalho duplicado acima do card
                self.assertNotIn('<p class="tema">Sessão da Semana', conteudo)
                self.assertEqual(conteudo.count("<h1>"), 1)
                self.assertIn("<h1>California water wars</h1>", conteudo)

    def test_artigo_longo_eh_truncado_por_palavras_sem_descartar(self):
        p1 = "<p>" + " ".join([f"p1_{i}" for i in range(2000)]) + "</p>"
        p2 = "<h2>Segunda Parte</h2>\n<p>" + " ".join([f"p2_{i}" for i in range(1800)]) + "</p>"
        p3 = "<h2>Terceira Parte</h2>\n<p>" + " ".join([f"p3_{i}" for i in range(500)]) + "</p>"
        art_longo = {
            "titulo": "Ensaio Longo",
            "pageid": 901,
            "url": "https://en.wikipedia.org/wiki/Ensaio_Longo",
            "html": f"{p1}\n{p2}\n{p3}",
            "chars": 25000,
            "lang": "en",
            "imagem": None,
        }
        with patch("src.cinema_clima.buscar_artigo", return_value=art_longo):
            item, motivo, info = coletar_cinema_clima(
                MagicMock(), self.cfg_base, dt.date(2027, 1, 3), semana=1,
            )
        self.assertIsNotNone(item)
        self.assertEqual(motivo, "")
        self.assertEqual(info["nivel"], "curado")
        self.assertLessEqual(contar_palavras(item["html"]), 3550)
        self.assertNotIn("Terceira Parte", item["html"])

    def test_wikisource_usa_dominio_proprio_e_nao_colide_pageid(self):
        manifesto_ws = {
            "ano": 2027,
            "semanas": [{
                "semana": 1,
                "tema": "Contos Fantásticos",
                "filme": {"titulo": "Filme Teste", "ano": 1970},
                "fontes_curadas": [{
                    "tipo": "wikisource",
                    "alvo": "O Alienista",
                    "idioma": "pt",
                }],
            }],
        }
        self.manifesto_path.write_text(
            yaml.dump(manifesto_ws, sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )
        art_ws = criar_artigo_mock(
            "O Alienista", palavras=400, pageid=1234, lang="pt",
            url="https://pt.wikisource.org/wiki/O_Alienista",
        )
        filtro_mock = MagicMock()
        filtro_mock.aceitavel.return_value = False

        with patch("src.cinema_clima.buscar_artigo", return_value=art_ws) as mock_buscar:
            item, _, info = coletar_cinema_clima(
                MagicMock(), self.cfg_base, dt.date(2027, 1, 3),
                filtro_qualidade=filtro_mock, semana=1,
            )

        self.assertIsNotNone(item)
        wcfg_usado = mock_buscar.call_args[0][1]
        self.assertEqual(wcfg_usado["api"], "https://pt.wikisource.org/w/api.php")
        self.assertIn("Wikisource", item["credito"])
        self.assertNotIn("pageid", item)  # evita colisão de pageid com pt.wikipedia.org
        filtro_mock.aceitavel.assert_not_called()

    def test_wikipedia_alemao_nao_chama_liftwing(self):
        manifesto_de = {
            "ano": 2027,
            "semanas": [{
                "semana": 1,
                "tema": "Expressionismo",
                "filme": {"titulo": "Metropolis", "ano": 1927},
                "fontes_curadas": [{
                    "tipo": "wikipedia",
                    "alvo": "Weimarer Republik",
                    "idioma": "de",
                }],
            }],
        }
        self.manifesto_path.write_text(
            yaml.dump(manifesto_de, sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )
        art_de = criar_artigo_mock("Weimarer Republik", palavras=400, pageid=7777, lang="de")
        filtro_mock = MagicMock()
        filtro_mock.aceitavel.return_value = False

        with patch("src.cinema_clima.buscar_artigo", return_value=art_de):
            item, _, info = coletar_cinema_clima(
                MagicMock(), self.cfg_base, dt.date(2027, 1, 3),
                filtro_qualidade=filtro_mock, semana=1,
            )

        self.assertIsNotNone(item)
        self.assertEqual(info["fonte"], "Wikipédia (de)")
        filtro_mock.aceitavel.assert_not_called()

    def test_curado_wikipedia_preserva_bio_e_bloqueia_proprio_filme(self):
        manifesto_bio = {
            "ano": 2027,
            "semanas": [{
                "semana": 1,
                "tema": "Ficção Científica",
                "filme": {"titulo": "Planet of the Apes", "ano": 1968},
                "fontes_curadas": [
                    {"tipo": "wikipedia", "alvo": "Planet of the Apes (1968 film)", "idioma": "en"},
                    {"tipo": "wikipedia", "alvo": "Pierre Boulle", "idioma": "pt"},
                ],
                "termos_bloqueados": ["Planet of the Apes", "O Planeta dos Macacos", "Estátua da Liberdade"],
            }],
        }
        self.manifesto_path.write_text(
            yaml.dump(manifesto_bio, sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )
        art_filme = criar_artigo_mock("Planet of the Apes (1968 film)", palavras=450, pageid=10, lang="en")
        art_bio = {
            "titulo": "Pierre Boulle",
            "pageid": 20,
            "url": "https://pt.wikipedia.org/wiki/Pierre_Boulle",
            "html": "<p>Pierre Boulle foi um escritor francês, autor de O Planeta dos Macacos. "
                    + " ".join([f"texto{i}" for i in range(400)]) + "</p>",
            "chars": 3000,
            "lang": "pt",
            "imagem": None,
        }
        with patch("src.cinema_clima.buscar_artigo", side_effect=[art_filme, art_bio]):
            item, _, info = coletar_cinema_clima(
                MagicMock(), self.cfg_base, dt.date(2027, 1, 3), semana=1,
            )
        self.assertIsNotNone(item)
        self.assertEqual(info["titulo_artigo"], "Pierre Boulle")

    def test_eh_candidato_seguro_pontuacao_e_falsos_positivos(self):
        entrada_mars = {
            "filme": {"titulo": "Mars Attacks!", "ano": 1996},
            "termos_bloqueados": ["Mars Attacks!", "Tim Burton"],
        }
        self.assertFalse(eh_candidato_seguro(
            "Cultura Pulp", "<p>Mars Attacks! is a 1996 American sci-fi film.</p>", entrada_mars,
        ))

        entrada_pi = {
            "filme": {"titulo": "Pi", "ano": 1998},
            "termos_bloqueados": ["Darren Aronofsky"],
        }
        self.assertTrue(eh_candidato_seguro("Número Pi", "<p>Constante matemática irracional.</p>", entrada_pi))
        self.assertFalse(eh_candidato_seguro("Pi (1998 film)", "<p>Thriller psicológico.</p>", entrada_pi))

        entrada_thief = {
            "filme": {"titulo": "Thief", "ano": 1981},
            "termos_bloqueados": ["Thief", "Michael Mann"],
        }
        # 'plot' longe de 'thief' em frases diferentes não deve causar falso positivo
        texto_distante = "<p>A thief stole bread in Paris. " + ("Historia da musica eletronica. " * 20) + "The plot of land was sold.</p>"
        self.assertTrue(eh_candidato_seguro("Musica Eletronica", texto_distante, {"filme": {"titulo": "Thief"}, "termos_bloqueados": []}))
        # Mas no fallback, 'thief' no texto bloqueado rejeita quando em termos_bloqueados
        self.assertFalse(eh_candidato_seguro("Musica Eletronica", texto_distante, entrada_thief))

    def test_resiliencia_yaml_nulo_e_html_invalido_em_url(self):
        manifesto_nulo = {
            "ano": 2027,
            "semanas": [{
                "semana": 1,
                "tema": "Tema Seguro",
                "filme": {"titulo": "Filme X", "ano": 1990},
                "fontes_curadas": [{"tipo": "url", "alvo": "https://exemplo.com/quebrado"}],
                "palavras_chave_fallback": None,
                "termos_bloqueados": None,
            }],
        }
        self.manifesto_path.write_text(
            yaml.dump(manifesto_nulo, sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )
        sessao = MagicMock()
        resp = MagicMock()
        resp.text = "<html></html>"
        resp.encoding = "utf-8"
        sessao.get.return_value = resp

        with patch("src.cinema_clima.extrair_html_artigo", side_effect=ValueError("Unparseable")), \
             patch("src.cinema_clima.api", return_value={"query": {"search": []}}):
            item, motivo, info = coletar_cinema_clima(
                sessao, self.cfg_base, dt.date(2027, 1, 3), semana=1,
            )
        self.assertIsNotNone(item)
        self.assertEqual(info["nivel"], "vazio")

    @patch("src.pipeline.coletar_curiosidades", return_value=([], [], {}))
    @patch("src.pipeline.coletar_secao_noticias", return_value=[])
    @patch("src.pipeline.coletar_secao_dw", return_value=[])
    @patch("src.pipeline.coletar_almanaque", return_value=None)
    @patch("src.pipeline.obter_secao_fofocas_com_motivo", return_value=(None, "sem fofocas"))
    @patch("src.cinema_clima.buscar_artigo")
    def test_gerar_edicao_com_semana_cinema(self, mock_buscar, mock_fofocas, mock_alm, mock_dw, mock_noticias, mock_curiosidades):
        import json
        from src.pipeline import gerar_edicao
        art = criar_artigo_mock("California water wars", palavras=400, pageid=888, lang="en")
        mock_buscar.return_value = art

        with tempfile.TemporaryDirectory() as pasta:
            saida_dir = Path(pasta) / "saida"
            hist_path = Path(pasta) / "historico.json"
            cfg = {
                "saida": str(saida_dir),
                "titulo": "Gazeta Teste",
                "autor": "Autor",
                "idioma": "pt",
                "temas": {},
                "secoes": [{"nome": "Sessão da Semana", "fontes": ["cinema_clima"]}],
                "historico": {"arquivo": str(hist_path), "esquecer_apos_semanas": 0},
                "cinema_clima": {
                    "ativo": True,
                    "manifesto": str(self.manifesto_path),
                    "titulo_secao": "Sessão da Semana",
                    "min_palavras": 350,
                    "max_palavras": 3500,
                    "idiomas_fallback": ["pt"],
                },
                "wikipedia": {"api": "https://pt.wikipedia.org/w/api.php"},
                "relatorio": {"ativar": True, "pasta": str(Path(pasta) / "relatorios")},
                "painel": {"ativar": True, "arquivo": str(Path(pasta) / "painel.html")},
            }
            sessao = MagicMock()
            destino = gerar_edicao(sessao, cfg, usar_hist=True, semana=1, hoje=dt.date(2026, 12, 2))
            self.assertTrue(destino.exists())

            rel_path = Path(pasta) / "relatorios" / f"{destino.stem}.relatorio.json"
            self.assertTrue(rel_path.exists())
            rel_dados = json.loads(rel_path.read_text(encoding="utf-8"))
            self.assertIn("cinema_clima", rel_dados)
            self.assertEqual(rel_dados["cinema_clima"]["semana"], 1)
            self.assertEqual(rel_dados["cinema_clima"]["nivel"], "curado")
            self.assertIn("Chinatown", rel_dados["cinema_clima"]["filme"])

            hist_dados = json.loads(hist_path.read_text(encoding="utf-8"))
            self.assertEqual(len(hist_dados), 1)
            self.assertEqual(hist_dados[0]["titulo"], "California water wars")
            self.assertEqual(hist_dados[0]["tipo"], "cinema_clima")
            self.assertEqual(hist_dados[0]["pageid"], 888)
            self.assertEqual(hist_dados[0]["lang"], "en")

    @patch("src.pipeline.coletar_curiosidades")
    @patch("src.pipeline.coletar_secao_noticias", return_value=[])
    @patch("src.pipeline.coletar_secao_dw", return_value=[])
    @patch("src.pipeline.coletar_almanaque", return_value=None)
    @patch("src.pipeline.obter_secao_fofocas_com_motivo", return_value=(None, "sem fofocas"))
    def test_gerar_edicao_em_2026_omite_secao_e_alerta(self, mock_fofocas, mock_alm, mock_dw, mock_noticias, mock_curiosidades):
        import json
        from src.pipeline import gerar_edicao
        art_tema = {
            "titulo": "Buraco negro", "pageid": 123,
            "url": "https://pt.wikipedia.org/wiki/Buraco_negro",
            "html": "<p>Texto.</p>", "chars": 2500, "caminho": "Astronomia", "imagem": None,
        }
        mock_curiosidades.return_value = ([("Astronomia", art_tema)], [], {})

        with tempfile.TemporaryDirectory() as pasta:
            cfg = {
                "saida": str(Path(pasta) / "saida"),
                "titulo": "Gazeta Teste",
                "autor": "Autor",
                "idioma": "pt",
                "temas": {"Astronomia": ["Astronomia"]},
                "secoes": [{"nome": "Ciência", "fontes": ["Astronomia"]}],
                "cinema_clima": {
                    "ativo": True,
                    "manifesto": str(self.manifesto_path),
                    "titulo_secao": "Sessão da Semana",
                },
                "wikipedia": {"api": "https://pt.wikipedia.org/w/api.php"},
                "relatorio": {"ativar": True, "pasta": str(Path(pasta) / "relatorios")},
                "painel": {"ativar": False},
            }
            destino = gerar_edicao(MagicMock(), cfg, usar_hist=False, hoje=dt.date(2026, 12, 2))
            rel_dados = json.loads((Path(pasta) / "relatorios" / f"{destino.stem}.relatorio.json").read_text(encoding="utf-8"))
            self.assertNotIn("cinema_clima", rel_dados)
            self.assertNotIn("Sessão da Semana", [s["nome"] for s in rel_dados["secoes"]])
            self.assertNotIn("cinema_clima", [f["fonte"] for f in rel_dados["fontes_sem_item"]])

    @patch("src.pipeline.coletar_curiosidades")
    @patch("src.pipeline.coletar_secao_noticias", return_value=[])
    @patch("src.pipeline.coletar_secao_dw", return_value=[])
    @patch("src.pipeline.coletar_almanaque", return_value=None)
    @patch("src.pipeline.obter_secao_fofocas_com_motivo", return_value=(None, "sem fofocas"))
    @patch("src.cinema_clima.api", return_value={"query": {"search": []}})
    @patch("src.cinema_clima.buscar_artigo", return_value=None)
    def test_gerar_edicao_2027_nivel_3_sem_card_omite_secao_e_registra_relatorio(
        self, mock_buscar, mock_api, mock_fofocas, mock_alm, mock_dw, mock_noticias, mock_curiosidades,
    ):
        import json
        from src.pipeline import gerar_edicao
        art_tema = {
            "titulo": "Buraco negro", "pageid": 123,
            "url": "https://pt.wikipedia.org/wiki/Buraco_negro",
            "html": "<p>Texto.</p>", "chars": 2500, "caminho": "Astronomia", "imagem": None,
        }
        mock_curiosidades.return_value = ([("Astronomia", art_tema)], [], {})

        with tempfile.TemporaryDirectory() as pasta:
            cfg = {
                "saida": str(Path(pasta) / "saida"),
                "titulo": "Gazeta Teste",
                "autor": "Autor",
                "idioma": "pt",
                "temas": {"Astronomia": ["Astronomia"]},
                "secoes": [{"nome": "Ciência", "fontes": ["Astronomia"]}],
                "cinema_clima": {
                    "ativo": True,
                    "manifesto": str(self.manifesto_path),
                    "titulo_secao": "Sessão da Semana",
                    "exibir_card_sem_texto": False,
                },
                "wikipedia": {"api": "https://pt.wikipedia.org/w/api.php"},
                "relatorio": {"ativar": True, "pasta": str(Path(pasta) / "relatorios")},
                "painel": {"ativar": False},
            }
            sessao = MagicMock()
            sessao.get.side_effect = Exception("Falha de rede")
            destino = gerar_edicao(sessao, cfg, usar_hist=False, hoje=dt.date(2027, 1, 3))
            rel_dados = json.loads((Path(pasta) / "relatorios" / f"{destino.stem}.relatorio.json").read_text(encoding="utf-8"))
            self.assertNotIn("Sessão da Semana", [s["nome"] for s in rel_dados["secoes"]])
            self.assertIn("cinema_clima", rel_dados)
            self.assertEqual(rel_dados["cinema_clima"]["nivel"], "vazio")
            self.assertEqual(rel_dados["cinema_clima"]["semana"], 1)

    @patch("src.cinema_clima.api")
    @patch("src.cinema_clima.buscar_artigo")
    def test_fallback_rejeita_lista_estrutural_e_desambiguacao(self, mock_buscar, mock_api):
        # Prosa > 100 chars e < 2000 chars, mas dominada por <ul><li> (> 55%) -> deve ser rejeitada como lista
        itens_li = "".join(f"<li>Item numero {i} com bastante texto para somar</li>" for i in range(60))
        art_lista = {
            "titulo": "Referencias diversas",
            "pageid": 301,
            "url": "https://pt.wikipedia.org/wiki/Referencias_diversas",
            "html": f"<p>Introducao curta com mais de cem caracteres para testar o limite minimo de prosa.</p><ul>{itens_li}</ul>",
            "chars": 2500,
            "lang": "pt",
            "categorias": [],
            "imagem": None,
        }
        art_desambig = {
            "titulo": "Termo ambiguo",
            "pageid": 302,
            "url": "https://pt.wikipedia.org/wiki/Termo_ambiguo",
            "html": "<p>" + " ".join(f"palavra{i}" for i in range(400)) + "</p>",
            "chars": 3000,
            "lang": "pt",
            "categorias": ["Categoria:!Desambiguação"],
            "imagem": None,
        }
        art_bom = criar_artigo_mock("Aqueduto de Los Angeles", palavras=400, pageid=303)

        mock_api.return_value = {
            "query": {
                "search": [
                    {"title": "Referencias diversas", "snippet": "Coletanea."},
                    {"title": "Termo ambiguo", "snippet": "Varios significados."},
                    {"title": "Aqueduto de Los Angeles", "snippet": "Obra historica."},
                ]
            }
        }

        def buscar_fn(sessao, wcfg, titulo):
            return {
                "Referencias diversas": art_lista,
                "Termo ambiguo": art_desambig,
                "Aqueduto de Los Angeles": art_bom,
            }.get(titulo)

        mock_buscar.side_effect = buscar_fn
        sessao = MagicMock()
        sessao.get.side_effect = Exception("404")

        item, _, info = coletar_cinema_clima(
            sessao, self.cfg_base, dt.date(2027, 1, 3), semana=1,
        )
        self.assertIsNotNone(item)
        self.assertEqual(info["nivel"], "fallback")
        self.assertEqual(info["titulo_artigo"], "Aqueduto de Los Angeles")

    def test_wikisource_fallback_limpa_ruido_mediawiki(self):
        manifesto_ws = {
            "ano": 2027,
            "semanas": [{
                "semana": 1,
                "tema": "Contos",
                "filme": {"titulo": "Filme Teste", "ano": 1970},
                "fontes_curadas": [{
                    "tipo": "wikisource",
                    "alvo": "O Alienista",
                    "idioma": "pt",
                }],
            }],
        }
        self.manifesto_path.write_text(
            yaml.dump(manifesto_ws, sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )
        corpo_ws = " ".join(f"conto{i}" for i in range(400))
        parse_json = {
            "parse": {
                "pageid": 555,
                "title": "O Alienista",
                "text": (
                    '<div class="mw-parser-output">'
                    '<div class="ws-noexport"><p>Capítulo anterior | Próximo capítulo</p></div>'
                    '<table class="navbox"><tr><td>Navegação</td></tr></table>'
                    f'<h2><span class="mw-editsection">[editar]</span>Capítulo I</h2>'
                    f'<p>{corpo_ws}</p>'
                    '</div>'
                ),
            }
        }
        with patch("src.cinema_clima.buscar_artigo", return_value=None), \
             patch("src.cinema_clima.api", return_value=parse_json):
            item, _, info = coletar_cinema_clima(
                MagicMock(), self.cfg_base, dt.date(2027, 1, 3), semana=1,
            )
        self.assertIsNotNone(item)
        self.assertEqual(info["titulo_artigo"], "O Alienista")
        self.assertNotIn("Capítulo anterior", item["html"])
        self.assertNotIn("[editar]", item["html"])
        self.assertIn("conto10", item["html"])

    def test_data_inicio_no_config_e_validacao(self):
        cfg_val = validar_config({"ativo": True, "data_inicio": "2027-01-04"})
        self.assertEqual(cfg_val["data_inicio"], "2027-01-04")
        with self.assertRaises(ValueError):
            validar_config({"data_inicio": "04/01/2027"})

        self.assertIsNone(resolver_semana(cfg_val, MANIFESTO_TESTE, hoje=dt.date(2027, 1, 3)))
        self.assertEqual(resolver_semana(cfg_val, MANIFESTO_TESTE, hoje=dt.date(2027, 1, 4)), 1)
        self.assertEqual(resolver_semana(cfg_val, MANIFESTO_TESTE, hoje=dt.date(2027, 1, 11)), 2)

    def test_manifesto_oficial_52_semanas_valido(self):
        manifesto = carregar_manifesto("dados/cinema_semanal.yaml")
        self.assertIsNotNone(manifesto)
        self.assertEqual(manifesto["ano"], 2027)
        semanas = manifesto["semanas"]
        self.assertEqual([s["semana"] for s in semanas], list(range(1, 53)))
        for s in semanas:
            self.assertTrue(s.get("tema"))
            self.assertTrue((s.get("filme") or {}).get("titulo"))
            fontes = s.get("fontes_curadas") or []
            self.assertGreaterEqual(len(fontes), 1)
            for fc in fontes:
                self.assertIn(fc.get("tipo"), {"wikipedia", "url", "wikisource"})
                self.assertTrue(fc.get("alvo"))
                self.assertTrue(_titulo_seguro(fc["alvo"], s), f"Semana {s['semana']}: {fc['alvo']}")


if __name__ == "__main__":
    unittest.main()
