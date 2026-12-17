"""Abre una pull request en Bitbucket (Cloud o Data Center) para la rama actual de un repo.

Detecta el tipo de Bitbucket por la URL del remoto `origin`:
  - Cloud:       bitbucket.org/<workspace>/<repo>
  - Data Center: cualquier otro host (https://<host>/scm/<PROYECTO>/<repo>.git o ssh://git@<host>:7999/...)

Credenciales, solo por variables de entorno (nunca en ficheros):
  - Cloud:       BITBUCKET_EMAIL y BITBUCKET_API_TOKEN (API token de Atlassian con permiso de pull requests)
  - Data Center: BITBUCKET_DC_TOKEN (HTTP access token personal o del repo)
                 BITBUCKET_DC_URL opcional, si la URL base no se deduce bien del remoto (p. ej. con contexto /bitbucket)

Sin credenciales, o con --url, solo imprime la URL para crear la PR a mano.

Uso:
    python scripts/bitbucket_pr.py <ruta-repo> --title "feat: ..." [--body "..."] [--dest main] [--source rama] [--url]
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request


def git(repo: str, *args: str) -> str:
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, check=True).stdout.strip()


def parse_remote(url: str) -> dict:
    """Devuelve {kind, base, owner, repo} a partir de la URL del remoto."""
    url = url.strip()
    m = re.match(r"^(?:https?://(?:[^@/]+@)?|ssh://git@|git@)bitbucket\.org[:/]([^/]+)/([^/]+?)(?:\.git)?/?$", url)
    if m:
        return {"kind": "cloud", "base": "https://bitbucket.org", "owner": m.group(1), "repo": m.group(2)}
    # Data Center por HTTPS: https://host[/contexto]/scm/PROYECTO/repo.git
    m = re.match(r"^(https?)://(?:[^@/]+@)?([^/]+)(/.*?)?/scm/([^/]+)/([^/]+?)(?:\.git)?/?$", url)
    if m:
        base = f"{m.group(1)}://{m.group(2)}{m.group(3) or ''}"
        return {"kind": "dc", "base": base, "owner": m.group(4), "repo": m.group(5)}
    # Data Center por SSH: ssh://git@host:7999/proyecto/repo.git
    m = re.match(r"^ssh://[^@]+@([^:/]+)(?::\d+)?/([^/]+)/([^/]+?)(?:\.git)?/?$", url)
    if m:
        return {"kind": "dc", "base": f"https://{m.group(1)}", "owner": m.group(2), "repo": m.group(3)}
    sys.exit(f"No reconozco el remoto como Bitbucket: {url}")


def manual_url(r: dict, source: str, dest: str) -> str:
    q = urllib.parse.quote
    if r["kind"] == "cloud":
        return f"{r['base']}/{r['owner']}/{r['repo']}/pull-requests/new?source={q(source)}&dest={q(dest)}"
    return (f"{r['base']}/projects/{r['owner'].upper()}/repos/{r['repo']}/pull-requests?create"
            f"&sourceBranch={q('refs/heads/' + source)}&targetBranch={q('refs/heads/' + dest)}")


def post(url: str, headers: dict, body: dict) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "Accept": "application/json", **headers})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        sys.exit(f"Bitbucket respondió {e.code}: {e.read().decode(errors='replace')[:800]}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("repo", help="ruta del repo local")
    ap.add_argument("--title", required=True)
    ap.add_argument("--body", default="")
    ap.add_argument("--source", help="rama origen (por defecto, la actual)")
    ap.add_argument("--dest", help="rama destino (por defecto, la principal del remoto)")
    ap.add_argument("--url", action="store_true", help="solo imprime la URL para crearla a mano")
    a = ap.parse_args()

    r = parse_remote(git(a.repo, "remote", "get-url", "origin"))
    source = a.source or git(a.repo, "rev-parse", "--abbrev-ref", "HEAD")
    dest = a.dest
    if not dest:
        try:
            dest = git(a.repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD").split("/", 1)[1]
        except subprocess.CalledProcessError:
            dest = "main"

    if r["kind"] == "cloud":
        email, token = os.environ.get("BITBUCKET_EMAIL"), os.environ.get("BITBUCKET_API_TOKEN")
        creds = email and token
    else:
        r["base"] = os.environ.get("BITBUCKET_DC_URL", r["base"]).rstrip("/")
        token = os.environ.get("BITBUCKET_DC_TOKEN")
        creds = bool(token)

    if a.url or not creds:
        if not a.url:
            print("Sin credenciales en variables de entorno: crea la PR a mano en esta URL.")
        print(manual_url(r, source, dest))
        return

    if r["kind"] == "cloud":
        auth = base64.b64encode(f"{email}:{token}".encode()).decode()
        res = post(f"https://api.bitbucket.org/2.0/repositories/{r['owner']}/{r['repo']}/pullrequests",
                   {"Authorization": f"Basic {auth}"},
                   {"title": a.title, "description": a.body,
                    "source": {"branch": {"name": source}}, "destination": {"branch": {"name": dest}}})
        link = res.get("links", {}).get("html", {}).get("href")
    else:
        res = post(f"{r['base']}/rest/api/1.0/projects/{r['owner'].upper()}/repos/{r['repo']}/pull-requests",
                   {"Authorization": f"Bearer {token}"},
                   {"title": a.title, "description": a.body,
                    "fromRef": {"id": f"refs/heads/{source}"}, "toRef": {"id": f"refs/heads/{dest}"}})
        link = (res.get("links", {}).get("self") or [{}])[0].get("href")
    print(link or json.dumps(res)[:500])


if __name__ == "__main__":
    main()
