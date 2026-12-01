import { DebugElement } from '@angular/core';
import { ComponentFixture } from '@angular/core/testing';
import { By } from '@angular/platform-browser';
import { SelectComponent } from '../app/shared/ui/select/select.component';

/**
 * O `app-select` dentro de `root` (o primeiro, ou o de índice `index`). A lista é uma sobreposição do
 * CDK, fora do componente; o valor e as opções se leem na instância, e a escolha passa pela lista.
 */
export function selectAt(
  fixture: ComponentFixture<unknown>,
  index = 0,
  root: DebugElement = fixture.debugElement,
): SelectComponent {
  return root.queryAll(By.directive(SelectComponent))[index].componentInstance as SelectComponent;
}

/** O `app-select` marcado com `data-test`. */
export function selectIn(fixture: ComponentFixture<unknown>, dataTest: string): SelectComponent {
  return fixture.debugElement.query(By.css(`app-select[data-test="${dataTest}"]`))
    .componentInstance as SelectComponent;
}

/** Abre a lista do select e clica na opção de valor `value`, como a pessoa faria. */
export async function chooseValue(
  fixture: ComponentFixture<unknown>,
  select: SelectComponent,
  value: string,
): Promise<void> {
  const host = fixture.debugElement
    .queryAll(By.directive(SelectComponent))
    .find((el) => el.componentInstance === select)!;
  (host.nativeElement as HTMLElement).querySelector<HTMLButtonElement>('[role="combobox"]')!.click();
  fixture.detectChanges();
  await fixture.whenStable();
  const offset = select.placeholder() !== null ? 1 : 0;
  const position = select.options().findIndex((o) => o.value === value) + offset;
  document.querySelectorAll<HTMLElement>('[role="listbox"] [role="option"]')[position].click();
  fixture.detectChanges();
}

/**
 * As caixas da lista do `app-multi-select` dentro de `root`. A de "Marcar
 * todas" fica de fora de propósito: ela não é uma opção, e contá-la junto
 * faria todo teste de lista errar por um.
 */
export function multiBoxes(root: HTMLElement): HTMLInputElement[] {
  return [...root.querySelectorAll<HTMLInputElement>('.ui-multi-select__list input')];
}

/**
 * Clica em Aplicar no rodapé do painel aberto. O `app-multi-select` trabalha
 * com rascunho: marcar não muda o valor, e sem isto o teste conferiria o que
 * a tela ainda não recebeu. Fecha o painel, como para quem usa.
 */
export function applyMulti(fixture: ComponentFixture<unknown>, root: HTMLElement): void {
  const rodape = root.querySelectorAll<HTMLButtonElement>('.ui-multi-select__footer button');
  rodape[rodape.length - 1].click();
  fixture.detectChanges();
}
