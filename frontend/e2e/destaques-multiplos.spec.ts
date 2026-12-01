import { expect, test } from '@playwright/test';
import { usePreferences } from './support/preferences';
import { goTo } from './support/navigation';

// O MR #7 do mock casa com as três: pipeline falhou, parado há 80 h e de ana.lima.
const REGRAS = [
  {
    id: 'r1',
    field: 'pipeline',
    operator: 'eq',
    value: 'failed',
    tone: 'danger',
    markStyle: 'solid',
    enabled: true,
  },
  {
    id: 'r2',
    field: 'idleHours',
    operator: 'gte',
    value: '72',
    tone: 'warning',
    markStyle: 'dashed',
    enabled: true,
  },
  {
    id: 'r3',
    field: 'author',
    operator: 'eq',
    value: 'ana.lima',
    tone: 'info',
    markStyle: 'dotted',
    enabled: true,
  },
];

test.describe('mais de um destaque na mesma linha', () => {
  test('desligado, a linha tem o fundo da primeira regra e nenhum traço extra', async ({
    page,
  }) => {
    await usePreferences(page, { rowRules: REGRAS });
    await page.goto('/');

    const linha = page.locator('tbody tr.ui-table__row--tone-danger').first();
    await expect(linha).toBeVisible();
    await expect(linha.locator('.ui-table__mark')).toHaveCount(0);
  });

  test('ligado, a linha ganha os traços das outras regras sem trocar de fundo', async ({
    page,
  }) => {
    await usePreferences(page, { rowRules: REGRAS, multiHighlight: true });
    await page.goto('/');

    const linha = page.locator('tbody tr.ui-table__row--tone-danger').first();
    await expect(linha).toBeVisible();
    // O fundo continua o da primeira; os dois traços são das outras duas.
    await expect(linha.locator('.ui-table__mark--tone-warning')).toHaveCount(1);
    await expect(linha.locator('.ui-table__mark--tone-info')).toHaveCount(1);
    await expect(linha.locator('.ui-table__mark')).toHaveCount(2);
  });

  test('a caixa das configurações liga o destaque múltiplo e ele vale na tabela', async ({
    page,
  }) => {
    const lidas = await usePreferences(page, { rowRules: REGRAS });
    await page.goto('/settings/highlights');

    await page.getByLabel('Mostrar mais de um destaque na mesma linha').check();
    await expect.poll(() => lidas().multiHighlight).toBe(true);

    await goTo(page, 'Painel');
    const linha = page.locator('tbody tr.ui-table__row--tone-danger').first();
    await expect(linha.locator('.ui-table__mark')).toHaveCount(2);
  });
});
