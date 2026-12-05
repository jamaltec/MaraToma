"""Dados iniciais: os animes citados na conversa que deu origem ao Maratona.

Cada item tem:
- status: "watching" (Assistindo), "planning" (Na fila) ou "completed" (Assistidos)
- anilist_id / id_mal: IDs conhecidos (quando houver) para achar o anime rápido
- query + dicas (ano, episódios, formato): usados para confirmar o anime certo no AniList
- dados de reserva (título, episódios, duração) para a tela funcionar mesmo antes
  da primeira sincronização ou sem internet

Na primeira vez que o servidor liga com internet, tudo é confirmado no AniList e
as capas são baixadas.
"""

SEED = [
    # ---------------- Assistindo ----------------
    {
        "status": "watching",
        "anilist_id": 13125, "id_mal": 13125,
        "query": "Shinsekai Yori",
        "title_romaji": "Shinsekai Yori", "title_english": "From the New World",
        "year": 2012, "episodes": 25, "duration": 25, "format": "TV",
    },
    # ---------------- Na fila ----------------
    {
        "status": "planning",
        "anilist_id": None, "id_mal": 38668,
        "query": "Dorohedoro",
        "title_romaji": "Dorohedoro", "title_english": "Dorohedoro",
        "year": 2020, "episodes": 12, "duration": 24, "format": "TV",
    },
    {
        "status": "planning",
        "anilist_id": None, "id_mal": None,
        "query": "Akudama Drive",
        "title_romaji": "Akudama Drive", "title_english": "Akudama Drive",
        "year": 2020, "episodes": 12, "duration": 24, "format": "TV",
    },
    {
        "status": "planning",
        "anilist_id": 790, "id_mal": 790,
        "query": "Ergo Proxy",
        "title_romaji": "Ergo Proxy", "title_english": "Ergo Proxy",
        "year": 2006, "episodes": 23, "duration": 25, "format": "TV",
    },
    {
        "status": "planning",
        "anilist_id": 110353, "id_mal": None,
        "query": "Deca-Dence",
        "title_romaji": "Deca-Dence", "title_english": "DECA-DENCE",
        "year": 2020, "episodes": 12, "duration": 24, "format": "TV",
    },
    {
        "status": "planning",
        "anilist_id": 155783, "id_mal": None,
        "query": "Tengoku Daimakyou",
        "title_romaji": "Tengoku Daimakyou", "title_english": "Heavenly Delusion",
        "year": 2023, "episodes": 13, "duration": 24, "format": "TV",
    },
    {
        "status": "planning",
        "anilist_id": 116589, "id_mal": 41457,
        "query": "86 Eighty Six",
        "title_romaji": "86: Eighty Six", "title_english": "86 EIGHTY-SIX",
        "year": 2021, "episodes": 11, "duration": 24, "format": "TV",
    },
    {
        "status": "planning",
        "anilist_id": 97986, "id_mal": 34599,
        "query": "Made in Abyss",
        "title_romaji": "Made in Abyss", "title_english": "Made in Abyss",
        "year": 2017, "episodes": 13, "duration": 25, "format": "TV",
    },
    # ---------------- Assistidos ----------------
    {
        "status": "completed",
        "anilist_id": 213457, "id_mal": None,
        "query": "Fool Night",
        "title_romaji": "Fool Night", "title_english": "Fool Night",
        "year": 2026, "episodes": 12, "duration": 26, "format": "ONA",
    },
    {
        "status": "completed",
        "anilist_id": None, "id_mal": 59062,
        "query": "Gachiakuta",
        "title_romaji": "Gachiakuta", "title_english": "Gachiakuta",
        "year": 2025, "episodes": 24, "duration": 24, "format": "TV",
    },
    {
        "status": "completed",
        "anilist_id": 16498, "id_mal": 16498,
        "query": "Shingeki no Kyojin",
        "title_romaji": "Shingeki no Kyojin", "title_english": "Attack on Titan",
        "year": 2013, "episodes": 25, "duration": 24, "format": "TV",
    },
    {
        "status": "completed",
        "anilist_id": 101347, "id_mal": 37520,
        "query": "Dororo",
        "title_romaji": "Dororo", "title_english": "Dororo",
        "year": 2019, "episodes": 24, "duration": 24, "format": "TV",
    },
    {
        "status": "completed",
        "anilist_id": 21355, "id_mal": 31240,
        "query": "Re:Zero kara Hajimeru Isekai Seikatsu",
        "title_romaji": "Re:Zero kara Hajimeru Isekai Seikatsu",
        "title_english": "Re:ZERO -Starting Life in Another World-",
        "year": 2016, "episodes": 25, "duration": 25, "format": "TV",
    },
    {
        "status": "completed",
        "anilist_id": 101759, "id_mal": 37779,
        "query": "Yakusoku no Neverland",
        "title_romaji": "Yakusoku no Neverland", "title_english": "The Promised Neverland",
        "year": 2019, "episodes": 12, "duration": 23, "format": "TV",
    },
]
