import { NgTemplateOutlet } from '@angular/common';
import {
  ChangeDetectionStrategy,
  Component,
  InputSignal,
  ModelSignal,
  OutputEmitterRef,
  Signal,
  TemplateRef,
  WritableSignal,
  computed,
  contentChildren,
  input,
  linkedSignal,
  model,
  output,
} from '@angular/core';
import { IconButtonDirective } from '../icon-button/icon-button.directive';
import { ErrorStateComponent } from '../error-state/error-state.component';
import { IconComponent } from '../icon/icon.component';
import { IconName } from '../icon/icon-registry';
import { SkeletonComponent } from '../skeleton/skeleton.component';
import { CellContext, CellDefDirective } from './cell-def.directive';
import { TableColumn, TableDensity, TableSort } from './data-table.model';
import { nextSort, sortRows } from './table-sort';

/** Contador para o id de cada tabela: o `aria-controls` do botão precisa de um id único na página. */
let nextTableId = 0;

/** `local`: a tabela ordena as linhas que recebe. `external`: só avisa
 * (`sort`) e quem ordena é a página. */
export type TableSortMode = 'local' | 'external';

/**
 * Tabela de dados: legenda, cabeçalhos com `scope`, números à direita com
 * `tabular-nums`, células com template próprio, e os estados vazio,
 * carregando e erro. Rola na horizontal dentro de uma região focável, com a
 * primeira coluna fixa. No celular (tela abaixo de `md`), cada linha vira um
 * cartão com o nome da coluna antes do valor (`stackOnNarrow`). Colunas
 * `sortable` ordenam pelo cabeçalho (`aria-sort`); `footerRows` vão no
 * `tfoot`, fora da ordenação.
 *
 * É o componente do fpf-metrics-web, com seis diferenças: sem `rowLink` (não há rota de
 * detalhe de um MR; o router existe só para `/settings`), `width` e `minWidth` por coluna (aqui a
 * largura sai dos pesos que o backend informa), `rowTone`, que pinta a linha inteira conforme as
 * regras de quem olha, `rowMarks`, os traços da borda da linha (o primeiro é a borda da célula, os demais vêm ao lado dela), e `rowMatch`, o texto que diz por quê
 * — o canal que o leitor de tela lê, já que cor e traço não se leem. E o trio do detalhe
 * (`rowDetail`, `rowHasDetail` e `detailLabel`): um botão na primeira célula abre uma `<tr>` logo
 * abaixo, com o tom e o traço da linha.
 */
/** Um traço do marcador da linha. O componente não conhece tons nem traços: só monta o nome da
 * classe, como faz com `rowTone`. Quem decide o vocabulário é quem usa a tabela. */
export interface RowMark {
  readonly tone: string;
  readonly mark: string;
}

@Component({
  selector: 'app-data-table',
  imports: [NgTemplateOutlet, IconButtonDirective, IconComponent, ErrorStateComponent, SkeletonComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (error(); as mensagem) {
      <app-error-state [message]="mensagem" (retry)="retry.emit()" />
    } @else {
      <div class="ui-table-wrapper" role="region" tabindex="0" [attr.aria-label]="caption()">
        <table
          class="ui-table"
          [class.ui-table--compact]="density() === 'compact'"
          [class.ui-table--stack]="stackOnNarrow()"
          [attr.aria-busy]="loading() ? 'true' : null"
        >
          <caption [class.ui-visually-hidden]="!captionVisible()">
            {{
              caption()
            }}
          </caption>
          <colgroup>
            @for (col of columns(); track col.key) {
              <col [style.width]="col.width" />
            }
          </colgroup>
          <thead>
            <tr>
              @for (col of columns(); track col.key) {
                <th
                  scope="col"
                  [style.minWidth]="col.minWidth"
                  [class.ui-table__cell--end]="col.align === 'end'"
                  [class.ui-table__th--sortable]="col.sortable"
                  [attr.aria-sort]="ariaSort(col)"
                >
                  @if (col.sortable) {
                    <button
                      type="button"
                      class="ui-table__sort"
                      [class.ui-table__sort--active]="sort()?.key === col.key"
                      (click)="toggleSort(col)"
                    >
                      {{ col.header }}
                      <app-icon [name]="sortIcon(col)" size="sm" />
                    </button>
                  } @else {
                    {{ col.header }}
                  }
                </th>
              }
            </tr>
          </thead>
          <tbody>
            @if (loading()) {
              <tr>
                <td [attr.colspan]="columns().length">
                  <app-skeleton variant="line" [lines]="3" />
                </td>
              </tr>
            } @else {
              @for (row of sortedRows(); track trackBy()(row, $index); let i = $index) {
                <ng-container
                  [ngTemplateOutlet]="linha"
                  [ngTemplateOutletContext]="{ $implicit: row, index: i }"
                />
                @if (rowDetail(); as detalhe) {
                  @if (isOpen(row, i)) {
                    <tr [class]="rowClass(row) + ' ui-table__detail'" [id]="detailId(i)">
                      <td [attr.colspan]="columns().length">
                        <div class="ui-table__detail-body">
                          <ng-container
                            [ngTemplateOutlet]="detalhe"
                            [ngTemplateOutletContext]="{ $implicit: row }"
                          />
                        </div>
                      </td>
                    </tr>
                  }
                }
              } @empty {
                <tr>
                  <td class="ui-table__empty" [attr.colspan]="columns().length">
                    {{ emptyMessage() }}
                  </td>
                </tr>
              }
            }
          </tbody>
          @if (!loading() && footerRows().length) {
            <tfoot>
              @for (row of footerRows(); track $index) {
                <ng-container
                  [ngTemplateOutlet]="linha"
                  [ngTemplateOutletContext]="{ $implicit: row, footer: true }"
                />
              }
            </tfoot>
          }
        </table>
      </div>
    }

    <ng-template #linha let-row let-i="index" let-rodape="footer">
      <tr [class]="rowClass(row)">
        @let marca = rowMatch()?.(row);
        @for (col of columns(); track col.key; let primeira = $first) {
          <td
            [attr.data-label]="col.header"
            [style.minWidth]="col.minWidth"
            [class.ui-table__cell--end]="col.align === 'end'"
            [class.ui-table__cell--mono]="col.mono"
            [class.ui-table__cell--nowrap]="col.nowrap"
          >
            @if (primeira && !rodape && rowDetail() && hasDetail(row)) {
              <button
                type="button"
                appIconButton
                size="sm"
                class="ui-table__disclosure"
                [label]="detailLabel()?.(row) ?? caption()"
                [attr.aria-expanded]="isOpen(row, i)"
                [attr.aria-controls]="detailId(i)"
                (click)="toggleDetail(row, i)"
              >
                <app-icon [name]="isOpen(row, i) ? 'chevron-down' : 'chevron-right'" size="sm" />
              </button>
            }
            @if (primeira && marca) {
              <span class="ui-table__match ui-visually-hidden">{{ marca }}</span>
            }
            @if (primeira && !rodape) {
              @let extras = extraMarks(row);
              @if (extras.length) {
                <span class="ui-table__marks" aria-hidden="true">
                  @for (marca of extras; track $index) {
                    <span
                      class="ui-table__mark ui-table__mark--tone-{{ marca.tone }} ui-table__mark--mark-{{
                        marca.mark
                      }}"
                    ></span>
                  }
                </span>
              }
            }
            @if (templates().get(col.key); as tpl) {
              <ng-container
                [ngTemplateOutlet]="tpl"
                [ngTemplateOutletContext]="{ $implicit: row }"
              />
            } @else {
              {{ cellText(col, row) }}
            }
          </td>
        }
      </tr>
    </ng-template>
  `,
})
export class DataTableComponent<T> {
  public readonly caption: InputSignal<string> = input.required<string>();
  public readonly captionVisible: InputSignal<boolean> = input<boolean>(false);
  public readonly columns: InputSignal<readonly TableColumn<T>[]> =
    input.required<readonly TableColumn<T>[]>();
  public readonly rows: InputSignal<readonly T[]> = input<readonly T[]>([]);
  /** Linhas do rodapé (`tfoot`): resíduo ou total que fecha a tabela, fora
   * da ordenação e da paginação. */
  public readonly footerRows: InputSignal<readonly T[]> = input<readonly T[]>([]);
  public readonly loading: InputSignal<boolean> = input<boolean>(false);
  public readonly error: InputSignal<string | null> = input<string | null>(null);
  public readonly emptyMessage: InputSignal<string> = input<string>('—');
  public readonly density: InputSignal<TableDensity> = input<TableDensity>('default');
  /** No celular (tela abaixo de `md`), cada linha vira um cartão (nome da
   * coluna antes do valor). */
  public readonly stackOnNarrow: InputSignal<boolean> = input<boolean>(true);
  /** Ordenação atual (coluna e sentido) ou nula, na ordem recebida. */
  public readonly sort: ModelSignal<TableSort | null> = model<TableSort | null>(null);
  public readonly sortMode: InputSignal<TableSortMode> = input<TableSortMode>('local');
  /** Idioma da colação da ordenação local; quem chama passa o idioma ativo. */
  public readonly lang: InputSignal<string> = input<string>('pt');
  public readonly trackBy: InputSignal<(row: T, index: number) => unknown> = input<
    (row: T, index: number) => unknown
  >((_: T, index: number): number => index);
  /** Tom da linha inteira (`danger`, `warning`, `success`, `strong`, `info` ou `neutral`), ou nulo para
   * a linha sem destaque. Quem decide é o chamador; a tabela só aplica a classe. */
  public readonly rowTone: InputSignal<((row: T) => string | null) | null> = input<
    ((row: T) => string | null) | null
  >(null);
  /** O texto do destaque desta linha (qual regra a destacou), ou nulo. Vai num
   * `ui-visually-hidden` na primeira célula: o fundo sozinho não é percebido por quem não
   * distingue cores, e o traço da borda não se lê. A tabela só desenha o que recebe. */
  public readonly rowMatch: InputSignal<((row: T) => string | null) | null> = input<
    ((row: T) => string | null) | null
  >(null);
  /** O traço da borda do marcador (`solid`, `dashed`, `dotted` ou `double`), ou nulo para a linha sem
   * destaque. Independe do tom: a cor sai de `rowTone`, o traço daqui. */
  public readonly rowMarks: InputSignal<((row: T) => readonly RowMark[]) | null> = input<
    ((row: T) => readonly RowMark[]) | null
  >(null);
  /** O conteúdo da linha expandida, desenhado numa `<tr>` logo abaixo da linha. Nulo (o padrão): a
   * tabela não tem expansão e não desenha botão nenhum. */
  public readonly rowDetail: InputSignal<TemplateRef<CellContext<T>> | null> = input<TemplateRef<
    CellContext<T>
  > | null>(null);
  /** Quais linhas têm detalhe. Nulo: com `rowDetail`, todas as linhas têm. */
  public readonly rowHasDetail: InputSignal<((row: T) => boolean) | null> = input<
    ((row: T) => boolean) | null
  >(null);
  /** O nome acessível do botão de cada linha. Numa tabela de 40 linhas, 40 botões "expandir" são 40
   * botões iguais para o leitor de tela; sem este, vale a legenda. */
  public readonly detailLabel: InputSignal<((row: T) => string) | null> = input<
    ((row: T) => string) | null
  >(null);
  public readonly retry: OutputEmitterRef<void> = output<void>();

  private readonly cellDefs: Signal<readonly CellDefDirective[]> =
    contentChildren(CellDefDirective);
  protected readonly templates: Signal<Map<string, TemplateRef<CellContext<unknown>>>> = computed(
    (): Map<string, TemplateRef<CellContext<unknown>>> =>
      new Map(this.cellDefs().map((d: CellDefDirective) => [d.appCellDef(), d.template])),
  );

  private readonly tableId: string = `ui-table-${nextTableId++}`;
  /** Linhas abertas, pela chave do `trackBy`. Não é persistido: recarregar fecha tudo. A cada lista
   * nova, as chaves de linhas que saíram são esquecidas: sem isso, uma linha que reaparece numa
   * resposta futura abriria sozinha, por uma abertura feita muito antes. */
  private readonly openKeys: WritableSignal<ReadonlySet<unknown>> = linkedSignal<
    readonly unknown[],
    ReadonlySet<unknown>
  >({
    source: (): readonly unknown[] => this.sortedRows().map((row, i) => this.trackBy()(row, i)),
    computation: (
      keys: readonly unknown[],
      anterior?: { value: ReadonlySet<unknown> },
    ): ReadonlySet<unknown> => {
      const presentes = new Set<unknown>(keys);
      return new Set<unknown>([...(anterior?.value ?? [])].filter((k) => presentes.has(k)));
    },
  });

  protected readonly sortedRows: Signal<readonly T[]> = computed((): readonly T[] =>
    this.sortMode() === 'local'
      ? sortRows(this.rows(), this.columns(), this.sort(), this.lang())
      : this.rows(),
  );

  protected toggleSort(col: TableColumn<T>): void {
    this.sort.set(nextSort(this.sort(), col));
  }

  protected ariaSort(col: TableColumn<T>): 'ascending' | 'descending' | null {
    const atual = this.sort();
    if (!col.sortable || atual?.key !== col.key) return null;
    return atual.direction === 'asc' ? 'ascending' : 'descending';
  }

  protected sortIcon(col: TableColumn<T>): IconName {
    const atual = this.sort();
    if (atual?.key !== col.key) return 'arrow-up-down';
    return atual.direction === 'asc' ? 'arrow-up' : 'arrow-down';
  }

  protected hasDetail(row: T): boolean {
    return this.rowHasDetail()?.(row) ?? true;
  }

  protected isOpen(row: T, index: number): boolean {
    return this.hasDetail(row) && this.openKeys().has(this.trackBy()(row, index));
  }

  protected detailId(index: number): string {
    return `${this.tableId}-detail-${index}`;
  }

  protected toggleDetail(row: T, index: number): void {
    const chave: unknown = this.trackBy()(row, index);
    this.openKeys.update((atual: ReadonlySet<unknown>): ReadonlySet<unknown> => {
      const proximo = new Set<unknown>(atual);
      if (!proximo.delete(chave)) proximo.add(chave);
      return proximo;
    });
  }

  /** Os traços além do primeiro: o primeiro é a borda da própria célula (classe na linha), e
   * estes são desenhados ao lado dela, de dentro para fora. */
  protected extraMarks(row: T): readonly RowMark[] {
    return this.rowMarks()?.(row).slice(1) ?? [];
  }

  protected rowClass(row: T): string {
    const tone = this.rowTone()?.(row);
    const marks = this.rowMarks()?.(row) ?? [];
    const first = marks[0];
    return [
      tone ? `ui-table__row--tone-${tone}` : '',
      first ? `ui-table__row--mark-${first.mark}` : '',
      // Quantos traços a linha tem: é o que o recuo da primeira célula desconta.
      marks.length > 1 ? `ui-table__row--marks-${marks.length}` : '',
    ]
      .filter(Boolean)
      .join(' ');
  }

  protected cellText(col: TableColumn<T>, row: T): string {
    if (col.value) return col.value(row);
    const bruto = (row as Record<string, unknown>)[col.key];
    return bruto === null || bruto === undefined || bruto === '' ? '—' : String(bruto);
  }
}
