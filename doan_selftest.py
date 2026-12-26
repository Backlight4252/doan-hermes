#!/usr/bin/env python3
"""Auto-test Doan/Hermes — tout ce qui ne demande PAS la fenêtre.

Objectif : vérifier l'intégration sans toucher au bureau, donc sans gêner
l'utilisateur qui travaille ailleurs. Ce script ne lance jamais Doan.exe :
il interroge l'ACP, la commande d'usage, le bundle installé et le profil.

Sortie : code 0 = tout va bien. Sinon une ligne par problème + code 1.

Usage :
    python doan_selftest.py            # test complet, silencieux si OK
    python doan_selftest.py --verbose  # détail de chaque vérification
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import shutil
from pathlib import Path

VERBOSE = "--verbose" in sys.argv
problems: list[str] = []
checked = 0

PROFILE = Path(os.environ.get("APPDATA", "")) / "doan" / "agent-auth" / "profiles" / "hermes"
RESOURCES = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "doan-app" / "resources"


def say(msg: str) -> None:
    if VERBOSE:
        print("  " + msg)


def check(name: str, ok: bool, detail: str = "") -> None:
    global checked
    checked += 1
    if ok:
        say(f"OK    {name}")
    else:
        problems.append(f"{name}{f' — {detail}' if detail else ''}")


def run_text(args, timeout=180, env=None, shell=False):
    res = subprocess.run(args, capture_output=True, timeout=timeout, shell=shell, env=env)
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


# 1. Installation présente -------------------------------------------------
check("Doan installé", (RESOURCES / "app.asar").exists(), str(RESOURCES))
check("sauvegarde d'origine", (RESOURCES / "app.asar.original").exists())
check("profil Hermes de Doan", PROFILE.is_dir(), str(PROFILE))
check("config du profil", (PROFILE / "config.yaml").exists())

# 2. Le profil a bien un provider ------------------------------------------
if (PROFILE / "config.yaml").exists():
    cfg = (PROFILE / "config.yaml").read_text(encoding="utf-8", errors="replace")
    check("provider configuré", "provider:" in cfg and "base_url:" in cfg)

# 3. ACP répond ------------------------------------------------------------
code, out, err = run_text(["hermes", "acp", "--check"], timeout=300)
check("hermes acp --check", code == 0, (err or out).strip()[:160])

# 4. Usage sans quota inventé ----------------------------------------------
env = dict(os.environ)
env["HERMES_HOME"] = str(PROFILE)
code, out, err = run_text(["hermes", "usage", "--tokens", "--json"], timeout=300, env=env)
if code != 0:
    check("hermes usage --tokens", False, (err or "").strip()[:160])
else:
    try:
        doc = json.loads(out)
        windows = doc.get("windows") or []
        check("usage: fenêtres", len(windows) >= 3, f"{len(windows)} fenêtre(s)")
        labels = " ".join(w.get("label", "") for w in windows)
        check("usage: volumes absolus", "tokens" in labels, labels[:120])
        check("usage: pas de quota factice",
              all(w.get("used_percent") == 0 for w in windows),
              "un pourcentage est publié alors qu'aucune limite n'existe")
        check("usage: compteur d'appels", all(k in (doc.get("totals") or {})
              for k in ("day", "day_calls", "all", "all_calls")))
    except json.JSONDecodeError:
        check("usage: JSON valide", False, out[:120])

# 5. La base de métrologie est lisible ------------------------------------
db = PROFILE / "state.db"
if db.exists():
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        n = con.execute("SELECT COUNT(*) FROM session_model_usage").fetchone()[0]
        con.close()
        check("state.db du profil", n > 0, f"{n} ligne(s)")
    except sqlite3.Error as exc:
        check("state.db du profil", False, str(exc)[:120])
else:
    check("state.db du profil", False, "absente")

# 6. Le bundle installé contient les patchs -------------------------------
def bundled_main() -> str | None:
    if not (RESOURCES / "app.asar").exists():
        return None
    stage = Path(tempfile.mkdtemp(prefix="selftest-"))
    try:
        shutil.copy2(RESOURCES / "app.asar", stage / "app.asar")
        if (RESOURCES / "app.asar.unpacked").is_dir():
            shutil.copytree(RESOURCES / "app.asar.unpacked", stage / "app.asar.unpacked")
        code, out, err = run_text(
            ["npx", "--yes", "@electron/asar", "extract",
             str(stage / "app.asar"), str(stage / "x")],
            timeout=600, shell=(sys.platform == "win32"))
        target = stage / "x" / "out" / "main" / "index.js"
        return target.read_text(encoding="utf-8", errors="surrogateescape") if target.exists() else None
    finally:
        shutil.rmtree(stage, ignore_errors=True)


main_src = bundled_main()
if main_src is None:
    check("bundle illisible", False)
else:
    checks = {
        "provider hermes déclaré": '"hermes"' in main_src.split("var PROVIDERS = [")[1].split("]")[0]
            if "var PROVIDERS = [" in main_src else False,
        "entrée MAC_AUTH": "var HERMES_AUTH = {" in main_src,
        "déconnexion exemptée": "signOutSkipsStatus: true" in main_src,
        "lecteur d'usage": "async function hermesTokensUsage" in main_src,
        "usage branché": 'provider === "hermes") return await hermesTokensUsage' in main_src,
        "aucun doublon hermesStatus": main_src.count("function hermesStatus(") == 1,
    }
    for name, ok in checks.items():
        check(name, ok)

# 7. Le patcheur est idempotent (empreinte à jour) -------------------------
state = Path.home() / ".doan-hermes" / "state.json"
if state.exists() and (RESOURCES / "app.asar").exists():
    try:
        import hashlib
        h = hashlib.sha256()
        with (RESOURCES / "app.asar").open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        patched = json.loads(state.read_text(encoding="utf-8")).get("patched_sha256")
        check("empreinte du patch à jour", patched == h.hexdigest())
    except (OSError, json.JSONDecodeError) as exc:
        check("empreinte du patch", False, str(exc)[:120])
else:
    check("état du patcheur", False, "state.json absent — lancer doan_repatch.py")

# 8. Le cron de repatch existe --------------------------------------------
cron_dir = Path(os.environ.get("HERMES_HOME", "")) / "cron"
if cron_dir.is_dir():
    found = any("doan_autopatch" in p.read_text(encoding="utf-8", errors="replace")
                for p in cron_dir.rglob("*.json") if p.is_file())
    check("cron de repatch", found)

# 9. Une fenêtre Doan visible n'est pas forcément lisible -------------------
# Une fenêtre minimisée occupe le rectangle (-32000, -32000) : les outils de
# capture n'en rapportent que les trois boutons système, ce qui ressemble
# exactement à une application vide. Ce faux positif a déjà coûté plusieurs
# cycles de diagnostic — on l'annonce explicitement.
if sys.platform == "win32":
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        windows: list[tuple[str, bool, int]] = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
        def _enum(hwnd, _lparam):
            title = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, title, 256)
            if title.value == "Doan Design":
                rc = wintypes.RECT()
                user32.GetWindowRect(hwnd, ctypes.byref(rc))
                windows.append((title.value, bool(user32.IsIconic(hwnd)), rc.left))
            return True

        user32.EnumWindows(_enum, 0)
        if windows:
            minimized = [w for w in windows if w[1] or w[2] <= -30000]
            check("fenêtre Doan lisible", not minimized,
                  "fenêtre minimisée : une capture ne montrerait que les boutons "
                  "système et ressemblerait à un écran vide")
        else:
            say("Doan n'est pas lancé (rien à vérifier côté fenêtre)")
    except OSError:
        say("vérification de fenêtre indisponible")

# 10. Les scripts du cron sont bien la version de travail ------------------
# `hermes/scripts` est ce que le cron exécute ; la copie de travail vit dans
# `Vibe coding/doan-hermes`. Une dérive entre les deux fait tourner un patcheur
# périmé sans le dire — exactement ce qui a laissé le cron sans MCP_PROVIDERS.
WORK_COPY = Path.home() / "Vibe coding" / "doan-hermes"
if WORK_COPY.is_dir():
    import hashlib

    def _digest(path: Path) -> str:
        h = hashlib.sha256()
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()

    here = Path(__file__).resolve().parent
    stale = [n for n in ("doan_repatch.py", "doan_autopatch.py", "doan_selftest.py")
             if (WORK_COPY / n).exists() and (here / n).exists()
             and _digest(WORK_COPY / n) != _digest(here / n)]
    check("scripts du cron à jour", not stale,
          f"dérive avec la copie de travail : {', '.join(stale)}")

# Résumé -------------------------------------------------------------------
if problems:
    print(f"Auto-test Doan : {len(problems)} problème(s) sur {checked} vérifications")
    for p in problems:
        print("  -", p)
    sys.exit(1)

say(f"{checked} vérifications, tout est bon")
sys.exit(0)
