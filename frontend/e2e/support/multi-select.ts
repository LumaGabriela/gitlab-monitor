import { Locator, Page } from '@playwright/test';

/**
 * Confirma a escolha do `app-multi-select` aberto.
 *
 * O painel trabalha com rascunho: marcar não filtra nada até Aplicar, que
 * também fecha o painel. Fechar de outro jeito (Esc, clique fora) descarta o
 * que foi marcado — por isso as jornadas chamam isto em vez de `Escape`.
 */
export async function aplicarSelecao(escopo: Page | Locator): Promise<void> {
  await escopo.locator('.ui-multi-select__footer').getByRole('button', { name: 'Aplicar' }).click();
}
