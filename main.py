import re
import json
import math
import time
import unicodedata
from typing import Optional
from fastapi import FastAPI, UploadFile, File
from fastapi.responses import FileResponse, JSONResponse
import shutil
import os
import sqlite3
from faster_whisper import WhisperModel
from jiwer import wer
from fastapi.staticfiles import StaticFiles
import database

app = FastAPI()
app.mount("/static", StaticFiles(directory="static"), name="static")


@app.on_event("startup")
def iniciar_banco():
    database.criar_tabelas()


# ---------- MODELO (faster-whisper) ----------
# Tudo pode ser trocado por variável de ambiente, sem mexer no código:
#   WHISPER_MODEL    modelo (padrão "large-v3-turbo"; para comparar: "medium")
#   WHISPER_DEVICE   "cuda" ou "cpu" (padrão: detecta sozinho)
#   WHISPER_COMPUTE  "float16" (GPU), "int8" (CPU), "int8_float16"... (padrão: o melhor p/ o dispositivo)
#   WHISPER_THREADS  threads de CPU (padrão: todas as da máquina)
#   WHISPER_BEAM     beam search (padrão 5; use 1 para ficar mais rápido, com um pouco menos de qualidade)
#   WHISPER_VAD      "1" liga o filtro de silêncio (padrão desligado: em música ele pode cortar trechos cantados)
# Exemplo (PowerShell):  $env:WHISPER_MODEL="medium"; uvicorn main:app
# Instalação:  pip install -U faster-whisper
MODELO_NOME = os.getenv("WHISPER_MODEL", "large-v3-turbo")
BEAM_SIZE = int(os.getenv("WHISPER_BEAM", "5"))
USAR_VAD = os.getenv("WHISPER_VAD", "0") == "1"


def _detectar_dispositivo() -> str:
    escolhido = os.getenv("WHISPER_DEVICE")
    if escolhido:
        return escolhido
    try:
        import ctranslate2
        return "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
    except Exception:
        return "cpu"


DISPOSITIVO = _detectar_dispositivo()
TIPO_COMPUTACAO = os.getenv("WHISPER_COMPUTE") or ("float16" if DISPOSITIVO == "cuda" else "int8")

# Carrega o modelo UMA vez, quando o servidor sobe
modelo_whisper = WhisperModel(
    MODELO_NOME,
    device=DISPOSITIVO,
    compute_type=TIPO_COMPUTACAO,
    cpu_threads=int(os.getenv("WHISPER_THREADS", os.cpu_count() or 4)),
)


# ---------- PROGRESSO DO PROCESSAMENTO ----------
# O faster-whisper entrega os trechos transcritos um a um, cada um com o
# tempo em que termina (segundos de áudio). Isso dá uma âncora real de
# quanto do áudio já foi processado. Como os trechos chegam em "rajadas"
# (uma por janela de ~30 s), entre uma rajada e outra a barra avança por
# estimativa, no ritmo medido nesta mesma transcrição (e, antes do primeiro
# trecho, no ritmo calibrado nas transcrições anteriores), sem nunca passar
# de 95% da janela até o próximo trecho chegar de verdade.
# O percentual é calculado na hora em que o navegador pergunta (/progresso)
# e nunca anda para trás.
PROGRESSO = {}  # id_tarefa -> _Acompanhamento

JANELA_SEGUNDOS = 30       # o Whisper processa o áudio em janelas de 30 s
INICIO_TRANSCRICAO = 5     # a transcrição ocupa de 5% a 90% da barra
FIM_TRANSCRICAO = 90

# Ritmo desta máquina: segundos de processamento por segundo de áudio. Começa
# com um palpite pelo tipo de dispositivo e é recalibrado com o tempo real de
# cada transcrição concluída, então as próximas barras ficam cada vez mais fiéis.
_RITMO = {"segundos_por_audio": 0.03 if DISPOSITIVO == "cuda" else 0.3, "calibrado": False}


class _Acompanhamento:
    """Estado de progresso de uma pontuação em andamento."""

    def __init__(self):
        self.etapa = "Iniciando..."
        self.fixo = 0.0             # percentual das etapas fora da transcrição
        self.transcrevendo = False
        self.duracao = 0.0          # duração total do áudio (s)
        self.alcancado = 0.0        # segundos de áudio já transcritos (fim do último trecho)
        self.inicio = 0.0           # quando a transcrição começou
        self.ultimo_avanco = 0.0    # quando chegou o último trecho
        self.maior = 0.0            # a barra nunca anda para trás

    def definir(self, etapa: str, fixo: float):
        self.etapa = etapa
        self.fixo = fixo
        self.transcrevendo = False

    def iniciar_transcricao(self, duracao: float):
        agora = time.monotonic()
        self.duracao = duracao
        self.alcancado = 0.0
        self.inicio = self.ultimo_avanco = agora
        self.etapa = "Transcrevendo sua voz"
        self.transcrevendo = True

    def avancar(self, fim_do_trecho: float):
        if fim_do_trecho > self.alcancado:
            self.alcancado = min(fim_do_trecho, self.duracao)
            self.ultimo_avanco = time.monotonic()

    def registrar_ritmo(self):
        """Ao fim da transcrição, guarda o ritmo real para calibrar as próximas barras."""
        if not self.duracao or not self.inicio:
            return
        medido = (time.monotonic() - self.inicio) / self.duracao
        if medido <= 0:
            return
        if _RITMO["calibrado"]:
            _RITMO["segundos_por_audio"] = 0.5 * _RITMO["segundos_por_audio"] + 0.5 * medido
        else:
            _RITMO["segundos_por_audio"] = medido
            _RITMO["calibrado"] = True

    def percentual(self) -> float:
        if not self.transcrevendo or not self.duracao:
            valor = self.fixo
        else:
            if self.alcancado > 0:
                # ritmo real desta transcrição, medido até o último trecho recebido
                ritmo = (self.ultimo_avanco - self.inicio) / self.alcancado
            else:
                ritmo = _RITMO["segundos_por_audio"]
            decorrido = time.monotonic() - self.ultimo_avanco
            estimado = decorrido / ritmo if ritmo > 0 else 0.0  # segundos de áudio processados desde o último trecho
            # linear até 85% da janela; depois desacelera sem nunca parar
            if estimado <= 0.85 * JANELA_SEGUNDOS:
                avanco = estimado
            else:
                excesso = estimado - 0.85 * JANELA_SEGUNDOS
                avanco = (0.85 + 0.10 * (1 - math.exp(-excesso / (0.5 * JANELA_SEGUNDOS)))) * JANELA_SEGUNDOS
            restante = max(0.0, self.duracao - self.alcancado)
            avanco = min(avanco, 0.95 * restante)
            fracao = (self.alcancado + avanco) / self.duracao
            valor = INICIO_TRANSCRICAO + (FIM_TRANSCRICAO - INICIO_TRANSCRICAO) * fracao
        self.maior = max(self.maior, valor)
        return round(self.maior, 1)


def transcrever(caminho: str, idioma: Optional[str] = None,
                acompanhamento: Optional[_Acompanhamento] = None,
                vocabulario_critico: Optional[str] = None) -> str:
    """Transcreve o áudio e devolve o texto. Se receber um `acompanhamento`,
    atualiza a barra de progresso a cada trecho transcrito.

    `vocabulario_critico`: lista de nomes próprios/gírias raras (ex: termos
    de anime) que o Whisper não tem motivo de conhecer, usada como
    initial_prompt SÓ nas músicas que tiverem isso cadastrado em
    database.obter_vocabulario_critico(). Em qualquer outra música esse
    parâmetro chega como None e o comportamento continua idêntico a antes
    (nenhum initial_prompt é passado)."""
    argumentos = dict(
        language=idioma,                   # fixa o idioma: pula a detecção e evita errar o idioma
        beam_size=BEAM_SIZE,
        condition_on_previous_text=False,  # evita o loop de repetição entre janelas
        compression_ratio_threshold=2.2,   # mais sensível a detectar repetição e tentar de novo
        vad_filter=USAR_VAD,
    )
    if vocabulario_critico:
        argumentos["initial_prompt"] = vocabulario_critico

    trechos, info = modelo_whisper.transcribe(caminho, **argumentos)
    if acompanhamento is not None:
        acompanhamento.iniciar_transcricao(info.duration)

    partes = []
    # `trechos` é um gerador: a transcrição de verdade acontece enquanto
    # percorremos ele, e é aqui que a barra anda.
    for trecho in trechos:
        partes.append(trecho.text.strip())
        if acompanhamento is not None:
            acompanhamento.avancar(trecho.end)
    return " ".join(p for p in partes if p)


def normalizar(texto: str) -> str:
    texto = texto.lower()
    # tira acentos (á -> a, ç -> c, ñ -> n...) para "voce" e "você" contarem como iguais
    texto = unicodedata.normalize("NFKD", texto)
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    texto = re.sub(r"[^\w\s]", "", texto)
    texto = re.sub(r"\s+", " ", texto).strip()
    return texto


def colapsar_repeticoes(texto: str, max_repeticoes: int = 3) -> str:
    """Rede de segurança contra loops de repetição do Whisper: se a mesma
    palavra ou sequência curta aparecer mais de `max_repeticoes` vezes
    seguidas, corta o excesso. Não deveria ser necessário com
    condition_on_previous_text=False, mas protege o WER de casos extremos."""
    palavras = texto.split()
    if not palavras:
        return texto

    resultado = []
    atual = palavras[0]
    contagem = 1
    for palavra in palavras[1:]:
        if palavra == atual:
            contagem += 1
            if contagem <= max_repeticoes:
                resultado.append(palavra)
        else:
            atual = palavra
            contagem = 1
            resultado.append(palavra)
    return " ".join(resultado)


@app.get("/")
def home():
    return {
        "status": "SingAI backend rodando",
        "modelo": MODELO_NOME,
        "dispositivo": DISPOSITIVO,
        "computacao": TIPO_COMPUTACAO,
    }


@app.post("/gravar")
async def receber_audio(audio: UploadFile = File(...)):
    caminho = os.path.join("audios", audio.filename)
    with open(caminho, "wb") as buffer:
        shutil.copyfileobj(audio.file, buffer)
    return {"mensagem": "Áudio recebido com sucesso", "arquivo": audio.filename}


# `def` (e não `async def`) para o FastAPI rodar numa thread separada e não
# travar o servidor enquanto o Whisper transcreve.
@app.post("/transcrever")
def transcrever_audio(nome_arquivo: str, idioma: Optional[str] = None):
    caminho = os.path.join("audios", nome_arquivo)
    return {"arquivo": nome_arquivo, "transcricao": transcrever(caminho, idioma)}


@app.get("/progresso/{id_tarefa}")
def obter_progresso(id_tarefa: str):
    acompanhamento = PROGRESSO.get(id_tarefa)
    if acompanhamento is None:
        return {"percentual": 0, "etapa": "Iniciando..."}
    return {"percentual": acompanhamento.percentual(), "etapa": acompanhamento.etapa}


# `def` (e não `async def`) de propósito: assim o FastAPI roda esta função
# numa thread separada e o servidor continua respondendo ao /progresso
# enquanto o Whisper transcreve.
@app.post("/pontuar")
def pontuar(nome_arquivo: str, musica_id: str, usuario: str, id_tarefa: Optional[str] = None):
    acompanhamento = _Acompanhamento()
    if id_tarefa:
        PROGRESSO[id_tarefa] = acompanhamento

    try:
        caminho_audio = os.path.join("audios", nome_arquivo)
        caminho_letra = os.path.join("letras", f"{musica_id}.txt")

        if not os.path.exists(caminho_letra):
            return {"erro": f"Música '{musica_id}' não encontrada no catálogo"}

        acompanhamento.definir("Carregando áudio", 3)

        # Idioma da música ('pt' ou 'en'); None = o Whisper detecta sozinho
        idioma = database.obter_idioma(musica_id)
        # Vocabulário crítico (nomes próprios/gírias raras); None na imensa
        # maioria das músicas — só "Rap da Akatsuki" tem isso cadastrado por ora
        vocabulario_critico = database.obter_vocabulario_critico(musica_id)

        # A barra passa a ser calculada pelo _Acompanhamento assim que a transcrição começa
        transcricao = transcrever(caminho_audio, idioma, acompanhamento, vocabulario_critico)

        acompanhamento.registrar_ritmo()
        acompanhamento.definir("Comparando com a letra", FIM_TRANSCRICAO)
        with open(caminho_letra, "r", encoding="utf-8") as f:
            letra_referencia = f.read()

        transcricao_protegida = colapsar_repeticoes(normalizar(transcricao))
        erro = wer(normalizar(letra_referencia), transcricao_protegida)
        pontuacao = max(0, (1 - erro) * 100)
        pontuacao = round(pontuacao, 2)

        acompanhamento.definir("Salvando seu resultado", 96)
        database.salvar_performance(usuario, musica_id, nome_arquivo, transcricao, pontuacao)

        return {
            "usuario": usuario,
            "musica_id": musica_id,
            "idioma": idioma,
            "modelo": MODELO_NOME,
            "transcricao": transcricao,
            "letra_referencia": letra_referencia,
            "wer": erro,
            "pontuacao": pontuacao
        }
    finally:
        if id_tarefa:
            PROGRESSO.pop(id_tarefa, None)


@app.get("/musicas")
def listar_musicas():
    # Fonte única de verdade: tabela `musicas`, filtrando só as ativas
    # (a coluna `ativa` é mantida pelo importar_musicas.py — ele desliga
    # automaticamente qualquer música cujo arquivo de áudio tenha sumido
    # de musicas/, sem apagar o histórico de performances já registradas).
    conn = sqlite3.connect("singai.db")
    try:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT titulo, artista, caminho_audio FROM musicas WHERE ativa = 1 ORDER BY titulo"
        )
        linhas = cursor.fetchall()
    finally:
        conn.close()

    musicas = []
    for titulo, artista, caminho_audio in linhas:
        if not caminho_audio:
            # música sem áudio vinculado ainda não deve aparecer no catálogo
            continue
        slug = os.path.splitext(os.path.basename(caminho_audio))[0]
        musicas.append({
            "id": slug,
            "titulo": titulo,
            "artista": artista,
        })

    return {"musicas": musicas}


# Entrega o MP3 original do catálogo (pasta musicas/) pro navegador tocar.
# Procura pelo musica_id em algumas extensões, já que o formato pode variar.
@app.get("/musica-audio/{musica_id}")
def obter_audio_musica(musica_id: str):
    extensoes = (".mp3", ".wav", ".m4a")
    for extensao in extensoes:
        caminho = os.path.join("musicas", musica_id + extensao)
        if os.path.exists(caminho):
            return FileResponse(caminho)
    return {"erro": f"Áudio de '{musica_id}' não encontrado em musicas/"}


@app.get("/sincronia/{musica_id}")
def obter_sincronia(musica_id: str):
    caminho = os.path.join("sincronia", f"{musica_id}.json")
    if not os.path.exists(caminho):
        return JSONResponse({"linhas": []}, status_code=200)
    with open(caminho, "r", encoding="utf-8") as f:
        linhas = json.load(f)
    return {"linhas": linhas}


@app.get("/historico")
def historico(usuario: str = None, limite: int = 5):
    dados = database.listar_historico(usuario=usuario, limite=limite)
    resultado = []
    for linha in dados:
        if usuario:
            resultado.append({"musica_id": linha[0], "pontuacao": linha[1], "data": linha[2]})
        else:
            resultado.append({"usuario": linha[0], "musica_id": linha[1], "pontuacao": linha[2], "data": linha[3]})
    return {"historico": resultado}


@app.get("/ranking")
def ranking(limite: int = 10):
    dados = database.ranking_usuarios(limite=limite)
    resultado = [{"usuario": linha[0], "melhor_pontuacao": linha[1]} for linha in dados]
    return {"ranking": resultado}
