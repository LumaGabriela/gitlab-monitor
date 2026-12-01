"""O que não é domínio: a pasta do script, a versão, o terminal, o disco e o notificador do sistema.

É a base dos módulos do monitor: não importa nenhum deles nem a CLI
(`gitlab_monitor`), e por isso carrega sozinho.
"""

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from html import escape
from pathlib import Path

# .env e histórico ficam na pasta do script, independentemente
# do diretório de trabalho usado para executar o comando.
ROOT = Path(__file__).resolve().parent

# Versão do monitor (o Python). Aparece em `meta.version` de /data e em --version.
VERSION = "1.0.0"

# O helper mantém o ícone e o loop de mensagens vivos até fechamento/clique
# ou 30 s após o pedido. O timeout Python deixa margem para iniciar/compilar.
WINDOWS_NOTIFY_SOURCE = r"""
using System;
using System.Drawing;
using System.Windows.Forms;

public static class GitLabBalloon
{
    public static void Show(string title, string message)
    {
        Application.SetUnhandledExceptionMode(UnhandledExceptionMode.ThrowException);
        using (var context = new ApplicationContext())
        using (var icon = new NotifyIcon())
        using (var timer = new Timer())
        {
            icon.Icon = SystemIcons.Information;
            icon.BalloonTipTitle = title;
            icon.BalloonTipText = message;
            icon.BalloonTipClosed += delegate { context.ExitThread(); };
            icon.BalloonTipClicked += delegate { context.ExitThread(); };
            bool requested = false;
            timer.Interval = 100;
            timer.Tick += delegate {
                if (!requested)
                {
                    requested = true;
                    icon.ShowBalloonTip(10000);
                    timer.Interval = 30000;
                }
                else
                {
                    context.ExitThread();
                }
            };
            icon.Visible = true;
            timer.Start();
            Application.Run(context);
        }
    }
}
"""

WINDOWS_NOTIFY_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
try {
    $payload = [Console]::In.ReadToEnd() | ConvertFrom-Json
    Add-Type -TypeDefinition @'
""" + WINDOWS_NOTIFY_SOURCE + r"""
'@ -ReferencedAssemblies System.Windows.Forms,System.Drawing
    [GitLabBalloon]::Show([string]$payload.title, [string]$payload.message)
    exit 0
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
"""


def log(message):
    # Remove caracteres de controle de títulos vindos do GitLab.
    message = "".join(c if c.isprintable() or c == "\n" else " " for c in message)
    # Linhas seguintes recuam para não se confundirem com um novo registro.
    stamp = f'[{datetime.now().astimezone():%Y-%m-%d %H:%M:%S %Z}] '
    # Diagnóstico vai para o stderr, e só o relatório (tabela ou JSON) para o
    # stdout: `--format json | jq` quebraria com uma linha de log pela frente,
    # e o terminal continua mostrando as duas coisas na mesma janela.
    print(stamp + message.replace("\n", "\n  "), file=sys.stderr, flush=True)


def windows_text(value, limit):
    """Limita unidades UTF-16 do balão Win32 sem partir um emoji."""
    encoded = value.encode("utf-16-le")
    if len(encoded) <= limit * 2:
        return value
    return encoded[:(limit - 1) * 2].decode("utf-16-le", errors="ignore") + "…"


def notification_error_detail(value):
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    return " ".join((value or "").split())[:500]


def notify(title, message):
    """True indica helper concluído; o SO ainda pode suprimir o banner."""
    message = message[:1000]
    options = {"timeout": 15}
    if sys.platform == "darwin":
        script = ('on run argv\n'
                  'display notification (item 2 of argv) with title (item 1 of argv) sound name "Glass"\n'
                  'end run')
        command = ["osascript", "-e", script, title, message]
    elif sys.platform.startswith("linux"):
        command = ["notify-send", "--app-name=GitLab Monitor", "--", title, escape(message, quote=False)]
    elif sys.platform == "win32":
        # Apenas código fixo em -EncodedCommand; dados ASCII/JSON em stdin.
        # ensure_ascii evita depender da página de código do PowerShell 5.1.
        encoded = base64.b64encode(WINDOWS_NOTIFY_SCRIPT.encode("utf-16-le")).decode("ascii")
        command = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Sta", "-WindowStyle", "Hidden",
                   "-EncodedCommand", encoded]
        options.update(timeout=45, input=json.dumps({
            "title": windows_text(title, 63),
            "message": windows_text(message or "Update in GitLab Monitor.", 255),
        }, ensure_ascii=True), text=True, encoding="utf-8", errors="replace")
    else:
        log(f"Native notifications aren't available on this platform: {sys.platform}.")
        return False
    executable = shutil.which(command[0])
    if not executable:
        hint = " Install libnotify-bin on Ubuntu Desktop." if sys.platform.startswith("linux") else ""
        log(f"Notification unavailable: executable {command[0]} not found.{hint}")
        return False
    command[0] = executable
    try:
        subprocess.run(command, check=True, capture_output=True, **options)
        return True
    except subprocess.TimeoutExpired:
        log(f"Notification failed ({Path(executable).name}): timeout of {options['timeout']}s exceeded.")
    except subprocess.CalledProcessError as exc:
        detail = notification_error_detail(exc.stderr)
        log(f"Notification failed ({Path(executable).name}): exit code {exc.returncode}. {detail}")
    except OSError as exc:
        log(f"Failed to start notifier ({Path(executable).name}): {notification_error_detail(str(exc))}")
    return False


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def acquire_lock(path):
    # Um monitor por alvo e instância; o SO libera o lock
    # sozinho quando o processo termina (normal, erro ou Ctrl+C).
    if sys.platform == "win32":
        import msvcrt
        handle = path.open("a+b")
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            handle.close()
            raise ValueError("A monitor is already running for this project.") from None
    else:
        import fcntl
        handle = path.open("a")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.close()
            raise ValueError("A monitor is already running for this project.") from None
    return handle
