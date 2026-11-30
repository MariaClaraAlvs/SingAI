import os
import sqlite3

IDIOMAS_VALIDOS = ("pt", "en")


def conectar():
    return sqlite3.connect("singai.db")


def _garantir_coluna(cursor, tabela, coluna, tipo):
    """Adiciona a coluna se ela ainda não existir (migração segura:
    funciona tanto em banco novo quanto no singai.db que você já tem)."""
    cursor.execute(f"PRAGMA table_info({tabela})")
    colunas = [linha[1] for linha in cursor.fetchall()]
    if coluna not in colunas:
        cursor.execute(f"ALTER TABLE {tabela} ADD COLUMN {coluna} {tipo}")


def criar_tabelas():
    conexao = conectar()
    cursor = conexao.cursor()

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS usuarios (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            nome TEXT NOT NULL UNIQUE
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS musicas (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            titulo TEXT NOT NULL,
            artista TEXT,
            idioma TEXT
        )
    """)

    # Se o singai.db já existia sem a coluna, adiciona agora
    _garantir_coluna(cursor, "musicas", "idioma", "TEXT")
    _garantir_coluna(cursor, "musicas", "vocabulario_critico", "TEXT")

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS performances (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            usuario_id INTEGER NOT NULL,
            musica_id INTEGER NOT NULL,
            arquivo_audio TEXT NOT NULL,
            transcricao TEXT,
            pontuacao REAL,
            data TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (usuario_id) REFERENCES usuarios(id),
            FOREIGN KEY (musica_id) REFERENCES musicas(id)
        )
    """)

    conexao.commit()
    conexao.close()


def _slug(caminho_audio):
    """'musicas/Minha Musica.mp3' -> 'Minha Musica' (aceita / e \\)."""
    caminho = caminho_audio.replace("\\", "/")
    return os.path.splitext(os.path.basename(caminho))[0]


def obter_idioma(musica_slug):
    """Devolve 'pt' ou 'en' para a música do catálogo (identificada pelo
    nome do arquivo, sem extensão). Devolve None se não houver idioma
    definido — nesse caso o Whisper detecta sozinho."""
    conexao = conectar()
    try:
        cursor = conexao.cursor()
        cursor.execute(
            "SELECT caminho_audio, idioma FROM musicas WHERE caminho_audio IS NOT NULL"
        )
        for caminho_audio, idioma in cursor.fetchall():
            if _slug(caminho_audio) == musica_slug:
                return idioma if idioma in IDIOMAS_VALIDOS else None
    except sqlite3.OperationalError:
        # banco sem a coluna caminho_audio/idioma ainda
        return None
    finally:
        conexao.close()
    return None


def definir_idioma(musica_slug, idioma):
    """Grava o idioma ('pt' ou 'en') da música. Devolve True se achou a música."""
    if idioma not in IDIOMAS_VALIDOS:
        raise ValueError(f"Idioma inválido: {idioma!r} (use 'pt' ou 'en')")
    conexao = conectar()
    try:
        cursor = conexao.cursor()
        cursor.execute(
            "SELECT id, caminho_audio FROM musicas WHERE caminho_audio IS NOT NULL"
        )
        for musica_id, caminho_audio in cursor.fetchall():
            if _slug(caminho_audio) == musica_slug:
                cursor.execute(
                    "UPDATE musicas SET idioma = ? WHERE id = ?", (idioma, musica_id)
                )
                conexao.commit()
                return True
        return False
    finally:
        conexao.close()


def obter_vocabulario_critico(musica_slug):
    """Devolve o texto de vocabulário crítico (nomes próprios/gírias raras)
    cadastrado pra essa música, pra usar como initial_prompt do Whisper.
    Devolve None se a música não tiver nada cadastrado — nesse caso o
    Whisper transcreve exatamente como antes, sem nenhum prompt."""
    conexao = conectar()
    try:
        cursor = conexao.cursor()
        cursor.execute(
            "SELECT caminho_audio, vocabulario_critico FROM musicas WHERE caminho_audio IS NOT NULL"
        )
        for caminho_audio, vocabulario in cursor.fetchall():
            if _slug(caminho_audio) == musica_slug:
                return vocabulario or None
    except sqlite3.OperationalError:
        return None
    finally:
        conexao.close()
    return None


def definir_vocabulario_critico(musica_slug, texto):
    """Grava o vocabulário crítico da música. Devolve True se achou a música."""
    conexao = conectar()
    try:
        cursor = conexao.cursor()
        cursor.execute(
            "SELECT id, caminho_audio FROM musicas WHERE caminho_audio IS NOT NULL"
        )
        for musica_id, caminho_audio in cursor.fetchall():
            if _slug(caminho_audio) == musica_slug:
                cursor.execute(
                    "UPDATE musicas SET vocabulario_critico = ? WHERE id = ?",
                    (texto, musica_id),
                )
                conexao.commit()
                return True
        return False
    finally:
        conexao.close()


def buscar_ou_criar_usuario(nome):
    conexao = conectar()
    cursor = conexao.cursor()

    cursor.execute("SELECT id FROM usuarios WHERE nome = ?", (nome,))
    resultado = cursor.fetchone()

    if resultado:
        usuario_id = resultado[0]
    else:
        cursor.execute("INSERT INTO usuarios (nome) VALUES (?)", (nome,))
        conexao.commit()
        usuario_id = cursor.lastrowid

    conexao.close()
    return usuario_id


def buscar_ou_criar_musica(titulo, artista=None):
    conexao = conectar()
    cursor = conexao.cursor()

    cursor.execute("SELECT id FROM musicas WHERE titulo = ?", (titulo,))
    resultado = cursor.fetchone()

    if resultado:
        musica_id = resultado[0]
    else:
        cursor.execute(
            "INSERT INTO musicas (titulo, artista) VALUES (?, ?)",
            (titulo, artista)
        )
        conexao.commit()
        musica_id = cursor.lastrowid

    conexao.close()
    return musica_id


def salvar_performance(usuario, musica_titulo, arquivo_audio, transcricao, pontuacao, artista=None):
    usuario_id = buscar_ou_criar_usuario(usuario)
    musica_id = buscar_ou_criar_musica(musica_titulo, artista)

    conexao = conectar()
    cursor = conexao.cursor()
    cursor.execute("""
        INSERT INTO performances (usuario_id, musica_id, arquivo_audio, transcricao, pontuacao)
        VALUES (?, ?, ?, ?, ?)
    """, (usuario_id, musica_id, arquivo_audio, transcricao, pontuacao))
    conexao.commit()
    conexao.close()


def listar_historico(usuario=None, limite=10):
    conexao = conectar()
    cursor = conexao.cursor()

    if usuario:
        cursor.execute("""
            SELECT m.titulo, p.pontuacao, p.data
            FROM performances p
            JOIN usuarios u ON u.id = p.usuario_id
            JOIN musicas m ON m.id = p.musica_id
            WHERE u.nome = ?
            ORDER BY p.data DESC
            LIMIT ?
        """, (usuario, limite))
    else:
        cursor.execute("""
            SELECT u.nome, m.titulo, p.pontuacao, p.data
            FROM performances p
            JOIN usuarios u ON u.id = p.usuario_id
            JOIN musicas m ON m.id = p.musica_id
            ORDER BY p.data DESC
            LIMIT ?
        """, (limite,))

    resultado = cursor.fetchall()
    conexao.close()
    return resultado


def ranking_usuarios(limite=10):
    conexao = conectar()
    cursor = conexao.cursor()
    cursor.execute("""
        SELECT u.nome, MAX(p.pontuacao) AS melhor_pontuacao
        FROM performances p
        JOIN usuarios u ON u.id = p.usuario_id
        GROUP BY u.id
        ORDER BY melhor_pontuacao DESC
        LIMIT ?
    """, (limite,))
    resultado = cursor.fetchall()
    conexao.close()
    return resultado
