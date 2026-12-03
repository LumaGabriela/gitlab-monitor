import { ComponentFixture, TestBed } from '@angular/core/testing';
import { DetailSectionModel, RowDetailModel } from '../../../core/models/api/panel-api.model';
import { provideTestTranslate } from '../../../../testing/translate';
import { MrDetailComponent } from './mr-detail.component';

const SECTIONS: readonly DetailSectionModel[] = [
  { key: 'review', label: 'Dados', kind: 'people-state', band: 'people' },
  { key: 'involvement', label: 'Envolvimento', kind: 'people-state', band: 'people' },
  { key: 'conversation', label: 'Conversa', kind: 'counts', band: 'work' },
  { key: 'state', label: 'Estado', kind: 'facts', band: 'work' },
];

const STATE = {
  pipelineStatus: 'failed',
  pipelineUrl: 'https://gitlab.example/pipelines/199',
  mergeable: false,
  conflicts: true,
  draft: false,
  ageHours: 72,
  idleHours: 5,
};

const DETAIL: RowDetailModel = {
  review: {
    repository: 'grupo/poc-sdd-backend',
    assignees: ['ana.lima'],
    reviewers: [
      { username: 'bruno.reis', state: 'requested_changes' },
      { username: 'carla.dias', state: 'approved' },
    ],
  },
  involvement: {
    likers: ['ana.lima', 'bruno.reis'],
    reactions: [{ name: 'party-parrot', users: ['carla.dias', 'davi.souza'] }],
    openers: ['bruno.reis'],
    responders: ['ana.lima'],
  },
  conversation: {
    threads: 7,
    resolved: 4,
    comments: 12,
    openThreads: [{ username: 'bruno.reis', notes: 3, replies: ['carla.dias'] }],
  },
  state: STATE,
};

describe('MrDetailComponent', () => {
  let fixture: ComponentFixture<MrDetailComponent>;
  const host = (): HTMLElement => fixture.nativeElement;

  const render = (detail: RowDetailModel | null = DETAIL): void => {
    fixture.componentRef.setInput('sections', SECTIONS);
    fixture.componentRef.setInput('detail', detail);
    fixture.detectChanges();
  };

  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [MrDetailComponent],
      providers: [provideTestTranslate()],
    }).compileComponents();
    fixture = TestBed.createComponent(MrDetailComponent);
  });

  it('desenha as duas faixas, gente em cima e trabalho embaixo', () => {
    render();
    const bands = Array.from(host().querySelectorAll<HTMLElement>('.ui-mr-detail__band'));
    expect(bands.map((band) => band.dataset['band'])).toEqual(['people', 'work']);
    expect(bands[0].querySelectorAll('.ui-mr-detail__section').length).toBe(2);
    expect(bands[1].querySelectorAll('.ui-mr-detail__section').length).toBe(2);
  });

  it('não desenha seção que o backend não mandou, nem a faixa que ficou vazia', () => {
    render({ state: STATE });
    expect(host().querySelectorAll('.ui-mr-detail__section').length).toBe(1);
    expect(host().querySelectorAll('.ui-mr-detail__band').length).toBe(1);
    expect(host().querySelector('[data-band="people"]')).toBeNull();
  });

  it('não desenha nada sem detalhe', () => {
    render(null);
    expect(host().querySelector('.ui-mr-detail__section')).toBeNull();
  });

  it('mostra o estado de cada revisor, um por linha', () => {
    render();
    const rows = Array.from(host().querySelectorAll('.ui-mr-detail__reviewer'));
    expect(rows.length).toBe(2);
    expect(rows[0].textContent).toContain('bruno.reis');
    expect(rows[0].textContent).toContain('Mudanças pedidas');
    expect(rows[1].textContent).toContain('carla.dias');
    expect(rows[1].textContent).toContain('Aprovado');
  });

  it('estado de revisão desconhecido aparece pelo valor cru, nunca pela chave', () => {
    render({
      review: { repository: 'g/p', assignees: [], reviewers: [{ username: 'eva', state: 'novo_estado' }] },
    });
    expect(host().textContent).toContain('Novo_estado');
    expect(host().textContent).not.toContain('detail.');
  });

  it('reação sem entrada no catálogo aparece pelo nome cru, não pela chave', () => {
    render();
    const text = host().textContent ?? '';
    expect(text).toContain('party-parrot 2');
    expect(text).not.toContain('detail.reaction.party-parrot');
    expect(text).toContain('carla.dias');
  });

  it('o nome da reação, mesmo longo, vai no elemento que recebe a classe de quebra', () => {
    render({
      involvement: {
        likers: [],
        reactions: [{ name: 'uma-reacao-com-um-nome-absurdamente-longo', users: ['x'] }],
        openers: [],
        responders: [],
      },
    });
    const name = host().querySelector('.ui-mr-detail__reaction-name');
    expect(name).not.toBeNull();
    expect(name?.textContent).toContain('uma-reacao-com-um-nome-absurdamente-longo 1');
  });

  it('o tom dos selos é o mesmo que o Python dá na tabela', () => {
    render({
      review: {
        repository: 'g/p',
        assignees: [],
        reviewers: [
          { username: 'a', state: 'unreviewed' },
          { username: 'b', state: 'reviewed' },
        ],
      },
      state: { ...STATE, pipelineStatus: 'pending' },
    });
    const tags = Array.from(host().querySelectorAll('app-badge'));
    expect(tags[0].classList).toContain('ui-tag--warning');
    expect(tags[1].classList).toContain('ui-tag--success');
    expect(tags[2].classList).toContain('ui-tag--warning');
  });

  it('as threads aparecem resolvidas de total e com quem as abriu', () => {
    render();
    const text = host().textContent ?? '';
    expect(text).toContain('4 de 7');
    expect(text).toContain('12');
    expect(text).toContain('bruno.reis');
    expect(text).toContain('3 notas');
  });

  it('duas threads abertas pela mesma pessoa aparecem as duas', () => {
    // open_threads é uma entrada por thread: num MR revisado por uma pessoa só,
    // o mesmo username se repete, e a chave de track não pode ser ele.
    render({
      ...DETAIL,
      conversation: {
        ...DETAIL.conversation!,
        openThreads: [
          { username: 'bruno.reis', notes: 3, replies: ['carla.dias'] },
          { username: 'bruno.reis', notes: 1, replies: [] },
        ],
      },
    });
    const rows = Array.from(
      host().querySelectorAll(
        '[data-section="conversation"] .ui-mr-detail__thread > .ui-mr-detail__row',
      ),
    ).map((row) => row.textContent ?? '');
    expect(rows.length).toBe(2);
    expect(rows[0]).toContain('3 notas');
    expect(rows[1]).toContain('1 nota');
  });

  it('o estado técnico traz pipeline com link, mergeável, conflito e tempos', () => {
    render();
    const link = host().querySelector<HTMLAnchorElement>(
      'a[href="https://gitlab.example/pipelines/199"]',
    );
    expect(link).not.toBeNull();
    const text = host().textContent ?? '';
    expect(text).toContain('Falhou');
    expect(text).toContain('bloqueado');
    expect(text).toContain('conflito');
    expect(text).toContain('3 d');
    expect(text).toContain('5 h');
  });

  it('sem pipeline não há link nem selo de pipeline', () => {
    render({ state: { ...STATE, pipelineStatus: null, pipelineUrl: null } });
    expect(host().querySelector('a')).toBeNull();
    expect(host().textContent).toContain('Sem pipeline');
  });

  it('não vaza chave de tradução crua em nenhuma seção', () => {
    render();
    expect(host().textContent).not.toMatch(/\bdetail\.[a-z-]+/);
  });

  it('não usa emoji em nenhum texto', () => {
    render();
    const emoji = /\p{Extended_Pictographic}/u;
    expect(emoji.test(host().textContent ?? '')).toBe(false);
  });

  describe('a seção Dados', () => {
    const grupos = (): string[] =>
      [...host().querySelectorAll('[data-section="review"] .ui-mr-detail__label')].map(
        (item) => item.textContent?.trim() ?? '',
      );

    it('abre pelo repositório, antes dos revisores', () => {
      render();

      expect(grupos()[0]).toBe('Repositório');
      expect(grupos()).toContain('Revisores');
      expect(host().querySelector('[data-section="review"]')!.textContent).toContain(
        'grupo/poc-sdd-backend',
      );
    });

    it('sem ninguém no MR, a seção fica só com o repositório', () => {
      // O backend não poda mais esta seção: o repositório é dela e existe
      // sempre, com ou sem responsável e revisor.
      render({ review: { repository: 'grupo/poc-sdd-frontend', assignees: [], reviewers: [] } });

      expect(grupos()).toEqual(['Repositório']);
      expect(host().querySelector('[data-section="review"]')!.textContent).toContain(
        'grupo/poc-sdd-frontend',
      );
    });
  });

  describe('a árvore de threads abertas', () => {
    const arvore = (): HTMLElement => host().querySelector('.ui-mr-detail__tree')!;

    it('cada thread é um galho com quem respondeu', () => {
      render();

      const thread = arvore().querySelector('.ui-mr-detail__thread')!;
      expect(thread.querySelector('.ui-mr-detail__name')!.textContent).toContain('bruno.reis');
      expect(thread.querySelector('.ui-mr-detail__branch')!.textContent).toContain('carla.dias');
    });

    it('thread sem resposta diz que está sem resposta, em vez de um galho vazio', () => {
      // Dois canais, como no marcador de linha: o desenho do galho vazio não
      // pode ser a única informação, senão some no leitor de tela.
      render({
        conversation: {
          threads: 1,
          resolved: 0,
          comments: 0,
          openThreads: [{ username: 'bruno.reis', notes: 2, replies: [] }],
        },
      });

      expect(arvore().textContent).toContain('Sem resposta');
      expect(arvore().querySelectorAll('.ui-mr-detail__branch-item').length).toBe(0);
    });
  });
});
