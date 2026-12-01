import { Component } from '@angular/core';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { FormControl, ReactiveFormsModule } from '@angular/forms';
import { MultiSelectComponent } from './multi-select.component';
import { SelectOption } from '../select/select.model';
import { provideTestTranslate } from '../../../../testing/translate';

const OPTIONS: readonly SelectOption[] = [
  { value: 'ana.lima', label: 'ana.lima' },
  { value: 'bia.sa', label: 'bia.sa' },
];

@Component({
  imports: [ReactiveFormsModule, MultiSelectComponent],
  template: `<app-multi-select [options]="options" [formControl]="control" placeholder="Todos" />`,
})
class HostComponent {
  public options: readonly SelectOption[] = OPTIONS;
  public readonly control = new FormControl<readonly string[]>([], { nonNullable: true });
}

describe('MultiSelectComponent', () => {
  let fixture: ComponentFixture<HostComponent>;
  const host = (): HTMLElement => fixture.nativeElement;
  const trigger = (): HTMLButtonElement => host().querySelector('.ui-multi-select__trigger')!;
  const boxes = (): HTMLInputElement[] => [
    ...host().querySelectorAll<HTMLInputElement>(
      '.ui-multi-select__list input[type="checkbox"]',
    ),
  ];
  const acao = (nome: string): HTMLButtonElement =>
    [...host().querySelectorAll<HTMLButtonElement>('.ui-multi-select__footer button')].find(
      (botao) => botao.textContent?.trim() === nome,
    )!;
  const aplicar = (): void => {
    acao('Aplicar').click();
    fixture.detectChanges();
  };

  const openPanel = (): void => {
    trigger().click();
    fixture.detectChanges();
  };

  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [HostComponent],
      providers: [provideTestTranslate()],
    }).compileComponents();
    fixture = TestBed.createComponent(HostComponent);
    fixture.detectChanges();
  });

  it('sem nada marcado, o gatilho mostra o placeholder', () => {
    expect(trigger().textContent).toContain('Todos');
    expect(trigger().getAttribute('aria-expanded')).toBe('false');
  });

  it('o painel marca várias opções sem fechar entre uma e outra', () => {
    // É o ponto da escolha múltipla: fechar a cada clique obrigaria a
    // reabrir o painel para cada autor.
    openPanel();
    expect(boxes().length).toBe(2);

    boxes()[0].click();
    fixture.detectChanges();
    expect(boxes().length).toBe(2);

    boxes()[1].click();
    fixture.detectChanges();
    aplicar();

    expect(fixture.componentInstance.control.value).toEqual(['ana.lima', 'bia.sa']);
  });

  it('clicar de novo em uma marcada desmarca', () => {
    fixture.componentInstance.control.setValue(['ana.lima']);
    openPanel();

    expect(boxes()[0].checked).toBe(true);
    boxes()[0].click();
    fixture.detectChanges();
    aplicar();

    expect(fixture.componentInstance.control.value).toEqual([]);
  });

  it('o gatilho diz se o painel está aberto', () => {
    openPanel();
    expect(trigger().getAttribute('aria-expanded')).toBe('true');
    const panel = host().querySelector('.ui-multi-select__panel');
    expect(trigger().getAttribute('aria-controls')).toBe(panel?.id);
  });

  it('com um só marcado mostra o nome; com vários, a contagem', () => {
    fixture.componentInstance.control.setValue(['ana.lima']);
    fixture.detectChanges();
    expect(trigger().textContent).toContain('ana.lima');

    fixture.componentInstance.control.setValue(['ana.lima', 'bia.sa']);
    fixture.detectChanges();
    expect(trigger().textContent).toContain('2 selecionados');
  });

  // O rascunho é o que separa este componente do anterior: marcar não filtra
  // nada até a confirmação, e desistir não deixa rastro.
  describe('rascunho e confirmação', () => {
    it('marcar não muda o valor antes de Aplicar', () => {
      openPanel();
      boxes()[0].click();
      fixture.detectChanges();

      expect(fixture.componentInstance.control.value).toEqual([]);
      // E o painel continua aberto, com a marca à vista.
      expect(boxes()[0].checked).toBe(true);
    });

    it('fechar pelo gatilho descarta o rascunho', () => {
      openPanel();
      boxes()[0].click();
      fixture.detectChanges();

      trigger().click();
      fixture.detectChanges();
      openPanel();

      expect(boxes()[0].checked).toBe(false);
      expect(fixture.componentInstance.control.value).toEqual([]);
    });

    it('Limpar desmarca tudo, e só vale depois de Aplicar', () => {
      fixture.componentInstance.control.setValue(['ana.lima', 'bia.sa']);
      openPanel();

      acao('Limpar').click();
      fixture.detectChanges();
      expect(boxes().every((caixa) => !caixa.checked)).toBe(true);
      expect(fixture.componentInstance.control.value).toEqual(['ana.lima', 'bia.sa']);

      aplicar();
      expect(fixture.componentInstance.control.value).toEqual([]);
    });

    it('o rodapé conta o rascunho, não o aplicado', () => {
      openPanel();
      boxes()[0].click();
      fixture.detectChanges();

      expect(host().querySelector('.ui-multi-select__count')?.textContent).toContain(
        '1 selecionados',
      );
    });

    it('Aplicar fecha o painel', () => {
      openPanel();
      aplicar();

      expect(host().querySelector('.ui-multi-select__panel')).toBeNull();
    });
  });

  describe('marcar todas', () => {
    const todas = (): HTMLInputElement =>
      host().querySelector('.ui-multi-select__option--all input')!;

    it('marca as visíveis de uma vez e desmarca no segundo clique', () => {
      openPanel();

      todas().click();
      fixture.detectChanges();
      expect(boxes().every((caixa) => caixa.checked)).toBe(true);

      todas().click();
      fixture.detectChanges();
      expect(boxes().every((caixa) => !caixa.checked)).toBe(true);
    });

    it('com parte marcada fica indeterminada', () => {
      openPanel();
      boxes()[0].click();
      fixture.detectChanges();

      expect(todas().indeterminate).toBe(true);
      expect(todas().checked).toBe(false);
    });

    it('com a lista filtrada, marca só o que está à vista', () => {
      openPanel();
      const campo = host().querySelector<HTMLInputElement>('.ui-multi-select__search-input')!;
      campo.value = 'bia';
      campo.dispatchEvent(new Event('input'));
      fixture.detectChanges();

      todas().click();
      fixture.detectChanges();
      aplicar();

      expect(fixture.componentInstance.control.value).toEqual(['bia.sa']);
    });
  });

  describe('busca', () => {
    const search = (): HTMLInputElement | null =>
      host().querySelector('.ui-multi-select__search-input');
    const labels = (): (string | undefined)[] =>
      [...host().querySelectorAll('.ui-multi-select__list .ui-multi-select__option-label')].map(
        (item) => item.textContent?.trim(),
      );

    const type = (term: string): void => {
      const campo = search() as HTMLInputElement;
      campo.value = term;
      campo.dispatchEvent(new Event('input'));
      fixture.detectChanges();
    };

    it('o painel abre com o campo de busca', () => {
      openPanel();
      expect(search()).not.toBeNull();
    });

    it('digitar filtra as caixas, sem desmarcar o que está fora do termo', () => {
      fixture.componentInstance.control.setValue(['ana.lima']);
      openPanel();
      type('bia');

      expect(labels()).toEqual(['bia.sa']);

      type('');
      expect(labels()).toEqual(['ana.lima', 'bia.sa']);
      expect(boxes()[0].checked).toBe(true);
    });

    it('termo sem resultado diz que não achou', () => {
      openPanel();
      type('zzz');

      expect(boxes()).toEqual([]);
      expect(host().textContent).toContain('Nenhuma opção encontrada');
    });

    it('reabrir limpa o termo e traz a lista inteira', () => {
      openPanel();
      type('bia');
      expect(labels()).toEqual(['bia.sa']);

      trigger().click();
      fixture.detectChanges();
      openPanel();

      expect(search()?.value).toBe('');
      expect(labels()).toEqual(['ana.lima', 'bia.sa']);
    });
  });

  it('a descrição da opção aparece ao lado do rótulo', () => {
    fixture.componentInstance.options = [
      { value: 'a', label: 'Regra A', description: 'casa 3 MRs' },
    ];
    fixture.detectChanges();
    openPanel();

    expect(host().querySelector('.ui-multi-select__option-description')?.textContent).toContain(
      'casa 3 MRs',
    );
  });

  it('Esc fecha o painel e descarta o rascunho', () => {
    openPanel();
    boxes()[0].click();
    fixture.detectChanges();

    host()
      .querySelector('app-multi-select')
      ?.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    fixture.detectChanges();

    expect(boxes().length).toBe(0);
    expect(fixture.componentInstance.control.value).toEqual([]);
  });

  // Fechar é por clique fora (como no original), não por perda de foco: a
  // barra de rolagem da lista tira o foco sem ser "sair do componente", e o
  // painel fechava no meio da escolha, descartando o rascunho.
  describe('fechar o painel', () => {
    it('perder o foco não fecha, nem para um elemento de fora', () => {
      openPanel();
      boxes()[0].click();
      fixture.detectChanges();

      // Arrastar a barra de rolagem da lista tira o foco do campo de busca e
      // o entrega ao primeiro ancestral focável — medido no Chrome: `<main>`,
      // de fora do componente, e sem nenhum evento de clique. Fechar por
      // `focusout` descartava o rascunho no meio da escolha.
      const fora = document.createElement('main');
      fora.tabIndex = -1;
      document.body.appendChild(fora);
      host()
        .querySelector('app-multi-select')!
        .dispatchEvent(new FocusEvent('focusout', { bubbles: true, relatedTarget: fora }));
      fixture.detectChanges();

      expect(host().querySelector('.ui-multi-select__panel')).not.toBeNull();
      expect(boxes()[0].checked).toBe(true);
      fora.remove();
    });

    it('clicar fora fecha e descarta o rascunho', () => {
      openPanel();
      boxes()[0].click();
      fixture.detectChanges();

      document.body.dispatchEvent(new MouseEvent('click', { bubbles: true }));
      fixture.detectChanges();

      expect(host().querySelector('.ui-multi-select__panel')).toBeNull();
      expect(fixture.componentInstance.control.value).toEqual([]);
    });

    it('clicar dentro do painel não fecha', () => {
      openPanel();

      host()
        .querySelector('.ui-multi-select__list')!
        .dispatchEvent(new MouseEvent('click', { bubbles: true }));
      fixture.detectChanges();

      expect(host().querySelector('.ui-multi-select__panel')).not.toBeNull();
    });

    it('quem fecha pelo teclado é o Esc', () => {
      // Sem `focusout`, sair com Tab deixa o painel aberto — é o que o
      // original faz. O Esc, o Aplicar e o clique fora continuam fechando.
      openPanel();
      host()
        .querySelector('app-multi-select')!
        .dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
      fixture.detectChanges();

      expect(host().querySelector('.ui-multi-select__panel')).toBeNull();
    });
  });
});
