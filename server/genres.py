"""Gêneros em português, iguais para animes (AniList, em inglês) e séries (TMDB, em pt-BR).

O TMDB junta gêneros ("Ação e Aventura"); aqui eles viram dois, para contar igual aos do AniList.
"""
from typing import Iterable, List

_MAP = {
    # AniList (inglês)
    "action": ["Ação"],
    "adventure": ["Aventura"],
    "comedy": ["Comédia"],
    "drama": ["Drama"],
    "ecchi": ["Ecchi"],
    "fantasy": ["Fantasia"],
    "hentai": ["Hentai"],
    "horror": ["Terror"],
    "mahou shoujo": ["Garota mágica"],
    "mecha": ["Mecha"],
    "music": ["Música"],
    "mystery": ["Mistério"],
    "psychological": ["Psicológico"],
    "romance": ["Romance"],
    "sci-fi": ["Ficção científica"],
    "slice of life": ["Cotidiano"],
    "sports": ["Esportes"],
    "supernatural": ["Sobrenatural"],
    "thriller": ["Suspense"],
    # TMDB (pt-BR; alguns vêm juntos)
    "ação": ["Ação"],
    "ação e aventura": ["Ação", "Aventura"],
    "action & adventure": ["Ação", "Aventura"],
    "animação": ["Animação"],
    "comédia": ["Comédia"],
    "crime": ["Crime"],
    "documentário": ["Documentário"],
    "família": ["Família"],
    "faroeste": ["Faroeste"],
    "ficção científica e fantasia": ["Ficção científica", "Fantasia"],
    "sci-fi & fantasy": ["Ficção científica", "Fantasia"],
    "guerra e política": ["Guerra", "Política"],
    "war & politics": ["Guerra", "Política"],
    "infantil": ["Infantil"],
    "kids": ["Infantil"],
    "mistério": ["Mistério"],
    "notícias": ["Notícias"],
    "reality": ["Reality"],
    "novela": ["Novela"],
    "soap": ["Novela"],
    "talk": ["Talk show"],
    "talk show": ["Talk show"],
}


def pt(genres: Iterable[str]) -> List[str]:
    """Traduz e junta sem repetir, na ordem em que vieram. Gênero desconhecido passa como veio."""
    out: List[str] = []
    for g in genres or []:
        if not isinstance(g, str) or not g.strip():
            continue
        for name in _MAP.get(g.strip().lower(), [g.strip()]):
            if name not in out:
                out.append(name)
    return out
