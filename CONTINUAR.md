# Maratona: passagem de bastão

Cole este arquivo no Claude Code / Codex: "Leia CONTINUAR.md e continue o projeto."

## O que é
Rastreador de animes no estilo Letterboxd, para rodar num PC com Windows e abrir no celular pela rede de casa.
O plano é que vire app ou site hospedado no futuro, então a API REST já está separada do front.

## Decisões já tomadas (pelo usuário)
- Dados: **AniList automático** (API GraphQL pública, sem chave): capas, sinopse, episódios e busca para adicionar qualquer anime.
- Abas: **Assistindo**, **Na fila**, **Assistidos**.
- Recursos da v1: **progresso de episódios** (botão +1) e **nota com estrelas** (0,5 a 5, meias estrelas). Sem review por enquanto.
- Servidor: **PC com Windows**. Python 3.8+ **só com a biblioteca padrão**, nada de pip.
- Idioma da interface: português (Brasil). O usuário tem TDAH: telas diretas, uma próxima ação óbvia e vitórias visíveis.

## Pronto e testado (simulação do AniList, sem internet)
| Arquivo | O que faz |
|---|---|
| `server/config.py` | constantes (porta 8765, pastas, prazos de atualização) |
| `server/anilist.py` | cliente GraphQL real e `MockAniListClient`, normalização, comparação de títulos (`is_good_match`, `pick_best`) |
| `server/seed_data.py` | os 14 animes iniciais (ver abaixo) |
| `server/store.py` | SQLite (tabelas meta/profiles/anime/entries/events), regras da lista em `compute_update`, export/import |
| `server/library.py` | sincronização em segundo plano (confirma seeds por ID → ID do MAL → busca), cache de capas em `data/covers`, cache de busca |
| `server/app.py` | servidor HTTP (ThreadingHTTPServer), rotas da API, arquivos estáticos de `web/` com MIME fixo (o registro do Windows às vezes manda .js como text/plain), CSP, porta livre automática, IP da rede no console, abre o navegador |
| `web/js/util.js` | rótulos em português (status, formatos, gêneros), formatação de tempo ("~9h"), estrelas, datas, ícones SVG |
| `web/js/api.js` | cliente `fetch` da API |
| `web/js/qr.js` | gerador de QR Code próprio (versões 1 a 10, nível M); **10 de 10 códigos decodificados no teste com OpenCV** |
| `tests/fixtures/anilist_mock.json` | 18 animes simulados no formato do AniList |
| `web/index.html` | casca da página: topo (logo, busca, ⋯), abas, estatísticas, grade, camadas de detalhe e menu. Sem script inline |
| `web/css/app.css` | tema escuro, celular primeiro (grade de 3 capas 2:3; 4/5/6 colunas em telas maiores); bottom sheet no celular e modal a partir de 720px |
| `web/js/app.js` | toda a interface (ver "Como o front funciona") |
| `web/manifest.webmanifest`, `web/icons/` | PWA: svg, 192, 512 e apple-touch 180. Os PNGs saem de `tools/make_icons.py` |
| `Iniciar Maratona.bat` | CRLF, só ASCII, sem parênteses em blocos. Tenta `py -3`, `python` e `python3` com um teste de versão (isso descarta o atalho da Microsoft Store), checa o zip não extraído e abre python.org se faltar Python |
| `iniciar.sh` | o mesmo para macOS e Linux |
| `LEIA-ME.md` | guia curto para o usuário: ligar, Firewall, celular, dados, problemas comuns |
| `tests/test_store.py`, `tests/test_api.py` | 32 testes `unittest` (regras, banco, backup, API com servidor numa thread e o mock, arquivos estáticos, segurança de caminho). **Todos passando** |

Rodar os testes: `python -m unittest discover -s tests -v`

## Como o front funciona (`web/js/app.js`)
- Estado único em `state`; tudo é re-renderizado por `renderList()`, `renderResults()`, `renderDetail()` e `renderMenu()`. Os cliques passam por um único listener (`data-action`).
- **+1**: atualiza a tela na hora e manda `progressDelta: 1`. Os toasts trazem "Desfazer", que manda `{status, progress, rating}` de antes.
- `flags.completed` dispara confete e um toast com "Dar nota". `flags.started` mostra "foi para Assistindo".
- **Camadas e botão voltar**: `pushLayer(nome, fechar)` faz `history.pushState`, e `popstate` fecha a camada de cima. As camadas são a busca, o detalhe e o menu. Esc também fecha.
- **Abas** usam o hash (`#assistindo`, `#fila`, `#assistidos`) com `replaceState`.
- **Capas**: tenta `/covers/:id`, depois a URL do AniList (`data-fallback`), depois um quadro colorido com o título.
- **Estrelas**: tocar, arrastar com meia estrela (`touch-action: pan-y`) e teclado (setas, 0 a 5). Tocar na mesma nota tira a nota.
- **Preferências** (idioma dos títulos e ordenação de cada aba) ficam no `localStorage` do aparelho.
- A lista recarrega a cada 2,5 s enquanto `sync.running`, e também quando a aba volta a ficar visível.

## Testado na interface (com o mock, celular 375px e PC)
Abas e hash, ordenação, +1 nos cards, concluir com confete, detalhe (status, −/+, estrelas, sinopse, temporadas, histórico), busca e adicionar, "Desfazer", menu, QR com o IP da rede, botão voltar e Esc. Nenhum erro de JavaScript no console.

Testar sem internet:
```
python server/app.py --mock tests/fixtures/anilist_mock.json --data-dir data-teste --no-browser
```

## API (JSON)
- `GET /api/health`
- `GET /api/library` → `{entries:[{id, animeId, status, progress, rating, createdAt, updatedAt, startedAt, completedAt, anime:{id, title:{romaji,english,native}, cover:{url,color,local}, episodes, duration, format, seasonYear, genres, studios, averageScore, siteUrl, fetched, pendingSync}}], sync:{running,lastRun,lastError,notFound}}`
- `POST /api/entries` `{animeId, status, progress?, rating?}` → 201 `{entry}` (409 se o anime já estiver na lista)
- `PATCH /api/entries/:id` `{status?, progress?, progressDelta?, rating?}` → `{entry, flags:{started?, completed?}}`
- `DELETE /api/entries/:id` → `{removed}` (dá para usar no "Desfazer")
- `GET /api/anime/:id` → `{anime (com description e relations[] anotadas com entry), entry, events[], warning}`
- `GET /api/search?q=` → `{results:[... , entry]}`
- `POST /api/sync`, `GET /api/export` (download), `POST /api/import`, `GET /api/server-info` → `{localUrl, lanUrls[]}`
- `/covers/:animeId` → capa em cache (404 se não houver; o front cai para `cover.url` e depois para um placeholder colorido)

Regras (em `store.compute_update`): +1 num anime da fila leva para Assistindo; chegar no último episódio leva para Assistidos (flag `completed`); marcar Assistido completa o progresso; voltar para a fila zera o progresso; baixar o progresso de um Assistido volta para Assistindo. Nota guardada em meias estrelas (1 a 10).

## Dados iniciais (seed)
IDs do AniList conferidos: Fool Night 213457, Made in Abyss 97986, Deca-Dence 110353, Tengoku Daimakyou 155783, Dorohedoro Season 2 173172, 86 Part 2 131586.
Prováveis (com reserva por ID do MAL ou busca): Shinsekai Yori 13125, Ergo Proxy 790, Shingeki no Kyojin 16498, Re:Zero 21355, Dororo 101347, Yakusoku no Neverland 101759, 86 116589.
Sem ID (resolvidos pela busca): Dorohedoro (MAL 38668), Akudama Drive, Gachiakuta (MAL 59062).
- Assistindo: Shinsekai Yori (ep 0/25)
- Na fila: Dorohedoro, Akudama Drive, Ergo Proxy, Deca-Dence, Tengoku Daimakyou (Heavenly Delusion), 86, Made in Abyss
- Assistidos: Fool Night, Gachiakuta, Attack on Titan, Dororo, Re:Zero, The Promised Neverland (sem nota ainda)

## Ambiente deste PC
- Python 3.12.10 instalado em 05/12/2026 pelo winget, no escopo do usuário: `%LOCALAPPDATA%\Programs\Python\Python312\python.exe` e o lançador `py`. Um terminal aberto antes da instalação pode não enxergar o `py` até ser reaberto.

- A rede do PC ("Rede 2", Ethernet) está como **Pública**, e o Firewall já tem regras de entrada liberando o `python.exe` do Python312 no perfil Público. O IP na rede é 192.168.0.27 (pode mudar).

## Testado com o AniList real (05/12/2026)
- Os 14 seeds foram resolvidos, sem nenhum em `notFound`. Dorohedoro saiu pelo ID do MAL como **105228** (o mock usa 105636), Akudama Drive como 116566 e Gachiakuta como 178025.
- As 14 capas foram baixadas em `data/covers`. A sinopse e as temporadas do detalhe vêm do AniList (Made in Abyss mostra 3 relacionados).
- Busca real funcionando. `GET /api/anime/<id de um relacionado>` também funciona, e é o mesmo caminho que o "+ Fila" usa.
- `Iniciar Maratona.bat --help` acha o Python e roda o servidor.
- A pasta `data/` já tem o banco com os seeds confirmados. A lista do usuário ainda não foi alterada.

## Falta fazer
1. **Abrir no celular** pelo QR do menu ⋯. Isso não foi testado, porque daqui não dá para usar um celular de verdade.
2. Limitação conhecida: o "+ Fila" de uma temporada relacionada precisa do AniList online (`ensure_anime` → `fetch_detail`).
3. Ideias para a v2 (o usuário ainda não pediu): reviews, vários perfis (a tabela `profiles` já existe), aviso de episódio novo (`nextAiring` já vem do AniList), hospedar online.
