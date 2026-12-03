import {
  ChangeDetectionStrategy,
  Component,
  InputSignal,
  Signal,
  computed,
  input,
} from '@angular/core';
import { TranslatePipe } from '@ngx-translate/core';
import {
  DetailBand,
  DetailSectionModel,
  RowDetailModel,
} from '../../../core/models/api/panel-api.model';
import { BadgeComponent, BadgeTone } from '../../ui/badge/badge.component';
import { ExternalLinkComponent } from '../../ui/external-link/external-link.component';
import { IconComponent } from '../../ui/icon/icon.component';
import { StackedListComponent } from '../../ui/stacked-list/stacked-list.component';

/** Uma seção que o backend descreveu e que tem conteúdo na linha. Cada
 * propriedade de conteúdo existe só na seção da chave dela. */
interface DetailEntry {
  readonly section: DetailSectionModel;
  readonly review?: RowDetailModel['review'];
  readonly involvement?: RowDetailModel['involvement'];
  readonly conversation?: RowDetailModel['conversation'];
  readonly state?: RowDetailModel['state'];
}

interface DetailBandView {
  readonly band: DetailBand;
  readonly entries: readonly DetailEntry[];
}

interface Duration {
  readonly key: string;
  readonly count: number;
}

const BAND_ORDER: readonly DetailBand[] = ['people', 'work'];

// CÓPIA de `REVIEW_TONES` e `PIPELINE_TONES` de monitor_report.py: o backend é
// o dono do tom, e a tabela e o painel precisam dar a mesma cor ao mesmo
// estado. Mudou lá, mude aqui — quem reprova a cópia atrasada é o gate
// `frontend/scripts/check-backend-constants.test.mjs`, entrada por entrada.
// Estado fora do mapa fica neutro, como no Python.
// (Melhor seria o backend mandar o `tone` no payload; fica para outro contrato.)
const REVIEW_TONES: Readonly<Record<string, BadgeTone>> = {
  unreviewed: 'warning',
  requested_changes: 'danger',
  approved: 'success',
  reviewed: 'success',
};

const PIPELINE_TONES: Readonly<Record<string, BadgeTone>> = {
  success: 'success',
  failed: 'danger',
  running: 'info',
  created: 'warning',
  preparing: 'warning',
  pending: 'warning',
  waiting_for_resource: 'warning',
};

/**
 * Painel de detalhe de uma linha de MR: responde quem está travando, o que
 * falta resolver, quem se envolveu e qual o estado técnico. Burro: só
 * `input()`, quem guarda se está aberto é a tela. Seção que o backend podou
 * (sem conteúdo) não ocupa espaço, e a faixa que ficou sem seção some.
 *
 * Nome de reação, de revisor e estado de revisão vêm do GitLab e o conjunto
 * deles é aberto: entram como valor interpolado, e o que o catálogo não
 * conhece aparece cru em vez de virar chave de tradução.
 */
@Component({
  selector: 'app-mr-detail',
  imports: [
    BadgeComponent,
    ExternalLinkComponent,
    IconComponent,
    StackedListComponent,
    TranslatePipe,
  ],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { class: 'ui-mr-detail' },
  template: `
    @for (band of bands(); track band.band) {
      <div class="ui-mr-detail__band" [attr.data-band]="band.band">
        @for (entry of band.entries; track entry.section.key) {
          @let titleKey = 'detail.section-' + entry.section.key;
          @let title = titleKey | translate;
          <section class="ui-mr-detail__section" [attr.data-section]="entry.section.key">
            <!-- h2: o painel mora na tela do painel, abaixo do único h1; um h4 pularia dois níveis. -->
            <h2 class="ui-mr-detail__title">
              {{ title === titleKey ? entry.section.label : title }}
            </h2>
            @switch (entry.section.kind) {
              @case ('people-state') {
                @if (entry.review; as review) {
                  <div class="ui-mr-detail__group">
                    <span class="ui-mr-detail__label">{{ 'detail.repository' | translate }}</span>
                    <span class="ui-mr-detail__value">{{ review.repository }}</span>
                  </div>
                  @if (review.assignees.length) {
                    <div class="ui-mr-detail__group">
                      <span class="ui-mr-detail__label">{{ 'detail.assignees' | translate }}</span>
                      <app-stacked-list [items]="review.assignees" variant="value" />
                    </div>
                  }
                  @if (review.reviewers.length) {
                    <div class="ui-mr-detail__group">
                      <span class="ui-mr-detail__label">{{ 'detail.reviewers' | translate }}</span>
                      <ul class="ui-mr-detail__list">
                        @for (reviewer of review.reviewers; track reviewer.username) {
                          @let stateKey = reviewStateKey(reviewer.state);
                          @let stateText = stateKey | translate;
                          <li class="ui-mr-detail__row ui-mr-detail__reviewer">
                            <span class="ui-mr-detail__name">{{ reviewer.username }}</span>
                            <app-badge
                              [text]="stateText === stateKey ? reviewer.state : stateText"
                              [tone]="reviewTone(reviewer.state)"
                            />
                          </li>
                        }
                      </ul>
                    </div>
                  }
                }
                @if (entry.involvement; as involvement) {
                  @if (involvement.likers.length) {
                    <div class="ui-mr-detail__group">
                      <span class="ui-mr-detail__label">
                        <app-icon name="likes" size="sm" />
                        {{ 'detail.likers' | translate }}
                      </span>
                      <app-stacked-list [items]="involvement.likers" variant="value" />
                    </div>
                  }
                  @for (reaction of involvement.reactions; track reaction.name) {
                    <div class="ui-mr-detail__group">
                      <span class="ui-mr-detail__label ui-mr-detail__reaction-name">{{
                        'detail.reaction'
                          | translate: { name: reaction.name, count: reaction.users.length }
                      }}</span>
                      <app-stacked-list [items]="reaction.users" variant="value" />
                    </div>
                  }
                  @if (involvement.openers.length) {
                    <div class="ui-mr-detail__group">
                      <span class="ui-mr-detail__label">{{ 'detail.openers' | translate }}</span>
                      <app-stacked-list [items]="involvement.openers" variant="value" />
                    </div>
                  }
                  @if (involvement.responders.length) {
                    <div class="ui-mr-detail__group">
                      <span class="ui-mr-detail__label">{{ 'detail.responders' | translate }}</span>
                      <app-stacked-list [items]="involvement.responders" variant="value" />
                    </div>
                  }
                }
              }
              @case ('counts') {
                @if (entry.conversation; as conversation) {
                  <dl class="ui-mr-detail__facts">
                    <div class="ui-mr-detail__fact">
                      <dt class="ui-mr-detail__label">
                        <app-icon name="threads" size="sm" />
                        {{ 'detail.threads' | translate }}
                      </dt>
                      <dd class="ui-mr-detail__value">
                        {{
                          'detail.threads-progress'
                            | translate
                              : { resolved: conversation.resolved, threads: conversation.threads }
                        }}
                      </dd>
                    </div>
                    <div class="ui-mr-detail__fact">
                      <dt class="ui-mr-detail__label">{{ 'detail.comments' | translate }}</dt>
                      <dd class="ui-mr-detail__value">{{ conversation.comments }}</dd>
                    </div>
                  </dl>
                  @if (conversation.openThreads.length) {
                    <div class="ui-mr-detail__group">
                      <span class="ui-mr-detail__label">{{
                        'detail.open-threads' | translate
                      }}</span>
                      <!-- track $index: open_threads é uma entrada por thread, e o
                           mesmo username se repete quando uma pessoa abriu duas. -->
                      <ul class="ui-mr-detail__tree">
                        @for (thread of conversation.openThreads; track $index) {
                          <li class="ui-mr-detail__thread">
                            <span class="ui-mr-detail__row">
                              <span class="ui-mr-detail__name">{{ thread.username }}</span>
                              <span class="ui-mr-detail__muted">{{
                                (thread.notes === 1 ? 'detail.note-one' : 'detail.note-many')
                                  | translate: { count: thread.notes }
                              }}</span>
                            </span>
                            @if (thread.replies.length) {
                              <ul class="ui-mr-detail__branch">
                                @for (reply of thread.replies; track reply) {
                                  <li class="ui-mr-detail__branch-item">
                                    <span class="ui-mr-detail__name">{{ reply }}</span>
                                  </li>
                                }
                              </ul>
                            } @else {
                              <!-- Dito, não só desenhado: o galho vazio é o canal
                                   visual, e o texto é o que o leitor de tela ouve. -->
                              <p class="ui-mr-detail__branch ui-mr-detail__branch--empty">
                                <span class="ui-mr-detail__muted">{{
                                  'detail.no-reply' | translate
                                }}</span>
                              </p>
                            }
                          </li>
                        }
                      </ul>
                    </div>
                  }
                }
              }
              @case ('facts') {
                @if (entry.state; as state) {
                  <dl class="ui-mr-detail__facts">
                    <div class="ui-mr-detail__fact">
                      <dt class="ui-mr-detail__label">{{ 'detail.pipeline' | translate }}</dt>
                      <dd class="ui-mr-detail__value">
                        @let pipelineKey = pipelineStatusKey(state.pipelineStatus);
                        @let pipelineText = pipelineKey | translate;
                        <app-badge
                          [text]="
                            pipelineText === pipelineKey
                              ? (state.pipelineStatus ?? '')
                              : pipelineText
                          "
                          [tone]="pipelineTone(state.pipelineStatus)"
                        />
                        @if (state.pipelineUrl) {
                          <app-external-link
                            [href]="state.pipelineUrl"
                            [label]="'detail.pipeline-link' | translate"
                          />
                        }
                      </dd>
                    </div>
                    <div class="ui-mr-detail__fact">
                      <dt class="ui-mr-detail__label">{{ 'detail.mergeable' | translate }}</dt>
                      <dd class="ui-mr-detail__value">
                        {{ triState('mergeable', state.mergeable) | translate }}
                      </dd>
                    </div>
                    <div class="ui-mr-detail__fact">
                      <dt class="ui-mr-detail__label">{{ 'detail.conflicts' | translate }}</dt>
                      <dd class="ui-mr-detail__value">
                        {{ triState('conflicts', state.conflicts) | translate }}
                      </dd>
                    </div>
                    <div class="ui-mr-detail__fact">
                      <dt class="ui-mr-detail__label">{{ 'detail.draft' | translate }}</dt>
                      <dd class="ui-mr-detail__value">
                        {{ (state.draft ? 'common.yes' : 'common.no') | translate }}
                      </dd>
                    </div>
                    <div class="ui-mr-detail__fact">
                      @let age = duration(state.ageHours);
                      <dt class="ui-mr-detail__label">{{ 'detail.age' | translate }}</dt>
                      <dd class="ui-mr-detail__value">
                        {{ age.key | translate: { count: age.count } }}
                      </dd>
                    </div>
                    <div class="ui-mr-detail__fact">
                      @let idle = duration(state.idleHours);
                      <dt class="ui-mr-detail__label">{{ 'detail.idle' | translate }}</dt>
                      <dd class="ui-mr-detail__value">
                        {{ idle.key | translate: { count: idle.count } }}
                      </dd>
                    </div>
                  </dl>
                }
              }
              @default never;
            }
          </section>
        }
      </div>
    }
  `,
})
export class MrDetailComponent {
  public readonly sections: InputSignal<readonly DetailSectionModel[]> = input<
    readonly DetailSectionModel[]
  >([]);
  public readonly detail: InputSignal<RowDetailModel | null> = input<RowDetailModel | null>(null);

  /** As faixas na ordem fixa (gente em cima, trabalho embaixo), só com as
   * seções que a linha tem. */
  public readonly bands: Signal<readonly DetailBandView[]> = computed(
    (): readonly DetailBandView[] => {
      const detail: RowDetailModel | null = this.detail();
      if (!detail) return [];
      const sections: readonly DetailSectionModel[] = this.sections();
      return BAND_ORDER.map((band: DetailBand): DetailBandView => ({
        band,
        entries: sections
          .filter((section: DetailSectionModel): boolean => section.band === band)
          .map((section: DetailSectionModel): DetailEntry => this.entryFor(section, detail))
          .filter((entry: DetailEntry): boolean => this.hasContent(entry)),
      })).filter((view: DetailBandView): boolean => view.entries.length > 0);
    },
  );

  public reviewStateKey(state: string): string {
    return `detail.review-state-${state.replace(/_/g, '-')}`;
  }

  public reviewTone(state: string): BadgeTone {
    return REVIEW_TONES[state] ?? 'neutral';
  }

  public pipelineStatusKey(status: string | null): string {
    return status ? `pipeline.${status.replace(/_/g, '-')}` : 'pipeline.none';
  }

  public pipelineTone(status: string | null): BadgeTone {
    return status ? (PIPELINE_TONES[status] ?? 'neutral') : 'neutral';
  }

  /** Reaproveita os textos de `mergeable` e `conflicts` da tabela.
   * "desconhecido" é um texto só para os dois campos, como no backend
   * (`UNKNOWN_LABEL`) e como no `cellText()`: daí a chave de `mergeable`
   * valer também para `conflicts`. */
  public triState(field: 'mergeable' | 'conflicts', value: boolean | null): string {
    return `monitor.${value === null ? 'mergeable-unknown' : `${field}-${value}`}`;
  }

  /** Horas até dois dias; depois disso, dias inteiros. */
  public duration(hours: number): Duration {
    return hours < 48
      ? { key: 'detail.duration-hours', count: Math.floor(hours) }
      : { key: 'detail.duration-days', count: Math.floor(hours / 24) };
  }

  private entryFor(section: DetailSectionModel, detail: RowDetailModel): DetailEntry {
    switch (section.key) {
      case 'review':
        return { section, review: detail.review };
      case 'involvement':
        return { section, involvement: detail.involvement };
      case 'conversation':
        return { section, conversation: detail.conversation };
      case 'state':
        return { section, state: detail.state };
      default:
        return { section };
    }
  }

  private hasContent(entry: DetailEntry): boolean {
    return Boolean(entry.review ?? entry.involvement ?? entry.conversation ?? entry.state);
  }
}
