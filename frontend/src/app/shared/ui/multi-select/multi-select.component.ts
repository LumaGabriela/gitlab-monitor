import {
  ChangeDetectionStrategy,
  Component,
  ElementRef,
  InputSignal,
  Injector,
  ModelSignal,
  Signal,
  WritableSignal,
  afterNextRender,
  computed,
  forwardRef,
  inject,
  input,
  model,
  signal,
  viewChild,
} from '@angular/core';
import { NG_VALUE_ACCESSOR } from '@angular/forms';
import { TranslatePipe } from '@ngx-translate/core';
import { ButtonDirective } from '../button/button.directive';
import { ControlBase } from '../field/control-base';
import { nextControlId } from '../field/field-context';
import { IconComponent } from '../icon/icon.component';
import { filterOptions } from '../select/option-filter';
import { SelectOption } from '../select/select.model';

/**
 * Escolha múltipla: um gatilho que resume o que está marcado e um painel de
 * caixas de seleção, com rascunho e confirmação explícita.
 *
 * Portado do `app-multi-select` do `fpf-metrics-web`/`poc-sdd-frontend` (o da
 * matrícula de alunos), com a mesma aparência e o mesmo comportamento: o
 * painel fica aberto durante a escolha e **nada é aplicado até Aplicar** —
 * fechar, cancelar ou apertar Esc descarta o rascunho e preserva o valor em
 * vigor. É o que separa marcar de filtrar: numa lista de dezenas de alvos,
 * aplicar a cada caixa dispararia uma consulta por clique.
 *
 * Não é um <select multiple>, que no desktop exige Ctrl+clique para somar
 * uma opção e no celular vira uma lista rolante sem rótulo. Também não é um
 * menu do CDK: lá o clique do mouse fecha o painel a cada item.
 *
 * **O painel abre com um campo de busca**, que é quem recebe o foco, com a
 * mesma regra do `app-select` (`option-filter.ts`): sem acento e sem caixa, em
 * qualquer parte do rótulo ou da descrição. Filtrar não desmarca nada, e
 * "marcar todas" vale só para o que está à vista.
 *
 * Adaptações conscientes em relação à origem: sem `fetchOptions`, paginação,
 * "carregar mais" nem estado de falha de consulta — aqui as opções já estão em
 * memória, e trazer os métodos seria trazer contrato que não existe (é a mesma
 * regra do `BaseService`, §2). O estilo mora em `src/styles/components/`, o
 * template é inline e o Esc e o clique fora chegam pelo `host`, não por
 * `@HostListener`. Não há `focusout`: arrastar a barra de rolagem da lista
 * entrega o foco ao primeiro ancestral focável de fora do componente (medido
 * no Chrome: `<main>`) sem disparar clique nenhum, e o painel fechava no meio
 * da escolha, descartando o rascunho.
 */
@Component({
  selector: 'app-multi-select',
  imports: [ButtonDirective, IconComponent, TranslatePipe],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: {
    class: 'ui-multi-select',
    '(keydown.escape)': 'cancel()',
    '(document:click)': 'closeOnOutsideClick($event)',
  },
  providers: [
    {
      provide: NG_VALUE_ACCESSOR,
      useExisting: forwardRef(() => MultiSelectComponent),
      multi: true,
    },
  ],
  template: `
    <button
      type="button"
      class="ui-multi-select__trigger"
      [id]="field?.controlId ?? null"
      [class.ui-multi-select__trigger--open]="open()"
      [disabled]="isDisabled()"
      [attr.aria-expanded]="open()"
      [attr.aria-controls]="panelId"
      [attr.aria-describedby]="field?.describedBy() ?? null"
      (click)="toggleOpen()"
    >
      <span class="ui-multi-select__value" [class.ui-multi-select__value--empty]="!value().length">
        @if (!value().length) {
          {{ placeholder() }}
        } @else if (value().length === 1) {
          {{ labelFor(value()[0]) }}
        } @else {
          {{ 'multi-select.selected' | translate: { count: value().length } }}
        }
      </span>
      <app-icon
        class="ui-multi-select__chevron"
        [class.ui-multi-select__chevron--open]="open()"
        name="chevron-down"
        size="sm"
      />
    </button>

    @if (open()) {
      <div class="ui-multi-select__panel" [id]="panelId" role="group">
        <div class="ui-multi-select__search">
          <app-icon name="search" size="sm" />
          <input
            #search
            type="text"
            class="ui-multi-select__search-input"
            autocomplete="off"
            [attr.aria-label]="'select.search' | translate"
            [attr.placeholder]="'select.search' | translate"
            [value]="term()"
            (input)="updateTerm($event)"
          />
        </div>

        @if (filtered().length) {
          @if (allowSelectAll()) {
            <label class="ui-checkbox ui-multi-select__option ui-multi-select__option--all">
              <input
                class="ui-checkbox__input"
                type="checkbox"
                [checked]="allVisibleSelected()"
                [indeterminate]="someVisibleSelected()"
                (change)="toggleAllVisible()"
              />
              <span class="ui-checkbox__label ui-multi-select__option-label">
                {{ 'multi-select.select-all' | translate }}
              </span>
            </label>
          }

          <div class="ui-multi-select__list">
            @for (option of filtered(); track option.value) {
              <label class="ui-checkbox ui-multi-select__option">
                <input
                  class="ui-checkbox__input"
                  type="checkbox"
                  [checked]="isDraftSelected(option.value)"
                  (change)="toggleOption(option.value)"
                />
                <span class="ui-checkbox__label ui-multi-select__option-label">
                  {{ option.label }}
                </span>
                @if (option.description) {
                  <span class="ui-multi-select__option-description">{{ option.description }}</span>
                }
              </label>
            }
          </div>
        } @else {
          <p class="ui-multi-select__empty" role="status">
            {{ 'select.no-results' | translate }}
          </p>
        }

        <footer class="ui-multi-select__footer">
          <span class="ui-multi-select__count">
            {{ 'multi-select.selected' | translate: { count: draftCount() } }}
          </span>
          <div class="ui-multi-select__actions">
            <button
              type="button"
              appButton
              variant="ghost"
              size="sm"
              [disabled]="!draftCount()"
              (click)="clearDraft()"
            >
              {{ 'multi-select.clear' | translate }}
            </button>
            <button type="button" appButton variant="primary" size="sm" (click)="confirm()">
              {{ 'multi-select.apply' | translate }}
            </button>
          </div>
        </footer>
      </div>
    }
  `,
})
export class MultiSelectComponent extends ControlBase<readonly string[]> {
  public override readonly value: ModelSignal<readonly string[]> = model<readonly string[]>([]);
  public readonly options: InputSignal<readonly SelectOption[]> = input<readonly SelectOption[]>(
    [],
  );
  /** Texto do gatilho quando nada está marcado. Já traduzido por quem usa. */
  public readonly placeholder: InputSignal<string> = input<string>('');
  /** A linha "Marcar todas", acima da lista. */
  public readonly allowSelectAll: InputSignal<boolean> = input<boolean>(true);

  protected readonly open: WritableSignal<boolean> = signal<boolean>(false);
  protected readonly panelId: string = nextControlId('multi-select-painel');
  /** O que foi digitado na busca; zerado a cada abertura. */
  protected readonly term: WritableSignal<string> = signal<string>('');
  /** A escolha em edição. Só vira `value` na confirmação. */
  protected readonly draft: WritableSignal<ReadonlySet<string>> = signal<ReadonlySet<string>>(
    new Set<string>(),
  );

  protected readonly filtered: Signal<readonly SelectOption[]> = computed(
    (): readonly SelectOption[] => filterOptions(this.options(), this.term()),
  );
  protected readonly draftCount: Signal<number> = computed((): number => this.draft().size);
  protected readonly allVisibleSelected: Signal<boolean> = computed((): boolean => {
    const visiveis = this.filtered();
    const rascunho = this.draft();
    return visiveis.length > 0 && visiveis.every((option) => rascunho.has(option.value));
  });
  protected readonly someVisibleSelected: Signal<boolean> = computed((): boolean => {
    const visiveis = this.filtered();
    const rascunho = this.draft();
    const marcadas = visiveis.filter((option) => rascunho.has(option.value)).length;
    return marcadas > 0 && marcadas < visiveis.length;
  });

  private readonly host = inject<ElementRef<HTMLElement>>(ElementRef);
  private readonly injector = inject(Injector);
  private readonly search: Signal<ElementRef<HTMLInputElement> | undefined> =
    viewChild<ElementRef<HTMLInputElement>>('search');

  protected toggleOpen(): void {
    if (this.open()) {
      this.cancel();
      return;
    }
    // Abrir parte sempre do que está aplicado: um rascunho abandonado numa
    // abertura anterior não pode reaparecer na seguinte. O termo é passageiro
    // pelo mesmo motivo — reabrir com o filtro da vez anterior esconderia
    // opções sem ninguém ter pedido.
    this.draft.set(new Set<string>(this.value()));
    this.term.set('');
    this.open.set(true);
    // O campo só existe depois que o painel é renderizado.
    afterNextRender((): void => void this.search()?.nativeElement.focus(), {
      injector: this.injector,
    });
  }

  /** Fecha sem aplicar: o rascunho morre e o valor em vigor fica. */
  protected cancel(): void {
    this.open.set(false);
    this.term.set('');
  }

  protected confirm(): void {
    this.commit([...this.draft()]);
    this.open.set(false);
    this.term.set('');
    this.markTouched();
  }

  protected updateTerm(event: Event): void {
    this.term.set((event.target as HTMLInputElement).value);
  }

  /**
   * Quem fecha no mouse é o clique fora, como no original: `contains` cobre o
   * painel inteiro, a barra de rolagem da lista incluída. Perder o foco não
   * basta — arrastar a barra tira o foco sem sair do componente, e o painel
   * fechava no meio da escolha, descartando o rascunho.
   */
  protected closeOnOutsideClick(event: MouseEvent): void {
    if (!this.open()) return;
    const target = event.target;
    if (target instanceof Node && this.host.nativeElement.contains(target)) return;
    this.markTouched();
    this.cancel();
  }


  protected isDraftSelected(value: string): boolean {
    return this.draft().has(value);
  }

  protected toggleOption(value: string): void {
    const proxima = new Set<string>(this.draft());
    if (!proxima.delete(value)) proxima.add(value);
    this.draft.set(proxima);
  }

  /** Vale só para o que está à vista: com a lista filtrada, marcar tudo não
   * pode arrastar junto o que o termo escondeu. */
  protected toggleAllVisible(): void {
    const visiveis = this.filtered();
    const proxima = new Set<string>(this.draft());
    const desmarcar = this.allVisibleSelected();
    for (const option of visiveis) {
      if (desmarcar) proxima.delete(option.value);
      else proxima.add(option.value);
    }
    this.draft.set(proxima);
  }

  protected clearDraft(): void {
    this.draft.set(new Set<string>());
  }

  /** Um nome quando é só um; a contagem quando são vários, porque a lista
   * inteira estouraria a largura do gatilho. */
  protected labelFor(value: string): string {
    return this.options().find((option) => option.value === value)?.label ?? value;
  }
}
