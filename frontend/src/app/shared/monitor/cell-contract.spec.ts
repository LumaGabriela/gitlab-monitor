import {
  CellIconName,
  CellTone,
  DetailKind,
  DetailSectionModel,
  MrRowModel,
  RowDetailModel,
} from '../../core/models/api/panel-api.model';
import { BadgeTone } from '../ui/badge/badge.component';
import { IconName } from '../ui/icon/icon-registry';

/**
 * `core/` declara o vocabulário do backend sem depender do Design System
 * (§3), então nada impede que as duas listas sejam editadas em separado e
 * passem a discordar. Esta é a trava, e quem reprova é o `tsc`: as duas
 * funções abaixo só compilam enquanto TODO tom que o backend manda couber no
 * selo e TODO ícone couber no registro. Tirar um valor de `BadgeTone` sem
 * tirá-lo de `CellTone` quebra aqui, na compilação, e não na tela.
 */
const toneFitsBadge = (tone: CellTone): BadgeTone => tone;
const iconFitsRegistry = (icon: CellIconName): IconName => icon;

describe('contrato das células', () => {
  it('o tom e o ícone que o backend manda existem no Design System', () => {
    expect(toneFitsBadge('danger')).toBe('danger');
    expect(iconFitsRegistry('likes')).toBe('likes');
  });

  it('todo kind do backend tem desenho no painel', () => {
    // A trava é a anotação `Record<DetailKind, true>`, e quem reprova é o
    // `tsc`: um kind novo sem entrada aqui não compila. A asserção abaixo só
    // dá corpo ao teste — não a "simplifique" tirando a anotação.
    const desenhados: Record<DetailKind, true> = {
      'people-state': true,
      counts: true,
      facts: true,
    };
    expect(Object.keys(desenhados).sort()).toEqual(['counts', 'facts', 'people-state']);
  });

  it('o detalhe descreve o que o backend emite, uma chave opcional por seção', () => {
    const secao: DetailSectionModel = {
      key: 'review',
      label: 'Revisão',
      kind: 'people-state',
      band: 'people',
    };
    const detalhe: RowDetailModel = {
      review: { repository: 'g/p', assignees: ['ana'], reviewers: [{ username: 'bia', state: 'approved' }] },
      involvement: {
        likers: ['ana'],
        reactions: [{ name: 'tada', users: ['bia'] }],
        openers: [],
        responders: [],
      },
      conversation: { threads: 2, resolved: 1, comments: 3, openThreads: [{ username: 'ana', notes: 2, replies: [] }] },
      state: {
        pipelineStatus: null,
        pipelineUrl: null,
        mergeable: false,
        conflicts: null,
        draft: false,
        ageHours: 4,
        idleHours: 1,
      },
    };
    const vazio: RowDetailModel = {};
    const semDetalhe: Pick<MrRowModel, 'details'> = {};
    expect(secao.band).toBe('people');
    expect(Object.keys(detalhe)).toEqual(['review', 'involvement', 'conversation', 'state']);
    expect(vazio.state).toBeUndefined();
    expect(semDetalhe.details).toBeUndefined();
  });
});
