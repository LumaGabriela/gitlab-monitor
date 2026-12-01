# 0011 — A notificação nativa do terminal não ganha ação de clique

**Data:** 2026-12-02 · **Situação:** aceita, com a limitação documentada no README

## Contexto

A notificação do navegador, no painel web, abre o MR no clique: traz a janela para a frente e abre
a URL numa aba nova. A notificação **nativa** — a que o modo terminal dispara por `notify()` em
`monitor_io.py` — não abre nada em nenhuma das três plataformas, e o `README.md` já diz isso em
*Notificadores*: clicar no balão não abre o MR.

A diferença incomoda de um jeito previsível: quem roda `make monitorar` vê o aviso de um MR e quer
chegar nele sem passar pelo log. O que cada plataforma oferece hoje, do jeito que `notify()` as usa:

- **macOS:** `osascript` com `display notification`. Esse comando não carrega ação de clique
  nem URL; o balão é só texto e som. Não se avaliou
  se outra rota do AppleScript ou do macOS oferece isso.
- **Windows:** o helper PowerShell com Windows Forms é **código nosso** e já recebe JSON por stdin.
  O clique no balão existe, mas hoje só encerra o helper (`BalloonTipClicked` chama
  `context.ExitThread()`). Fazê-lo abrir uma URL custaria algumas linhas de C# e **nenhuma
  dependência**: a ação é viável aqui.
- **Linux:** `notify-send`. **Não avaliado**: não foi verificado se ele, ou o servidor de
  notificações, oferece ação de clique, e o README mantém o Linux como pendente de teste em máquina
  real. Este ADR não afirma nem a viabilidade nem a inviabilidade.

O monitor usa **só a biblioteca padrão** do Python; os notificadores são recursos do sistema
operacional, chamados por subprocesso. Isso é regra do projeto, e não acaso.

## Decisão

**Não adicionar a ação de clique à notificação nativa.** Quem precisa do clique usa `--mode web`,
onde ele já existe; quem fica no terminal tem o link do MR no log, que sai em toda notificação.

Isto é uma **escolha**, não uma impossibilidade, e há dois motivos.

**Consistência entre plataformas.** Um clique que só funciona em um dos três sistemas é uma promessa
que o produto não cumpre nos outros dois. Hoje o comportamento é o mesmo nos três, e o README o
descreve numa frase; com a ação só no Windows, cada linha de *Notificadores* passaria a ter
exceção, e quem usa macOS ou Linux concluiria que o recurso está quebrado.

**Custo no macOS.** O caminho que se costuma citar para um balão clicável é o `terminal-notifier`,
programa de terceiros que o usuário teria de instalar à parte: a **primeira dependência externa**
de um projeto que hoje roda com `python3` e nada mais. Não foi verificado aqui que ele resolve o
caso. O preço, de todo modo, não é a linha que o chama, é a regra deixar de valer. Há outros
caminhos possíveis (um helper compilado, um script JXA pelo `osascript` que o monitor já usa), e
**nenhum foi avaliado**.

Alternativas consideradas e rejeitadas:

**Clique aberto só no Windows.** Viável sem dependência e barato. Rejeitada pela consistência acima:
resolveria um sistema e deixaria o terminal com três comportamentos.

**`terminal-notifier` no macOS.** Rejeitada porque seria a primeira dependência de terceiros e
resolveria só uma das três plataformas. Não foi verificado aqui que ele entrega o clique.

**Helper compilado ou JXA no macOS.** Caminhos possíveis e **não avaliados**: não se sabe se algum
deles chega a um balão clicável. O JXA roda pelo `osascript`, então não seria dependência nova; o
que pesa contra é o custo e a complexidade de um caminho sem avaliação, para um ganho que a decisão
já descartou por consistência entre plataformas. O helper compilado, além disso, traria um binário
para construir e distribuir.

**Ação de clique do `notify-send` no Linux.** Não verificada: não sei se existe nem como se
comportaria, e o Linux nem tem teste em máquina real. Não há base para adotá-la nem para descartá-la
por impossibilidade; fica como a pergunta aberta do gatilho.

**Um protocolo próprio, ou um servidor local, para o balão chamar.** Rejeitada por ser mecanismo
demais para abrir uma URL: registrar um esquema mexe na configuração do sistema do usuário, e um
servidor local obriga o modo terminal a manter uma porta aberta que hoje ele não tem.

## Consequência

- **O clique é uma diferença de modo, e fica dita.** O painel do navegador abre o MR; o terminal
  não. O README já registra a limitação em *Notificadores*, e este ADR é o porquê.
- Quem usa o terminal copia o link do log. Ele sai em toda notificação, então não há MR sem
  endereço à mão; o que falta é o atalho, não a informação.
- Nenhuma linha de código muda: `notify()` continua chamando `osascript`, `notify-send` e o helper
  PowerShell, sem dependência nova.
- A limitação é parte do desenho, não um defeito aberto. Quem a "consertar" sem reabrir a decisão
  está trocando a regra de zero dependências por um atalho.

## Gatilho de revisão

O caso Windows já existe hoje: a ação é possível sem dependência. O gatilho real, portanto, é um
destes: as **três plataformas** passarem a conseguir a ação sem dependência (o macOS aceitar uma URL
de destino no `display notification`, e o Linux ser avaliado e confirmado), caso em que a ação entra
em `notify()` sem nova decisão; ou o projeto aceitar a **primeira dependência de terceiros** por
outro motivo, caso em que o `terminal-notifier` deixa de custar a regra e a alternativa reabre.
