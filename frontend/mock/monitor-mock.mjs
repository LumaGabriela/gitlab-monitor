// Monitor de mentira: responde /data, /settings, /preferences e /refresh com o mesmo
// contrato do monitor em Python (monitor_web.py e módulos), para as jornadas rodarem sem GitLab, sem
// token e sem o seu .env.
//
// O formato aqui é o que panel_snapshot/serialize_row produzem; se um deles
// mudar, este arquivo muda junto — é o preço de testar sem o servidor real,
// e o que evita uma suíte que depende da rede de terceiros.
//
// O vocabulário (colunas, ordenações, filtros) mora em monitor-contract.mjs,
// e `scripts/check-mock-contract.test.mjs` o compara com o Python: mock que
// descola do backend reprova o gate em vez de silenciosamente deixar de
// cobrir o que parece cobrir.
import { createServer } from 'node:http';
import {
  COLUMNS,
  DETAIL_SECTIONS,
  DIRECTIONS,
  MAX_TARGETS,
  NO_PIPELINE,
  PIPELINE_OPTIONS,
  REVIEW_FILTERS,
  SORTS,
} from './monitor-contract.mjs';

/** O instante de `hours` horas atrás, em ISO. */
function hoursAgo(hours) {
  return new Date(Date.now() - hours * 3_600_000).toISOString();
}

/**
 * "há 2 horas", "há 1 mês": a mesma grafia e as mesmas unidades de
 * relative_time() do Python (ano 365 d, mês 30 d, dia, hora, minuto), a partir
 * de horas. Menos de um minuto é "agora mesmo".
 */
function relativeTime(hours) {
  const seconds = hours * 3600;
  if (seconds < 60) return 'agora mesmo';
  const units = [
    [365 * 86400, 'ano', 'anos'],
    [30 * 86400, 'mês', 'meses'],
    [86400, 'dia', 'dias'],
    [3600, 'hora', 'horas'],
    [60, 'minuto', 'minutos'],
  ];
  for (const [duration, singular, plural] of units) {
    const amount = Math.floor(seconds / duration);
    if (amount >= 1) return `há ${amount} ${amount === 1 ? singular : plural}`;
  }
  return 'agora mesmo';
}

/** dd/mm/aaaa de um ISO, como o created_label do Python. */
function dayLabel(iso) {
  const [year, month, day] = iso.slice(0, 10).split('-');
  return `${day}/${month}/${year}`;
}

function row(
  {
    iid,
    title,
    author,
    likes,
    mine,
    involved,
    pipeline,
    tone,
    status,
    changed = [],
    idleHours = 2,
    ageHours = 24 * 46,
    // Os valores crus que decidem o que o detalhe da linha emite: o Python só
    // leva uma seção quando ela tem conteúdo, então uma linha sem `details`
    // precisa ter threads, participantes, pipeline e idade realmente vazios.
    resolved = 1,
    total = 2,
    openers = ['heloysa.uchoa'],
    mergeable = true,
    assignedToMe = false,
    reviewingMine = false,
    myReviewState = '',
    assignees = 0,
    reviewers = 0,
    details,
  },
  likesHighlight,
) {
  return {
    cells: {
      likes: {
        label: String(likes),
        // Mesma regra do serialize_row: quem decide o tom é o backend, a
        // partir do limite que o painel informa. Zero não destaca nada.
        tone: likesHighlight && likes >= likesHighlight ? 'strong' : null,
        icon: 'likes',
        mine,
        likers: likes ? ['ana.lima'] : [],
      },
      mr: { label: `BE #${iid} ${title}`, url: `https://gitlab.example/mr/${iid}` },
      author: { label: author },
      threads: total
        ? {
            label: `${resolved}/${total} resolvidas`,
            tone: 'warning',
            icon: 'threads',
            resolved,
            total,
          }
        : { label: 'sem threads', tone: null, icon: 'threads', resolved, total },
      openers: { label: openers.join(', ') || '—', names: openers },
      review: {
        label: assignedToMe ? 'geovana.medeiros · luma.silva' : '—',
        names: assignedToMe ? ['geovana.medeiros', 'luma.silva'] : [],
        tone: myReviewState === 'unreviewed' ? 'warning' : null,
        state: myReviewState,
      },
      mergeable:
        mergeable === null
          ? { label: '— desconhecido', tone: null, value: null }
          : { label: 'mergeável', tone: 'success', value: mergeable },
      conflicts: { label: 'sem conflito', tone: null, value: false },
      pipeline: { label: pipeline, tone, status },
      // Os valores crus (iso, status, contagens) vão ao lado do rótulo, como no
      // serialize_row: o painel reformata no idioma ativo.
      // As datas saem do mesmo instante que alimenta ageHours e idleHours, como
      // no Python: uma linha com 0 h de idade não pode mostrar data de 61 dias.
      updated_label: {
        label: relativeTime(idleHours),
        title: hoursAgo(idleHours),
        iso: hoursAgo(idleHours),
      },
      created_label: { label: dayLabel(hoursAgo(ageHours)), iso: hoursAgo(ageHours) },
      age_label: {
        label: relativeTime(ageHours),
        title: hoursAgo(ageHours),
        iso: hoursAgo(ageHours),
      },
    },
    changed,
    // Mesmos campos do serialize_row: o que as regras de destaque comparam.
    facts: {
      likes,
      unresolved: total - resolved,
      participants: openers.length,
      mergeable,
      conflicts: false,
      pipeline: status,
      author,
      mine,
      involved,
      draft: false,
      ageHours,
      idleHours,
      assignedToMe,
      reviewingMine,
      myReviewState,
      assignees,
      reviewers,
    },
    // Como no serialize_row, a chave só existe quando há conteúdo: a linha sem
    // `details` é o caso que a jornada do detalhe precisa cobrir.
    ...(details ? { details } : {}),
  };
}

const BASE_ROWS = [
  {
    iid: 199,
    title: 'ajusta o contrato da tabela',
    author: 'geovana.medeiros',
    likes: 2,
    mine: true,
    involved: true,
    pipeline: 'sucesso',
    tone: 'success',
    status: 'success',
    changed: ['pipeline'],
    assignedToMe: true,
    myReviewState: 'unreviewed',
    assignees: 1,
    reviewers: 1,
    details: {
      review: {
        repository: 'grupo/projeto',
        assignees: ['geovana.medeiros'],
        reviewers: [{ username: 'luma.silva', state: 'unreviewed' }],
      },
      involvement: {
        likers: ['ana.lima'],
        reactions: [],
        openers: ['heloysa.uchoa'],
        responders: ['geovana.medeiros'],
      },
      conversation: { threads: 2, resolved: 1, comments: 4, openThreads: [] },
      state: {
        pipelineStatus: 'success',
        pipelineUrl: 'https://gitlab.example/pipelines/199',
        mergeable: true,
        conflicts: false,
        draft: false,
        ageHours: 24 * 46,
        idleHours: 2,
      },
    },
  },
  {
    iid: 7,
    title: 'corrige o filtro de autores',
    author: 'ana.lima',
    likes: 1,
    mine: false,
    involved: false,
    pipeline: 'falhou',
    tone: 'danger',
    status: 'failed',
    idleHours: 80,
    // A célula de Threads sai daqui, e o detalhe abaixo diz as mesmas três:
    // duas abertas pela mesma pessoa, uma resolvida.
    total: 3,
    details: {
      involvement: {
        likers: ['ana.lima'],
        reactions: [{ name: 'tada', users: ['ana.lima'] }],
        openers: ['heloysa.uchoa'],
        responders: [],
      },
      // Duas threads abertas pela mesma pessoa: o caso corriqueiro do MR
      // revisado por uma pessoa só, e o que quebrava o track por username.
      conversation: {
        threads: 3,
        resolved: 1,
        comments: 3,
        openThreads: [
          { username: 'heloysa.uchoa', notes: 2, replies: ['ana.lima'] },
          // Sem resposta: duas notas, as duas de quem abriu.
          { username: 'heloysa.uchoa', notes: 2, replies: [] },
        ],
      },
      state: {
        pipelineStatus: 'failed',
        pipelineUrl: 'https://gitlab.example/pipelines/7',
        mergeable: false,
        conflicts: false,
        draft: false,
        ageHours: 24 * 46,
        idleHours: 80,
      },
    },
  },
  {
    // Sem nenhum conteúdo de detalhe, e coerente com isso: o Python só omite
    // `details` quando não há likes, reações, participantes, threads, pipeline,
    // conflito, rascunho, nem uma hora de idade, e o mergeable é desconhecido.
    iid: 3,
    title: 'revisa a documentação',
    author: 'ana.lima',
    likes: 0,
    mine: false,
    involved: false,
    pipeline: 'sem pipeline',
    tone: null,
    status: '',
    idleHours: 0,
    ageHours: 0,
    resolved: 0,
    total: 0,
    openers: [],
    mergeable: null,
  },
];

// Alvos que o monitor de verdade lista (GET /projects): grupos primeiro, depois
// projetos, cada grupo em ordem alfabética do rótulo. `value` é a forma
// canônica de project_path (projeto escapado, grupo prefixado).
const AVAILABLE_TARGETS = [
  { value: 'groups/grupo', label: 'grupo', kind: 'group' },
  { value: 'grupo%2Fprojeto', label: 'grupo/projeto', kind: 'project' },
  { value: 'grupo%2Foutro', label: 'grupo/outro', kind: 'project' },
];
let targets = ['grupo%2Fprojeto'];
let interval = 15;
// Documento de preferências em memória: some ao reiniciar o mock, como o
// README explica. O backend de verdade o guarda em user-data/preferences.json.
let preferences = {};

const EVENTO_BASE = {
  title: 'Ajusta o filtro',
  author: 'ana.lima',
  likes: 2,
  mine: true,
  involved: true,
  draft: false,
};
/** Os facts do evento são os da linha do mesmo MR, como no servidor. */
const factsDoMr = (iid) =>
  row(
    BASE_ROWS.find((item) => item.iid === iid),
    0,
  ).facts;
const EVENTOS = [
  {
    ...EVENTO_BASE,
    kind: 'likes',
    // O MR 7 não é meu nem participo: o filtro "só o que é meu" o descarta.
    mine: false,
    involved: false,
    mr: '7',
    facts: factsDoMr(7),
    text: 'BE #7 recebeu likes\nana.lima',
    url: 'https://gitlab.example/mr/7',
  },
  {
    ...EVENTO_BASE,
    kind: 'pipeline',
    mr: '199',
    facts: factsDoMr(199),
    text: 'BE #199 pipeline falhou\nana.lima',
    url: 'https://gitlab.example/mr/199',
  },
];

/** O rótulo do alvo, sem escape, como o monitor o mostra em meta.projects.
 * É o `unquote` do Python e nada mais: o prefixo `groups/` continua no rótulo
 * de um grupo, e o `label` de /projects (o full_path, sem prefixo) é outra
 * coisa. Devolver o `label` aqui faria o mock mentir sobre grupos. */
function rotulo(value) {
  return decodeURIComponent(value);
}

/** A ordenação acontece no servidor, como no monitor de verdade; `direction`
 * diferente do sentido natural sai invertida, como no arrange() do Python. */
function ordenar(linhas, sort, direction) {
  const opcao = SORTS.find((item) => item.value === sort);
  if (!opcao) return linhas;
  const invertida = DIRECTIONS.includes(direction) && direction !== opcao.direction;
  if (opcao.value === 'recent') return invertida ? [...linhas].reverse() : linhas;
  const sinal = (opcao.direction === 'asc' ? 1 : -1) * (invertida ? -1 : 1);
  return [...linhas].sort((a, b) => {
    const x = a.cells[opcao.column].label;
    const y = b.cells[opcao.column].label;
    const numerico = Number(x) - Number(y);
    return (
      sinal * (Number.isNaN(numerico) ? String(x).localeCompare(String(y), 'pt-BR') : numerico)
    );
  });
}

/** Sem acento, sem caixa: o `normalize_term` do Python, em JavaScript. */
function normalizar(texto) {
  return (texto ?? '')
    .trim()
    .normalize('NFD')
    .replace(/\p{Mn}/gu, '')
    .toLowerCase();
}

function snapshot(query) {
  const likesHighlight = Number(query.get('likes') ?? 0) || 0;
  const todas = ordenar(
    BASE_ROWS.map((item) => row(item, likesHighlight)),
    query.get('sort') ?? 'recent',
    query.get('direction') ?? '',
  );
  const authors = query.getAll('author');
  // OU entre os valores, como no servidor; desconhecido é ignorado.
  const review = query.getAll('review').filter((value) => Object.hasOwn(REVIEW_FILTERS, value));
  // O MR sem pipeline entra como NO_PIPELINE, como no arrange() do Python.
  const pipelines = query.getAll('pipeline');
  // Mesma regra do normalize_term() do Python: sem acento, sem caixa e em
  // qualquer parte do rótulo do MR ou do autor. Texto literal, não padrão.
  const termo = normalizar(query.get('search') ?? '');
  const rows = todas
    .filter(
      (item) =>
        !termo ||
        normalizar(`${item.cells.mr.label} ${item.cells.author.label}`).includes(termo),
    )
    .filter((item) => !authors.length || authors.includes(item.cells.author.label))
    .filter(
      (item) => !pipelines.length || pipelines.includes(item.cells.pipeline.status || NO_PIPELINE),
    )
    .filter((item) => !review.length || review.some((value) => REVIEW_FILTERS[value](item)));
  const filtrado =
    authors.length > 0 || pipelines.length > 0 || review.length > 0 || termo.length > 0;
  return {
    rows,
    collected: true,
    emptyMessage: rows.length
      ? null
      : filtrado
        ? { key: 'empty-filter', label: 'Nenhum MR corresponde aos filtros.' }
        : { key: 'empty-target', label: 'Nenhum MR aberto para este alvo.' },
    columns: COLUMNS,
    detailSections: DETAIL_SECTIONS,
    sorts: SORTS,
    meta: {
      version: '1.0.0',
      projects: targets.map(rotulo),
      // A forma canônica, com que o painel reconcilia a escolha guardada.
      targets,
      // O mock nunca falha por alvo; a chave existe porque o contrato a tem.
      failed: [],
      // Idem para o teto de 100 discussões: o mock não o atinge.
      truncated: [],
      interval,
      shown: rows.length,
      total: todas.length,
      updated: '2026-11-16T10:00:00Z',
    },
    filters: {
      authors: [
        { value: 'geovana.medeiros', label: 'geovana.medeiros' },
        { value: 'ana.lima', label: 'ana.lima' },
      ],
      pipelines: PIPELINE_OPTIONS,
    },
    error: null,
    // Dois eventos de tipos diferentes, entregues só a quem ainda não os viu
    // (`since` zero), como o servidor: é o que as jornadas de aviso usam.
    events: Number(query.get('since') ?? 0) < 1 ? EVENTOS : [],
    sequence: 1,
    updated: '2026-11-16T10:00:00Z',
    // Alto de propósito: sem isso o painel consultaria a cada 10s durante o
    // teste e disputaria o DOM com as asserções.
    poll: 3600,
  };
}

function body(request) {
  return new Promise((resolve) => {
    let raw = '';
    request.on('data', (chunk) => (raw += chunk));
    request.on('end', () => {
      try {
        resolve(JSON.parse(raw || '{}'));
      } catch {
        resolve({});
      }
    });
  });
}

const port = Number(process.env['MOCK_PORT'] ?? 8791);

createServer(async (request, response) => {
  const url = new URL(request.url, `http://localhost:${port}`);
  const send = (status, payload) => {
    response.writeHead(status, { 'Content-Type': 'application/json' });
    response.end(JSON.stringify(payload));
  };

  if (url.pathname === '/data') return send(200, snapshot(url.searchParams));
  if (url.pathname === '/projects') return send(200, { targets: AVAILABLE_TARGETS });
  if (url.pathname === '/settings') {
    const payload = await body(request);
    // Como apply_settings: `project` singular não vale mais; duplicata some
    // preservando a ordem.
    // O `code` acompanha a mensagem, como no apply_settings: é por ele que o
    // painel escolhe o texto no catálogo.
    if (!Array.isArray(payload.projects) || payload.projects.length === 0) {
      return send(400, { error: 'Provide at least one project or group.', code: 'no-targets' });
    }
    const escolhidos = [...new Set(payload.projects)];
    if (escolhidos.length > MAX_TARGETS) {
      return send(400, {
        error: `Choose at most ${MAX_TARGETS} projects or groups.`,
        code: 'too-many-targets',
      });
    }
    targets = escolhidos;
    interval = Number(payload.interval) || interval;
    return send(200, {});
  }
  if (url.pathname === '/preferences') {
    if (request.method === 'POST') {
      const payload = await body(request);
      if (
        payload.version !== 1 ||
        typeof payload.preferences !== 'object' ||
        !payload.preferences
      ) {
        return send(400, { error: 'Documento de preferências inválido.' });
      }
      preferences = payload.preferences;
      return send(200, { version: 1, preferences });
    }
    return send(200, { version: 1, preferences, file: 'user-data/preferences.json' });
  }
  if (url.pathname === '/refresh') return send(200, {});
  return send(404, { error: 'rota inexistente no mock' });
}).listen(port, () => console.log(`monitor-mock em http://localhost:${port}`));
