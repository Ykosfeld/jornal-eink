"""Testes para o workflow do GitHub Actions e o utilitário scripts/pos_viagem.py."""
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml

from scripts.pos_viagem import (
    criar_backup,
    executar_git,
    extrair_slug_github,
    limpar_viagem,
    restaurar_estado,
)
from src.layout import fontes_usadas, layout_padrao, resolver_layout

RAIZ = Path(__file__).resolve().parent.parent


class PosViagemTests(unittest.TestCase):
    def test_extrair_slug_github(self):
        self.assertEqual(extrair_slug_github("git@github.com:Ykosfeld/jornal-eink.git"), "Ykosfeld/jornal-eink")
        self.assertEqual(extrair_slug_github("https://github.com/Ykosfeld/jornal-eink.git"), "Ykosfeld/jornal-eink")
        self.assertEqual(extrair_slug_github("https://github.com/Ykosfeld/jornal-eink"), "Ykosfeld/jornal-eink")
        self.assertIsNone(extrair_slug_github("https://gitlab.com/user/repo.git"))

    def test_workflow_yml_valido_e_config_sem_editor(self):
        wf_path = RAIZ / ".github" / "workflows" / "jornal.yml"
        wf = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
        # Em YAML, a chave 'on' pode virar booleano True se carregada por PyYAML 1.1; ambos identificam o bloco de gatilho
        gatilho = wf.get("on") if "on" in wf else wf.get(True)
        self.assertIn("workflow_dispatch", gatilho)
        self.assertNotIn("schedule", gatilho)
        self.assertEqual(wf["permissions"]["contents"], "write")

        cfg = yaml.safe_load((RAIZ / "config.yaml").read_text(encoding="utf-8"))
        cfg["saida"] = "saida"
        brutas = cfg.get("secoes") or layout_padrao(cfg)
        cfg["secoes"] = [
            {**sec, "fontes": [f for f in sec.get("fontes", []) if f != "editor"]}
            for sec in brutas
            if any(f != "editor" for f in sec.get("fontes", []))
        ]
        layout = resolver_layout(cfg)
        usadas = fontes_usadas(layout)
        self.assertNotIn("editor", usadas)
        self.assertIn("Música", usadas)
        self.assertIn("Cinema", usadas)

    def test_backup_restauracao_e_limpeza_local_em_repo_temporario(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.name", "Teste"], cwd=repo, check=True, capture_output=True)

            (repo / ".gitignore").write_text("historico.json\nrelatorios/\n", encoding="utf-8")
            (repo / "README.md").write_text("repo\n", encoding="utf-8")
            executar_git(repo, "add", ".gitignore", "README.md")
            executar_git(repo, "commit", "-m", "inicial")

            (repo / "historico.json").write_text('[{"titulo": "Antigo"}]\n', encoding="utf-8")
            (repo / "relatorios").mkdir()
            (repo / "relatorios" / "jornal_2026-11-29.relatorio.json").write_text("{}", encoding="utf-8")

            wt = base / "wt_viagem"
            executar_git(repo, "worktree", "add", "--orphan", "-b", "viagem", str(wt))
            (wt / "historico.json").write_text('[{"titulo": "Antigo"}, {"titulo": "Viagem"}]\n', encoding="utf-8")
            (wt / "relatorios").mkdir()
            (wt / "relatorios" / "jornal_2026-11-29.relatorio.json").write_text("{}", encoding="utf-8")
            (wt / "relatorios" / "jornal_2026-12-06.relatorio.json").write_text('{"novo": true}', encoding="utf-8")
            executar_git(wt, "add", "historico.json", "relatorios/")
            executar_git(wt, "commit", "-m", "estado viagem")
            executar_git(repo, "worktree", "remove", str(wt))
            executar_git(repo, "tag", "viagem-2026-12-06", "viagem")

            backup_dir = criar_backup(repo, pasta_base=base / "backups")
            self.assertIsNotNone(backup_dir)
            self.assertIn("Antigo", (backup_dir / "historico.json").read_text(encoding="utf-8"))

            restaurados = restaurar_estado(repo, ref="viagem")
            self.assertEqual(sorted(restaurados), ["historico.json", "relatorios"])
            self.assertIn("Viagem", (repo / "historico.json").read_text(encoding="utf-8"))
            self.assertTrue((repo / "relatorios" / "jornal_2026-12-06.relatorio.json").is_file())
            self.assertEqual(executar_git(repo, "status", "--short").stdout.strip(), "")

            res_limpeza = limpar_viagem(repo, slug=None, branch="viagem", apenas_local=True)
            self.assertTrue(res_limpeza["branch_local_removida"])
            self.assertEqual(res_limpeza["tags_locais_removidas"], ["viagem-2026-12-06"])
            self.assertEqual(executar_git(repo, "branch", "--list", "viagem").stdout.strip(), "")
