"""Define o idioma ('pt' ou 'en') de cada música do catálogo.

Uso:
  1) python definir_idiomas.py          -> lista as músicas e o idioma atual
  2) preencha o dicionário IDIOMAS abaixo (nome do arquivo SEM extensão)
  3) python definir_idiomas.py          -> aplica e mostra o resultado
"""
import os
import sqlite3

import database

# "nome_do_arquivo_sem_extensao": "pt" ou "en"
IDIOMAS = {
    "amorhospitalar": "pt",
    "barbiegirl": "en",
    "cachimbodapaz": "pt",
    "epitafio": "pt",
    "eutedevoro": "pt",
    "eyeofthetiger": "en",
    "likeastone": "en",
    "meninaveneno": "pt",
    "pescadordeilusoes": "pt",
    "primeiroserros": "pt",
    "rapdaakatsuki": "pt",
    "snow": "en",
    "soniferailha": "pt",
    "takeonme": "en",
    "tempoperdido": "pt",
    "terradegigantes": "pt",
    "vienna": "en",
    "zoiodelula": "pt",
}


def listar():
    conexao = sqlite3.connect("singai.db")
    try:
        cursor = conexao.cursor()
        cursor.execute(
            "SELECT titulo, artista, caminho_audio, idioma FROM musicas "
            "WHERE caminho_audio IS NOT NULL ORDER BY titulo"
        )
        linhas = cursor.fetchall()
    finally:
        conexao.close()

    print(f"{'slug (nome do arquivo)':40} {'idioma':8} título")
    for titulo, artista, caminho_audio, idioma in linhas:
        slug = os.path.splitext(os.path.basename(caminho_audio.replace("\\", "/")))[0]
        print(f"{slug:40} {idioma or '-':8} {titulo}")


if __name__ == "__main__":
    database.criar_tabelas()  # garante a coluna idioma

    for slug, idioma in IDIOMAS.items():
        if database.definir_idioma(slug, idioma):
            print(f"OK   {slug} -> {idioma}")
        else:
            print(f"NÃO ACHEI {slug} (confira o nome do arquivo em musicas/)")

    print()
    listar()
