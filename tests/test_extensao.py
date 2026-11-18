"""Testes unitários para o host nativo da extensão (extensao/host.py) e limpeza de fila."""
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest

from src.escolha import consumir_fila, ler_fila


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


if __name__ == "__main__":
    unittest.main()
