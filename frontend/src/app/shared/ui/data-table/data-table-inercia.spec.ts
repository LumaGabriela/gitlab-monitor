import { Component } from '@angular/core';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { CellDefDirective } from './cell-def.directive';
import { DataTableComponent, RowMark } from './data-table.component';
import { TableColumn } from './data-table.model';
import { provideTestTranslate } from '../../../../testing/translate';

interface Linha {
  readonly nome: string;
  readonly total: number;
}

const COLUNAS: readonly TableColumn<Linha>[] = [
  { key: 'nome', header: 'Nome', width: '60%' },
  { key: 'total', header: 'Total', align: 'end', width: '40%' },
];

/** O desenho que a tabela tinha antes de existir `rowDetail` (capturado do commit anterior à
 * capacidade), sem os comentários que o Angular deixa no lugar dos blocos de controle. */
const MARCACAO_ANTERIOR =
  '<caption class="ui-visually-hidden"> X </caption><colgroup><col style="width: 60%;"><col style="width: 40%;"></colgroup><thead><tr><th scope="col"> Nome </th><th scope="col" class="ui-table__cell--end"> Total </th></tr></thead><tbody><tr class="ui-table__row--mark-dashed ui-table__row--tone-danger"><td data-label="Nome"><span class="ui-table__match ui-visually-hidden">Falhou</span><strong>ana</strong></td><td class="ui-table__cell--end" data-label="Total"> 3 </td></tr><tr><td data-label="Nome"><strong>bia</strong></td><td class="ui-table__cell--end" data-label="Total"> 5 </td></tr></tbody><tfoot><tr><td data-label="Nome"><strong>soma</strong></td><td class="ui-table__cell--end" data-label="Total"> 8 </td></tr></tfoot>';

@Component({
  imports: [CellDefDirective, DataTableComponent],
  template: `
    <app-data-table
      caption="X"
      [columns]="colunas"
      [rows]="linhas"
      [footerRows]="rodape"
      [rowTone]="tom"
      [rowMarks]="traco"
      [rowMatch]="texto"
    >
      <ng-template appCellDef="nome" let-row
        ><strong>{{ row.nome }}</strong></ng-template
      >
    </app-data-table>
  `,
})
class SemDetalheComponent {
  public readonly colunas = COLUNAS;
  public readonly linhas: readonly Linha[] = [
    { nome: 'ana', total: 3 },
    { nome: 'bia', total: 5 },
  ];
  public readonly rodape: readonly Linha[] = [{ nome: 'soma', total: 8 }];
  public readonly tom = (row: Linha): string | null => (row.nome === 'ana' ? 'danger' : null);
  public readonly traco = (row: Linha): readonly RowMark[] =>
    row.nome === 'ana' ? [{ tone: 'warning', mark: 'dashed' }] : [];
  public readonly texto = (row: Linha): string | null => (row.nome === 'ana' ? 'Falhou' : null);
}

/** `rowHasDetail` e `detailLabel` sozinhos, com `rowDetail` nulo: o guarda tem de mandar. */
@Component({
  imports: [CellDefDirective, DataTableComponent],
  template: `
    <app-data-table
      caption="X"
      [columns]="colunas"
      [rows]="linhas"
      [footerRows]="rodape"
      [rowTone]="tom"
      [rowMarks]="traco"
      [rowMatch]="texto"
      [rowHasDetail]="temDetalhe"
      [detailLabel]="rotulo"
    >
      <ng-template appCellDef="nome" let-row
        ><strong>{{ row.nome }}</strong></ng-template
      >
    </app-data-table>
  `,
})
class SoComGuardasComponent extends SemDetalheComponent {
  public readonly temDetalhe = (): boolean => true;
  public readonly rotulo = (row: Linha): string => `Detalhes de ${row.nome}`;
}

const normalizar = (tabela: HTMLElement): string => tabela.innerHTML.replace(/<!--.*?-->/g, '');

describe('DataTableComponent sem rowDetail (inércia)', () => {
  const montar = async (tipo: typeof SemDetalheComponent): Promise<HTMLElement> => {
    await TestBed.configureTestingModule({
      imports: [tipo],
      providers: [provideTestTranslate()],
    }).compileComponents();
    const fixture: ComponentFixture<SemDetalheComponent> = TestBed.createComponent(tipo);
    fixture.detectChanges();
    return fixture.nativeElement.querySelector('table') as HTMLElement;
  };

  it('desenha exatamente o que desenhava antes da capacidade existir', async () => {
    expect(normalizar(await montar(SemDetalheComponent))).toBe(MARCACAO_ANTERIOR);
  });

  it('rowHasDetail e detailLabel sem rowDetail não mudam o desenho', async () => {
    expect(normalizar(await montar(SoComGuardasComponent))).toBe(MARCACAO_ANTERIOR);
  });
});
