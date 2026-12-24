# Connecting

How to authenticate to MySQL/MariaDB without ever putting a password on the command line.

## The four credential sources `mysql` reads

`mysql` reads all of them, in this order, and for any given option **the last one wins**. An option on the command line beats them all.

1. **`/etc/mysql/my.cnf` and friends** — system-wide. Usually empty of credentials.
2. **`--defaults-extra-file=<path>`** — an option file of your own on top of the system-wide ones. `~/.my.cnf` is read after it and wins.
3. **`~/.my.cnf`** — per-user default. Sections: `[client]` (read by every client), `[mysql]` (the CLI only), `[mysqldump]`, etc.
4. **`~/.mylogin.cnf`** — encrypted, managed by `mysql_config_editor`. **MySQL only**; MariaDB's client ignores the file, and its packages don't ship `mysql_config_editor`. `--login-path=<name>` picks an entry. Its `[client]` and `[mysql]` entries, which `mysql_config_editor set` writes without `--login-path`, apply to every call.

**`--defaults-file=<path>`** is read *instead of* 1–3, but not of 4: with a `[client]` entry in `~/.mylogin.cnf`, the query goes to the server stored there and not to the one in your file, without a word. Put `MYSQL_TEST_LOGIN_FILE=/dev/null` in front of a `--defaults-file` call where that file exists; every client accepts it. (`--no-login-paths` does the same, but only MySQL 8.4 and later know it, and never use either with `--login-path`.)

`-p<password>` on the command line is **never** acceptable — visible to anyone who can `ps`, logged by audit systems, saved in shell history.

## Login-paths (MySQL only)

One-time setup per host/user/role you need to connect as:

```bash
mysql_config_editor set \
  --login-path=prod-reader \
  --host=db.internal --user=reader --port=3306 --password
# Prompts for the password; stores in ~/.mylogin.cnf (mode 600, weakly encrypted).
```

Then everywhere:

```bash
mysql --login-path=prod-reader
mysql --login-path=prod-reader -e 'SELECT 1'
mysqldump --login-path=prod-reader ...        # other client tools too
```

List / remove:

```bash
mysql_config_editor print --all
mysql_config_editor remove --login-path=prod-reader
```

Caveat: `~/.mylogin.cnf` is obfuscated, not encrypted with a user-supplied key. Anyone with read access to the file (root, the user's own processes) can decrypt it. Treat it as "not in clear text", not as "secret-store-grade".

## `~/.my.cnf` (MySQL and MariaDB)

Plain INI, must be `chmod 600`:

```ini
[client]
host=db.internal
user=reader
password=...
default-character-set=utf8mb4

[mysql]
prompt="\u@\h [\d]> "
pager=less -SFXR
auto-rehash
```

The `[client]` section is read by `mysql`, `mysqldump`, `mysqladmin`, etc. The `[mysql]` section is the CLI-specific UX (prompt, pager, completion). Splitting by section keeps passwords out of pre-prompt code.

For multiple hosts, use a single `~/.my.cnf` with sections and pass `--defaults-group-suffix`:

```ini
[clientprod]
host=db.prod.internal
user=reader
password=...

[clientstage]
host=db.stage.internal
user=reader
password=...
```

```bash
mysql --defaults-group-suffix=prod        # reads [clientprod]
mysql --defaults-group-suffix=stage       # reads [clientstage]
```

## `--defaults-file` (scripted / per-task)

For ephemeral configs (e.g. a credentials file produced by a secret manager):

```bash
umask 077
secret=$(mktemp --suffix=.cnf)
pw=$(vault read -field=password secret/db/reader)
pw=${pw//\\/\\\\}; pw=${pw//\"/\\\"}     # inside quotes, an option file reads \ and " specially
cat > "$secret" <<EOF
[client]
host=db.internal
user=reader
password="$pw"

[mysql]
init-command="SET SESSION TRANSACTION READ ONLY"
EOF
MYSQL_TEST_LOGIN_FILE=/dev/null mysql --defaults-file="$secret" --safe-updates -e 'SELECT 1'
rm -f "$secret"
```

Quote and escape the password as shown: unquoted, a `#` starts a comment, and the login fails with a shortened password (`Access denied`). Where the secret store holds a whole `mysql://` URL, let the bundled converter write the file instead ([`local-settings.md`](local-settings.md)).

`--defaults-file` *replaces* the option files — your `~/.my.cnf` is ignored, but [`~/.mylogin.cnf` is not](#the-four-credential-sources-mysql-reads). `--defaults-extra-file` keeps them all, and `~/.my.cnf` wins over it.

## Sockets vs TCP

Local connections default to a Unix socket if no `--host` (or `--host=localhost`) is given. Common socket paths: `/var/run/mysqld/mysqld.sock` (Debian/Ubuntu), `/var/lib/mysql/mysql.sock` (RHEL family), `/tmp/mysql.sock` (Homebrew).

```bash
mysql -S /var/run/mysqld/mysqld.sock -u reader
mysql --host=127.0.0.1 --port=3306 -u reader     # forces TCP even when "localhost"
```

`--host=localhost` selects the socket; `--host=127.0.0.1` forces TCP. This trips people up — if you need to talk to a port on the same host (e.g. a tunneled forwarder), say `127.0.0.1`, or add `--protocol=TCP`. A `--port` beside `localhost` is not enough: MySQL's client ignores it and uses the socket. In a settings-file URL, `localhost:<port>` is TCP (from 0.5.4; before, the port was ignored there too).

## SSL / TLS

`mysql --ssl-mode=...`:

| Mode               | Server cert checked? | Hostname verified? | Use when                                |
|--------------------|----------------------|---------------------|------------------------------------------|
| `DISABLED`         | —                    | —                   | dev only; refuses TLS                    |
| `PREFERRED`        | no                   | no                  | default; falls back to plaintext silently |
| `REQUIRED`         | no                   | no                  | minimum bar for prod                     |
| `VERIFY_CA`        | yes (via `--ssl-ca`) | no                  | pinned CA, host can differ                |
| `VERIFY_IDENTITY`  | yes                  | yes                 | use for prod across networks              |

```bash
mysql --login-path=prod-reader \
  --ssl-mode=VERIFY_IDENTITY \
  --ssl-ca=/etc/ssl/certs/rds-combined-ca-bundle.pem
```

`--ssl-mode=PREFERRED` is the default and is **not** safe across an untrusted network — it negotiates TLS but doesn't verify anything. For RDS/Aurora over the public internet (or even cross-VPC), use at least `VERIFY_CA` with the AWS-published CA bundle.

### MariaDB's client

The table above is MySQL's client. MariaDB's `mysql` / `mariadb` has no `--ssl-mode` and stops on it (`unknown variable 'ssl-mode=REQUIRED'`), whichever server it talks to. Its own options:

| MySQL mode                                 | MariaDB client                        | What it does                                                                   |
|--------------------------------------------|---------------------------------------|--------------------------------------------------------------------------------|
| `DISABLED`                                 | `--skip-ssl`                          | no TLS                                                                         |
| `PREFERRED`                                | `--ssl --skip-ssl-verify-server-cert` | TLS when the server offers it; otherwise an unencrypted login, with no warning |
| `REQUIRED`, `VERIFY_CA`, `VERIFY_IDENTITY` | `--ssl --ssl-verify-server-cert`      | refuses a server without TLS; checks the certificate chain and the host name   |

This client has no "must encrypt, don't verify": `--ssl-verify-server-cert` is the only option that makes it refuse an unencrypted connection, and it checks chain and host name together. One exception: from 11.4 this client silently skips the check for `127.0.0.1` and `::1` (an SSH tunnel, a port mapping) unless it is given `--ssl-ca`. Without `--ssl-ca` it checks against the system CA store: an RDS Proxy passes as is (Amazon-issued certificate), an RDS/Aurora instance endpoint needs the AWS CA bundle. From MariaDB 10.10 `--ssl` is on by default, and from 11.4 `--ssl-verify-server-cert` too: such a client refuses a server without TLS, or with a certificate it can't verify, even when nothing in the settings asks for TLS.

### In a settings-file URL

A URL from `connection_cmd` carries the TLS settings with it: `?sslmode=verify-full&ssl-ca=/path/to/ca.pem`. The converter writes them for whichever client is installed, and refuses a URL whose TLS setting it can't pass on; the accepted names are in [`local-settings.md`](local-settings.md#tls-in-the-url).

Either client: `SHOW SESSION STATUS LIKE 'Ssl_version';` shows what was negotiated — an empty value means the connection is not encrypted.

## Verify the connection

Run this first, before any other work. Surface the answer:

```sql
SELECT
  @@hostname,
  @@version,
  @@version_comment,        -- "MySQL Community Server" / "MariaDB" / "Percona Server"
  @@read_only,
  USER(),                   -- "reader@10.0.1.42" — the connection the server sees
  CURRENT_USER(),           -- "reader@%" — the granted identity
  DATABASE();               -- NULL if no default set
SHOW VARIABLES WHERE Variable_name IN ('super_read_only', 'transaction_read_only', 'tx_read_only');
```

Both are portable across MySQL and MariaDB. `SHOW` lists only the variables the server has: no `super_read_only` row (MariaDB) means unavailable. `transaction_read_only` / `tx_read_only` is this session, and `ON` means the server refuses its writes; how to get there is rule 4 in [`safety-perimeter.md`](safety-perimeter.md). Use the version/comment to choose the server-specific timeout in [`safety-perimeter.md`](safety-perimeter.md), and set it in every connection before workload queries. Do not carry a `SET SESSION` from one `mysql` invocation into another.

Cross-check `USER()` vs `CURRENT_USER()`: they distinguish the connecting identity from the account whose grants apply. A wildcard host match is useful context; inspect its grants rather than assuming it is overprivileged.

Then check what you can actually do:

```sql
SHOW GRANTS;                  -- you, current host
SHOW GRANTS FOR CURRENT_USER; -- same
```

If you don't have `SELECT` on the schemas you need, **stop and tell the user** — don't try to work around the grant.

## Provider quirks

- **Amazon RDS / Aurora MySQL.** SSL is on by default; use the AWS CA bundle (`rds-combined-ca-bundle.pem`) with `--ssl-mode=VERIFY_IDENTITY`. The endpoint is `<id>.<region>.rds.amazonaws.com`. Cluster endpoints write; reader endpoints are forced read-only — verify with `@@read_only`.
- **Google Cloud SQL.** Same SSL story; CA at `server-ca.pem`. Cloud SQL Proxy connects via a Unix socket — pair with `-S` not TCP.
- **PlanetScale.** Uses MySQL wire protocol but enforces SSL and rejects some DDL. Always use the proxy or the published TLS cert. Vitess, which it runs on, accepts `SET SESSION TRANSACTION READ ONLY` and ignores it: the probe shows `OFF`, and only a read-only password keeps the session from writing.
- **MariaDB.** Mostly drop-in for client purposes. `mysql_config_editor` isn't available — fall back to `~/.my.cnf`. New MariaDB packages ship the binary as `mariadb` (with a `mysql` symlink). `@@version_comment` is `"MariaDB Server"`.

## Common failure modes

- **`Access denied for user 'reader'@'10.0.1.42'`** — wrong host part of the grant. Run `SHOW GRANTS;` (as the user that *does* work) for `'reader'@'%'` etc.
- **`ERROR 1792 … Cannot execute statement in a READ ONLY transaction`** — not a connection problem: the session is read-only on purpose and the statement writes, perhaps inside a function or procedure. Hand it back to the user. An `EXPLAIN` of a write is refused too: explain `SELECT *` with the same tables and `WHERE`.
- **`ERROR 1235 … READ ONLY has only noop implementation`, or another SQL error before any query ran** — the server or a proxy rejects the `init-command` that makes the session read-only. See "The read-only session" in [`safety-perimeter.md`](safety-perimeter.md).
- **`mysql: unknown variable 'ssl-mode=…'`** — the client is MariaDB's (`mysql --version` says so), which has no `--ssl-mode`. Use its own options: [MariaDB's client](#mariadbs-client).
- **`SSL connection error: SSL_CTX_set_default_verify_paths failed`** (MariaDB's client: `TLS/SSL error: No such file or directory`) — the `ssl-ca` path is wrong or the CA bundle isn't readable. Write it in full: MariaDB's client does not expand `~`.
- **`CA certificate is required if ssl-mode is VERIFY_CA or VERIFY_IDENTITY`** — MySQL's client has no default CA store. Add `--ssl-ca`, or `ssl-ca=` in a settings-file URL.
- **`Can't connect to local MySQL server through socket`** — `--host=localhost` picked a socket that doesn't exist. Try `--host=127.0.0.1` or `-S <correct path>`.
- **`ERROR 2026 … certificate verify failed`** (MySQL's client) or **`… self-signed certificate in certificate chain`** (MariaDB's) — the server's certificate comes from another CA than the one checked against, often a private one. Name the server's CA with `ssl-ca`.
- **`ERROR 2026 … Hostname verification failed`** or **`… Validation of SSL server certificate failed`** (MariaDB's client; MySQL's says `certificate verify failed` here too) — the host name isn't in the certificate, e.g. behind a tunnel. With MySQL's client use `VERIFY_CA` if you're sure of the CA. MariaDB's client can't check the CA alone: connect by a name the certificate holds.
- **`ERROR 2026 … SSL is required`** (`but the server doesn't support it`) — the server offers no TLS. Tell the user; whether to go on without it (`sslmode=disable`) is their decision. MariaDB's client from 11.4 says this even when no setting asks for TLS.
- **Auth plugin mismatch** (`Plugin '...' is not loaded`) — usually `mysql_native_password` vs `caching_sha2_password`. Older clients can't speak the newer plugin; upgrade `mysql-client` or have the user's account altered to `mysql_native_password` (server-side).
