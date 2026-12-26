"""A short-lived loopback PostgreSQL instance for the presentation."""

from contextlib import contextmanager
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import tempfile

from .i18n import tr
from .config import DatabaseSettings


def _bin_dir():
    directories = []
    if os.name == "nt":
        root = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "PostgreSQL"
        directories.extend(folder / "bin" for folder in sorted(root.glob("[0-9]*"), reverse=True))
    else:
        directories.extend(sorted(Path("/usr/lib/postgresql").glob("*/bin"), reverse=True))
    executable = shutil.which("initdb")
    if executable:
        directories.append(Path(executable).parent)
    for folder in directories:
        if all((folder / (name + (".exe" if os.name == "nt" else ""))).is_file()
               for name in ("initdb", "postgres", "pg_ctl")):
            return folder
    raise RuntimeError(tr("Нужны серверные утилиты PostgreSQL (initdb и pg_ctl). "
                       "Установите PostgreSQL или добавьте его каталог bin в PATH."))


@contextmanager
def local_postgres():
    binaries = _bin_dir()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    directory = Path(tempfile.mkdtemp(prefix="pqo-demo-"))
    data = directory / "data"
    password_file = directory / "password"
    settings = DatabaseSettings(host="127.0.0.1", port=port, dbname="postgres",
                                password=secrets.token_hex(24))

    def run(name, *args):
        executable = binaries / (name + (".exe" if os.name == "nt" else ""))
        with (directory / "setup.log").open("ab") as log:
            proc = subprocess.run([executable, "-D", data, *args], cwd=directory,
                                  stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                                  timeout=75, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if proc.returncode:
            raise RuntimeError(tr('Ошибка {0}. Журнал запуска находится в {1}', name, directory))

    try:
        print(tr('Отдельный PostgreSQL на 127.0.0.1, порт {0}. Подготовка стенда…', port), flush=True)
        password_file.write_text(settings.password + "\n", encoding="ascii")
        try:
            run("initdb", "-U", settings.user, f"--pwfile={password_file}",
                "--auth=scram-sha-256", "--encoding=UTF8", "--locale=C")
        finally:
            password_file.unlink(missing_ok=True)
        (data / "postgresql.auto.conf").write_text(
            f"listen_addresses='127.0.0.1'\nport={port}\nunix_socket_directories=''\n"
            "jit=off\nmax_parallel_workers_per_gather=0\nmax_parallel_maintenance_workers=0\n",
            encoding="ascii",
        )
        run("pg_ctl", "-l", directory / "postgres.log", "-w", "start")
    except BaseException:
        if (data / "postmaster.pid").exists():
            run("pg_ctl", "-m", "fast", "-w", "stop")
        raise
    try:
        yield settings
    finally:
        run("pg_ctl", "-m", "fast", "-w", "stop")
        shutil.rmtree(directory)
