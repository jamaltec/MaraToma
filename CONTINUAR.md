# Maratoma: passagem de bastão

Cole este arquivo no Claude Code / Codex: "Leia CONTINUAR.md e continue o projeto."

## O que é
Rastreador de animes no estilo Letterboxd, para rodar num PC com Windows e abrir no celular pela rede de casa.
O plano é que vire app ou site hospedado no futuro, então a API REST já está separada do front.
Repositório: https://github.com/jamaltec/MaraToma (tags `v0.1` e `v0.2`).

## Decisões já tomadas (pelo usuário)
- Dados: **AniList automático** (API GraphQL pública, sem chave): capas, sinopse, episódios e busca para adicionar qualquer anime.
- Abas: **Assistindo**, **Na fila**, **Assistidos**, **Diário**, **Abandonados** e **Estatísticas** (por último). Abandonados mostra animes e séries juntos (sem seletor); no celular as abas rolam para o lado. Marcar vários episódios de uma vez (Assistido, Marcar T como vista, pular eps, digitar o número) pergunta **Quando você viu?** (Hoje, Não lembro = sem data, ou outro dia); o +1 segue com a data de hoje. Em Assistidos, a data de término é a do último episódio com data, e sem data vai para o fim. O botão **Abandonar** fica embaixo do status, na tela do anime/série (vale para a temporada aberta); para voltar, toca em Assistindo.
- v0.1: **progresso de episódios** (botão +1) e **nota com estrelas** (0,5 a 5, meias estrelas). Sem review por enquanto.
- v0.2 (temporadas e Diário):
  - **Um card por temporada** na grade. Cada temporada é um anime separado no AniList. Na tela do anime, as temporadas viram abas **T1, T2…**, mais uma aba **Extras** (filmes, OVAs, especiais).
  - **Cada episódio individual**, com título. O usuário pediu títulos do MAL, mas a API Jikan não responde desta rede. Por isso o **Kitsu** é a fonte principal e o Jikan fica de reserva.
  - **Marcar a temporada inteira** cria **uma linha por episódio** no Diário.
  - O **Diário** é parecido com o do Letterboxd: agrupado por mês, com ícone de calendário. Cada linha tem a capa com selo verde "E10", o título em negrito, "T4 E10 · título do episódio", as estrelas em verde e a data. Dá para editar a data e dar nota por episódio.
- Padrões que escolhi e avisei o usuário (dá para mudar):
  - Ao marcar um episódio pulando outros, aparece a pergunta "Marcar também os eps 1 a 6?".
  - Os animes que já estavam como Assistidos na v0.1 contam como vistos, sem data, e por isso não entram no Diário.
  - Ainda não há reassistir.
- v0.4 (24/12/2026): tocar num episódio não visto abre um pop-up com **comentário rápido** opcional (🎬 ABSOLUTE CINEMA, 🔥 Valeu cada minuto, 👍 Cumpriu seu papel, 😕 Deixou a desejar, 🗑️ Perdi meu tempo) e a data (**Hoje**, outro dia no calendário, ou Não lembro). Fica em `watches.reaction` (schema v4, chaves em `store.REACTIONS`, rótulos em `util.REACTIONS`), aparece na lista de episódios e no Diário e dá para trocar no editor do episódio. O +1 continua direto, com a data de hoje.
  - O número da temporada vem da cadeia anterior/continuação do AniList.
- v0.3 (séries, 06/12/2026):
  - Fonte: **TMDB** (o usuário escolheu depois de comparar com IMDb e TVmaze: tem recomendados, média, português e o mesmo ID do Serializd). Animes continuam no AniList. O IMDb fica para depois, só como segunda nota (arquivo `title.ratings`).
  - **Mesmo padrão dos animes**: cada temporada é uma linha de `anime` com `media_type = 'tv'`, um card por temporada, abas T1, T2… e **Extras** (os especiais, temporada 0), episódio por episódio, +1, estrelas e Diário.
  - **Assistindo** e **Diário** mostram os dois juntos. **Na fila**, **Assistidos** e a busca têm o seletor **Animes | Séries** (preferência `media` no navegador).
  - Títulos de série: o nome em **português** aparece; o inglês fica como segundo título. A opção Inglês/Romaji vale só para anime.
  - Na busca, uma série só tem **Fila** e **Assistindo** (valem para a T1). As outras temporadas ficam nas abas.
  - Chave do TMDB: variável `MARATOMA_TMDB_KEY` (ou `TMDB_API_KEY`) ou colada no menu **⋯ → Séries (TMDB)** (fica em `meta.tmdb_key`, nunca volta inteira pela API). Os dois repositórios são públicos: a chave nunca vai para o Git.
- Servidor: **PC com Windows**. Python 3.8+ **só com a biblioteca padrão**, nada de pip.
- Idioma da interface: português (Brasil). O usuário tem TDAH: telas diretas, uma próxima ação óbvia e vitórias visíveis.

## Arquivos
| Arquivo | O que faz |
|---|---|
| `server/config.py` | constantes (porta 8765, pastas, prazos de atualização, versão) |
| `server/anilist.py` | cliente GraphQL real e `MockAniListClient`, normalização, comparação de títulos, `fetch_many_detail` (várias mídias com relações) |
| `server/episode_titles.py` | títulos e datas de cada episódio: `KitsuClient` (aceita o ID do AniList), `JikanClient` (ID do MAL), `EpisodeTitles` (tenta em ordem), `MockEpisodeTitles` |
| `server/tmdb.py` | séries: `TMDBClient` (busca, `fetch_show` = série + temporadas + episódios em 2 ou 3 chamadas), `normalize_show`, `MockTMDBClient`, `tv_id()` (= `TV_ID_BASE` + ID da temporada no TMDB) |
| `server/seed_data.py` | os 14 animes iniciais |
| `server/store.py` | SQLite **schema v2** (com cópia automática em `data/backups/` antes de migrar), regras da lista, episódios vistos (`watches`), Diário, "Desfazer" com recibo (`Change`), export/import |
| `server/library.py` | sincronização em segundo plano, cache de capas, `episodes()` (cache dos títulos: 30 dias para finalizados e 12 h para os em lançamento), `franchise()` (monta T1…Tn e Extras), cálculo das temporadas da lista em segundo plano (2,5 s entre consultas) |
| `server/app.py` | servidor HTTP, rotas, arquivos estáticos com MIME fixo, CSP |
| `web/js/app.js` | toda a interface (ver "Como o front funciona") |
| `web/js/util.js` | rótulos em português, datas (`formatDay`, `monthLabel`, `todayStr`), `episodeCode` ("T2 E10"), ícones |
| `web/js/api.js`, `web/js/qr.js` | cliente da API e QR Code próprio |
| `web/index.html`, `web/css/app.css` | casca da página (sem script inline) e tema escuro, celular primeiro |
| `server/jellyfin.py` | **beta**: lê o evento do plugin Webhook do Jellyfin (`parse_event`), acha o anime/série (`match`: título + temporada; numeração absoluta S01E30 vira T2/T3), token do webhook e aviso opcional no Telegram |
| `tests/` | **125 testes** (`test_jellyfin.py`: evento, palpite e fluxo do webhook); (`test_import_serializd.py`, `test_tv.py` + fixture `tmdb_mock.json`, séries inventadas); `unittest` (`test_store`, `test_api`, `test_episodes`) + fixtures `anilist_mock.json` e `episodes_mock.json` (títulos inventados). **Todos passando** |
| `.claude/launch.json` | servidores de teste para o painel do navegador (não vai para o Git) |

Rodar os testes: `python -m unittest discover -s tests -v`

## Modelo de dados (v3)
- v3: `anime.media_type` ('anime' | 'tv'), `anime.show_id` (série no TMDB), `anime.imdb_id`; tabela `imports (source, ext_id)`.
- Série: o ID da linha é `1_000_000_000 + ID da temporada no TMDB` (`config.TV_ID_BASE`), para nunca bater com o AniList. `season_number` vem direto do TMDB (especiais = NULL, vão para Extras). Para séries, `title_english` = nome em português, `title_romaji` = inglês, `title_native` = original.
- Séries nunca entram na atualização do AniList nem no cálculo de franquia (filtro `media_type = 'anime'`). A sincronização tem a etapa `refresh_tv` (pula sem chave).
- `watches`: uma linha por episódio visto, com `episode`, `watched_on` (AAAA-MM-DD ou NULL), `rating` (1 a 10) e `active`.
  - `entries.progress` é sempre a **contagem de watches ativos**.
  - `watched_on` NULL quer dizer visto sem data, e por isso fica fora do Diário.
  - `active=0` é só histórico: voltou para a fila ou saiu da lista, mas tinha data, então continua no Diário.
- `episodes`: cache dos títulos (`anime_id`, `number`, `title`, `aired`, `filler`, `recap`).
- `anime.season_number`: T1, T2… (NULL = extra ou ainda não calculado). `franchise_checked_at` marca o que já foi calculado.
- Regras:
  - +1 marca o **menor episódio ainda não visto**, com a data de hoje.
  - −1 desmarca o **último que você marcou**.
  - `progress=N` deixa os N menores.
  - Assistido marca o resto. Na fila tira todos da contagem.
- Desfazer: toda mudança devolve `undo` (um recibo com `entryBefore`, `added`, `removed`, `archived` e `events`), e `POST /api/undo {token}` aplica.

## Como o front funciona (`web/js/app.js`)
- Estado único em `state`. Tudo é re-renderizado por `renderList()`, `renderDiary()`, `renderResults()`, `renderDetail()`, `renderEditor()` e `renderMenu()`. Os cliques passam por um único listener (`data-action`).
- Camadas com `history.pushState`, para o botão voltar do Android funcionar: busca, detalhe, menu e **editor** (fica por cima do detalhe; data e nota do episódio, ou a pergunta dos episódios pulados). `closeLayerThen()` espera o voltar terminar antes de abrir outra camada.
- Detalhe:
  - Abas de temporada (`seasonTabsHtml`). Trocar de aba abre outro anime e reaproveita a franquia já carregada.
  - Lista de episódios (`episodeListHtml`). Em séries com mais de 60 episódios, o começo já visto fica escondido e a lista mostra 100 por vez.
- Toasts com "Desfazer" usam o recibo do servidor (`undoAction(res.undo)`).
- O Diário recarrega quando algo muda (`invalidateDiary()`).

## API (JSON)
- `GET /api/health`, `GET /api/library`, `GET /api/search?q=`, `GET /api/anime/:id`, `POST /api/sync`, `GET /api/export`, `POST /api/import`, `GET /api/server-info`, `/covers/:id`
- `POST /api/entries` `{animeId, status, progress?, rating?}` → 201 `{entry, undo}`
- `PATCH /api/entries/:id` `{status?, progress?, progressDelta?, rating?, watchedOn?}` → `{entry, flags, undo}`
- `DELETE /api/entries/:id` → `{removed, undo}`
- `GET /api/anime/:id/episodes` → `{animeId, total, items:[{number, title, aired, filler, recap, notAired, airingAt, watch}], source, warning, entry}`
- `GET /api/anime/:id/franchise` → `{seasons:[{id, number, title, format, episodes, cover, entry…}], extras:[… relation], warning}`
- `POST /api/anime/:id/watches` `{episodes:[n…], watchedOn?, rating?}` → `{entry, flags (added/started/completed), watches, undo}`. Se o anime não está na lista, entra em Assistindo.
- `PATCH /api/watches/:id` `{watchedOn?, rating?}` → `{watch}`; `DELETE /api/watches/:id` → `{animeId, entry, flags, undo}`
- `GET /api/diary?offset=&limit=` → `{items:[watch + episodeTitle + anime{id,title,cover,format,episodes,duration,seasonNumber}], hasMore, nextOffset}`
- `POST /api/undo` `{token}` → `{animeId, entry}`
- `GET /api/search?q=&type=tv` → séries do TMDB: `{id: null, showId, mediaType: "tv", entry: {animeId, status, seasonNumber}|null …}`. Sem chave: 409 `{kind: "no_key"}`.
- `POST /api/tv/:showId/open` → grava as temporadas e devolve `{openId, anime, seasons, warning}` (abre a temporada em que você está, ou a T1).
- `GET|POST|DELETE /api/settings/tmdb` → `{configured, source: env|app|mock, hint: "…1234"}`; o POST testa a chave antes de salvar.
- O resto (`/api/anime/:id`, episódios, franquia, watches, entradas) é o mesmo para séries, usando o ID da temporada.

## Jellyfin (beta, 24/12/2026)
- Ideia do usuário: terminar algo no Jellyfin (TV LG webOS) e já avaliar. O app da TV não aceita pop-up de terceiros, então o pop-up aparece **no Maratoma do celular**.
- O plugin oficial **Webhook** do Jellyfin manda `PlaybackStop` para `POST /api/jellyfin/webhook` (header `X-Maratoma-Token` ou `?token=`). Desligado sem `MARATOMA_JELLYFIN_TOKEN` (503).
- Conta como "terminou": `PlayedToCompletion` ou ≥ 85% do vídeo. Mesmo item de novo em 12 h não duplica.
- Tabela `jellyfin_pending` (schema v5). Palpite em `anime_id`/`anime_episode`; NULL = o app pergunta qual foi.
- `GET /api/jellyfin/pending` → `{enabled, items:[{id, kind, jellyfin{seriesName,name,season,episode}, animeId, episode, episodeTitle, sure, anime, watch, watchedOn}]}`
- `POST /api/jellyfin/pending/:id` `{action:"rate", animeId?, episode?, watchedOn?, reaction?, rating?}` → `{entry, flags, watch, undo}` (se já estava marcado, só grava o comentário); `{action:"dismiss"}`.
- Front: `checkJellyfin()` ao abrir, ao voltar para o app e a cada minuto; editor `kind: "jellyfin"` com a mesma escala do pop-up de episódio (`reactionPickerHtml`). "Depois" adia só nesta aba; `#jellyfin` (link do Telegram) abre na hora.
- Telegram opcional: `MARATOMA_TELEGRAM_BOT_TOKEN` + `MARATOMA_TELEGRAM_CHAT_ID`; o link usa `MARATOMA_PUBLIC_URL`.
- Como ligar no servidor: `docs/JELLYFIN-AVALIAR.md` no repositório docker-infra.

## Testado (05/12/2026)
- **Mock, no painel do navegador, no PC e no celular (375 px):**
  - abas T1/T2/T3/Extras
  - marcar um episódio com a pergunta dos pulados
  - marcar a temporada inteira, com confete
  - editor de data e nota
  - Diário agrupado por mês
  - desmarcar e "Desfazer"
  - nenhum erro de JavaScript
- **Real, numa cópia do banco do usuário:**
  - migração v1→v2 com backup
  - títulos do Kitsu em cerca de 0,6 s (Dorohedoro, Made in Abyss, Shinsekai Yori, Attack on Titan)
  - franquias corretas: Dorohedoro T1–T3, com a T3 anunciada e ainda sem formato; Attack on Titan T1–T6, porque o AniList separa as "Partes"
- Títulos do Kitsu TODO EM MAIÚSCULAS são corrigidos (`_fix_caps`).

Testar sem internet:
```
python server/app.py --mock tests/fixtures/anilist_mock.json --data-dir data-teste --no-browser
```

## Onde roda (desde 05/12/2026): servidor de casa
O nome novo do projeto é **Maratoma** (o repositório está escrito `MaraToma`). Desde 06/12/2026 o app inteiro usa esse nome: o banco virou `maratoma.db` e o `maratona.db` antigo é renomeado sozinho ao ligar (`store._adopt_legacy_db`); as preferências do navegador com a chave antiga `maratona:` continuam valendo.
- Roda no **JamalServer** (Ubuntu 24.04, `192.168.0.45`), em Docker, gerenciado pelo **Komodo** (`:9120`). O PC Windows deixou de ser o servidor.
- Endereço: `http://192.168.0.45:8765`.
- A stack fica no repositório público `jamaltec/docker-infra`, em `stacks/compose/maratoma/compose.yaml`. A ficha do servidor é `docs/SERVIDOR.md`, também nesse repositório.
- A imagem é montada direto do GitHub (`Dockerfile` na raiz deste repositório, `pull_policy: build`). Por isso este repositório é **público**: o usuário escolheu deixar assim.
- No Komodo: Run Directory `stacks/compose/maratoma`, **Build Images** ligado e **Pull Images** desligado.
- **Atualizar o app:** commit e push aqui, depois Deploy no Komodo, que monta a imagem de novo.
- **Dados:** ficam em `/srv/docker/volumes/maratoma/data`, montado como `/data` dentro do container (UID 1000). O banco do PC foi copiado para lá com `scp` (14 animes e o diário).
- `MARATOMA_PUBLIC_URL`, no compose, define o endereço que aparece no QR. Sem ela, o QR mostraria o IP interno do container.
- Horário: vem do `/etc/localtime` montado no container. A variável `TZ` fica de fora de propósito, porque a imagem slim não tem os arquivos de fuso.
- SSH: `ssh jamal@192.168.0.45`. Ainda não há chave SSH do Claude cadastrada no servidor.

## Ambiente do PC antigo (o usuário vai formatar)
- Python 3.12 em `%LOCALAPPDATA%\Programs\Python\Python312\python.exe`; Git em `C:\Program Files\Git`.
- Num clone novo, rode antes do primeiro commit: `git config user.email 356718030+jamaltec@users.noreply.github.com`.

## Aba Estatísticas (feita em 06/12/2026)
Última aba (`#estatisticas`). Tudo usa **só episódios com data** (o que está no Diário, inclusive os desmarcados que ficaram no Diário), por decisão do usuário.
- **Recorte:** Tudo | Animes | Séries e período (Este mês, cada ano com registro, Desde sempre). O recorte fica salvo no aparelho (`statsMedia`, `statsPeriod`).
- **Retrospectiva:** ao escolher um ano, aparece no topo (mês mais intenso, mais assistido, melhor avaliado).
- **Topo:** horas assistidas, episódios vistos, temporadas terminadas (data de término dentro do período).
- **Ritmo:** horas por mês (o ano escolhido, ou os últimos 12 meses) com a comparação com o mês passado; calendário estilo GitHub, que mostra as semanas que cabem na tela (uns 5 meses no celular, o ano inteiro no PC); sequência atual e recorde de dias seguidos.
- **Gostos:** 5 gêneros mais vistos (em horas; "Animação" fica de fora) e top 10 pela **média das notas dos episódios** (mínimo de 2 com nota). Tocar num item abre a temporada mais recente.
- Destaques juntam as temporadas da mesma franquia: séries pelo `show_id`, animes pela corrente PREQUEL/SEQUEL, com o nome da temporada mais antiga.
- Servidor: `GET /api/stats?media=all|anime|tv&period=all|month|AAAA` (`server/stats.py`). Gêneros saem em português na API inteira (`server/genres.py`). Front: `renderInsights` em `web/js/app.js`, estilos `.ins-*` e `.cal-*` no fim do `app.css`, cor roxa `--purple`.
- Rascunho visual aprovado: https://claude.ai/artifact/YKK6QHe2mUFikPUh9PYtt5

## Falta fazer
1. **Importar o Diário do Serializd** (feito em 06/12/2026: 116 episódios no servidor). O Serializd não exporta: o usuário salvou as 5 páginas do Diário com Ctrl+S (ficam em `Downloads/logs serialz`). `tools/importar_serializd.py PASTA --mapa data/serializd_mapa.json --servidor URL` monta o plano (sem gravar) e `--aplicar` manda para `POST /api/import/serializd`, que faz cópia do banco em `data/backups`, grava cada episódio com data e nota, e usa `imports (source, ext_id)` para nunca duplicar. Animes vão para o AniList pelo mapa (o Serializd numera como o TMDB: Demon Slayer T4 = Swordsmith Village; Hell's Paradise eps 14+ = 2ª temporada). Decisões do usuário: animes como anime; temporada terminada vai para Assistidos e incompleta para Assistindo (o usuário mudou de ideia sobre o Pausado; as 13 incompletas foram movidas). Se rodar o script de novo, use `--pausar-apos 9999`. Nada do visual do Serializd entra no app.
2. **Acesso fora de casa** (domínio e HTTPS): um passo por vez, e só quando o usuário pedir. A ficha do servidor tem os planos (Oracle Cloud, Tailscale).
3. ~~Backup do banco~~ feito: o servidor copia o banco uma vez por dia em `data/backups/maratoma-diario-*.db` e guarda as últimas 30 (`store.daily_backup`, conferido de hora em hora; `config.BACKUP_KEEP`).
4. Ideias (o usuário ainda não pediu): reassistir, comentário por episódio, aviso de episódio novo (`nextAiring` já vem do AniList), vários perfis (a tabela `profiles` já existe).
