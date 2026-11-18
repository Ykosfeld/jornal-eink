import random
import unittest
from unittest.mock import patch

from src.qualidade import FiltroQualidade, avaliar_qualidade
from src.wikipedia import (
    artigo_aceitavel,
    buscar_artigo,
    eh_artigo_lista,
    limpar_html,
    sortear_artigo,
    subcategoria_eh_lista,
    titulo_eh_lista,
)


class Resposta:
    def __init__(self, dados, status_code=200, headers=None):
        self.dados = dados
        self.status_code = status_code
        self.headers = headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(f"status {self.status_code}")

    def json(self):
        return self.dados


class SessaoFalsa:
    def __init__(self, resposta=None, erro=None):
        self.resposta = resposta
        self.erro = erro
        self.chamadas = []

    def get(self, url, params=None, timeout=None):
        self.chamadas.append(("get", url, params, timeout))
        return self.resposta

    def post(self, url, **kwargs):
        self.chamadas.append(("post", url, kwargs))
        if self.erro:
            raise self.erro
        return self.resposta


def configuracao(**extra):
    return {
        "api": "https://pt.wikipedia.org/w/api.php",
        "max_caracteres": 15000,
        "min_caracteres": 20,
        "tentativas": 2,
        "profundidade_max": 0,
        "titulos_ignorados_prefixos": [],
        **extra,
    }


class WikipediaQualityTests(unittest.TestCase):
    def test_limpar_html_converte_formula_wikipedia_uma_unica_vez(self):
        extrato = """
        <p>Fermat: <span class="mwe-math-element">
          <span class="mwe-math-mathml-inline">
            <math><semantics><mrow><mn>5</mn></mrow>
              <annotation encoding="application/x-tex">{\\displaystyle 5}</annotation>
            </semantics></math>
          </span>
          <img class="mwe-math-fallback-image-inline" alt="{\\displaystyle 5}"/>
        </span> até <span class="mwe-math-element">
          <span class="mwe-math-mathml-inline">
            <math><semantics><mrow><msub><mi>F</mi><mn>23288</mn></msub></mrow>
              <annotation encoding="application/x-tex">F_{23288}</annotation>
            </semantics></math>
          </span>
          <img class="mwe-math-fallback-image-inline" alt="{\\displaystyle F_{23288}}"/>
        </span>.</p>
        """
        corpo, _ = limpar_html(extrato, 15000)
        self.assertEqual(corpo.count("<math"), 2)
        self.assertNotIn("<img", corpo)
        self.assertIn("F_{23288}", corpo)
        self.assertEqual(corpo.count("<mn>5</mn>"), 1)

    def test_limpar_html_com_math_tag_tendo_classe_mwe_math_element(self):
        extrato = """
        <p>A equação mais famosa:
          <math class="mwe-math-element" xmlns="http://www.w3.org/1998/Math/MathML">
            <semantics>
              <mrow><mi>E</mi><mo>=</mo><mi>m</mi><msup><mi>c</mi><mn>2</mn></msup></mrow>
              <annotation encoding="application/x-tex">E=mc^2</annotation>
            </semantics>
          </math>
        e outra fórmula simples:
          <math><semantics><annotation encoding="application/x-tex">F=ma</annotation></semantics></math>
        .</p>
        """
        corpo, _ = limpar_html(extrato, 15000)
        self.assertEqual(corpo.count("<math"), 2)
        self.assertIn("E=mc^2", corpo)
        self.assertIn("F=ma", corpo)

    def test_limpar_html_com_formulas_aninhadas(self):
        extrato = """
        <p>Fórmula:
          <span class="mwe-math-element">
            <span class="mwe-math-mathml-inline">
              <math class="mwe-math-element">
                <annotation encoding="application/x-tex">a + b = c</annotation>
              </math>
            </span>
          </span>
        .</p>
        """
        corpo, _ = limpar_html(extrato, 15000)
        self.assertEqual(corpo.count("<math"), 1)
        self.assertIn("a + b = c", corpo)

    def test_buscar_artigo_retorna_id_da_revisao_atual(self):
        sessao = SessaoFalsa(Resposta({"query": {"pages": [{
            "pageid": 12, "title": "Artigo redirecionado",
            "fullurl": "https://pt.wikipedia.org/wiki/Artigo_redirecionado",
            "extract": "<p>Texto do artigo com conteúdo suficiente.</p>",
            "revisions": [{"revid": 456}],
        }]}}))
        artigo = buscar_artigo(sessao, configuracao(), "Artigo")
        self.assertEqual(artigo["revid"], 456)

    def test_liftwing_envia_post_e_interpreta_classe_por_nome(self):
        sessao = SessaoFalsa(Resposta({"ptwiki": {"scores": {"456": {
            "articlequality": {"score": {"prediction": "B"}}
        }}}}))
        classe, erro = avaliar_qualidade(
            sessao, 456, {"modelo": "ptwiki-articlequality", "timeout": 7},
        )
        self.assertEqual((classe, erro), (4, None))
        metodo, url, kwargs = sessao.chamadas[0]
        self.assertEqual(metodo, "post")
        self.assertTrue(url.endswith("/ptwiki-articlequality:predict"))
        self.assertEqual(kwargs["json"], {"rev_id": 456})
        self.assertEqual(kwargs["timeout"], 7)

    @patch("src.wikipedia.membros", return_value=(["Candidato"], []))
    @patch("src.wikipedia.buscar_artigo")
    @patch("src.qualidade.avaliar_qualidade", side_effect=[(3, None), (4, None)])
    def test_rejeita_classe_inferior_e_tenta_outro_candidato(
        self, avaliar, buscar, _membros
    ):
        buscar.return_value = {"pageid": 12, "titulo": "Candidato", "chars": 100, "revid": 456}
        artigo = sortear_artigo(
            object(), configuracao(filtro_qualidade={"ativar": True, "classe_minima": "B"}),
            ["Raiz"], set(), set(), random.Random(1),
        )
        self.assertEqual(artigo["titulo"], "Candidato")
        self.assertEqual(avaliar.call_count, 2)

    def test_disjuntor_para_de_fazer_requisicoes(self):
        class Falha:
            def post(self, *args, **kwargs):
                self.chamadas += 1
                raise TimeoutError("falha")

            chamadas = 0

        sessao = Falha()
        filtro = FiltroQualidade({"filtro_qualidade": {
            "ativar": True, "falhas_consecutivas_max": 2,
        }})
        art = {"titulo": "A", "revid": 1}
        with patch("src.qualidade.avaliar_qualidade", return_value=(None, "timeout")):
            self.assertTrue(filtro.aceitavel(sessao, art))
            self.assertTrue(filtro.aceitavel(sessao, {"titulo": "B", "revid": 2}))
            self.assertTrue(filtro.aceitavel(sessao, {"titulo": "C", "revid": 3}))
        self.assertTrue(filtro.disjuntor_acionado)
        self.assertEqual(filtro.sem_filtro, ["A", "B", "C"])

    @patch("src.wikipedia.membros", return_value=(["ArtigoComFalha", "ArtigoBom"], []))
    @patch("src.wikipedia.buscar_artigo")
    def test_sortear_artigo_continua_quando_artigo_lanca_excecao(self, buscar, _membros):
        buscar.side_effect = [
            ValueError("Cannot replace one element with another when the element to be replaced is not part of a tree."),
            {"pageid": 99, "titulo": "ArtigoBom", "chars": 500, "revid": 10},
        ]
        with self.assertLogs("src.wikipedia", level="WARNING") as cm:
            artigo = sortear_artigo(
                object(), configuracao(tentativas=2),
                ["Raiz"], set(), set(), random.Random(1),
            )
        self.assertIsNotNone(artigo)
        self.assertEqual(artigo["titulo"], "ArtigoBom")
        self.assertIn("Falha ao processar artigo", cm.output[0])

    @patch("src.wikipedia.baixar_imagem")
    def test_adiar_imagem_baixa_somente_quando_aprovado(self, mock_img):
        mock_img.return_value = {"bytes": b"jpg", "arquivo": "Foto.jpg"}
        sessao = SessaoFalsa(Resposta({"query": {"pages": [{
            "pageid": 55, "title": "Artigo",
            "fullurl": "https://pt.wikipedia.org/wiki/Artigo",
            "extract": "<p>Texto longo suficiente para passar no filtro.</p>",
            "revisions": [{"revid": 789}],
            "thumbnail": {"source": "https://upload.wikimedia.org/t.jpg", "width": 400, "height": 300},
            "pageimage": "Foto.jpg",
        }]}}))
        cfg = configuracao(adiar_imagem=True, imagens={"ativar": True, "tamanho_min": 150})
        art = buscar_artigo(sessao, cfg, "Artigo")
        self.assertIsNone(art["imagem"])
        mock_img.assert_not_called()

        from src.wikipedia import garantir_imagem
        garantir_imagem(sessao, art, cfg["imagens"])
        self.assertEqual(mock_img.call_count, 1)
        self.assertEqual(art["imagem"]["arquivo"], "Foto.jpg")

    @patch("src.wikipedia.membros", return_value=(["Esboco", "Completo"], []))
    @patch("src.wikipedia.buscar_artigo")
    def test_sortear_artigo_usa_cache_membros_e_testa_outros_da_mesma_folha(self, mock_buscar, mock_membros):
        def side_buscar(sessao, cfg, titulo):
            if titulo == "Esboco":
                return {"pageid": 1, "titulo": "Esboco", "chars": 5, "revid": 10}
            return {"pageid": 2, "titulo": "Completo", "chars": 500, "revid": 20}

        mock_buscar.side_effect = side_buscar
        cache = {}
        diag = {}
        art = sortear_artigo(
            object(), configuracao(tentativas=1, min_caracteres=50),
            ["Raiz"], set(), set(), random.Random(0),
            cache_membros=cache, diagnostico=diag,
        )
        self.assertIsNotNone(art)
        self.assertEqual(art["titulo"], "Completo")
        self.assertEqual(mock_membros.call_count, 1)

    @patch("src.wikipedia.membros", return_value=(["ArtigoPT"], []))
    @patch("src.wikipedia.buscar_artigo")
    def test_pageid_de_outro_idioma_nao_colide_com_ptwiki(self, mock_buscar, _membros):
        mock_buscar.return_value = {"pageid": 777, "titulo": "ArtigoPT", "chars": 500, "revid": 1, "lang": "pt"}
        # ID 777 publicado na enwiki não deve bloquear pageid 777 da ptwiki
        art = sortear_artigo(
            object(), configuracao(tentativas=1),
            ["Raiz"], set(), {("en", 777)}, random.Random(1),
        )
        self.assertIsNotNone(art)
        self.assertEqual(art["pageid"], 777)

        # Já ("pt", 777) bloqueia corretamente
        art_bloq = sortear_artigo(
            object(), configuracao(tentativas=1),
            ["Raiz"], set(), {("pt", 777)}, random.Random(1),
        )
        self.assertIsNone(art_bloq)

    def test_filtro_anti_listas_tres_camadas(self):
        # Camada 1: títulos PT/EN (prefixos e sufixos) e subcategorias
        self.assertTrue(titulo_eh_lista("Cronologia da Segunda Guerra Mundial"))
        self.assertTrue(titulo_eh_lista("Discografia de Chico Buarque"))
        self.assertTrue(titulo_eh_lista("List of unsolved problems in physics"))
        self.assertTrue(titulo_eh_lista("The Beatles discography"))
        self.assertTrue(titulo_eh_lista("Martin Scorsese filmography"))
        self.assertFalse(titulo_eh_lista("Teorema Fundamental da Álgebra"))

        self.assertTrue(subcategoria_eh_lista("Listas de matemática"))
        self.assertTrue(subcategoria_eh_lista("Discografias de músicos britânicos"))
        self.assertFalse(subcategoria_eh_lista("Físicos do século XX"))

        # Camada 2: categorias da Wikipédia retornadas pela API
        art_cat_lista = {
            "titulo": "Obras de Fulano",
            "chars": 3000,
            "categorias": ["Categoria:Músicos", "Categoria:Discografias de rock"],
            "html": "<p>" + (" prosa " * 400) + "</p>",
        }
        self.assertTrue(eh_artigo_lista(art_cat_lista, {"min_caracteres": 2000}))

        # Camada 3: proporção estrutural <li> vs <p> (lista disfarçada vs artigo com lista auxiliar)
        itens_li = "".join(f"<li>Item enumerado número {i} com descrição curta</li>" for i in range(40))
        art_estrutural_lista = {
            "titulo": "Campeões Regionais",
            "chars": 2500,
            "categorias": ["Categoria:Esporte"],
            "html": f"<p>Introdução curtinha.</p><ul>{itens_li}</ul>",
        }
        self.assertTrue(eh_artigo_lista(art_estrutural_lista, {"min_caracteres": 2000}))
        self.assertFalse(artigo_aceitavel(object(), {"min_caracteres": 500, "filtro_qualidade": {"ativar": False}}, art_estrutural_lista))

        # Artigo normal com prosa longa (>= min_caracteres) + lista de exemplos deve passar!
        prosa_rica = "<p>" + ("Explicação científica detalhada sobre o fenômeno físico. " * 45) + "</p>"
        art_prosa_com_lista = {
            "titulo": "Efeito Fotoelétrico",
            "chars": 3500,
            "categorias": ["Categoria:Física quântica"],
            "html": f"{prosa_rica}<ul><li>Aplicação 1</li><li>Aplicação 2</li></ul>",
        }
        self.assertFalse(eh_artigo_lista(art_prosa_com_lista, {"min_caracteres": 2000}))

    @patch("src.wikipedia.membros", return_value=(["Cronologia da Física", "Eletrodinâmica"], ["Listas de física"]))
    @patch("src.wikipedia.buscar_artigo")
    def test_sortear_artigo_ignora_subcategoria_de_listas_e_titulos_lista(self, mock_buscar, _membros):
        mock_buscar.return_value = {
            "pageid": 88, "titulo": "Eletrodinâmica", "chars": 2500, "revid": 12,
            "categorias": ["Categoria:Eletromagnetismo"], "html": "<p>" + ("x" * 2500) + "</p>",
        }
        art = sortear_artigo(
            object(), configuracao(tentativas=2, profundidade_max=2, min_caracteres=500),
            ["Física"], set(), set(), random.Random(3),
        )
        self.assertIsNotNone(art)
        self.assertEqual(art["titulo"], "Eletrodinâmica")
        # Garante que nunca tentou buscar 'Cronologia da Física' nem desceu em 'Listas de física'
        self.assertEqual([c.args[2] for c in mock_buscar.call_args_list], ["Eletrodinâmica"])


if __name__ == "__main__":
    unittest.main()
