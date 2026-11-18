"""Histórico de itens já publicados (para nunca repetir entre edições)."""
import datetime as dt
import json
import re
import sys
from urllib.parse import urlsplit

from .config import resolver_caminho

_WIKI_HOST = re.compile(r"^([\w-]+)(?:\.m)?\.wikipedia\.org$", re.I)


def inferir_lang_registro(registro):
    """Infere o idioma de um registro da Wikipédia (explícito, via URL ou heurística legada)."""
    if registro.get("lang"):
        return str(registro["lang"]).lower()
    url = registro.get("url") or ""
    if url:
        m = _WIKI_HOST.match(urlsplit(url).netloc)
        if m:
            return m.group(1).lower()
    fonte = registro.get("fonte") or ""
    if fonte.startswith("Wikipédia (") and fonte.endswith(")"):
        return fonte[len("Wikipédia ("):-1].strip().lower()
    titulo = registro.get("titulo") or ""
    if re.search(r"\((?:\d{4}\s+)?(?:film|album|song|band|musician|singer)\)$", titulo, re.I):
        return "en"
    return "pt"


def chave_id_wiki(pageid, lang="pt"):
    """Identificador qualificado por idioma para evitar colisão de pageid entre wikis distintas."""
    return ((lang or "pt").lower(), pageid)


def id_wiki_usado(usados_ids, pageid, lang="pt"):
    """Verifica se (lang, pageid) já está em `usados_ids` (aceita int puro para retrocompatibilidade)."""
    if pageid is None:
        return False
    return chave_id_wiki(pageid, lang) in usados_ids or pageid in usados_ids


def caminho_historico(hcfg):
    return resolver_caminho(hcfg["arquivo"])


def carregar_historico(caminho, esquecer_semanas, hoje):
    """Lê o histórico; descarta registros mais antigos que `esquecer_semanas` (0 = nunca esquece)."""
    if not caminho.exists():
        return []
    try:
        registros = json.loads(caminho.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        sys.exit(f"Histórico corrompido ({caminho}): {e}\nCorrija ou renomeie o arquivo e rode de novo.")
    if esquecer_semanas > 0:
        limite = hoje - dt.timedelta(weeks=esquecer_semanas)
        registros = [r for r in registros if dt.date.fromisoformat(r["data"]) >= limite]
    return registros


def salvar_historico(caminho, registros):
    """Grava de forma atômica (arquivo temporário + rename), para não corromper se cair no meio."""
    caminho.parent.mkdir(parents=True, exist_ok=True)
    tmp = caminho.with_suffix(".tmp")
    tmp.write_text(json.dumps(registros, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(caminho)
