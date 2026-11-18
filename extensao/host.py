#!/usr/bin/env python3
import sys
sys.dont_write_bytecode = True

import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import struct

# Caminhos relativos à raiz do projeto
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILE_PATH = os.path.join(BASE_DIR, "escolha_do_editor.txt")
SAVED_HTML_DIR = os.path.join(BASE_DIR, "escolhas_salvas")

_URL_RE = re.compile(r"^https?://\S+$", re.I)
_LANG_RE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})?$")
_MAX_HTML_BYTES = 4 * 1024 * 1024  # limite defensivo de 4 MB no disco


def sanitizar_comentario(texto):
    """Remove quebras de linha e substitui '|' para não corromper a sintaxe da fila."""
    limpo = re.sub(r"[\r\n]+", " ", str(texto or "")).strip()
    limpo = limpo.replace("|", "·")
    return re.sub(r"\s{2,}", " ", limpo)


def _montar_linha(url, comment="", ref_html="", lang=""):
    partes = [url]
    if comment:
        partes.append(comment)
    if ref_html:
        partes.append(f"@{ref_html}")
    if lang:
        partes.append(f"lang={lang}")
    return " | ".join(partes)


def _gravar_snapshot_html(url, html_content, pasta_destino, pasta_base_fila):
    pasta = Path(pasta_destino)
    pasta.mkdir(parents=True, exist_ok=True)
    carimbo = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    resumo_hash = hashlib.sha1(url.encode("utf-8")).hexdigest()[:8]
    nome_arq = f"{carimbo}_{resumo_hash}.html"
    destino = pasta / nome_arq
    tmp = destino.with_suffix(".tmp")
    tmp.write_text(html_content, encoding="utf-8")
    tmp.replace(destino)

    try:
        rel = destino.resolve().relative_to(Path(pasta_base_fila).resolve())
        return rel.as_posix()
    except ValueError:
        return f"escolhas_salvas/{nome_arq}"


def salvar_entrada(data, file_path=FILE_PATH, saved_dir=None):
    """Valida, higieniza e grava uma entrada em `escolha_do_editor.txt` (com snapshot HTML opcional)."""
    if not isinstance(data, dict):
        return {"success": False, "error": "Payload inválido"}

    url = re.sub(r"[\r\n\s]+", "", str(data.get("url") or "")).replace("|", "%7C")
    if not url:
        return {"success": False, "error": "URL vazia"}
    if not _URL_RE.match(url):
        return {"success": False, "error": "A URL deve começar com http:// ou https://"}

    comment = sanitizar_comentario(data.get("comment", ""))
    lang = str(data.get("lang") or "").strip().lower()
    if lang and not _LANG_RE.match(lang):
        return {"success": False, "error": f"Código de idioma inválido: {lang}"}

    html_content = str(data.get("htmlContent") or "").strip()
    if html_content and len(html_content.encode("utf-8")) > _MAX_HTML_BYTES:
        return {"success": False, "error": "Conteúdo HTML excede o tamanho máximo permitido (4 MB)"}

    caminho = Path(file_path)
    pasta_snapshots = Path(saved_dir) if saved_dir is not None else (caminho.parent / "escolhas_salvas")

    linhas_existentes = caminho.read_text(encoding="utf-8").splitlines() if caminho.exists() else []
    linhas_limpas = [l for l in linhas_existentes if l.strip()]

    indice_existente = None
    tem_html_existente = False
    comentario_existente = ""
    lang_existente = ""
    for idx, linha in enumerate(linhas_limpas):
        t = linha.strip()
        if t.startswith("#"):
            continue
        partes = [p.strip() for p in t.split("|")]
        if partes[0] == url:
            indice_existente = idx
            for c in partes[1:]:
                if c.startswith("@"):
                    tem_html_existente = True
                elif c.lower().startswith("lang="):
                    lang_existente = c.split("=", 1)[1].strip().lower()
                elif c:
                    comentario_existente = f"{comentario_existente} · {c}".strip(" ·")
            break

    if indice_existente is not None:
        # Se já existe e não estamos adicionando um HTML inédito, evita duplicar e não grava snapshot órfão
        if not html_content or tem_html_existente:
            return {"success": True, "duplicate": True, "saved_html": False}
        ref_html = _gravar_snapshot_html(url, html_content, pasta_snapshots, caminho.parent)
        linhas_limpas[indice_existente] = _montar_linha(
            url,
            comment or comentario_existente,
            ref_html,
            lang or lang_existente,
        )
        caminho.parent.mkdir(parents=True, exist_ok=True)
        tmp = caminho.with_suffix(".tmp")
        tmp.write_text("\n".join(linhas_limpas) + "\n", encoding="utf-8")
        tmp.replace(caminho)
        return {"success": True, "duplicate": False, "upgraded": True, "saved_html": True, "html_file": ref_html}

    ref_html = ""
    if html_content:
        ref_html = _gravar_snapshot_html(url, html_content, pasta_snapshots, caminho.parent)

    entry = _montar_linha(url, comment, ref_html, lang)
    linhas_limpas.append(entry)

    caminho.parent.mkdir(parents=True, exist_ok=True)
    tmp = caminho.with_suffix(".tmp")
    tmp.write_text("\n".join(linhas_limpas) + "\n", encoding="utf-8")
    tmp.replace(caminho)
    return {"success": True, "duplicate": False, "saved_html": bool(ref_html), "html_file": ref_html}


def read_message():
    raw_length = sys.stdin.buffer.read(4)
    if len(raw_length) == 0:
        sys.exit(0)
    message_length = struct.unpack('@I', raw_length)[0]
    message = sys.stdin.buffer.read(message_length).decode('utf-8')
    return json.loads(message)


def send_message(message_dict):
    encoded_content = json.dumps(message_dict).encode('utf-8')
    sys.stdout.buffer.write(struct.pack('@I', len(encoded_content)))
    sys.stdout.buffer.write(encoded_content)
    sys.stdout.buffer.flush()


def main():
    while True:
        try:
            data = read_message()
            resposta = salvar_entrada(data)
            send_message(resposta)
        except Exception as e:
            send_message({"success": False, "error": str(e)})
            sys.exit(1)


if __name__ == '__main__':
    main()
