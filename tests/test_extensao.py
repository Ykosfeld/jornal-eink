"""Testes unitários para o host nativo da extensão (extensao/host.py) e limpeza de fila."""
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest

from src.escolha import coletar_escolhas, consumir_fila, ler_fila


def _carregar_host_sem_pycache():
    """Carrega extensao/host.py sem criar __pycache__ (o Chromium proíbe pastas '_' na extensão)."""
    anterior = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        caminho_host = Path(__file__).resolve().parent.parent / "extensao" / "host.py"
        spec = importlib.util.spec_from_file_location("jornal_eink_host", caminho_host)
        modulo = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(modulo)
        return modulo
    finally:
        sys.dont_write_bytecode = anterior


_host = _carregar_host_sem_pycache()
salvar_entrada = _host.salvar_entrada
sanitizar_comentario = _host.sanitizar_comentario


class TestExtensaoHost(unittest.TestCase):
    def test_sanitizar_comentario_remove_pipes_e_quebras(self):
        bruto = "Nota linha 1\nlinha 2 | com pipe\r\ne espaços"
        limpo = sanitizar_comentario(bruto)
        self.assertNotIn("|", limpo)
        self.assertNotIn("\n", limpo)
        self.assertIn("·", limpo)

    def test_salvar_entrada_valida_deduplica_e_nao_cria_linhas_em_branco(self):
        with tempfile.TemporaryDirectory() as pasta:
            arq = Path(pasta) / "escolha_do_editor.txt"
            # Simula arquivo legado cheio de linhas vazias no início
            arq.write_text("\n\n\n", encoding="utf-8")

            r_vazio = salvar_entrada({"url": ""}, file_path=arq)
            self.assertFalse(r_vazio["success"])

            r_invalido = salvar_entrada({"url": "ftp://exemplo.com"}, file_path=arq)
            self.assertFalse(r_invalido["success"])

            r1 = salvar_entrada({
                "url": "https://pt.wikipedia.org/wiki/Fuga_(música)",
                "comment": "muito bom | recomendo\nmesmo",
                "lang": "pt",
            }, file_path=arq)
            self.assertTrue(r1["success"])
            self.assertFalse(r1["duplicate"])

            # Duplicata não é gravada de novo
            r_dup = salvar_entrada({
                "url": "https://pt.wikipedia.org/wiki/Fuga_(música)",
                "comment": "outra nota",
                "lang": "pt",
            }, file_path=arq)
            self.assertTrue(r_dup["success"])
            self.assertTrue(r_dup["duplicate"])

            conteudo = arq.read_text(encoding="utf-8")
            linhas = conteudo.splitlines()
            self.assertEqual(len(linhas), 1)
            self.assertEqual(
                linhas[0],
                "https://pt.wikipedia.org/wiki/Fuga_(música) | muito bom · recomendo mesmo | lang=pt",
            )

            # A linha gerada é interpretada sem erros pelo coletor da Escolha do Editor
            _, entradas = ler_fila(arq)
            self.assertEqual(len(entradas), 1)
            self.assertEqual(entradas[0]["lang"], "pt")
            self.assertEqual(entradas[0]["nota"], "muito bom · recomendo mesmo")

    def test_consumir_fila_remove_linhas_vazias_acumuladas(self):
        with tempfile.TemporaryDirectory() as pasta:
            arq = Path(pasta) / "escolha_do_editor.txt"
            arq.write_text(
                "\n\n\nhttps://exemplo.com/1\n\n\nhttps://exemplo.com/2\n\n",
                encoding="utf-8",
            )
            linhas, entradas = ler_fila(arq)
            fila = {"caminho": arq, "linhas": linhas, "publicados": {entradas[0]["idx"]}}
            consumir_fila(fila)
            self.assertEqual(arq.read_text(encoding="utf-8"), "https://exemplo.com/2\n")

    def test_pasta_extensao_nao_cria_pycache(self):
        pasta_ext = Path(__file__).resolve().parent.parent / "extensao"
        proibidos = [p.name for p in pasta_ext.iterdir() if p.name.startswith("_") and p.name != "_locales"]
        self.assertEqual(proibidos, [])

    def test_captura_html_upgrade_de_entrada_e_limpeza_pos_publicacao(self):
        html_autenticado = """<!DOCTYPE html>
        <html lang="en">
        <head><title>Exclusive Investigation</title></head>
        <body><article>""" + "".join(
            f"<p>Paragraph {i} of the subscriber-only article captured directly from the browser tab.</p>"
            for i in range(1, 12)
        ) + """</article></body></html>"""

        with tempfile.TemporaryDirectory() as pasta:
            raiz_tmp = Path(pasta)
            arq_fila = raiz_tmp / "escolha_do_editor.txt"
            pasta_salvas = raiz_tmp / "escolhas_salvas"
            arq_manual_externo = raiz_tmp / "manual_fora_da_pasta.html"
            arq_manual_externo.write_text(html_autenticado, encoding="utf-8")

            # 1. Salva primeiro sem HTML, depois atualiza (upgrade) o mesmo link enviando htmlContent
            r_sem_html = salvar_entrada({
                "url": "https://revista.exemplo.com/exclusivo",
                "comment": "ler no domingo",
                "lang": "en",
            }, file_path=arq_fila, saved_dir=pasta_salvas)
            self.assertTrue(r_sem_html["success"])
            self.assertFalse(r_sem_html["saved_html"])

            r_upgrade = salvar_entrada({
                "url": "https://revista.exemplo.com/exclusivo",
                "comment": "",
                "lang": "en",
                "htmlContent": html_autenticado,
            }, file_path=arq_fila, saved_dir=pasta_salvas)
            self.assertTrue(r_upgrade["success"])
            self.assertTrue(r_upgrade["upgraded"])
            self.assertTrue(r_upgrade["saved_html"])
            self.assertTrue(r_upgrade["html_file"].startswith("escolhas_salvas/"))

            caminho_snapshot = raiz_tmp / r_upgrade["html_file"]
            self.assertTrue(caminho_snapshot.is_file())

            # Adiciona também um item apontando para arquivo manual fora de escolhas_salvas/
            with arq_fila.open("a", encoding="utf-8") as f:
                f.write(f"https://outro.com/manual | @{arq_manual_externo.name} | lang=en\n")

            # 2. Coleta ambas as escolhas a partir dos HTMLs locais (zero chamadas de rede!)
            cfg = {
                "escolha_do_editor": {"arquivo": str(arq_fila), "quantidade": 5, "min_caracteres": 200},
                "wikipedia": {"api": "https://pt.wikipedia.org/w/api.php"},
            }
            itens, fila = coletar_escolhas(object(), cfg)
            self.assertEqual(len(itens), 2)
            self.assertIn("subscriber-only article captured directly", itens[0]["html"])
            self.assertEqual(itens[0]["nota"], "ler no domingo")
            self.assertEqual(itens[0]["lang"], "en")

            # 3. Consumir a fila apaga o snapshot em escolhas_salvas/, mas preserva o arquivo manual fora dela!
            consumir_fila(fila)
            self.assertFalse(caminho_snapshot.exists())
            self.assertTrue(arq_manual_externo.exists())
            self.assertEqual(arq_fila.read_text(encoding="utf-8"), "")


if __name__ == "__main__":
    unittest.main()
