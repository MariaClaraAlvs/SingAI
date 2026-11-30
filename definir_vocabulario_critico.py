"""Define o vocabulário crítico (nomes próprios/gírias raras) de uma música,
usado como initial_prompt do Whisper SÓ nela — nas demais músicas isso fica
None e o comportamento continua exatamente igual ao de antes.

Uso:
  1) preencha o dicionário VOCABULARIOS abaixo (nome do arquivo SEM extensão)
  2) python definir_vocabulario_critico.py   -> aplica e mostra o resultado
"""
import os
import sqlite3

import database

# "nome_do_arquivo_sem_extensao": "lista de palavras críticas, separadas por vírgula"
VOCABULARIOS = {
    "rapdaakatsuki": (
        "Akatsuki, Sharingan, Uchiha Madara, Madara, Obito Uchiha, Itachi Uchiha, Sasuke, "
        "Hoshigaki Kisame, Samehada, Kakuzu, Zetsu, Kaguya, Nukenin, Konan, Minutoz "
        "Jinchuurikis, Shinra Tensei, Rinnegan, Konoha, Kages, Nagato, Chakra, "
        "Jashin, Asuma, Shikamaru Nara, Deidara, Gaara, Jibaku Bunshin, Bijuu"
    ),
}


def listar():
    conexao = sqlite3.connect("singai.db")
    try:
        cursor = conexao.cursor()
        cursor.execute(
            "SELECT titulo, caminho_audio, vocabulario_critico FROM musicas "
            "WHERE caminho_audio IS NOT NULL ORDER BY titulo"
        )
        linhas = cursor.fetchall()
    finally:
        conexao.close()

    print(f"{'slug (nome do arquivo)':40} título / vocabulário cadastrado")
    for titulo, caminho_audio, vocabulario in linhas:
        slug = os.path.splitext(os.path.basename(caminho_audio.replace("\\", "/")))[0]
        marca = "✓" if vocabulario else "-"
        print(f"{slug:40} [{marca}] {titulo}")


if __name__ == "__main__":
    database.criar_tabelas()  # garante a coluna vocabulario_critico

    for slug, vocabulario in VOCABULARIOS.items():
        if database.definir_vocabulario_critico(slug, vocabulario):
            print(f"OK   {slug} -> vocabulário cadastrado")
        else:
            print(f"NÃO ACHEI {slug} (confira o nome do arquivo em musicas/)")

    print()
    listar()
