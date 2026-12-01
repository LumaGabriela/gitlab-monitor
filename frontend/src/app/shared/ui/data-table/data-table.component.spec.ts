import { Component, WritableSignal, signal } from '@angular/core';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { By } from '@angular/platform-browser';
import { CellDefDirective } from './cell-def.directive';
import { DataTableComponent, RowMark } from './data-table.component';
import { TableColumn } from './data-table.model';
import { provideTestTranslate } from '../../../../testing/translate';

interface Linha {
  readonly nome: string;
  readonly total: number;
  readonly vazio?: string;
}

const COLUNAS: readonly TableColumn<Linha>[] = [
  { key: 'nome', header: 'Nome', width: '60%' },
  { key: 'total', header: 'Total', align: 'end', width: '20%' },
  { key: 'vazio', header: 'Vazio', width: '20%' },
];

@Component({
  imports: [CellDefDirective, DataTableComponent],
  template: `
    <app-data-table
      caption="Merge requests abertos"
      [columns]="colunas"
      [rows]="linhas()"
      [loading]="loading()"
      [error]="error()"
      emptyMessage="Nada por aqui."
      [rowTone]="rowTone()"
      [rowMarks]="rowMarks()"
      [rowMatch]="rowMatch()"
      [footerRows]="rodape()"
      [rowHasDetail]="rowHasDetail()"
      [detailLabel]="detailLabel()"
      [rowDetail]="usaDetalhe() ? detalhe : null"
      [trackBy]="chave"
    >
      <ng-template appCellDef="nome" let-row>
        <strong>{{ row.nome }}</strong>
      </ng-template>
    </app-data-table>
    <ng-template #detalhe let-row>
      <p class="conteudo-detalhe">Detalhe de {{ row.nome }}</p>
    </ng-template>
  `,
})
class HostComponent {
  public readonly rodape: WritableSignal<readonly Linha[]> = signal<readonly Linha[]>([]);
  public readonly usaDetalhe: WritableSignal<boolean> = signal(false);
  public readonly rowHasDetail: WritableSignal<((row: Linha) => boolean) | null> = signal<
    ((row: Linha) => boolean) | null
  >(null);
  public readonly detailLabel: WritableSignal<((row: Linha) => string) | null> = signal<
    ((row: Linha) => string) | null
  >(null);
  public readonly chave = (row: Linha): string => row.nome;
  public readonly colunas = COLUNAS;
  public readonly linhas: WritableSignal<readonly Linha[]> = signal<readonly Linha[]>([
    { nome: 'ana.lima', total: 3 },
  ]);
  public readonly loading: WritableSignal<boolean> = signal(false);
  public readonly error: WritableSignal<string | null> = signal<string | null>(null);
  public readonly rowTone: WritableSignal<((row: Linha) => string | null) | null> = signal<
    ((row: Linha) => string | null) | null
  >(null);
  public readonly rowMarks: WritableSignal<((row: Linha) => readonly RowMark[]) | null> = signal<
    ((row: Linha) => readonly RowMark[]) | null
  >(null);
  public readonly rowMatch: WritableSignal<((row: Linha) => string | null) | null> = signal<
    ((row: Linha) => string | null) | null
  >(null);
}

describe('DataTableComponent', () => {
  let fixture: ComponentFixture<HostComponent>;
  const host = (): HTMLElement => fixture.nativeElement;

  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [HostComponent],
      providers: [provideTestTranslate()],
    }).compileComponents();
    fixture = TestBed.createComponent(HostComponent);
    fixture.detectChanges();
  });

  it('a área rolável é uma região nomeada pela legenda e alcançável pelo teclado', () => {
    const wrapper = host().querySelector('.ui-table-wrapper');
    expect(wrapper?.getAttribute('role')).toBe('region');
    expect(wrapper?.getAttribute('tabindex')).toBe('0');
    expect(wrapper?.getAttribute('aria-label')).toBe('Merge requests abertos');
  });

  it('a legenda some da tela mas fica para o leitor de tela', () => {
    expect(host().querySelector('caption')?.classList).toContain('ui-visually-hidden');
  });

  it('cada coluna vira um cabeçalho com escopo e a largura pedida', () => {
    const headers = [...host().querySelectorAll('th')];
    expect(headers.map((th) => th.textContent?.trim())).toEqual(['Nome', 'Total', 'Vazio']);
    expect(headers.every((th) => th.scope === 'col')).toBe(true);
    expect(host().querySelector('col')?.getAttribute('style')).toContain('60%');
  });

  it('a coluna com template próprio usa o template; as outras, o valor da linha', () => {
    expect(host().querySelector('td strong')?.textContent).toBe('ana.lima');
    expect(host().querySelectorAll('td')[1].textContent?.trim()).toBe('3');
  });

  it('célula sem valor mostra travessão, não um espaço em branco', () => {
    expect(host().querySelectorAll('td')[2].textContent?.trim()).toBe('—');
  });

  it('aplica a classe do traço ao lado da classe do tom', () => {
    fixture.componentInstance.rowTone.set(() => 'info');
    fixture.componentInstance.rowMarks.set(() => [{ tone: 'info', mark: 'dotted' }]);
    fixture.detectChanges();

    const linha = host().querySelector('tbody tr') as HTMLElement;
    expect(linha.classList).toContain('ui-table__row--tone-info');
    expect(linha.classList).toContain('ui-table__row--mark-dotted');
  });

  // O fundo continua do primeiro casamento; os demais só ganham traço, e só até o teto.
  it('desenha um traço por regra casada além da primeira, na ordem recebida', () => {
    fixture.componentInstance.rowTone.set(() => 'danger');
    fixture.componentInstance.rowMarks.set(() => [
      { tone: 'danger', mark: 'solid' },
      { tone: 'warning', mark: 'dashed' },
      { tone: 'info', mark: 'dotted' },
    ]);
    fixture.detectChanges();

    const linha = host().querySelector('tbody tr') as HTMLElement;
    // O primeiro é a borda da própria célula; os outros dois são traços desenhados.
    expect(linha.classList).toContain('ui-table__row--mark-solid');
    expect(linha.classList).toContain('ui-table__row--marks-3');

    const tracos = [...host().querySelectorAll('tbody .ui-table__mark')];
    expect(tracos).toHaveLength(2);
    expect([...tracos[0]!.classList]).toContain('ui-table__mark--tone-warning');
    expect([...tracos[0]!.classList]).toContain('ui-table__mark--mark-dashed');
    expect([...tracos[1]!.classList]).toContain('ui-table__mark--tone-info');
    // A pilha inteira é decorativa: quem não vê cor lê o texto escondido de `rowMatch`.
    expect(host().querySelector('.ui-table__marks')?.getAttribute('aria-hidden')).toBe('true');
  });

  it('com um casamento só não desenha traço extra nenhum', () => {
    fixture.componentInstance.rowMarks.set(() => [{ tone: 'danger', mark: 'solid' }]);
    fixture.detectChanges();

    const linha = host().querySelector('tbody tr') as HTMLElement;
    expect([...linha.classList].some((nome) => nome.includes('--marks-'))).toBe(false);
    expect(host().querySelectorAll('.ui-table__mark')).toHaveLength(0);
  });

  it('não aplica classe de traço quando rowMarks não é informado', () => {
    fixture.componentInstance.rowTone.set(() => 'info');
    fixture.detectChanges();

    const linha = host().querySelector('tbody tr') as HTMLElement;
    expect(linha.classList).toContain('ui-table__row--tone-info');
    expect([...linha.classList].some((nome) => nome.includes('--mark-'))).toBe(false);
  });

  it('a linha destacada leva o texto do destaque, sem ícone', () => {
    fixture.componentInstance.rowTone.set(() => 'info');
    fixture.componentInstance.rowMatch.set(() => 'Pipeline falhou');
    fixture.detectChanges();

    expect(fixture.debugElement.query(By.css('tbody tr app-icon'))).toBeNull();
    const textos = [...host().querySelectorAll('tbody tr .ui-table__match')].map((span) =>
      span.textContent?.trim(),
    );
    expect(textos).toEqual(['Pipeline falhou']);
  });

  it('sem rowMatch a célula não ganha span nenhum, mesmo com tom', () => {
    fixture.componentInstance.rowTone.set(() => 'info');
    fixture.detectChanges();

    expect(host().querySelector('tbody tr .ui-table__match')).toBeNull();
  });

  it('sem linhas, o motivo ocupa a largura inteira', () => {
    fixture.componentInstance.linhas.set([]);
    fixture.detectChanges();

    const vazio = host().querySelector('.ui-table__empty');
    expect(vazio?.textContent).toContain('Nada por aqui.');
    expect(vazio?.getAttribute('colspan')).toBe('3');
  });

  it('carregando, anuncia ocupado e mostra esqueleto no lugar das linhas', () => {
    fixture.componentInstance.loading.set(true);
    fixture.detectChanges();

    expect(host().querySelector('table')?.getAttribute('aria-busy')).toBe('true');
    expect(host().querySelector('app-skeleton')?.getAttribute('aria-hidden')).toBe('true');
    expect(host().querySelector('td strong')).toBeNull();
  });

  it('com erro, diz o que falhou em vez de parecer vazia', () => {
    // Erro não vira "sem dados": a tela estaria quebrada, não vazia.
    fixture.componentInstance.error.set('O monitor não respondeu.');
    fixture.detectChanges();

    expect(host().querySelector('table')).toBeNull();
    const erro = host().querySelector('.ui-error-state');
    expect(erro?.getAttribute('role')).toBe('alert');
    expect(erro?.textContent).toContain('O monitor não respondeu.');
    expect(erro?.textContent).toContain('Tentar de novo');
  });

  describe('linha expansível', () => {
    const habilitar = (): void => {
      const c = fixture.componentInstance;
      c.linhas.set([
        { nome: 'ana.lima', total: 3 },
        { nome: 'bia.souza', total: 5 },
        { nome: 'caio.reis', total: 1 },
      ]);
      c.detailLabel.set((row) => `Detalhes de ${row.nome}`);
      c.usaDetalhe.set(true);
      fixture.detectChanges();
    };
    const botoes = (): HTMLButtonElement[] => [
      ...host().querySelectorAll<HTMLButtonElement>('tbody .ui-table__disclosure'),
    ];

    it('sem rowDetail, a tabela desenha como antes: sem botão nem linha de detalhe', () => {
      expect(botoes()).toHaveLength(0);
      expect(host().querySelector('.ui-table__detail')).toBeNull();
      expect(host().querySelectorAll('tbody tr')).toHaveLength(1);
    });

    it('linha sem detalhe não desenha o botão', () => {
      habilitar();
      fixture.componentInstance.rowHasDetail.set((row) => row.nome !== 'bia.souza');
      fixture.detectChanges();

      const linhas = [...host().querySelectorAll('tbody tr')];
      expect(linhas).toHaveLength(3);
      expect(linhas[0].querySelector('.ui-table__disclosure')).not.toBeNull();
      expect(linhas[1].querySelector('.ui-table__disclosure')).toBeNull();
      expect(linhas[2].querySelector('.ui-table__disclosure')).not.toBeNull();
    });

    it('o botão alterna aria-expanded e a linha de detalhe', () => {
      habilitar();
      const [primeiro] = botoes();
      expect(primeiro.getAttribute('aria-expanded')).toBe('false');
      expect(host().querySelector('.ui-table__detail')).toBeNull();

      primeiro.click();
      fixture.detectChanges();
      expect(botoes()[0].getAttribute('aria-expanded')).toBe('true');
      expect(host().querySelector('.ui-table__detail .conteudo-detalhe')?.textContent).toContain(
        'Detalhe de ana.lima',
      );

      botoes()[0].click();
      fixture.detectChanges();
      expect(botoes()[0].getAttribute('aria-expanded')).toBe('false');
      expect(host().querySelector('.ui-table__detail')).toBeNull();
    });

    it('a linha de detalhe cobre todas as colunas visíveis', () => {
      habilitar();
      botoes()[0].click();
      fixture.detectChanges();

      const celula = host().querySelector('.ui-table__detail td');
      expect(celula?.getAttribute('colspan')).toBe('3');
    });

    it('o botão leva aria-controls para o id da linha de detalhe', () => {
      habilitar();
      botoes()[1].click();
      fixture.detectChanges();

      const id = botoes()[1].getAttribute('aria-controls');
      expect(id).toBeTruthy();
      const detalhe = host().querySelector('.ui-table__detail');
      expect(detalhe?.id).toBe(id);
    });

    it('o nome acessível vem de detailLabel, um por linha', () => {
      habilitar();
      expect(botoes().map((b) => b.getAttribute('aria-label'))).toEqual([
        'Detalhes de ana.lima',
        'Detalhes de bia.souza',
        'Detalhes de caio.reis',
      ]);
    });

    it('várias linhas ficam abertas ao mesmo tempo', () => {
      habilitar();
      botoes()[0].click();
      fixture.detectChanges();
      botoes()[2].click();
      fixture.detectChanges();

      expect(host().querySelectorAll('.ui-table__detail')).toHaveLength(2);
      expect(botoes().map((b) => b.getAttribute('aria-expanded'))).toEqual([
        'true',
        'false',
        'true',
      ]);
    });

    it('linha que sumiu da lista não volta aberta quando reaparece', () => {
      habilitar();
      botoes()[0].click();
      fixture.detectChanges();
      expect(host().querySelectorAll('.ui-table__detail')).toHaveLength(1);

      // A lista é refeita a cada resposta: o MR sai e depois volta.
      const todas = fixture.componentInstance.linhas();
      fixture.componentInstance.linhas.set(todas.slice(1));
      fixture.detectChanges();
      fixture.componentInstance.linhas.set(todas);
      fixture.detectChanges();

      expect(host().querySelectorAll('.ui-table__detail')).toHaveLength(0);
    });

    it('linha que continua na lista continua aberta quando a lista é refeita', () => {
      habilitar();
      botoes()[1].click();
      fixture.detectChanges();

      fixture.componentInstance.linhas.set([...fixture.componentInstance.linhas()].reverse());
      fixture.detectChanges();

      expect(host().querySelectorAll('.ui-table__detail')).toHaveLength(1);
    });

    it('o rodapé não ganha botão de disclosure, mesmo com rowDetail ligado', () => {
      habilitar();
      fixture.componentInstance.rodape.set([{ nome: 'soma', total: 9 }]);
      fixture.detectChanges();

      expect(host().querySelectorAll('tfoot tr')).toHaveLength(1);
      expect(host().querySelector('tfoot .ui-table__disclosure')).toBeNull();
      expect(host().querySelectorAll('tbody .ui-table__disclosure')).toHaveLength(3);
    });

    it('a linha de detalhe herda tom e traço da linha', () => {
      habilitar();
      fixture.componentInstance.rowTone.set(() => 'danger');
      fixture.componentInstance.rowMarks.set(() => [{ tone: 'danger', mark: 'dashed' }]);
      fixture.detectChanges();
      botoes()[0].click();
      fixture.detectChanges();

      const detalhe = host().querySelector('.ui-table__detail') as HTMLElement;
      expect(detalhe.classList).toContain('ui-table__row--tone-danger');
      expect(detalhe.classList).toContain('ui-table__row--mark-dashed');
    });

    it('a abertura acompanha a linha pelo trackBy, mesmo reordenada', () => {
      habilitar();
      botoes()[0].click();
      fixture.detectChanges();

      fixture.componentInstance.linhas.update((l) => [...l].reverse());
      fixture.detectChanges();

      const abertas = [...host().querySelectorAll('tbody tr')]
        .filter((tr) => tr.querySelector('.ui-table__disclosure[aria-expanded="true"]'))
        .map((tr) => tr.querySelector('strong')?.textContent);
      expect(abertas).toEqual(['ana.lima']);
    });
  });
});
