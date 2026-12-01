import { TestBed } from '@angular/core/testing';
import { TranslateService } from '@ngx-translate/core';
import { HighlightRule } from '../../../core/rules/rule-engine';
import { provideTestTranslate } from '../../../../testing/translate';
import { describeRuleBody } from './rule-description';

const REGRA: HighlightRule = {
  id: 'r1',
  field: 'pipeline',
  operator: 'eq',
  value: 'failed',
  tone: 'danger',
  markStyle: 'solid',
  enabled: true,
};

describe('describeRuleBody', () => {
  let translate: TranslateService;

  beforeEach(() => {
    TestBed.configureTestingModule({ providers: [provideTestTranslate()] });
    translate = TestBed.inject(TranslateService);
  });

  it('sem nome, descreve a regra pela sugestão de que ela nasceu', () => {
    expect(describeRuleBody(translate, REGRA)).toBe('Pipeline falhou');
  });

  it('o nome escolhido vence a descrição derivada', () => {
    // É o ponto do nome: no select do painel, "Pipeline falhou" e a condição
    // crua disputam a mesma largura, e quem olha reconhece o nome dela.
    expect(describeRuleBody(translate, { ...REGRA, name: 'Fogo' })).toBe('Fogo');
  });

  it('nome só de espaço não vale: volta a descrição derivada', () => {
    expect(describeRuleBody(translate, { ...REGRA, name: '   ' })).toBe('Pipeline falhou');
  });
});
