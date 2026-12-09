"""Where finboard keeps secrets: Gmail app passwords and the identifiers that open protected statements.

Two backends, one interface (get / has / store / accounts):

  keychain  macOS Keychain, the default on macOS. Items are generic passwords: service `finboard-gmail` (account =
            mail address) and `finboard-cas` (accounts pan, name, dob, pran, cas, id:<anything>). Reads also accept
            the pre-1.0 service names (finance-dashboard-*). Values are written through `security -i` with the command
            on stdin, so a secret is never a process argument (ps).
  file      environment variables, then a dotenv file: the default everywhere else, or anywhere with
            FINBOARD_SECRETS=file. The file is FINBOARD_SECRETS_FILE (default <FINBOARD_HOME>/.env, git-ignored); it
            must be readable by its owner only (chmod 600) or it is ignored. One line per secret:
                FINBOARD_GMAIL__JANE_DOE_EXAMPLE_COM=abcdabcdabcdabcd
                FINBOARD_CAS__PAN=<your PAN>
                FINBOARD_CAS__ID_HDFC_CUSTOMER=12345678
            The name is FINBOARD_<service without finboard->__<account>, upper case, every other character `_`
            (`env_name()`); an environment variable of the same name wins over the file.

Choose with FINBOARD_SECRETS=keychain|file. Nothing here logs or returns a secret except get().
"""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from .config import ROOT

GMAIL, CAS = "finboard-gmail", "finboard-cas"
SECURITY = "/usr/bin/security"
PREFIX = "FINBOARD_"
_KEY = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")


class SecretsError(RuntimeError):
    """A secret could not be stored (the message never contains it)."""


def backend():
    """'keychain' or 'file'."""
    b = (os.environ.get("FINBOARD_SECRETS") or "").strip().lower()
    if b in ("keychain", "file"):
        return b
    return "keychain" if sys.platform == "darwin" else "file"


def where():
    """Human description of where secrets live, for messages ('Keychain' or the .env path)."""
    return "Keychain" if backend() == "keychain" else str(env_file())


def _legacy(service):
    return (service, service.replace("finboard-", "finance-dashboard-", 1)) if service.startswith("finboard-") else (service,)


# ---------------------------------------------------------------- keychain
def _security(args, **kw):
    try:
        return subprocess.run([SECURITY, *args], **kw)
    except (OSError, subprocess.SubprocessError):
        return None


def _kc_get(service, account):
    for svc in _legacy(service):
        r = _security(["find-generic-password", "-s", svc, "-a", account, "-w"], capture_output=True, text=True)
        if r is not None and r.returncode == 0:
            return r.stdout.strip()
    return None


def _kc_has(service, account):
    """Presence only: no -w, so the secret is never read."""
    for svc in _legacy(service):
        r = _security(["find-generic-password", "-s", svc, "-a", account],
                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if r is not None and r.returncode == 0:
            return True
    return False


def _q(s):
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _kc_store(service, account, value):
    cmd = f"add-generic-password -U -s {_q(service)} -a {_q(account)} -T {SECURITY} -w {_q(value)}\n"
    r = _security(["-i"], input=cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True, timeout=20)
    if r is None or r.returncode != 0:
        raise SecretsError("the Keychain refused the item (is the login keychain unlocked?)")


def _kc_accounts(service):
    """Account names under a service (and its legacy name). Lists attributes only; no secret is read."""
    r = _security(["dump-keychain"], capture_output=True, text=True)
    out = r.stdout if r is not None and r.returncode == 0 else ""
    names, cur, services = set(), {}, set(_legacy(service))
    for line in out.splitlines():
        m = re.search(r'"(svce|acct)"<blob>="([^"]*)"', line)
        if m:
            cur[m.group(1)] = m.group(2)
            if "svce" in cur and "acct" in cur:
                if cur["svce"] in services:
                    names.add(cur["acct"])
                cur = {}
        elif line.startswith("keychain:") or line.startswith("class:"):
            cur = {}
    return names


# ---------------------------------------------------------------- environment + .env file
def env_file():
    return Path(os.environ.get("FINBOARD_SECRETS_FILE") or ROOT / ".env")


def env_name(service, account):
    """FINBOARD_<SERVICE>__<ACCOUNT>: 'finboard-cas', 'id:hdfc_customer' -> FINBOARD_CAS__ID_HDFC_CUSTOMER."""
    norm = lambda s: re.sub(r"[^A-Z0-9]", "_", str(s).upper())
    return f"{PREFIX}{norm(service.removeprefix('finboard-'))}__{norm(account)}"


def file_problem(path=None):
    """Why the secrets file can't be used (too open, not ours), or None (fine, or absent)."""
    p = Path(path or env_file())
    try:
        st = p.stat()
    except FileNotFoundError:
        return None
    except OSError as e:
        return f"{p}: {e.strerror}"
    if os.name == "posix":
        if st.st_mode & 0o077:
            return f"{p} is readable by others (mode {oct(st.st_mode & 0o777)[2:]}); run: chmod 600 {p}"
        if hasattr(os, "getuid") and st.st_uid != os.getuid():
            return f"{p} belongs to another user"
    return None


def _read_file():
    """{NAME: value} from the secrets file; empty when absent or unsafe (file_problem says why)."""
    p = env_file()
    if not p.exists() or file_problem(p):
        return {}
    out = {}
    for line in p.read_text().splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = _KEY.match(line)
        if m:
            v = m.group(2)
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
                v = v[1:-1].replace('\\"', '"').replace("\\\\", "\\") if v[0] == '"' else v[1:-1]
            out[m.group(1)] = v
    return out


def _file_get(service, account):
    name = env_name(service, account)
    v = os.environ.get(name)
    if v is None:
        v = _read_file().get(name)
    return v if v else None


def _file_store(service, account, value):
    """Rewrite the file with this line added or replaced: written to a 0600 temporary file, then renamed over."""
    p = env_file()
    problem = file_problem(p)
    if problem:
        raise SecretsError(problem)
    name = env_name(service, account)
    lines = p.read_text().splitlines() if p.exists() else ["# finboard secrets: keep private (chmod 600), never commit"]
    esc = '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    new, done = [], False
    for line in lines:
        m = _KEY.match(line)
        if m and m.group(1) == name:
            if not done:
                new.append(f"{name}={esc}")
                done = True
            continue
        new.append(line)
    if not done:
        new.append(f"{name}={esc}")
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".env.", suffix=".tmp")      # mkstemp creates it 0600
    try:
        with os.fdopen(fd, "w") as f:
            f.write("\n".join(new) + "\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _file_accounts(service):
    """Account names stored for a service, as env_name() would rebuild them: lower case, 'ID_X' -> 'id:x'."""
    head = env_name(service, "")
    names = set()
    for key in {*os.environ, *_read_file()}:
        if key.startswith(head) and len(key) > len(head):
            acct = key[len(head):].lower()
            names.add("id:" + acct[3:] if acct.startswith("id_") else acct)
    return names


# ---------------------------------------------------------------- interface
def get(service, account):
    """The secret, or None."""
    return _kc_get(service, account) if backend() == "keychain" else _file_get(service, account)


def has(service, account):
    """Is a secret stored? Never returns or logs the value (on the keychain backend it isn't even read)."""
    return _kc_has(service, account) if backend() == "keychain" else _file_get(service, account) is not None


def store(service, account, value):
    """Store or replace a secret. Raises SecretsError (without the secret in its message)."""
    if not value or any(c in str(value) for c in "\r\n\0") or any(c in str(account) for c in "\r\n\0"):
        raise SecretsError("invalid characters")
    (_kc_store if backend() == "keychain" else _file_store)(service, account, str(value))


def accounts(service):
    """Names of the accounts stored under a service (never the values)."""
    return _kc_accounts(service) if backend() == "keychain" else _file_accounts(service)


# ---------------------------------------------------------------- CLI: python -m finboard secret ...
USAGE = """usage: python -m finboard secret set <gmail|cas> <account>   prompt for a value (hidden) and store it
       python -m finboard secret list [gmail|cas]          names stored (never values)
       python -m finboard secret where                     which backend, and where
accounts: gmail -> the mail address; cas -> pan, name (as on statements), dob (DDMMYYYY), pran, id:<anything>"""


def main(args):
    import getpass
    svc = lambda s: {"gmail": GMAIL, "cas": CAS}.get(s, s)
    if args[:1] == ["where"]:
        print(f"{backend()}: {where()}")
        problem = backend() == "file" and file_problem()
        if problem:
            print("problem:", problem)
            return 1
        return 0
    if args[:1] == ["list"]:
        for s in [svc(a) for a in args[1:]] or [GMAIL, CAS]:
            for a in sorted(accounts(s)):
                print(f"{s}\t{a}")
        return 0
    if args[:1] == ["set"] and len(args) == 3:
        value = getpass.getpass(f"value for {svc(args[1])} / {args[2]} (hidden): ")
        try:
            store(svc(args[1]), args[2], value)
        except SecretsError as e:
            print("not stored:", e)
            return 1
        print(f"stored in {where()}")
        return 0
    print(USAGE)
    return 2
