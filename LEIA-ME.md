# Maratona

Seu diário de animes. Roda no seu PC e abre no celular pela rede de casa.

---

## 1. Ligar (Windows)

1. Instale o **Python 3.8 ou mais novo** em https://www.python.org/downloads/windows/
   - Na primeira tela da instalação, marque **"Add python.exe to PATH"**.
2. Dê dois cliques em **`Iniciar Maratona.bat`**.
3. Uma janela preta abre e o navegador abre sozinho no Maratona.
4. **Deixe a janela preta aberta** enquanto usa. Para desligar, feche essa janela.

Na primeira vez, o Maratona busca capas e sinopses no AniList. Isso leva uns segundos e precisa de internet.

> macOS ou Linux: rode `sh iniciar.sh` no terminal.

---

## 2. Liberar no Firewall (só na primeira vez)

Na primeira vez, o Windows pergunta se o Python pode usar a rede.

1. Marque **Redes privadas**.
2. Clique em **Permitir acesso**.

Já fechou a pergunta sem querer? Veja "O celular não abre" lá embaixo.

---

## 3. Abrir no celular

1. Deixe o celular no **mesmo Wi-Fi** do PC.
2. No Maratona do PC, toque em **⋯** (canto de cima) e depois em **Abrir no celular**.
3. Aponte a câmera do celular para o QR Code.
4. Dica: no navegador do celular, use **"Adicionar à tela inicial"**. Ele vira um ícone, como um app.

O endereço também aparece na janela preta, na linha "No celular".

---

## 4. Usar

- **Assistindo**: aperte **+1** a cada episódio. No último, ele vai sozinho para Assistidos. 🎉
- **Na fila**: o que você quer ver depois. Dar +1 num anime da fila leva ele para Assistindo.
- **Assistidos**: toque na capa para dar nota (de meia a 5 estrelas; dá para arrastar o dedo).
- **Diário**: cada episódio que você marca aparece aqui com a data, separado por mês. Toque numa linha para trocar a data ou dar nota ao episódio.
- **Episódios e temporadas**: toque na capa de um anime. Em cima ficam as abas **T1, T2, T3…** e **Extras** (filmes, OVAs). Embaixo, a lista de episódios: toque no círculo para marcar. **Marcar T1 como vista** marca a temporada inteira.
- **Buscar**: digite o nome na barra de cima e toque em **Fila**, **Assistindo** ou **Já vi**.
- Errou? Quase tudo tem **Desfazer** na mensagem que aparece embaixo.

> Os animes que você já tinha como Assistidos antes da versão 0.2 contam como vistos, mas não entram no Diário (não sabemos a data). Os títulos dos episódios vêm do [Kitsu](https://kitsu.io) (em inglês).

---

## 5. Onde ficam os seus dados

Tudo fica na pasta **`data`**, ao lado do `Iniciar Maratona.bat`:

- `data/maratona.db`: a sua lista e o Diário (o arquivo mais importante)
- `data/covers/`: capas guardadas (para abrir rápido e sem internet)
- `data/backups/`: cópia automática do banco feita antes de cada atualização do Maratona

**Backup:** ⋯ → **Exportar backup** baixa um arquivo `.json`. Para recuperar: ⋯ → **Importar backup**. Importar não apaga nada: junta com a lista atual.

Vai trocar de PC? Copie a pasta inteira do Maratona, junto com a `data`.

---

## 6. Problemas comuns

**"O Maratona precisa do Python"**
Instale o Python (passo 1) e marque "Add python.exe to PATH". Depois rode o `.bat` de novo.

**"Não achei a pasta server"**
Você abriu o arquivo de dentro do `.zip`. Clique com o botão direito no `.zip`, escolha **Extrair tudo** e rode o `.bat` da pasta extraída.

**O celular não abre**
1. Confira se o celular está no mesmo Wi-Fi (não pode ser o 4G/5G).
2. Confira se a janela preta está aberta no PC.
3. Libere o Firewall: menu Iniciar → **Firewall do Windows Defender** → **Permitir um aplicativo** → **Alterar configurações** → marque **Python** em **Privada**.
4. A rede do PC precisa estar como **Privada**: Configurações → Rede e Internet → sua rede → **Rede privada**.

**Sem capas ou "não consegui falar com o AniList"**
Precisa de internet só para buscar dados novos. A lista funciona sem internet com o que já foi salvo. Quando a internet voltar: ⋯ → **Atualizar dados do AniList**.

**"Banco travado" e a pasta está no OneDrive**
Mova a pasta do Maratona para fora do OneDrive, por exemplo para `C:\Maratona`.

**A porta 8765 está ocupada**
O Maratona tenta sozinho as próximas portas (8766, 8767…). O endereço certo aparece na janela preta.

---

## Para quem programa

- Servidor: `python server/app.py --help` (só biblioteca padrão, nada de pip)
- Testar sem internet: `python server/app.py --mock tests/fixtures/anilist_mock.json --data-dir data-teste --no-browser`
- Testes: `python -m unittest discover -s tests -v`
- API REST em `/api/...` (lista em `CONTINUAR.md`)
- Dados de anime: [AniList](https://anilist.co) (API GraphQL pública). Títulos dos episódios: [Kitsu](https://kitsu.io), com o [Jikan/MyAnimeList](https://jikan.moe) de reserva
