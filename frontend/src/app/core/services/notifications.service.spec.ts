import { TestBed } from '@angular/core/testing';
import { PanelEventModel } from '../models/api/panel-api.model';
import { NotificationsService } from './notifications.service';

function event(text: string, url = 'https://gitlab.example/1'): PanelEventModel {
  return {
    kind: 'likes',
    text,
    mr: '1:1',
    title: 'MR 1',
    author: 'ana.lima',
    url,
    likes: 2,
    mine: false,
    involved: false,
    draft: false,
  };
}

describe('NotificationsService.announce', () => {
  const created: {
    title: string;
    options: NotificationOptions;
    instance: { onclick: (() => void) | null; closed: boolean };
  }[] = [];

  beforeEach(() => {
    created.length = 0;
    class FakeNotification {
      public static readonly permission: NotificationPermission = 'granted';
      public onclick: (() => void) | null = null;
      public closed = false;
      public constructor(title: string, options: NotificationOptions) {
        created.push({ title, options, instance: this });
      }
      public close(): void {
        this.closed = true;
      }
    }
    vi.stubGlobal('Notification', FakeNotification);
  });

  afterEach(() => vi.unstubAllGlobals());

  it('mostra o texto de três linhas do evento: a primeira é o título, o resto o corpo', () => {
    const delivered = TestBed.inject(NotificationsService).announce(
      [event('!1 — MR 1\nLIKES 1 → 2\nhttps://gitlab.example/1')],
      'resumo',
    );

    expect(delivered).toBe(true);
    expect(created).toHaveLength(1);
    expect(created[0].title).toBe('!1 — MR 1');
    expect(created[0].options.body).toBe('LIKES 1 → 2\nhttps://gitlab.example/1');
  });

  it('clicar no aviso abre o MR e traz a janela para a frente', () => {
    const abrir = vi.fn();
    vi.stubGlobal('open', abrir);
    const focar = vi.spyOn(window, 'focus').mockImplementation(() => undefined);

    TestBed.inject(NotificationsService).announce(
      [event('!1 — MR 1\nLIKES 1 → 2\nhttps://gitlab.example/1')],
      'resumo',
    );
    created[0].instance.onclick?.();

    expect(abrir).toHaveBeenCalledWith('https://gitlab.example/1', '_blank', 'noopener');
    expect(focar).toHaveBeenCalled();
    // O balão sai da tela: o MR já está aberto.
    expect(created[0].instance.closed).toBe(true);
  });

  it('o resumo de vários eventos não abre MR nenhum', () => {
    // Acima de MAX_NOTIFICATIONS há um balão só, que não é de um MR
    // específico: o clique nele apenas traz a janela para a frente.
    const abrir = vi.fn();
    vi.stubGlobal('open', abrir);
    const focar = vi.spyOn(window, 'focus').mockImplementation(() => undefined);
    const eventos = Array.from({ length: 6 }, (_, i) => event(`!${i} — MR\nLIKES\nurl`));

    TestBed.inject(NotificationsService).announce(eventos, 'resumo');
    expect(created).toHaveLength(1);
    created[0].instance.onclick?.();

    expect(abrir).not.toHaveBeenCalled();
    expect(focar).toHaveBeenCalled();
  });

  it('evento sem URL utilizável não abre nada', () => {
    const abrir = vi.fn();
    vi.stubGlobal('open', abrir);
    vi.spyOn(window, 'focus').mockImplementation(() => undefined);
    const servico = TestBed.inject(NotificationsService);

    for (const url of ['', 'javascript:alert(1)', 'ftp://g/1', 'nao-e-url']) {
      created.length = 0;
      servico.announce([event('!1 — MR\nLIKES\nurl', url)], 'resumo');
      created[0].instance.onclick?.();
    }

    expect(abrir).not.toHaveBeenCalled();
  });
});
