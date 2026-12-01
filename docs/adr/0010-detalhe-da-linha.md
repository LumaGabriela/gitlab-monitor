# 0010 — O detalhe da linha é expansível, e a nota de sistema sai da contagem

**Data:** 2026-12-01 · **Situação:** aceita

## Contexto

A tabela resume cada MR em seis colunas, e o que não cabe nelas ficava invisível: quem reagiu e com
quê, quantas threads continuam abertas e de quem, comentários avulsos, a idade do MR, o caminho da
pipeline. Havia também um defeito de contagem: a nota de sistema do GitLab ("alterou a label",
"mudou o assignee") entrava como participação, então a coluna Participantes e o fato `involved`
incluíam quem só mexeu em metadado.

## Decisão

**1. Linha expansível, em vez de mais colunas.** Cada linha ganha um botão que abre, dentro da
própria tabela, um painel com quatro seções (`review`, `involvement`, `conversation`, `state`). Mais
colunas estreitariam todas as outras e empurrariam a tabela para a rolagem lateral; o detalhe é
bloco de leitura, não dado tabular. O `app-data-table` ganhou `rowDetail`, `rowHasDetail` e
`detailLabel`; várias linhas podem ficar abertas, e o que está aberto não é guardado (um
`linkedSignal` poda as chaves que saem da lista: o MR que some e volta volta fechado). O corpo do
detalhe é `position: sticky` com largura em `100cqw`, e para isso `.ui-table-wrapper` virou
`container-type: inline-size`.

**2. O backend descreve as seções; o texto nasce no catálogo.** `DETAIL_SECTIONS` diz chave, rótulo,
`kind` e faixa, e `/data` manda o valor cru em cada linha, sem seção vazia. Nenhuma frase pronta
sai do Python: o painel monta o texto em `detail.*`, nos dois idiomas. O detalhe viaja no `/data`
a cada ciclo, e não numa rota sob demanda: os dados já estão em memória, e a poda segura o tamanho.
Nenhum número novo entra em `facts`, porque `RuleField = keyof RowFactsModel` faria cada fato virar
campo de regra de destaque e de aviso, puxando o porte em Python e o gate `check-rule-engine`.

**3. A nota de sistema sai da contagem e fica no snapshot.** Contar e diferenciar são dois usos do
mesmo dado. Se a discussão só-de-sistema sumisse do dict, `discussion_changes` veria
`len(old) != len(new)` na primeira comparação com o histórico já gravado e dispararia
`event.discussions` para quase todo MR. Por isso a nota é ignorada nos números e mantida no que vai
para o disco: sem bump de `version`, sem recusa de arquivo, sem migração.

**4. Mudança de comportamento: os números de participação caem.** `facts.participants` e `involved`
saem de quem abriu thread, então quem só trocou uma label ou um assignee deixa de ser "envolvido".
Muda a coluna Participantes, o filtro "só o que é meu", a regra "Meu ou em que participo" e o corte
geral de notificações. Uma regra de destaque ou de aviso ajustada ao número de hoje pode deixar de
casar. Reações que não são 👍 entram como informação no painel; o que é "like" continua sendo só
`thumbsup`.

## O que isso custa

- **O detalhe não segue a premissa "coluna nova é só Python".** `review` e `involvement` têm o mesmo
  `kind` (`people-state`), então o `app-mr-detail` despacha por **chave**. Uma seção nova do
  backend, mesmo com `kind` conhecido, é descartada em silêncio até o componente ganhar o `case`.
- **Os tons do detalhe são copiados.** `REVIEW_TONES` e `PIPELINE_TONES` repetem os do Python,
  porque `/data` não manda o tom do detalhe. Mudou um, muda o outro.
- **`container-type` zera a largura intrínseca do `app-data-table`**, que é compartilhado. Hoje o
  único consumidor dimensiona pelo pai; um uso futuro em flex `auto`, `inline-flex` ou
  `fit-content` colapsaria a tabela. E o `100cqw` do detalhe depende de o wrapper continuar sendo o
  contêiner. Ambos estão registrados em comentário no `_table.scss`.
- **O marcador de borda só é contínuo sem rolagem horizontal.** Ao rolar, a borda da célula do
  detalhe sai com a tabela, porque só a primeira coluna da linha acima é fixa.
- **Não dá para escrever regra sobre comentários avulsos, reações ou threads por pessoa**: vivem só
  em `details`.
- **Limite herdado:** 100 threads e 100 notas por MR na consulta; o painel não o contorna.

## Gatilho de revisão

Uma seção do detalhe precisar de dado que o `/data` não carrega, ou o payload pesar a ponto de pedir
uma rota sob demanda; alguém precisar de regra sobre os números que ficaram fora de `facts`; o
`app-data-table` ganhar um segundo consumidor (reabra o `container-type`); ou o terceiro tipo de
seção a pedir despacho por chave, caso em que vale um registro de seções em vez do `switch`.
