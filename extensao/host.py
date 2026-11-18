#!/usr/bin/env python3
import sys
sys.dont_write_bytecode = True

import json
import os
from pathlib import Path
import re
import struct

# Caminho para o arquivo escolha_do_editor.txt
# Presume que este script está na pasta 'extensao' e o .txt está na raiz do projeto
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILE_PATH = os.path.join(BASE_DIR, "escolha_do_editor.txt")

_URL_RE = re.compile(r"^https?://\S+$", re.I)
_LANG_RE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})?$")


def sanitizar_comentario(texto):
    """Remove quebras de linha e substitui '|' para não corromper a sintaxe da fila."""
    limpo = re.sub(r"[\r\n]+", " ", str(texto or "")).strip()
    limpo = limpo.replace("|", "·")
    return re.sub(r"\s{2,}", " ", limpo)


def salvar_entrada(data, file_path=FILE_PATH):
    """Valida, higieniza e grava uma entrada em `escolha_do_editor.txt` sem duplicar nem gerar linhas vazias."""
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

    caminho = Path(file_path)
    linhas_existentes = []
    if caminho.exists():
        linhas_existentes = caminho.read_text(encoding="utf-8").splitlines()
        for linha in linhas_existentes:
            t = linha.strip()
            if not t or t.startswith("#"):
                continue
            url_existente = t.split("|", 1)[0].strip()
            if url_existente == url:
                return {"success": True, "duplicate": True}

    entry = url
    if comment:
        entry += f" | {comment}"
    if lang:
        entry += f" | lang={lang}"

    # Mantém o arquivo enxuto sem acumular linhas em branco órfãs no início
    linhas_limpas = [l for l in linhas_existentes if l.strip()]
    linhas_limpas.append(entry)

    caminho.parent.mkdir(parents=True, exist_ok=True)
    tmp = caminho.with_suffix(".tmp")
    tmp.write_text("\n".join(linhas_limpas) + "\n", encoding="utf-8")
    tmp.replace(caminho)
    return {"success": True, "duplicate": False}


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
