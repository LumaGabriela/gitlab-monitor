import { Page, expect, test } from '@playwright/test';
import { goTo } from './support/navigation';
import { usePreferences } from './support/preferences';
import { aplicarSelecao } from './support/multi-select';

/** O seletor de preset da barra de filtros do Painel. */
const seletor = (page: Page) =>
  page.locator('.ui-toolbar').getByRole('combobox', { name: 'Preset' });

/**
 * Deixa o filtro "Atribuídos a mim" ligado (1 linha), salva o estado como
 * preset. Termina na seção Presets, com o aviso "Preset salvo." já lido.
 */
async function saveCurrentAs(page: Page, name: string): Promise<void> {
  await page.locator('.ui-toolbar').getByRole('button', { name: 'Revisão' }).click();
  await page.getByRole('checkbox', { name: 'Atribuídos a mim' }).check();
  // Aplicar fecha o painel: aberto, ele cobre o resto da tela em 375 px.
  await aplicarSelecao(page);
  await expect(page.locator('tbody tr')).toHaveCount(1);

  await page.getByRole('link', { name: 'Abrir configurações' }).click();
  await goTo(page, 'Presets');
  await page.getByLabel('Nome do novo preset').fill(name);
  await page.getByRole('button', { name: 'Salvar o atual como preset' }).click();
  await expect(page.locator('#predefinicoes').getByRole('status')).toContainText('Preset salvo.');
}

test.describe('Presets', () => {
  test.beforeEach(async ({ page }) => {
    await usePreferences(page);
    await page.goto('/');
    // O catálogo chega depois da primeira pintura: o título traduzido é o sinal.
    await expect(page.getByRole('heading', { level: 1 })).toHaveText('Merge requests abertos', {
      timeout: 15_000,
    });
    await expect(page.locator('tbody tr')).toHaveCount(3);
  });

  test('renomear um preset troca o nome no seletor da barra', async ({ page }) => {
    await saveCurrentAs(page, 'Só os meus');

    // Só o preset da pessoa tem o campo de nome.
    await page.getByLabel('Nome do preset').fill('Meus pendentes');
    await goTo(page, 'Painel');

    await seletor(page).click();
    const opcoes = page.getByRole('listbox');
    await expect(opcoes.getByRole('option', { name: 'Meus pendentes' })).toBeVisible();
    await expect(opcoes.getByRole('option', { name: 'Só os meus' })).toHaveCount(0);
  });

  test('apagar o preset aplicado devolve o seletor a "Nenhum preset", sem mexer nas linhas', async ({
    page,
  }) => {
    await saveCurrentAs(page, 'Só os meus');
    await goTo(page, 'Painel');
    await page.getByRole('button', { name: 'Limpar filtros' }).click();
    await expect(page.locator('tbody tr')).toHaveCount(3);

    await page.getByRole('link', { name: 'Abrir configurações' }).click();
    await goTo(page, 'Presets');
    await page.getByRole('button', { name: 'Aplicar o preset Só os meus' }).click();
    await goTo(page, 'Painel');
    await expect(page.locator('tbody tr')).toHaveCount(1);
    await expect(seletor(page)).toHaveText('Só os meus');

    await page.getByRole('link', { name: 'Abrir configurações' }).click();
    await goTo(page, 'Presets');
    await page.getByRole('button', { name: 'Remover o preset Só os meus' }).click();
    await expect(page.getByRole('button', { name: 'Aplicar o preset Só os meus' })).toHaveCount(0);
    await goTo(page, 'Painel');

    await expect(seletor(page)).toHaveText('Nenhum preset');
    // Apagar o preset não desfaz os filtros que ele aplicou.
    await expect(page.locator('tbody tr')).toHaveCount(1);
  });
});
