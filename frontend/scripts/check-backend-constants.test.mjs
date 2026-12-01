// Duas constantes do backend (monitor_preferences.py) têm cópia no painel: o teto de alvos
// (o formulário precisa impedir antes de o backend recusar) e o intervalo
// padrão (a reserva quando a consulta de confirmação não traz um snapshot
// novo). Cópia sem guarda descola: o mock já teve a sua, e por isso ganhou o
// gate de contrato. Este é o mesmo gate, para as cópias que moram em `src/`.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import assert from 'node:assert/strict';
import { test } from 'node:test';

const ROOT = new URL('../..', import.meta.url).pathname;
const PYTHON = readFileSync(join(ROOT, 'gitlab_monitor.py'), 'utf8');
// Os tons do detalhe moram no módulo do domínio.
const REPORT = readFileSync(join(ROOT, 'monitor_report.py'), 'utf8');
// DEFAULT_INTERVAL mora no módulo das preferências, que é quem o aplica; MAX_TARGETS, no do
// cliente do GitLab, ao lado de `project_path`, que define a forma canônica de um alvo.
const PREFERENCES = readFileSync(join(ROOT, 'monitor_preferences.py'), 'utf8');
const GITLAB = readFileSync(join(ROOT, 'monitor_gitlab.py'), 'utf8');
const SERVICE = readFileSync(
  join(ROOT, 'frontend/src/app/core/services/gitlab-monitor.service.ts'),
  'utf8',
);

const COLUMN_VISIBILITY = readFileSync(
  join(ROOT, 'frontend/src/app/core/services/column-visibility.service.ts'),
  'utf8',
);

const MR_DETAIL = readFileSync(
  join(ROOT, 'frontend/src/app/shared/monitor/mr-detail/mr-detail.component.ts'),
  'utf8',
);

const numero = (fonte, padrao, onde) => {
  const achado = padrao.exec(fonte)?.[1];
  assert.ok(achado, `${padrao} não encontrado em ${onde}`);
  return Number(achado);
};

test('o teto de alvos do painel é o MAX_TARGETS do backend', () => {
  assert.equal(
    numero(SERVICE, /export const MAX_TARGETS = (\d+)/, 'gitlab-monitor.service.ts'),
    numero(GITLAB, /MAX_TARGETS = (\d+)/, 'monitor_gitlab.py'),
  );
});

test('o intervalo padrão do painel é o DEFAULT_INTERVAL do backend', () => {
  assert.equal(
    numero(SERVICE, /const DEFAULT_INTERVAL = ([\d.]+)/, 'gitlab-monitor.service.ts'),
    numero(PREFERENCES, /DEFAULT_INTERVAL = ([\d.]+)/, 'monitor_preferences.py'),
  );
});

test('as colunas ocultas por padrão do painel são o DEFAULT_HIDDEN_COLUMNS do backend', () => {
  const lista = (fonte, padrao, onde) => {
    const achado = padrao.exec(fonte)?.[1];
    assert.ok(achado !== undefined, `${padrao} não encontrado em ${onde}`);
    return [...achado.matchAll(/['"](\w+)['"]/g)].map(([, chave]) => chave);
  };
  const painel = lista(
    COLUMN_VISIBILITY,
    /DEFAULT_HIDDEN_COLUMNS[^=]*=\s*\[([^\]]*)\]/,
    'column-visibility.service.ts',
  );
  assert.ok(painel.length > 0, 'o painel não semeia nenhuma coluna oculta');
  assert.deepEqual(painel, lista(PYTHON, /DEFAULT_HIDDEN_COLUMNS = \(([^)]*)\)/, 'gitlab_monitor.py'));
});

/** Os pares de um mapa `chave: valor` entre chaves, em qualquer das duas
 * linguagens: as duas escrevem `"chave": "valor"` ou `chave: 'valor'`. */
const mapa = (fonte, padrao, onde) => {
  const corpo = padrao.exec(fonte)?.[1];
  assert.ok(corpo !== undefined, `${padrao} não encontrado em ${onde}`);
  const pares = [...corpo.matchAll(/['"]?(\w+)['"]?\s*:\s*['"](\w+)['"]/g)].map(
    ([, chave, valor]) => [chave, valor],
  );
  assert.ok(pares.length > 0, `mapa vazio em ${onde}`);
  return Object.fromEntries(pares);
};

// O detalhe da linha repete os dois mapas de tom do Python, porque /data manda
// o tom da célula e não o do detalhe (ADR 0010). Até esta guarda existir, só um
// comentário segurava a cópia, e o teste de unidade cobria 3 das 6 entradas de
// pipeline: `created` voltar para `info` passaria em silêncio.
test('os tons de revisão do detalhe são os REVIEW_TONES do backend', () => {
  assert.deepEqual(
    mapa(MR_DETAIL, /const REVIEW_TONES[^=]*=\s*\{([^}]*)\}/, 'mr-detail.component.ts'),
    mapa(REPORT, /\nREVIEW_TONES = \{([^}]*)\}/, 'monitor_report.py'),
  );
});

test('os tons de pipeline do detalhe são os PIPELINE_TONES do backend', () => {
  assert.deepEqual(
    mapa(MR_DETAIL, /const PIPELINE_TONES[^=]*=\s*\{([^}]*)\}/, 'mr-detail.component.ts'),
    mapa(REPORT, /\nPIPELINE_TONES = \{([^}]*)\}/, 'monitor_report.py'),
  );
});
