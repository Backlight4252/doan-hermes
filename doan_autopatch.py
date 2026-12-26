#!/usr/bin/env python3
"""Garde-fou automatique : re-patche Doan après chaque mise à jour, sans rien casser.

Différence avec `doan_repatch.py` (qui fait le travail) : ce script décide
**s'il faut** le lancer, et **s'il est raisonnable** de le faire.

Règles de décision :
  1. Doan absent ............................ sortie 0, rien à faire
  2. Doan.exe en cours d'exécution ........... report (l'asar est verrouillé)
  3. asar déjà patché (empreinte connue) ..... sortie 0, silencieux
  4. repères introuvables sur la nouvelle
     version de Doan ......................... **abandon**, rien n'est touché,
                                                une ligne claire dans le journal
  5. sinon ................................... patch appliqué

Sortie : toujours 0, sauf échec technique inattendu. Un cron `no_agent` alerte
sur tout code non nul, et « Doan est ouvert » n'est pas un incident : ce cas
n'écrit qu'une ligne dans le journal. Quand il y a vraiment quelque chose à
dire (patch appliqué, structure de Doan changée), le message va sur stdout.

À planifier toutes les 6 h ; ne produit aucune sortie quand tout est normal.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

try:  # POSIX
    import fcntl
except ImportError:  # Windows
    fcntl = None  # type: ignore
    import msvcrt


@contextmanager
def exclusive_lock(path: Path):
    """Verrou exclusif non bloquant, portable Windows/POSIX.

    Deux autopatchs simultanés écriraient le même asar : c'est le seul risque
    réel de corruption, donc on refuse plutôt que d'attendre.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("w")
    acquired = False
    try:
        if fcntl is not None:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
        else:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            acquired = True
    except OSError:
        acquired = False
    try:
        yield acquired
    finally:
        if acquired:
            try:
                if fcntl is not None:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                else:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
        handle.close()

HERE = Path(__file__).resolve().parent
PATCHER = HERE / "doan_repatch.py"
STATE = Path.home() / ".doan-hermes"
LOCK = STATE / "autopatch.lock"
LOG = STATE / "autopatch.log"
HISTORY = STATE / "history.json"

PROCESS_NAMES = ("Doan.exe", "Doan", "doan-app")


def run_text(args, timeout, shell=False):
    """subprocess run() tolérant à l'encodage de la console Windows.

    `tasklist` et `npx` écrivent en cp1252 : un décodage strict en utf-8 lève
    UnicodeDecodeError et renvoie stdout=None, ce qui masque la vraie erreur.
    """
    res = subprocess.run(args, capture_output=True, timeout=timeout, shell=shell)
    def dec(b):
        if b is None:
            return ""
        for enc in ("utf-8", "cp1252", "latin-1"):
            try:
                return b.decode(enc)
            except UnicodeDecodeError:
                continue
        return b.decode("latin-1", "replace")
    return res.returncode, dec(res.stdout), dec(res.stderr)


def log(message: str) -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    with LOG.open("a", encoding="utf-8") as fh:
        fh.write(f"[{stamp}] {message}\n")


def doan_running() -> bool:
    """True si Doan tourne (l'asar est alors verrouillé sous Windows)."""
    if sys.platform == "win32":
        try:
            _, out, _ = run_text(["tasklist", "/FI", "IMAGENAME eq Doan.exe"], 30)
            return "Doan.exe" in out
        except (OSError, subprocess.SubprocessError):
            return False
    try:
        _, out, _ = run_text(["pgrep", "-fl", "doan"], 15)
        return "doan" in out.lower()
    except (OSError, subprocess.SubprocessError):
        return False


FUSE_INTEGRITY = "EnableEmbeddedAsarIntegrityValidation"


def read_fuses(exe: Path) -> dict[str, bool]:
    """Lit les fuses d'Electron sans lancer l'application.

    `--app` pointe l'exécutable : aucune fenêtre ne s'ouvre, aucun process Doan
    n'est créé. C'est ce qui permet de surveiller la protection d'intégrité sans
    jamais voler l'écran de l'utilisateur.
    """
    code, out, err = run_text(
        ["npx", "--yes", "@electron/fuses", "read", "--app", str(exe)],
        180, shell=(sys.platform == "win32"))
    if code != 0:
        return {}
    fuses: dict[str, bool] = {}
    for line in out.splitlines():
        line = line.strip()
        if " is " not in line:
            continue
        name, _, value = line.partition(" is ")
        fuses[name.strip()] = value.strip().lower() == "enabled"
    return fuses


def ensure_fuse_disabled(exe: Path) -> tuple[str, str]:
    """Garantit que la validation d'intégrité asar reste désactivée.

    Une mise à jour de Doan peut réactiver ce fuse : le bundle patché serait
    alors rejeté au démarrage, sans message clair pour l'utilisateur. Retourne
    (état, détail) avec état parmi ok / repaired / failed / unknown.
    """
    fuses = read_fuses(exe)
    if not fuses:
        return "unknown", "fuses illisibles"
    if fuses.get(FUSE_INTEGRITY) is False:
        return "ok", ""
    code, out, err = run_text(
        ["npx", "--yes", "@electron/fuses", "write", "--app", str(exe),
         f"{FUSE_INTEGRITY}=off"],
        300, shell=(sys.platform == "win32"))
    after = read_fuses(exe)
    if after.get(FUSE_INTEGRITY) is False:
        return "repaired", "fuse réactivé par une mise à jour, désactivé à nouveau"
    return "failed", (err or out).strip()[:200]


def doan_version(resources: Path) -> str | None:
    """Version lue dans l'asar, sans le décompresser entièrement."""
    try:
        code, out, _ = run_text(
            ["npx", "--yes", "@electron/asar", "extract-file",
             str(resources / "app.asar"), "package.json"],
            180, shell=(sys.platform == "win32"))
        if code == 0 and out.strip():
            return str(json.loads(out).get("version") or "")
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        pass
    return None


def record(entry: dict) -> None:
    data: list[dict] = []
    if HISTORY.exists():
        try:
            data = json.loads(HISTORY.read_text(encoding="utf-8"))
            if not isinstance(data, list):
                data = []
        except json.JSONDecodeError:
            data = []
    data.append(entry)
    HISTORY.write_text(json.dumps(data[-50:], indent=2), encoding="utf-8")


def main() -> int:
    STATE.mkdir(parents=True, exist_ok=True)

    # Un seul autopatch à la fois : deux patchs concurrents corrompraient l'asar.
    with exclusive_lock(LOCK) as acquired:
        if not acquired:
            log("report : un autre autopatch est déjà en cours")
            return 0
        return _run()


def _run() -> int:
    if True:
        check_code, check_out, check_err = run_text(
            [sys.executable, str(PATCHER), "--check", "--quiet"], 900)
        # --check sort 0 quand les repères existent, 2 quand la structure a bougé.
        resources_hint = ""
        for line in check_out.splitlines():
            if line.startswith("Doan :"):
                resources_hint = line.split(":", 1)[1].strip()
                break

        if check_code == 2:
            detail = "\n".join(
                l for l in (check_out + check_err).splitlines()
                if l.strip().startswith("-")
            )
            message = ("Doan a changé de structure : le patch Hermes ne s'applique plus. "
                       "Doan est resté intact (aucune modification). Intervention manuelle requise.")
            log(message)
            for line in detail.splitlines():
                log("   " + line.strip())
            record({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "result": "aborted",
                    "detail": detail.strip().splitlines()[:5]})
            print(message)
            return 0

        if check_code != 0:
            log(f"report : la vérification a échoué (code {check_code})")
            record({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "result": "check_failed",
                    "detail": (check_err or "")[-400:]})
            return 0

        resources = Path(resources_hint) if resources_hint else None
        version = doan_version(resources) if resources else None

        # La validation d'intégrité asar rejette le bundle patché : on la surveille
        # avant tout, sinon un patch « réussi » donnerait une app qui ne démarre pas.
        exe = resources.parent / "Doan.exe" if resources else None
        if exe and exe.exists():
            fuse_state, fuse_detail = ensure_fuse_disabled(exe)
            if fuse_state == "repaired":
                log(f"fuse d'intégrité : {fuse_detail}")
                record({"at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                        "result": "fuse_repaired", "detail": fuse_detail})
            elif fuse_state == "failed":
                message = ("Doan refuse le bundle patché : la validation d'intégrité "
                           "asar est réactivée et n'a pas pu être désactivée. "
                           "Doan va probablement refuser de démarrer.")
                log("fuse d'intégrité : " + fuse_detail)
                record({"at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                        "result": "fuse_failed", "detail": fuse_detail})
                print(message)
                return 0


        if doan_running():
            # Le patch lui-même vérifie l'empreinte : inutile de le lancer pour rien.
            state = STATE / "state.json"
            already = False
            if state.exists() and resources:
                try:
                    import hashlib
                    h = hashlib.sha256()
                    with (resources / "app.asar").open("rb") as fh:
                        for chunk in iter(lambda: fh.read(1 << 20), b""):
                            h.update(chunk)
                    already = json.loads(state.read_text(encoding="utf-8")).get(
                        "patched_sha256") == h.hexdigest()
                except (OSError, json.JSONDecodeError):
                    already = False
            if not already:
                log("report : Doan est ouvert, le patch sera appliqué au prochain créneau")
                return 0

        # Le patcheur décide seul s'il y a quelque chose à faire (comparaison
        # d'empreintes). En `--quiet` il n'écrit RIEN quand tout est déjà patché :
        # son silence n'est donc pas un succès de patch, et conclure « patch
        # appliqué » à chaque passage rendait le cron bruyant pour rien.
        # On lit l'état avant/après plutôt que de deviner d'après stdout.
        stamp = STATE / "state.json"

        def patched_at() -> str:
            try:
                return str(json.loads(stamp.read_text(encoding="utf-8")).get("patched_at") or "")
            except (OSError, json.JSONDecodeError):
                return ""

        before = patched_at()
        run_code, run_out, run_err = run_text([sys.executable, str(PATCHER), "--quiet"], 1500)
        summary = (run_out + run_err).strip().splitlines()
        tail = summary[-1] if summary else ""
        after = patched_at()

        if run_code == 2:
            message = ("Doan a changé de structure : patch impossible, Doan laissé intact. "
                       "Intervention manuelle requise.")
            log(message)
            record({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "result": "aborted",
                    "version": version})
            print(message)
            return 0
        if run_code != 0:
            log(f"échec du patch (code {run_code}) : {tail}")
            record({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "result": "failed",
                    "version": version, "detail": tail})
            print(f"Repatch Doan : échec ({tail or 'sans détail'}). Doan est resté intact.")
            return 0

        if "déjà patché" in tail or before == after:
            return 0  # silencieux : rien n'a bougé

        log(f"patch appliqué (Doan {version or 'version inconnue'}) : {tail or 'nouvelle version'}")
        record({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "result": "patched",
                "version": version, "patched_at": after})
        print(f"Doan {version or ''} mis à jour : Hermes réintégré.".replace("  ", " "))
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
