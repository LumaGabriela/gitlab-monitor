import { Locator, Page, expect, test } from '@playwright/test';
import { usePreferences } from './support/preferences';

/** Uma palavra sem espaço, que só cabe na coluna se o elemento a quebrar. */
const NOME_LONGO =
  'reacao-com-um-nome-muito-comprido-sem-nenhum-espaco-para-quebrar-em-lugar-algum';

/** O botão que expande o detalhe do MR, achado pelo nome que o identifica. */
const botao = (page: Page, iid: number): Locator =>
  page.getByRole('button', { name: new RegExp(`^Detalhes de BE #${iid}\\b`) });

test.describe('Detalhe da linha de MR', () => {
  test.beforeEach(async ({ page }) => {
    await usePreferences(page);
    await page.goto('/');
    // O catálogo chega por HTTP depois da primeira renderização: o título já traduzido é o sinal
    // de que ele entrou, e de que o nome acessível dos botões também já está no idioma.
    await expect(page.getByRole('heading', { level: 1 })).toHaveText('Merge requests abertos', {
      timeout: 15_000,
    });
    // E as linhas só existem depois da primeira resposta de /data.
    await expect(page.locator('tbody tr')).toHaveCount(3, { timeout: 15_000 });
  });

  test('abre e fecha o detalhe, e o botão diz em qual MR', async ({ page }) => {
    const abrir = botao(page, 199);
    await expect(abrir).toHaveAttribute('aria-expanded', 'false');
    await expect(page.locator('app-mr-detail')).toHaveCount(0);

    await abrir.click();
    await expect(abrir).toHaveAttribute('aria-expanded', 'true');
    const detalhe = page.locator('.ui-table__detail app-mr-detail');
    await expect(detalhe).toBeVisible();
    await expect(detalhe.getByRole('heading', { name: 'Dados' })).toBeVisible();
    // A seção abre pelo repositório, antes dos revisores.
    const dados = detalhe.locator('[data-section="review"]');
    await expect(dados.locator('.ui-mr-detail__label').first()).toHaveText('Repositório');
    await expect(dados).toContainText('grupo/projeto');
    await expect(detalhe).toContainText('luma.silva');
    // O que o botão controla é o painel que abriu.
    const controla = await abrir.getAttribute('aria-controls');
    await expect(page.locator(`#${controla}`)).toBeVisible();

    await abrir.click();
    await expect(abrir).toHaveAttribute('aria-expanded', 'false');
    await expect(page.locator('app-mr-detail')).toHaveCount(0);
  });

  test('linha sem detalhe não oferece o botão', async ({ page }) => {
    await expect(botao(page, 199)).toBeVisible();
    await expect(botao(page, 7)).toBeVisible();
    await expect(botao(page, 3)).toHaveCount(0);
    await expect(page.locator('tbody .ui-table__disclosure')).toHaveCount(2);
  });

  test('os nomes dos botões são distintos entre as linhas', async ({ page }) => {
    const nomes = await page
      .locator('tbody .ui-table__disclosure')
      .evaluateAll((els) => els.map((el) => el.getAttribute('aria-label')));
    expect(nomes).toHaveLength(2);
    expect(new Set(nomes).size).toBe(nomes.length);
  });

  test('os títulos do detalhe não pulam nível a partir do h1', async ({ page }) => {
    await botao(page, 7).click();
    await expect(page.locator('.ui-table__detail app-mr-detail')).toBeVisible();

    const niveis = await page
      .locator('h1, h2, h3, h4, h5, h6')
      .evaluateAll((els) => els.map((el) => Number(el.tagName.slice(1))));
    expect(niveis[0]).toBe(1);
    niveis.slice(1).forEach((nivel, i) => {
      expect(nivel, `h${nivel} depois de h${niveis[i]}`).toBeLessThanOrEqual(niveis[i] + 1);
    });
  });

  test('duas threads abertas pela mesma pessoa aparecem as duas', async ({ page }) => {
    await botao(page, 7).click();
    const linhas = page.locator(
      '.ui-table__detail [data-section="conversation"] .ui-mr-detail__thread > .ui-mr-detail__row',
    );
    await expect(linhas).toHaveCount(2);
    await expect(linhas.nth(0)).toContainText('heloysa.uchoa');
    await expect(linhas.nth(1)).toContainText('heloysa.uchoa');
  });

  test('a thread respondida mostra o galho; a sem resposta diz que não tem', async ({ page }) => {
    await botao(page, 7).click();
    const threads = page.locator(
      '.ui-table__detail [data-section="conversation"] .ui-mr-detail__thread',
    );

    await expect(threads.nth(0).locator('.ui-mr-detail__branch-item')).toHaveText(['ana.lima']);
    await expect(threads.nth(1).locator('.ui-mr-detail__branch-item')).toHaveCount(0);
    await expect(threads.nth(1)).toContainText('Sem resposta');
  });

  test('o nome de reação comprido quebra em vez de estourar a coluna', async ({ page }) => {
    // O mock manda "tada"; aqui o nome vira uma palavra sem espaço que não cabe em 375 px.
    await page.route('**/data*', async (route) => {
      const resposta = await route.fetch();
      const corpo = await resposta.json();
      for (const linha of corpo.rows) {
        for (const reacao of linha.details?.involvement?.reactions ?? []) {
          reacao.name = NOME_LONGO;
        }
      }
      await route.fulfill({ response: resposta, json: corpo });
    });
    await page.reload();
    await expect(page.locator('tbody tr')).toHaveCount(3, { timeout: 15_000 });

    await botao(page, 7).click();
    const nome = page.locator('.ui-mr-detail__reaction-name');
    await expect(nome).toContainText(NOME_LONGO);

    const medidas = await nome.evaluate((el) => ({
      scroll: el.scrollWidth,
      client: el.clientWidth,
    }));
    expect(medidas.scroll).toBeLessThanOrEqual(medidas.client);
  });

  test('em 375 px o detalhe cabe na tela e as seções empilham', async ({ page, viewport }) => {
    test.skip((viewport?.width ?? 1280) > 480, 'só vale no celular');
    await botao(page, 199).click();
    await expect(page.locator('.ui-table__detail app-mr-detail')).toBeVisible();

    const pagina = await page.evaluate(() => ({
      scroll: document.documentElement.scrollWidth,
      client: document.documentElement.clientWidth,
    }));
    expect(pagina.scroll).toBeLessThanOrEqual(pagina.client);

    // As duas seções da faixa de pessoas (Dados e Envolvimento) ficam uma abaixo da outra.
    const secoes = page.locator('.ui-table__detail [data-band="people"] .ui-mr-detail__section');
    await expect(secoes).toHaveCount(2);
    const a = await secoes.nth(0).boundingBox();
    const b = await secoes.nth(1).boundingBox();
    expect(b!.y).toBeGreaterThanOrEqual(a!.y + a!.height - 1);
  });

  // O detalhe é uma grade só, de quatro seções: a partir de 1300 px de tela elas
  // cabem numa linha. Antes eram duas faixas de duas, e a altura de uma faixa era
  // a da seção mais alta dela — as colunas saíam em alturas diferentes.
  test('a partir de 1300 px as quatro seções ficam numa linha só', async ({ page, viewport }) => {
    test.skip((viewport?.width ?? 1280) < 1000, 'só vale no desktop');
    await page.setViewportSize({ width: 1300, height: 900 });
    await botao(page, 199).click();
    await expect(page.locator('.ui-table__detail app-mr-detail')).toBeVisible();

    const secoes = page.locator('.ui-table__detail .ui-mr-detail__section');
    await expect(secoes).toHaveCount(4);
    const caixas = await secoes.evaluateAll((nos: Element[]) =>
      nos.map((no: Element) => {
        const caixa = no.getBoundingClientRect();
        return { x: Math.round(caixa.x), y: Math.round(caixa.y) };
      }),
    );

    // Mesma linha: um `y` só para as quatro, e cada uma à direita da anterior.
    expect(new Set(caixas.map((caixa) => caixa.y)).size).toBe(1);
    for (let i = 1; i < caixas.length; i += 1) {
      expect(caixas[i].x).toBeGreaterThan(caixas[i - 1].x);
    }
  });

  test('em 1280 px as seções da faixa ficam lado a lado', async ({ page, viewport }) => {
    test.skip((viewport?.width ?? 1280) < 1000, 'só vale no desktop');
    await botao(page, 199).click();
    await expect(page.locator('.ui-table__detail app-mr-detail')).toBeVisible();

    const secoes = page.locator('.ui-table__detail [data-band="people"] .ui-mr-detail__section');
    await expect(secoes).toHaveCount(2);
    const a = await secoes.nth(0).boundingBox();
    const b = await secoes.nth(1).boundingBox();
    expect(b!.x).toBeGreaterThan(a!.x);
    expect(Math.abs(b!.y - a!.y)).toBeLessThan(4);
  });

  test('todas as seções ficam dentro da área visível, mesmo com a tabela rolando', async ({
    page,
  }) => {
    await botao(page, 199).click();
    await expect(page.locator('.ui-table__detail app-mr-detail')).toBeVisible();

    const secoes = page.locator('.ui-table__detail .ui-mr-detail__section');
    await expect(secoes).toHaveCount(4);
    const regiao = page.locator('.ui-table-wrapper');

    // `toBeVisible` não olha a viewport: o que importa aqui é a posição medida, na região rolável e na janela.
    const dentro = async (): Promise<void> => {
      const janela = page.viewportSize()!;
      const area = (await regiao.boundingBox())!;
      for (let i = 0; i < 4; i++) {
        const caixa = (await secoes.nth(i).boundingBox())!;
        expect(caixa.x, `seção ${i} à esquerda`).toBeGreaterThanOrEqual(area.x);
        expect(caixa.x + caixa.width, `seção ${i} à direita da região`).toBeLessThanOrEqual(
          area.x + area.width + 1,
        );
        expect(caixa.x + caixa.width, `seção ${i} à direita da janela`).toBeLessThanOrEqual(
          janela.width,
        );
      }
    };
    await dentro();

    // Rolada na horizontal, o painel acompanha a área visível em vez de sair com a tabela.
    await regiao.evaluate((el) => {
      el.scrollLeft = el.scrollWidth;
    });
    await dentro();
  });
});
