import { Injectable, Signal, WritableSignal, inject, signal } from '@angular/core';
import { RowFactsModel } from '../models/api/panel-api.model';
import {
  HighlightRule,
  RULE_FIELD_KINDS,
  RULE_OPERATORS,
  RULE_TONES,
  RuleMarkStyle,
  RuleTone,
  allMatches,
  firstMatch,
  firstTone,
  markStyleOf,
} from '../rules/rule-engine';

import { PreferencesStore } from './preferences-store.service';
import { uniqueId } from './unique-id';

export type NewHighlightRule = Omit<HighlightRule, 'id'>;

/** Uma regra pronta, oferecida como botão em Configurações. `key` escolhe o
 * texto no catálogo (`settings.suggestion-<key>`). */
export interface RuleSuggestion {
  readonly key: string;
  readonly rule: NewHighlightRule;
}

// Cada regra compara um fato só: as sugestões escolhem a condição que mais
// se aproxima do que o nome promete.
export const ROW_RULE_SUGGESTIONS: readonly RuleSuggestion[] = [
  {
    key: 'pipeline-failed',
    rule: {
      field: 'pipeline',
      operator: 'eq',
      value: 'failed',
      tone: 'danger',
      markStyle: 'solid',
      enabled: true,
    },
  },
  {
    key: 'conflicts',
    rule: {
      field: 'conflicts',
      operator: 'eq',
      value: 'true',
      tone: 'danger',
      markStyle: 'solid',
      enabled: true,
    },
  },
  {
    key: 'ready-to-merge',
    rule: {
      field: 'mergeable',
      operator: 'eq',
      value: 'true',
      tone: 'success',
      markStyle: 'double',
      enabled: true,
    },
  },
  {
    key: 'idle-3-days',
    rule: {
      field: 'idleHours',
      operator: 'gte',
      value: '72',
      tone: 'warning',
      markStyle: 'dashed',
      enabled: true,
    },
  },
  {
    key: 'mine-without-reviewer',
    rule: {
      field: 'participants',
      operator: 'eq',
      value: '0',
      tone: 'warning',
      markStyle: 'dashed',
      enabled: true,
    },
  },
  {
    key: 'assigned-unreviewed',
    rule: {
      field: 'myReviewState',
      operator: 'eq',
      value: 'unreviewed',
      tone: 'warning',
      markStyle: 'dashed',
      enabled: true,
    },
  },
];

/** Quantos traços a linha aguenta antes de virar listrado. Cap de desenho, não de regra:
 * o texto escondido da primeira célula continua listando TODAS as regras casadas. */
export const MAX_ROW_MARKS = 3;

/** Um traço do marcador da linha: a cor sai do tom, o desenho e a espessura do traço. */
export interface RowMark {
  readonly tone: RuleTone;
  readonly markStyle: RuleMarkStyle;
}

/** As regras de destaque de linha escolhidas por quem olha, lembradas entre sessões. */
@Injectable({ providedIn: 'root' })
export class RowRulesService {
  private readonly store: PreferencesStore = inject(PreferencesStore);
  private readonly stored: WritableSignal<readonly HighlightRule[]> = signal<
    readonly HighlightRule[]
  >(parseRules(this.store.read('rowRules')));

  private readonly multiState: WritableSignal<boolean> = signal<boolean>(
    this.store.read('multiHighlight') === true,
  );

  public readonly rules: Signal<readonly HighlightRule[]> = this.stored.asReadonly();

  /** Ligado, a linha desenha um traço por regra casada, até `MAX_ROW_MARKS`. O fundo não muda:
   * é sempre o da primeira. */
  public readonly multi: Signal<boolean> = this.multiState.asReadonly();

  public add(rule: NewHighlightRule): void {
    this.save([...this.stored(), { ...rule, id: uniqueId() }]);
  }

  public update(id: string, patch: Partial<HighlightRule>): void {
    this.save(
      this.stored().map((rule) => (rule.id === id ? { ...rule, ...patch, id: rule.id } : rule)),
    );
  }

  /** Troca a regra de lugar com a vizinha. Fora da ponta ou com id
   * desconhecido, não muda nada e não grava. */
  public move(id: string, delta: -1 | 1): void {
    const rules = this.stored();
    const from = rules.findIndex((rule) => rule.id === id);
    const to = from + delta;
    if (from === -1 || to < 0 || to >= rules.length) return;

    const next = [...rules];
    const moved = next[from];
    const neighbour = next[to];
    if (moved === undefined || neighbour === undefined) return;
    next[from] = neighbour;
    next[to] = moved;
    this.save(next);
  }

  public remove(id: string): void {
    this.save(this.stored().filter((rule) => rule.id !== id));
  }

  public setMulti(value: boolean): void {
    this.multiState.set(value);
    this.store.write('multiHighlight', value);
  }

  public toneFor(facts: RowFactsModel): RuleTone | null {
    return firstTone(this.stored(), facts);
  }

  /** Os traços da linha, na ordem da lista. Desligado o toggle, só o da regra que pinta o
   * fundo; ligado, até `MAX_ROW_MARKS` — passar disso vira listrado, e a linha deixa de
   * dizer o que importa primeiro. */
  public marksFor(facts: RowFactsModel): readonly RowMark[] {
    const casadas = allMatches(this.stored(), facts);
    return casadas
      .slice(0, this.multiState() ? MAX_ROW_MARKS : 1)
      .map((rule) => ({ tone: rule.tone, markStyle: markStyleOf(rule) }));
  }

  /** A linha casa com alguma das regras escolhidas no filtro da barra. Lista
   * vazia não filtra: é o "todos" do seletor. */
  public matchesAny(facts: RowFactsModel, ids: readonly string[]): boolean {
    if (!ids.length) return true;
    return allMatches(this.stored(), facts).some((rule) => ids.includes(rule.id));
  }

  public matchFor(facts: RowFactsModel): HighlightRule | null {
    return firstMatch(this.stored(), facts);
  }

  private save(rules: readonly HighlightRule[]): void {
    this.stored.set(rules);
    this.store.write('rowRules', rules);
  }
}

function parseRules(value: unknown): readonly HighlightRule[] {
  return Array.isArray(value)
    ? value.filter(isRule).map((rule) => ({ ...rule, markStyle: markStyleOf(rule), name: nameOf(rule) }))
    : [];
}

/** O nome aparado, ou nada. Como o `markStyle`, um nome estranho no arquivo não
 * derruba a regra: ele some e a descrição volta a ser a derivada do campo. */
function nameOf(rule: HighlightRule): string | undefined {
  const name = typeof rule.name === 'string' ? rule.name.trim() : '';
  return name || undefined;
}

/** Descarta o que o código atual não sabe ler: um fato que deixou de existir
 * não pode derrubar o painel nem virar uma regra que casa com tudo. O
 * `markStyle` é a exceção: ausente ou inválido, a regra fica e `parseRules` o
 * normaliza. */
export function isRule(item: unknown): item is HighlightRule {
  if (typeof item !== 'object' || item === null) return false;
  const rule = item as Record<string, unknown>;
  return (
    typeof rule['id'] === 'string' &&
    typeof rule['field'] === 'string' &&
    Object.hasOwn(RULE_FIELD_KINDS, rule['field']) &&
    typeof rule['operator'] === 'string' &&
    (RULE_OPERATORS as readonly string[]).includes(rule['operator']) &&
    typeof rule['value'] === 'string' &&
    typeof rule['tone'] === 'string' &&
    (RULE_TONES as readonly string[]).includes(rule['tone']) &&
    typeof rule['enabled'] === 'boolean'
  );
}
