#!/usr/bin/env python3
"""Restaura histórico/relatórios da branch de viagem e limpa tags/branches após o retorno.

Uso típico na volta da viagem (na branch main):
    python3 scripts/pos_viagem.py                  # traz historico.json e relatorios/ de origin/viagem
    python3 scripts/pos_viagem.py --baixar-epubs   # também baixa os .epub das Releases viagem-*
    python3 scripts/pos_viagem.py --limpar         # restaura e remove tags viagem-* e branch viagem
"""
import argparse
import datetime as dt
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request

RAIZ_PADRAO = Path(__file__).resolve().parent.parent
_SSH_RE = re.compile(r"^git@github\.com:([^/]+/[^/]+?)(?:\.git)?/?$")
_HTTPS_RE = re.compile(r"^https?://(?:[^@]+@)?github\.com/([^/]+/[^/]+?)(?:\.git)?/?$")


def extrair_slug_github(url_remote: str) -> str | None:
    """Extrai 'owner/repo' de uma URL SSH ou HTTPS do GitHub."""
    url = (url_remote or "").strip()
    for padrao in (_SSH_RE, _HTTPS_RE):
        m = padrao.fullmatch(url)
        if m:
            return m.group(1)
    return None


def executar_git(raiz: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    """Executa comando git na raiz informada."""
    return subprocess.run(
        ["git", *args],
        cwd=raiz,
        text=True,
        capture_output=True,
        check=check,
    )


def criar_backup(raiz: Path, pasta_base: Path | None = None) -> Path | None:
    """Salva cópia de segurança de historico.json e relatorios/ antes de sobrescrever."""
    origens = [p for p in (raiz / "historico.json", raiz / "relatorios") if p.exists()]
    if not origens:
        return None
    carimbo = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    base = pasta_base or Path(tempfile.gettempdir())
    destino = base / f"jornal-eink-backup-{carimbo}"
    destino.mkdir(parents=True, exist_ok=True)
    for origem in origens:
        alvo = destino / origem.name
        if origem.is_dir():
            shutil.copytree(origem, alvo)
        else:
            shutil.copy2(origem, alvo)
    return destino


def _caminhos_na_ref(raiz: Path, ref: str) -> list[str]:
    res = executar_git(raiz, "ls-tree", "--name-only", ref, "--", "historico.json", "relatorios")
    return [linha.strip() for linha in res.stdout.splitlines() if linha.strip()]


def restaurar_estado(raiz: Path, ref: str = "origin/viagem") -> list[str]:
    """Restaura historico.json e relatorios/ da ref para o working tree sem fazer stage."""
    disponiveis = _caminhos_na_ref(raiz, ref)
    if not disponiveis:
        raise RuntimeError(f"Nenhum arquivo esperado (historico.json ou relatorios/) encontrado em '{ref}'.")
    executar_git(raiz, "restore", f"--source={ref}", "--worktree", "--", *disponiveis)
    return disponiveis


def _ler_saida_config(raiz: Path) -> Path:
    cfg_path = raiz / "config.yaml"
    if cfg_path.is_file():
        for linha in cfg_path.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^\s*saida\s*:\s*([^#\n]+)", linha)
            if m:
                valor = m.group(1).strip().strip("'\"")
                if valor:
                    p = Path(valor).expanduser()
                    return p if p.is_absolute() else raiz / p
    return Path("~/biblioteca-opds").expanduser()


def _requisicao_github(url: str, token: str | None = None, method: str = "GET") -> bytes:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "jornal-eink-pos-viagem",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read()


def listar_releases_viagem(slug: str, token: str | None = None, prefixo_tag: str = "viagem-") -> list[dict]:
    """Lista releases do GitHub cuja tag começa com `prefixo_tag`."""
    url = f"https://api.github.com/repos/{slug}/releases?per_page=100"
    dados = json.loads(_requisicao_github(url, token=token).decode("utf-8"))
    return [r for r in dados if str(r.get("tag_name") or "").startswith(prefixo_tag)]


def baixar_epubs_viagem(releases: list[dict], pasta_destino: Path, token: str | None = None) -> tuple[list[Path], list[Path]]:
    """Baixa anexos .epub das releases para `pasta_destino`, preservando arquivos existentes."""
    pasta_destino.mkdir(parents=True, exist_ok=True)
    baixados, pulados = [], []
    for rel in releases:
        for asset in rel.get("assets") or []:
            nome = asset.get("name") or ""
            url = asset.get("browser_download_url") or ""
            if not nome.endswith(".epub") or not url:
                continue
            destino = pasta_destino / Path(nome).name
            if destino.exists():
                pulados.append(destino)
                continue
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "jornal-eink-pos-viagem",
                    **({"Authorization": f"Bearer {token}"} if token else {}),
                },
            )
            with urllib.request.urlopen(req, timeout=60) as resp:
                tmp = destino.with_suffix(".tmp")
                tmp.write_bytes(resp.read())
                tmp.replace(destino)
            baixados.append(destino)
    return baixados, pulados


def limpar_viagem(
    raiz: Path,
    slug: str | None,
    branch: str = "viagem",
    prefixo_tag: str = "viagem-",
    token: str | None = None,
    apenas_local: bool = False,
) -> dict:
    """Remove releases (com token), tags viagem-* e branch de estado local/remota."""
    resultado = {
        "releases_removidas": [],
        "releases_pendentes": [],
        "tags_remotas_removidas": [],
        "tags_locais_removidas": [],
        "branch_remota_removida": False,
        "branch_local_removida": False,
    }

    if not apenas_local and slug:
        try:
            releases = listar_releases_viagem(slug, token=token, prefixo_tag=prefixo_tag)
        except (urllib.error.URLError, ValueError) as e:
            releases = []
            print(f"Aviso: não foi possível consultar releases no GitHub ({e}).")
        for rel in releases:
            tag = rel.get("tag_name") or str(rel.get("id"))
            if token:
                url = f"https://api.github.com/repos/{slug}/releases/{rel['id']}"
                _requisicao_github(url, token=token, method="DELETE")
                resultado["releases_removidas"].append(tag)
            else:
                resultado["releases_pendentes"].append(tag)

        tags_res = executar_git(raiz, "ls-remote", "--tags", "origin", f"refs/tags/{prefixo_tag}*")
        tags_remotas = []
        for linha in tags_res.stdout.splitlines():
            partes = linha.split("\t", 1)
            if len(partes) == 2 and not partes[1].endswith("^{}"):
                tags_remotas.append(partes[1].removeprefix("refs/tags/"))
        if tags_remotas:
            executar_git(raiz, "push", "origin", "--delete", *tags_remotas)
            resultado["tags_remotas_removidas"] = tags_remotas

        branch_res = executar_git(raiz, "ls-remote", "--heads", "origin", f"refs/heads/{branch}")
        if branch_res.stdout.strip():
            executar_git(raiz, "push", "origin", "--delete", branch)
            resultado["branch_remota_removida"] = True

    tags_locais = [
        t.strip()
        for t in executar_git(raiz, "tag", "--list", f"{prefixo_tag}*").stdout.splitlines()
        if t.strip()
    ]
    if tags_locais:
        executar_git(raiz, "tag", "-d", *tags_locais)
        resultado["tags_locais_removidas"] = tags_locais

    existe_branch_local = executar_git(
        raiz, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}", check=False
    ).returncode == 0
    if existe_branch_local:
        executar_git(raiz, "branch", "-D", branch)
        resultado["branch_local_removida"] = True

    return resultado


def _contar_resumo_local(raiz: Path) -> tuple[int, int]:
    hist_path = raiz / "historico.json"
    itens_hist = 0
    if hist_path.is_file():
        itens_hist = len(json.loads(hist_path.read_text(encoding="utf-8")))
    rel_dir = raiz / "relatorios"
    relatorios = len(list(rel_dir.glob("*.relatorio.json"))) if rel_dir.is_dir() else 0
    return itens_hist, relatorios


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--branch", default="viagem", help="nome da branch de estado da viagem (padrão: viagem)")
    ap.add_argument("--local", action="store_true", help="usa a branch local sem acessar o remoto origin")
    ap.add_argument("--baixar-epubs", action="store_true", help="baixa os .epub das Releases viagem-*")
    ap.add_argument("--pasta-epubs", help="pasta de destino para os .epub (padrão: pasta saida do config.yaml)")
    ap.add_argument("--limpar", action="store_true", help="apaga tags viagem-* e a branch viagem após restaurar")
    ap.add_argument("--sim", action="store_true", help="não pede confirmação interativa antes de --limpar")
    ap.add_argument("--forcar-branch", action="store_true", help="permite executar fora da branch main")
    args = ap.parse_args()

    raiz = RAIZ_PADRAO
    branch_atual = executar_git(raiz, "branch", "--show-current").stdout.strip()
    if branch_atual != "main" and not args.forcar_branch:
        sys.exit(
            f"Você está na branch '{branch_atual}'. Troque para 'main' antes de restaurar "
            "(ou passe --forcar-branch)."
        )

    slug = None
    remote_res = executar_git(raiz, "remote", "get-url", "origin", check=False)
    if remote_res.returncode == 0:
        slug = extrair_slug_github(remote_res.stdout)

    ref = args.branch if args.local else f"origin/{args.branch}"
    try:
        if not args.local:
            print(f"Buscando atualizações de origin/{args.branch}...")
            executar_git(raiz, "fetch", "origin", args.branch)

        backup = criar_backup(raiz)
        if backup:
            print(f"Backup local salvo em: {backup}")

        restaurados = restaurar_estado(raiz, ref=ref)
        itens_hist, qtd_rels = _contar_resumo_local(raiz)
        print(f"Restaurado de '{ref}': {', '.join(restaurados)}")
        print(f"Estado atual local: {itens_hist} item(ns) no historico.json e {qtd_rels} relatório(s) JSON.")

        token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
        if args.baixar_epubs:
            if not slug:
                sys.exit("Não foi possível identificar o repositório GitHub pelo remote 'origin'.")
            destino_epubs = Path(args.pasta_epubs).expanduser() if args.pasta_epubs else _ler_saida_config(raiz)
            releases = listar_releases_viagem(slug, token=token)
            baixados, pulados = baixar_epubs_viagem(releases, destino_epubs, token=token)
            print(f"EPUBs em {destino_epubs}: {len(baixados)} baixado(s), {len(pulados)} já existente(s).")

        if args.limpar:
            if not args.sim:
                alvo = "apenas localmente" if args.local else f"localmente e em origin ({slug or 'origin'})"
                resp = input(
                    f"\nIsso vai remover a branch '{args.branch}' e tags 'viagem-*' {alvo}. Continuar? [s/N] "
                ).strip().lower()
                if resp not in {"s", "sim", "y", "yes"}:
                    print("Limpeza cancelada (histórico e relatórios já foram restaurados).")
                    return
            res = limpar_viagem(raiz, slug, branch=args.branch, token=token, apenas_local=args.local)
            print("Limpeza concluída:")
            if res["releases_removidas"]:
                print(f"  - Releases apagadas via API: {', '.join(res['releases_removidas'])}")
            if res["tags_remotas_removidas"]:
                print(f"  - Tags remotas apagadas: {', '.join(res['tags_remotas_removidas'])}")
            if res["tags_locais_removidas"]:
                print(f"  - Tags locais apagadas: {', '.join(res['tags_locais_removidas'])}")
            if res["branch_remota_removida"]:
                print(f"  - Branch remota origin/{args.branch} apagada.")
            if res["branch_local_removida"]:
                print(f"  - Branch local {args.branch} apagada.")
            if res["releases_pendentes"] and slug:
                print(
                    f"  - Atenção: como GITHUB_TOKEN não estava definido, apague as Releases na web em "
                    f"https://github.com/{slug}/releases ({', '.join(res['releases_pendentes'])})"
                )
    except subprocess.CalledProcessError as e:
        detalhe = (e.stderr or e.stdout or str(e)).strip()
        sys.exit(f"Erro ao executar git ({' '.join(e.cmd)}): {detalhe}")
    except (RuntimeError, urllib.error.URLError) as e:
        sys.exit(f"Erro: {e}")


if __name__ == "__main__":
    main()
