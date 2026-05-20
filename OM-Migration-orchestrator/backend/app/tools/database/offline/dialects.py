"""Database dialect catalog for offline (dump + restore) migration.

Every entry describes how to take a logical dump of a database from a
source VM and load it into a target VM. The orchestration runner reads
this catalog to assemble the actual shell commands; new databases are
added here, not in the runner.

Fields per dialect:

  label             Human display name.
  default_port      TCP port the DB listens on.
  supported         True if dump+restore is fully implemented.
  dump_cmd          Template for the dump command. Placeholders: any
                    key from MigrationParams.params plus `dump_path`.
                    Passwords are passed via env vars where the CLI
                    tool supports them, never on the command line.
  restore_cmd       Template for the restore command (same placeholders).
  dump_env          Dict of env vars to set when running dump_cmd.
                    Values may use placeholders too.
  restore_env       Dict of env vars to set when running restore_cmd.
  dump_filename     Basename of the dump file on disk (no path).
  explanation       Short plain-text explanation shown in the UI.
  prereqs           List of checklist items shown in the UI.
  required_fields   Form fields the UI must collect. Each item is
                    (name, label, kind) where kind ∈ {"text","password","number"}.
  tooling_notes     One-liner describing the CLI binaries required.
"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple


REQUIRED_SSH_FIELDS: List[Tuple[str, str, str]] = [
    ("ssh_host", "SSH host / IP", "text"),
    ("ssh_port", "SSH port", "number"),
    ("ssh_user", "SSH user", "text"),
    ("ssh_password", "SSH password", "password"),
    ("ssh_private_key", "SSH private key (PEM, optional — used if password is blank)", "textarea"),
]

REQUIRED_DB_FIELDS: List[Tuple[str, str, str]] = [
    ("db_host", "Database host (as seen from the VM)", "text"),
    ("db_port", "Database port", "number"),
    ("db_user", "Database user", "text"),
    ("db_password", "Database password", "password"),
    ("db_name", "Database name", "text"),
]


def _dialect(
    *,
    label: str,
    default_port: int,
    supported: bool,
    dump_cmd: str = "",
    restore_cmd: str = "",
    test_cmd: str = "",
    pre_restore_cmd: str = "",
    dump_env: Dict[str, str] | None = None,
    restore_env: Dict[str, str] | None = None,
    test_env: Dict[str, str] | None = None,
    pre_restore_env: Dict[str, str] | None = None,
    # Docker variants. When connection_mode=docker on an endpoint, the
    # runner reads these instead. Docker mode injects env via `-e KEY=VAL`
    # on docker exec, so the matching *_env_docker dicts are typically
    # empty (env is inlined into the *_cmd_docker template).
    dump_cmd_docker: str = "",
    restore_cmd_docker: str = "",
    test_cmd_docker: str = "",
    pre_restore_cmd_docker: str = "",
    dump_env_docker: Dict[str, str] | None = None,
    restore_env_docker: Dict[str, str] | None = None,
    test_env_docker: Dict[str, str] | None = None,
    pre_restore_env_docker: Dict[str, str] | None = None,
    docker_supported: bool = False,
    dump_filename: str = "dump.bin",
    explanation: str = "",
    prereqs: List[str] | None = None,
    tooling_notes: str = "",
    extra_fields: List[Tuple[str, str, str]] | None = None,
) -> Dict[str, Any]:
    return {
        "label": label,
        "default_port": default_port,
        "supported": supported,
        "dump_cmd": dump_cmd,
        "restore_cmd": restore_cmd,
        "test_cmd": test_cmd,
        "pre_restore_cmd": pre_restore_cmd,
        "dump_env": dump_env or {},
        "restore_env": restore_env or {},
        "test_env": test_env or {},
        "pre_restore_env": pre_restore_env or {},
        "dump_cmd_docker": dump_cmd_docker,
        "restore_cmd_docker": restore_cmd_docker,
        "test_cmd_docker": test_cmd_docker,
        "pre_restore_cmd_docker": pre_restore_cmd_docker,
        "dump_env_docker": dump_env_docker or {},
        "restore_env_docker": restore_env_docker or {},
        "test_env_docker": test_env_docker or {},
        "pre_restore_env_docker": pre_restore_env_docker or {},
        "docker_supported": docker_supported,
        "dump_filename": dump_filename,
        "explanation": explanation,
        "prereqs": prereqs or [],
        "tooling_notes": tooling_notes,
        "extra_fields": extra_fields or [],
    }


def select_command(
    dialect: Dict[str, Any], connection_mode: str, cmd_key: str
) -> Tuple[str, Dict[str, str]]:
    """Pick the right command template + env dict for the endpoint's mode.

    cmd_key is one of: "dump_cmd", "restore_cmd", "test_cmd", "pre_restore_cmd".
    Returns (template, env_template). Empty template means the step is a
    no-op for this dialect.
    """
    env_key = cmd_key.replace("_cmd", "_env")
    if connection_mode == "docker":
        return dialect.get(f"{cmd_key}_docker", ""), dialect.get(f"{env_key}_docker", {})
    return dialect.get(cmd_key, ""), dialect.get(env_key, {})


DIALECTS: Dict[str, Dict[str, Any]] = {
    "mysql": _dialect(
        label="MySQL",
        default_port=3306,
        supported=True,
        dump_filename="dump.sql",
        dump_cmd=(
            "mysqldump --protocol=TCP -h {db_host} -P {db_port} -u {db_user} "
            "--single-transaction --quick --routines --triggers --events "
            "{db_name} > {dump_path}"
        ),
        restore_cmd=(
            "mysql --protocol=TCP -h {db_host} -P {db_port} -u {db_user} {db_name} < {dump_path}"
        ),
        test_cmd=(
            "mysql --protocol=TCP -h {db_host} -P {db_port} -u {db_user} "
            "-e 'SELECT 1' {db_name}"
        ),
        pre_restore_cmd=(
            "mysql --protocol=TCP -h {db_host} -P {db_port} -u {db_user} "
            "-e 'CREATE DATABASE IF NOT EXISTS `{db_name}`'"
        ),
        dump_env={"MYSQL_PWD": "{db_password}"},
        restore_env={"MYSQL_PWD": "{db_password}"},
        test_env={"MYSQL_PWD": "{db_password}"},
        pre_restore_env={"MYSQL_PWD": "{db_password}"},
        docker_supported=True,
        dump_cmd_docker=(
            "docker exec -e MYSQL_PWD={db_password} {container_name} "
            "mysqldump --protocol=TCP -h {db_host} -P {db_port} -u {db_user} "
            "--single-transaction --quick --routines --triggers --events "
            "{db_name} > {dump_path}"
        ),
        restore_cmd_docker=(
            "docker exec -i -e MYSQL_PWD={db_password} {container_name} "
            "mysql --protocol=TCP -h {db_host} -P {db_port} -u {db_user} "
            "{db_name} < {dump_path}"
        ),
        test_cmd_docker=(
            "docker exec -e MYSQL_PWD={db_password} {container_name} "
            "mysql --protocol=TCP -h {db_host} -P {db_port} -u {db_user} "
            "-e 'SELECT 1' {db_name}"
        ),
        pre_restore_cmd_docker=(
            "docker exec -e MYSQL_PWD={db_password} {container_name} "
            "mysql --protocol=TCP -h {db_host} -P {db_port} -u {db_user} "
            "-e 'CREATE DATABASE IF NOT EXISTS `{db_name}`'"
        ),
        explanation=(
            "mysqldump streams a transactionally consistent SQL dump on the source VM. "
            "The orchestrator pulls the file via SFTP, pushes it to the target VM, "
            "creates the target database if it does not already exist, then pipes the "
            "dump into the mysql client to restore. We force --protocol=TCP so MySQL "
            "identifies the connection by its real IP instead of falling back to a "
            "Unix socket (which always authenticates as @'localhost' regardless of -h). "
            "When the endpoint is in Docker mode, every command is wrapped in "
            "`docker exec` against the named container; the dump file still lives "
            "on the VM filesystem via stdout/stdin redirection."
        ),
        tooling_notes="`mysqldump` on source, `mysql` on target.",
        prereqs=[
            "SSH (port 22) reachable on both source and target from this orchestrator host.",
            "Use `127.0.0.1` for DB host when the DB lives on the VM (NOT `0.0.0.0`, which is a listen address, not a connect address).",
            "MySQL user has a GRANT for the host it's connecting from. Simplest robust setup: `GRANT ALL ON db.* TO 'user'@'%'; GRANT ALL ON db.* TO 'user'@'localhost'; FLUSH PRIVILEGES;`",
            "Source user has SELECT, LOCK TABLES, SHOW VIEW, EVENT, TRIGGER on the database.",
            "Target user has CREATE (the orchestrator runs CREATE DATABASE IF NOT EXISTS before restore), ALTER, INSERT, DROP, INDEX, REFERENCES.",
            "Enough free space in /tmp on both VMs for the dump file.",
        ],
    ),
    "mariadb": _dialect(
        label="MariaDB",
        default_port=3306,
        supported=True,
        dump_filename="dump.sql",
        dump_cmd=(
            "mysqldump --protocol=TCP -h {db_host} -P {db_port} -u {db_user} "
            "--single-transaction --quick --routines --triggers --events "
            "{db_name} > {dump_path}"
        ),
        restore_cmd=(
            "mysql --protocol=TCP -h {db_host} -P {db_port} -u {db_user} {db_name} < {dump_path}"
        ),
        test_cmd=(
            "mysql --protocol=TCP -h {db_host} -P {db_port} -u {db_user} "
            "-e 'SELECT 1' {db_name}"
        ),
        pre_restore_cmd=(
            "mysql --protocol=TCP -h {db_host} -P {db_port} -u {db_user} "
            "-e 'CREATE DATABASE IF NOT EXISTS `{db_name}`'"
        ),
        dump_env={"MYSQL_PWD": "{db_password}"},
        restore_env={"MYSQL_PWD": "{db_password}"},
        test_env={"MYSQL_PWD": "{db_password}"},
        pre_restore_env={"MYSQL_PWD": "{db_password}"},
        docker_supported=True,
        dump_cmd_docker=(
            "docker exec -e MYSQL_PWD={db_password} {container_name} "
            "mysqldump --protocol=TCP -h {db_host} -P {db_port} -u {db_user} "
            "--single-transaction --quick --routines --triggers --events "
            "{db_name} > {dump_path}"
        ),
        restore_cmd_docker=(
            "docker exec -i -e MYSQL_PWD={db_password} {container_name} "
            "mysql --protocol=TCP -h {db_host} -P {db_port} -u {db_user} "
            "{db_name} < {dump_path}"
        ),
        test_cmd_docker=(
            "docker exec -e MYSQL_PWD={db_password} {container_name} "
            "mysql --protocol=TCP -h {db_host} -P {db_port} -u {db_user} "
            "-e 'SELECT 1' {db_name}"
        ),
        pre_restore_cmd_docker=(
            "docker exec -e MYSQL_PWD={db_password} {container_name} "
            "mysql --protocol=TCP -h {db_host} -P {db_port} -u {db_user} "
            "-e 'CREATE DATABASE IF NOT EXISTS `{db_name}`'"
        ),
        explanation=(
            "MariaDB uses the same mysqldump/mysql tooling as MySQL. A logical SQL dump "
            "is taken on the source, the target database is created if missing, and the "
            "dump is restored on the target. --protocol=TCP is forced for the same "
            "reason as MySQL. Docker mode wraps every command in `docker exec` against "
            "the named container."
        ),
        tooling_notes="`mysqldump` on source, `mysql` on target (both ship with MariaDB).",
        prereqs=[
            "SSH (port 22) reachable on both source and target.",
            "Use `127.0.0.1` for DB host when MariaDB is on the VM (not `0.0.0.0`).",
            "MariaDB user has a GRANT matching the connect host (recommend `'user'@'%'` + `'user'@'localhost'`).",
            "Source MariaDB user has SELECT, LOCK TABLES, SHOW VIEW, EVENT, TRIGGER.",
            "Target MariaDB user has CREATE (auto-creates the target DB if missing), ALTER, INSERT, DROP, INDEX, REFERENCES.",
            "Enough free space in /tmp on both VMs.",
        ],
    ),
    "postgresql": _dialect(
        label="PostgreSQL",
        default_port=5432,
        supported=True,
        dump_filename="dump.pgcustom",
        dump_cmd=(
            "pg_dump -h {db_host} -p {db_port} -U {db_user} -d {db_name} "
            "-F c -Z 6 -f {dump_path}"
        ),
        restore_cmd=(
            "pg_restore -h {db_host} -p {db_port} -U {db_user} -d {db_name} "
            "--clean --if-exists --no-owner --no-privileges {dump_path}"
        ),
        test_cmd=(
            "psql -h {db_host} -p {db_port} -U {db_user} -d {db_name} "
            "-c 'SELECT 1' -tA"
        ),
        pre_restore_cmd=(
            "psql -h {db_host} -p {db_port} -U {db_user} -d postgres -tA "
            "-c \"SELECT 1 FROM pg_database WHERE datname='{db_name}'\" "
            "| grep -q 1 "
            "|| psql -h {db_host} -p {db_port} -U {db_user} -d postgres "
            "-c 'CREATE DATABASE \"{db_name}\"'"
        ),
        dump_env={"PGPASSWORD": "{db_password}"},
        restore_env={"PGPASSWORD": "{db_password}"},
        test_env={"PGPASSWORD": "{db_password}"},
        pre_restore_env={"PGPASSWORD": "{db_password}"},
        docker_supported=True,
        dump_cmd_docker=(
            "docker exec -e PGPASSWORD={db_password} {container_name} "
            "pg_dump -h {db_host} -p {db_port} -U {db_user} -d {db_name} "
            "-F c -Z 6 > {dump_path}"
        ),
        restore_cmd_docker=(
            "docker exec -i -e PGPASSWORD={db_password} {container_name} "
            "pg_restore -h {db_host} -p {db_port} -U {db_user} -d {db_name} "
            "--clean --if-exists --no-owner --no-privileges < {dump_path}"
        ),
        test_cmd_docker=(
            "docker exec -e PGPASSWORD={db_password} {container_name} "
            "psql -h {db_host} -p {db_port} -U {db_user} -d {db_name} "
            "-c 'SELECT 1' -tA"
        ),
        pre_restore_cmd_docker=(
            "docker exec -e PGPASSWORD={db_password} {container_name} sh -c "
            "\"psql -h {db_host} -p {db_port} -U {db_user} -d postgres -tA "
            "-c 'SELECT 1 FROM pg_database WHERE datname='\\''{db_name}'\\''' "
            "| grep -q 1 || psql -h {db_host} -p {db_port} -U {db_user} -d postgres "
            "-c 'CREATE DATABASE \\\"{db_name}\\\"'\""
        ),
        explanation=(
            "pg_dump produces a custom-format (compressed) dump on the source. "
            "The file is transferred via SFTP and replayed on the target with "
            "pg_restore, cleaning existing objects first."
        ),
        tooling_notes="`pg_dump` on source, `pg_restore` on target. Versions must be compatible.",
        prereqs=[
            "SSH (port 22) reachable on both source and target.",
            "Source role can read all objects in the database (typically a superuser or pg_read_all_data).",
            "Target role has CREATEDB privilege (the orchestrator runs `CREATE DATABASE` against the `postgres` admin DB if the target database does not already exist), plus CREATE on the database and ownership of the schema being restored.",
            "Matching `pg_dump`/`pg_restore` major version between source and target.",
            "Enough free space in /tmp on both VMs.",
        ],
    ),
    "mongodb": _dialect(
        label="MongoDB",
        default_port=27017,
        supported=True,
        dump_filename="dump.archive.gz",
        dump_cmd=(
            "mongodump --host {db_host} --port {db_port} "
            "--username {db_user} --password {db_password} "
            "--authenticationDatabase {auth_database} "
            "--db {db_name} --gzip --archive={dump_path}"
        ),
        restore_cmd=(
            "mongorestore --host {db_host} --port {db_port} "
            "--username {db_user} --password {db_password} "
            "--authenticationDatabase {auth_database} "
            "--nsInclude={db_name}.* --drop --gzip --archive={dump_path}"
        ),
        test_cmd=(
            'echo "[diag-remote] PWLEN=${{#OMM_DB_PWD}}"; '
            "mongosh --host {db_host} --port {db_port} "
            '-u {db_user} -p "$OMM_DB_PWD" '
            "--authenticationDatabase {auth_database} "
            "--quiet --eval 'db.runCommand({{ping:1}})'"
        ),
        test_env={"OMM_DB_PWD": "{db_password}"},
        docker_supported=True,
        dump_cmd_docker=(
            "docker exec {container_name} "
            "mongodump --host {db_host} --port {db_port} "
            "--username {db_user} --password {db_password} "
            "--authenticationDatabase {auth_database} "
            "--db {db_name} --gzip --archive > {dump_path}"
        ),
        restore_cmd_docker=(
            "docker exec -i {container_name} "
            "mongorestore --host {db_host} --port {db_port} "
            "--username {db_user} --password {db_password} "
            "--authenticationDatabase {auth_database} "
            "--nsInclude={db_name}.* --drop --gzip --archive < {dump_path}"
        ),
        test_cmd_docker=(
            "docker exec {container_name} "
            "mongosh --host {db_host} --port {db_port} "
            "-u {db_user} -p {db_password} "
            "--authenticationDatabase {auth_database} "
            "--quiet --eval 'db.runCommand({{ping:1}})'"
        ),
        explanation=(
            "mongodump writes a single gzipped BSON archive on the source. "
            "The archive is transferred via SFTP and replayed on the target with mongorestore. "
            "Authentication is performed against the `auth database` you specify "
            "(default `admin` — that's where most deployments keep their users)."
        ),
        tooling_notes="`mongodump` on source, `mongorestore` on target (both from `mongodb-database-tools`).",
        prereqs=[
            "SSH (port 22) reachable on both source and target.",
            "Source MongoDB user has `read` on the database (or `backup` for cluster-wide).",
            "Target MongoDB user has `readWrite` and `dbAdmin` on the database.",
            "Auth database is correct (usually `admin`; check `db.runCommand({connectionStatus:1})` if unsure).",
            "Target replica set / cluster is reachable from the target VM.",
            "Enough free space in /tmp on both VMs.",
        ],
        extra_fields=[
            ("auth_database", "MongoDB auth database (where the user is defined)", "text"),
        ],
    ),
    "mssql": _dialect(
        label="Microsoft SQL Server",
        default_port=1433,
        supported=True,
        dump_filename="dump.bak",
        dump_cmd=(
            "sqlcmd -C -S {db_host},{db_port} -U {db_user} -P {db_password} "
            "-Q \"BACKUP DATABASE [{db_name}] TO DISK = N'{dump_path}' "
            "WITH NOFORMAT, INIT, COMPRESSION, STATS = 10\""
        ),
        restore_cmd=(
            "sqlcmd -C -S {db_host},{db_port} -U {db_user} -P {db_password} "
            "-Q \"RESTORE DATABASE [{db_name}] FROM DISK = N'{dump_path}' "
            "WITH REPLACE, STATS = 10\""
        ),
        test_cmd=(
            "sqlcmd -C -S {db_host},{db_port} -U {db_user} -P {db_password} "
            "-d {db_name} -Q 'SELECT 1' -h -1 -W"
        ),
        pre_restore_cmd=(
            "sqlcmd -C -S {db_host},{db_port} -U {db_user} -P {db_password} "
            "-d master -Q \"IF NOT EXISTS (SELECT name FROM sys.databases "
            "WHERE name = N'{db_name}') CREATE DATABASE [{db_name}]\""
        ),
        docker_supported=True,
        # The official mssql server image keeps sqlcmd under /opt/mssql-tools18/bin
        # (or /opt/mssql-tools/bin on legacy 2019 images), neither on PATH. We
        # prepend both. -C trusts the self-signed cert the image ships with,
        # which sqlcmd 18+ rejects by default.
        dump_cmd_docker=(
            'docker exec {container_name} bash -c '
            '"export PATH=/opt/mssql-tools18/bin:/opt/mssql-tools/bin:$PATH && '
            "sqlcmd -C -S {db_host},{db_port} -U {db_user} -P {db_password} "
            "-Q \\\"BACKUP DATABASE [{db_name}] TO DISK = N'/var/opt/mssql/backup/dump.bak' "
            "WITH NOFORMAT, INIT, COMPRESSION, STATS = 10\\\""
            '" '
            "&& docker cp {container_name}:/var/opt/mssql/backup/dump.bak {dump_path}"
        ),
        restore_cmd_docker=(
            "docker cp {dump_path} {container_name}:/var/opt/mssql/backup/dump.bak "
            '&& docker exec {container_name} bash -c '
            '"export PATH=/opt/mssql-tools18/bin:/opt/mssql-tools/bin:$PATH && '
            "sqlcmd -C -S {db_host},{db_port} -U {db_user} -P {db_password} "
            "-Q \\\"RESTORE DATABASE [{db_name}] FROM DISK = N'/var/opt/mssql/backup/dump.bak' "
            "WITH REPLACE, STATS = 10\\\""
            '"'
        ),
        test_cmd_docker=(
            'docker exec {container_name} bash -c '
            '"export PATH=/opt/mssql-tools18/bin:/opt/mssql-tools/bin:$PATH && '
            "sqlcmd -C -S {db_host},{db_port} -U {db_user} -P {db_password} "
            "-d {db_name} -Q 'SELECT 1' -h -1 -W"
            '"'
        ),
        pre_restore_cmd_docker=(
            'docker exec {container_name} bash -c '
            '"export PATH=/opt/mssql-tools18/bin:/opt/mssql-tools/bin:$PATH && '
            "sqlcmd -C -S {db_host},{db_port} -U {db_user} -P {db_password} "
            "-d master -Q \\\"IF NOT EXISTS (SELECT name FROM sys.databases "
            "WHERE name = N'{db_name}') CREATE DATABASE [{db_name}]\\\""
            '"'
        ),
        explanation=(
            "T-SQL BACKUP DATABASE writes a .bak file on the source. The orchestrator "
            "transfers it via SFTP and RESTORE DATABASE pulls it in on the target."
        ),
        tooling_notes="`sqlcmd` on both source and target.",
        prereqs=[
            "SSH (port 22) on both VMs.",
            "Source login has BACKUP DATABASE privilege on the database.",
            "Target login is sysadmin or has dbcreator + db_owner of the target DB.",
            "Both VMs trust the SQL Server certificates (or use `-C` to skip).",
            "Logical file names match between source and target (or use WITH MOVE).",
            "/tmp has space for the .bak file (these can be large; compression is on).",
        ],
    ),
    "oracle": _dialect(
        label="Oracle Database",
        default_port=1521,
        supported=True,
        dump_filename="dump.dmp",
        dump_cmd=(
            "expdp {db_user}/{db_password}@//{db_host}:{db_port}/{db_name} "
            "schemas={db_user} directory=DATA_PUMP_DIR dumpfile=dump.dmp logfile=dump.log "
            "&& DUMP_DIR=$(sqlplus -s {db_user}/{db_password}@//{db_host}:{db_port}/{db_name} <<'EOF'\nset heading off feedback off pagesize 0\nselect directory_path from dba_directories where directory_name='DATA_PUMP_DIR';\nexit\nEOF\n) "
            "&& cp \"${{DUMP_DIR}}/dump.dmp\" {dump_path}"
        ),
        restore_cmd=(
            "DUMP_DIR=$(sqlplus -s {db_user}/{db_password}@//{db_host}:{db_port}/{db_name} <<'EOF'\nset heading off feedback off pagesize 0\nselect directory_path from dba_directories where directory_name='DATA_PUMP_DIR';\nexit\nEOF\n) "
            "&& cp {dump_path} \"${{DUMP_DIR}}/dump.dmp\" "
            "&& impdp {db_user}/{db_password}@//{db_host}:{db_port}/{db_name} "
            "schemas={db_user} directory=DATA_PUMP_DIR dumpfile=dump.dmp "
            "logfile=restore.log table_exists_action=replace"
        ),
        test_cmd=(
            "echo 'select 1 from dual; exit;' | "
            "sqlplus -s {db_user}/{db_password}@//{db_host}:{db_port}/{db_name}"
        ),
        explanation=(
            "expdp produces a Data Pump dump on the source's DATA_PUMP_DIR. The orchestrator "
            "stages the file via SFTP and impdp loads it on the target."
        ),
        tooling_notes="`expdp`/`impdp` and `sqlplus` on both source and target.",
        prereqs=[
            "SSH (port 22) on both VMs.",
            "Oracle Net listener reachable from each VM to its DB (port 1521 by default).",
            "Source user has DATAPUMP_EXP_FULL_DATABASE and read access to DATA_PUMP_DIR.",
            "Target user has DATAPUMP_IMP_FULL_DATABASE and write access to DATA_PUMP_DIR.",
            "Compatible Oracle major versions (impdp cannot import a higher-version dump).",
            "/tmp has space; DATA_PUMP_DIR has space for the dumpfile.",
        ],
    ),
    "redis": _dialect(
        label="Redis",
        default_port=6379,
        supported=True,
        dump_filename="dump.rdb",
        dump_cmd=(
            "redis-cli -h {db_host} -p {db_port} -a {db_password} --no-auth-warning "
            "--rdb {dump_path}"
        ),
        restore_cmd=(
            "redis-cli -h {db_host} -p {db_port} -a {db_password} --no-auth-warning SHUTDOWN NOSAVE; "
            "sudo cp {dump_path} /var/lib/redis/dump.rdb && sudo chown redis:redis /var/lib/redis/dump.rdb && "
            "sudo systemctl start redis-server"
        ),
        test_cmd="redis-cli -h {db_host} -p {db_port} -a {db_password} --no-auth-warning PING",
        explanation=(
            "redis-cli --rdb writes a point-in-time RDB snapshot on the source. The orchestrator "
            "ships it via SFTP, stops the target redis-server, replaces its dump.rdb, then restarts."
        ),
        tooling_notes="`redis-cli` on source, `sudo`-capable user on target.",
        prereqs=[
            "SSH (port 22) on both VMs.",
            "Target SSH user can `sudo` redis-server commands without password (or include a sudo password in the runbook).",
            "Target redis-server uses the default /var/lib/redis/dump.rdb path (adjust the template if not).",
            "Brief downtime on the target during shutdown/replace/restart is acceptable.",
        ],
    ),
    "cassandra": _dialect(
        label="Apache Cassandra",
        default_port=9042,
        supported=False,
        explanation=(
            "Cassandra uses nodetool snapshot + sstableloader. Not yet implemented in this tool — "
            "the dialect is in the dropdown so it can be selected for planning, but starting a job "
            "will be rejected by the backend."
        ),
        tooling_notes="`nodetool` + `sstableloader` (planned).",
        prereqs=[
            "Coming soon.",
        ],
    ),
    "db2": _dialect(
        label="IBM Db2",
        default_port=50000,
        supported=False,
        explanation=(
            "Db2 uses `db2 backup database` / `db2 restore database`. Not yet implemented in this "
            "tool."
        ),
        tooling_notes="`db2` CLP (planned).",
        prereqs=[
            "Coming soon.",
        ],
    ),
    "cockroachdb": _dialect(
        label="CockroachDB",
        default_port=26257,
        supported=False,
        explanation=(
            "CockroachDB uses BACKUP / RESTORE or `cockroach dump` (deprecated). Not yet "
            "implemented in this tool."
        ),
        tooling_notes="`cockroach sql` (planned).",
        prereqs=[
            "Coming soon.",
        ],
    ),
}


def list_dialects() -> List[Dict[str, Any]]:
    return [
        {
            "key": key,
            "label": d["label"],
            "default_port": d["default_port"],
            "supported": d["supported"],
            "tooling_notes": d["tooling_notes"],
        }
        for key, d in DIALECTS.items()
    ]


def get_dialect(key: str) -> Dict[str, Any]:
    if key not in DIALECTS:
        raise KeyError(key)
    return DIALECTS[key]


def required_fields(key: str) -> List[Dict[str, str]]:
    """Return form field metadata: SSH + DB + dialect extras, for both endpoints."""
    d = get_dialect(key)
    base = REQUIRED_SSH_FIELDS + REQUIRED_DB_FIELDS + d["extra_fields"]
    return [
        {"name": name, "label": label, "kind": kind}
        for (name, label, kind) in base
    ]
