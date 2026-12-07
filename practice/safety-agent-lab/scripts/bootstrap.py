"""Create/stop only the DB resources owned by this checkout."""
import hashlib, json, os, secrets, socket, subprocess, sys
from pathlib import Path
from urllib.parse import urlsplit
from dotenv import dotenv_values
import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / ".lab"
MARKER = STATE / "db.json"
CLUSTER = STATE / "pg"
ENV = ROOT / ".env"
DEFAULT_PORT = 55432


def lab_port():
    """The DB port is fixed per checkout: CLI/env on first setup, then the ownership marker."""
    if MARKER.exists():
        return int(json.loads(MARKER.read_text(encoding="utf-8")).get("port", DEFAULT_PORT))
    port = int(os.getenv("LAB_DB_PORT", DEFAULT_PORT))
    if not 1024 <= port <= 65535:
        raise RuntimeError("LAB_DB_PORT must be between 1024 and 65535")
    return port


PROJECT = "safety-lab-" + hashlib.sha256(str(ROOT).encode()).hexdigest()[:12]

def run(args, **kwargs):
    return subprocess.run(args, cwd=ROOT, check=True, **kwargs)

def owned(meta):
    return (meta["project"] == PROJECT and meta["backend"] in ("Local", "Docker")
            and CLUSTER.resolve() == CLUSTER and STATE.resolve() == STATE)

def setup(backend, bin_path):
    STATE.mkdir(exist_ok=True)
    PORT = lab_port()
    if not MARKER.exists():
        if ENV.exists() or CLUSTER.exists():
            raise RuntimeError("Existing DB state has no ownership marker; use a clean checkout.")
        with socket.socket() as s:
            s.bind(("127.0.0.1", PORT))
        meta = {"backend": backend, "pg_bin": str(Path(bin_path).resolve()), "project": PROJECT, "port": PORT}
        if not owned(meta):
            raise RuntimeError("Unexpected lab directory")
        password = secrets.token_hex(24)
        reader = secrets.token_hex(24)
        ENV.write_text(f"LAB_MODE=OFFLINE\nENABLE_PAID_CALLS=0\nDB_PASSWORD={password}\n"
                       f"DATABASE_URL=postgresql://safety_writer:{password}@127.0.0.1:{PORT}/safety\n"
                       f"READ_DATABASE_URL=postgresql://safety_reader:{reader}@127.0.0.1:{PORT}/safety\n", encoding="utf-8")
        MARKER.write_text(json.dumps(meta),encoding="utf-8")
    else:
        meta = json.loads(MARKER.read_text(encoding="utf-8"))
    if not owned(meta) or meta["backend"] != backend:
        raise RuntimeError("Lab ownership or backend mismatch")
    cfg = dotenv_values(ENV)
    dsn = cfg["DATABASE_URL"]
    writer = urlsplit(dsn)
    reader = urlsplit(cfg["READ_DATABASE_URL"])
    if (writer.hostname, writer.port, writer.path, writer.username) != ("127.0.0.1",PORT,"/safety","safety_writer") or (reader.hostname,reader.port,reader.path,reader.username)!=("127.0.0.1",PORT,"/safety","safety_reader"):
        raise RuntimeError("Setup accepts only this lab's local DB endpoints")
    if backend == "Docker":
        docker_env = {**os.environ, "POSTGRES_PASSWORD": cfg["DB_PASSWORD"], "LAB_DB_PORT": str(PORT)}
        run(["docker","compose","-p",PROJECT,"up","-d","--wait"], env=docker_env)
    else:
        pg = Path(meta["pg_bin"])
        extension = pg.parent/"share/extension/vector.control"
        if not extension.is_file():
            raise RuntimeError("pgvector extension missing in selected PostgreSQL installation")
        if not CLUSTER.exists():
            secret = STATE/"init-password"
            with secret.open("x",encoding="utf-8") as f:
                f.write(cfg["DB_PASSWORD"]+"\n")
            try:
                run([pg/"initdb.exe","-D",CLUSTER,"-U","safety_writer","-A","scram-sha-256",
                     f"--pwfile={secret}","--encoding=UTF8"])
            finally:
                secret.unlink()
        status = subprocess.run([pg/"pg_ctl.exe","-D",CLUSTER,"status"],capture_output=True)
        if status.returncode != 0:
            with socket.socket() as s:
                s.bind(("127.0.0.1",PORT))
            # The server inherits pg_ctl's handles. Detach them so a piped or logged setup
            # (for example `| Tee-Object`) does not wait forever; details go to postgres.log.
            try:
                run([pg/"pg_ctl.exe","-D",CLUSTER,"-l",STATE/"postgres.log",
                     "-o",f"-h 127.0.0.1 -p {PORT}","-w","start"],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except subprocess.CalledProcessError:
                raise RuntimeError(f"PostgreSQL did not start; see {STATE/'postgres.log'}") from None
        with psycopg.connect(dsn.rsplit("/",1)[0]+"/postgres",autocommit=True) as c:
            if not c.execute("SELECT 1 FROM pg_database WHERE datname='safety'").fetchone():
                c.execute("CREATE DATABASE safety")
    with psycopg.connect(dsn) as c:
        if not c.execute("SELECT 1 FROM pg_roles WHERE rolname='safety_reader'").fetchone():
            c.execute(sql.SQL("CREATE ROLE safety_reader LOGIN PASSWORD {}").format(sql.Literal(reader.password)))
        c.execute((ROOT/"schema.sql").read_text(encoding="utf-8"))
        print("DB ready:",c.execute("SELECT extversion FROM pg_extension WHERE extname='vector'").fetchone()[0])

def stop():
    if not MARKER.exists():
        print("No owned database to stop")
        return
    meta = json.loads(MARKER.read_text(encoding="utf-8"))
    if not owned(meta):
        raise RuntimeError("Database ownership marker mismatch")
    if meta["backend"] == "Docker":
        run(["docker","compose","-p",PROJECT,"stop"])
    else:
        pg = Path(meta["pg_bin"])/"pg_ctl.exe"
        if subprocess.run([pg,"-D",CLUSTER,"status"],capture_output=True).returncode == 0:
            run([pg,"-D",CLUSTER,"-m","fast","-w","stop"])

if __name__ == "__main__":
    if sys.argv[1:] == ["stop"]:
        stop()
    else:
        setup(*sys.argv[1:])
