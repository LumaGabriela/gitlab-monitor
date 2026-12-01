"""O Taskfile.yml e o Makefile oferecem os mesmos alvos, com os mesmos padrões.

Os dois são atalhos para o mesmo monitor, e quem não tem `make` usa o `task`.
Um alvo que entra só de um lado não quebra nada: ele some, em silêncio, para
metade de quem usa a ferramenta. O `.pre-commit-config.yaml` chama o `make`, e
por isso nunca perceberia a falta do outro lado.

Sem PyYAML (o monitor é só biblioteca padrão), a leitura é por expressão
regular: os dois arquivos têm forma fixa o bastante para isso, e o teste falha
se a forma mudar, que é o que se quer.
"""

import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Alvo do Makefile: só os documentados, que são os que o `make help` lista.
MAKE_TARGET = re.compile(r"(?m)^([a-zA-Z0-9_-]+):.*?## ")
# Chave de `tasks:` no Taskfile: dois espaços de recuo e nada depois do ':'.
TASK_NAME = re.compile(r"(?m)^  ([a-zA-Z0-9_-]+):\s*$")
# Variável do Makefile com default: `NOME ?= valor`.
MAKE_VAR = re.compile(r"(?m)^([A-Z_]+) \?= *(.*?)\s*$")


def read(name):
    with open(os.path.join(ROOT, name), encoding="utf-8") as handle:
        return handle.read()


class TaskfileParity(unittest.TestCase):
    def setUp(self):
        self.makefile = read("Makefile")
        self.taskfile = read("Taskfile.yml")
        _, _, tasks = self.taskfile.partition("\ntasks:\n")
        self.tasks = {name for name in TASK_NAME.findall(tasks)}

    def test_parsers_found_something(self):
        # Se a forma de um dos arquivos mudar, o teste abaixo passaria vazio.
        self.assertGreater(len(MAKE_TARGET.findall(self.makefile)), 15)
        self.assertGreater(len(self.tasks), 15)

    def test_same_targets(self):
        make = set(MAKE_TARGET.findall(self.makefile))
        # `default` é o alvo sem nome do Task; os `_` são internos (guardas).
        task = {name for name in self.tasks
                if name != "default" and not name.startswith("_")}
        self.assertEqual(make, task)

    def test_internal_tasks_are_marked_internal(self):
        # Guarda que vazasse para o `task --list` viraria alvo público sem par
        # no Makefile, e o teste acima passaria a reprovar por engano.
        for name in self.tasks:
            if not name.startswith("_"):
                continue
            block = self.taskfile.split("\n  %s:\n" % name, 1)[1]
            self.assertIn("internal: true", block.split("\n  ", 1)[0], name)

    def test_same_defaults(self):
        expected = {key: value for key, value in MAKE_VAR.findall(self.makefile)}
        self.assertEqual(expected["PORT"], "8765")
        for key, value in expected.items():
            if not value:
                # Vazio de propósito nos dois: o default vem do .env ou do script.
                self.assertRegex(self.taskfile, r"(?m)^  %s: ''$" % key, key)
            elif "$(" in value:
                # MONITOR_API deriva de outra variável; comparar texto não diz nada.
                continue
            else:
                self.assertRegex(
                    self.taskfile,
                    r"(?m)^  %s: '\{\{\.%s \| default \"%s\"\}\}'$" % (key, key, value),
                    key,
                )


if __name__ == "__main__":
    unittest.main()
