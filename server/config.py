"""Configurações centrais do Maratoma.

Tudo que pode mudar de uma instalação para outra fica aqui, num lugar só.
"""
from pathlib import Path

APP_NAME = "Maratoma"
APP_VERSION = "0.3.1"
# Só ASCII: com acento (ex.: "séries") o AniList recusa tudo com erro 403.
USER_AGENT = f"{APP_NAME}/{APP_VERSION} (rastreador pessoal de animes e series)"

ROOT_DIR = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT_DIR / "web"

# Pasta de dados. Pode ser trocada com --data-dir (ver app.py).
DATA_DIR = ROOT_DIR / "data"

# "0.0.0.0" aceita conexões de outros aparelhos da rede (o celular, por exemplo).
DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 8765

ANILIST_URL = "https://graphql.anilist.co"
HTTP_TIMEOUT = 15  # segundos

# Séries (TMDB). A chave é grátis (themoviedb.org > Configurações > API) e NUNCA vai para o Git:
# vem da variável de ambiente abaixo ou é colada no menu do app (fica no banco).
TMDB_URL = "https://api.themoviedb.org/3"
TMDB_IMAGE_URL = "https://image.tmdb.org/t/p"
TMDB_KEY_ENV = ("MARATOMA_TMDB_KEY", "TMDB_API_KEY")
TMDB_LANGUAGE = "pt-BR"

# Cada temporada de série vira uma linha na tabela "anime", como as temporadas de anime.
# O ID é este número + o ID da temporada no TMDB, para nunca bater com um ID do AniList.
TV_ID_BASE = 1_000_000_000

# Quando atualizar os dados vindos do AniList.
REFRESH_FINISHED_DAYS = 14     # animes já finalizados
REFRESH_RELEASING_HOURS = 12   # animes em lançamento (episódios novos)
REFRESH_RELATIONS_DAYS = 7     # temporadas relacionadas

# Perfil padrão. A tabela de perfis já existe para a versão com várias pessoas.
DEFAULT_PROFILE_ID = 1

MAX_REQUEST_BYTES = 20 * 1024 * 1024  # limite de upload (importar backup)

# Cópia automática do banco em data/backups: uma por dia, guardando as últimas 30.
BACKUP_EVERY_HOURS = 24
BACKUP_KEEP = 30


def db_path() -> Path:
    return DATA_DIR / "maratoma.db"


# Nome do banco antes do app se chamar Maratoma. Ao ligar, ele é renomeado (ver store.init_db).
LEGACY_DB_NAME = "maratona.db"


def covers_dir() -> Path:
    return DATA_DIR / "covers"
