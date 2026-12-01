"""O grafo de módulos: cada módulo extraído carrega sozinho e não depende da CLI."""

import ast
import subprocess
import sys
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
# Cada módulo e os `monitor_*` que ele importa diretamente: as arestas do grafo.
# Não é o fecho transitivo; quem importa `monitor_gitlab` leva `monitor_io` junto
# sem precisar declará-lo. Cada tarefa seguinte acrescenta o seu.
GRAFO = {
    "monitor_io": frozenset(),
    "monitor_gitlab": frozenset({"monitor_io"}),
    "monitor_preferences": frozenset({"monitor_io", "monitor_gitlab"}),
    "monitor_rules": frozenset(),
    "monitor_text": frozenset(),
    "monitor_table": frozenset({"monitor_rules", "monitor_text"}),
    "monitor_report": frozenset({"monitor_io", "monitor_gitlab", "monitor_text"}),
    "monitor_panel": frozenset({"monitor_io", "monitor_gitlab", "monitor_report",
                                "monitor_table"}),
    # O topo: é o único que serve o painel, e só a CLI o importa. Não importa
    # `monitor_gitlab`: o cliente chega por parâmetro, e declarar a aresta
    # sem usá-la esconderia o acoplamento de verdade.
    "monitor_web": frozenset({"monitor_io", "monitor_panel", "monitor_preferences",
                              "monitor_report"}),
}
# Módulo `monitor_*.py` que existe mas ainda não está no GRAFO, com o motivo.
# Vazio hoje; uma entrada aqui é dívida declarada, e não esquecimento.
PENDENTES = {}
MODULOS = tuple(GRAFO)
# O que `gitlab_monitor.py` define por conta própria: a CLI e as três decisões
# que ficaram nela de propósito (`json_report`, `json_events` e
# `DEFAULT_HIDDEN_COLUMNS`). É a rede que impede o arquivo de voltar a inchar:
# o conjunto é exato, então tanto o nome novo quanto o que sumiu reprovam.
DEFINIDOS_NA_CLI = frozenset({
    "DEFAULT_HIDDEN_COLUMNS", "MODES", "TerminalSettings", "build_parser", "choose_mode",
    "failure_message", "hidden_columns", "json_events", "json_report", "main",
    "show_panel", "terminal_settings",
})


def definidos(nome):
    """Os nomes que `nome.py` define no topo (def, class e atribuição)."""
    achados = set()
    for no in ast.parse((RAIZ / f"{nome}.py").read_text("utf-8")).body:
        if isinstance(no, (ast.FunctionDef, ast.ClassDef)):
            achados.add(no.name)
        elif isinstance(no, ast.Assign):
            achados.update(alvo.id for alvo in no.targets if isinstance(alvo, ast.Name))
    return achados


def importados(nome):
    """Os módulos de topo que `nome.py` importa, `import` e `from ... import` juntos."""
    arvore = ast.parse((RAIZ / f"{nome}.py").read_text("utf-8"))
    achados = set()
    for no in ast.walk(arvore):
        if isinstance(no, ast.Import):
            achados.update(item.name.split(".")[0] for item in no.names)
        elif isinstance(no, ast.ImportFrom) and no.level == 0:
            achados.add((no.module or "").split(".")[0])
    return achados


class ModuleGraphTests(unittest.TestCase):
    def test_cada_modulo_importa_sozinho(self):
        # Subprocesso: importar neste processo, depois de a suíte já ter
        # importado gitlab_monitor, esconderia um ciclo.
        for nome in MODULOS:
            with self.subTest(nome):
                fim = subprocess.run([sys.executable, "-c", f"import {nome}"],
                                     cwd=RAIZ, capture_output=True)
                self.assertEqual(fim.returncode, 0, fim.stderr.decode())

    def test_cada_modulo_so_importa_o_que_o_grafo_permite(self):
        # Pela árvore: `sys.modules` depois do import traria também as
        # dependências transitivas e esconderia uma aresta direta a mais.
        for nome, permitidos in GRAFO.items():
            with self.subTest(nome):
                diretos = {modulo for modulo in importados(nome) if modulo.startswith("monitor_")}
                self.assertEqual(diretos, permitidos)

    def test_todo_modulo_da_raiz_esta_no_grafo(self):
        # Sem isto, um `monitor_x.py` novo esquecido no GRAFO deixaria de ser
        # verificado em silêncio: os outros testes só olham o que está listado.
        existentes = {caminho.stem for caminho in RAIZ.glob("monitor_*.py")}
        self.assertEqual(existentes - set(GRAFO) - set(PENDENTES), set())
        self.assertEqual(set(GRAFO) & set(PENDENTES), set())
        self.assertEqual((set(GRAFO) | set(PENDENTES)) - existentes, set())

    def test_nenhum_modulo_importa_a_cli(self):
        # Pela árvore, e não por texto: cobre `import gitlab_monitor`,
        # `import gitlab_monitor as x` e `from gitlab_monitor import y`.
        for nome in MODULOS:
            with self.subTest(nome):
                self.assertNotIn("gitlab_monitor", importados(nome))

    def test_a_cli_define_so_o_que_ficou_nela(self):
        self.assertEqual(definidos("gitlab_monitor"), DEFINIDOS_NA_CLI)

    def test_a_cli_continua_expondo_o_que_ela_chama(self):
        # Os nomes que `main` e os testes alcançam como atributo: se um import
        # sumir, o `patch.object(monitor, ...)` deixa de ter onde remendar.
        import gitlab_monitor
        for nome in ("GitLab", "VERSION", "next_wait", "serve_panel", "scan", "announce",
                     "notify", "load_preferences", "credentials", "NotifyGate"):
            with self.subTest(nome):
                self.assertTrue(hasattr(gitlab_monitor, nome))
