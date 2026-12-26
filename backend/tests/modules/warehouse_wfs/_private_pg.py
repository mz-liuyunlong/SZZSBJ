"""Additional opt-in for runners without AF_UNIX. Never take an application DSN."""

import os
from pathlib import Path

from sqlalchemy import URL, create_engine, text


def private_engine():
    root = Path(os.environ["WFS_TEST_CLUSTER"]).resolve(strict=True)
    if (
        root.parent != Path("/tmp").resolve()
        or not root.name.startswith("szzsbj-wfs-evidence.")
        or root.stat().st_uid != os.getuid()
        or root.stat().st_mode & 0o077
    ):
        raise RuntimeError("Expected a private disposable WFS cluster")
    data = root / "data"
    if data.is_symlink() or not data.is_dir():
        raise RuntimeError("Invalid WFS test data directory")
    pid = (data / "postmaster.pid").read_text().splitlines()
    port = int(pid[3])
    if port < 1024 or pid[5] != "127.0.0.1" or pid[4] or Path(pid[1]).resolve() != data:
        raise RuntimeError("Expected isolated loopback-only postmaster")
    url = URL.create(
        "postgresql+psycopg",
        username="fixture",
        password=(root / "password").read_text().strip(),
        host="127.0.0.1",
        port=port,
        database="wfs_dev_test",
    )
    engine = create_engine(url, hide_parameters=True)
    with engine.connect() as cx:
        info = cx.execute(
            text("""select current_user,current_database(),host(inet_server_addr()),
        current_setting('listen_addresses'),current_setting('data_directory'),
        current_setting('unix_socket_directories'),inet_server_port()""")
        ).one()
        if tuple(info) != (
            "fixture",
            "wfs_dev_test",
            "127.0.0.1",
            "127.0.0.1",
            str(data),
            "",
            port,
        ):
            raise RuntimeError("WFS test cluster identity mismatch")
    return engine
