#!/usr/bin/env python3
"""Installe Hermes comme agent dans Doan — portable Windows / macOS / Linux.

Trois choses, dans l'ordre :
  1. copie les scripts là où un cron peut les exécuter ($HERMES_HOME/scripts) ;
  2. crée le profil Hermes propre à Doan (le point n°1 des « Models unavailable ») ;
  3. applique le patch sur app.asar.

Aucune donnée n'est inventée : si la configuration Hermes existe déjà sur la
machine, elle est reprise comme valeur par défaut. Rien n'est écrit sans que le
dossier cible soit détecté.

    python install.py                 # installation guidée
    python install.py --yes           # accepte les valeurs par défaut
    python install.py --dry-run       # montre le plan, ne touche à rien
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_BASE_URL = "http://127.0.0.1:8000/v1"
DEFAULT_MODEL = "deepseek-v4.1-flash"


# ---------------------------------------------------------------------------
# Détection
# ---------------------------------------------------------------------------

def find_resources(explicit: str | None) -> Path | None:
    if explicit:
        p = Path(os.path.expandvars(explicit)).expanduser()
        return p if p.name == "resources" else p / "resources"
    candidates = [
        r"%LOCALAPPDATA%\Programs\doan-app\resources",
        r"%LOCALAPPDATA%\doan-app\resources",
        r"%PROGRAMFILES%\Doan\resources",
        "/Applications/Doan.app/Contents/Resources",
        "~/Applications/Doan.app/Contents/Resources",
        "/opt/Doan/resources",
        "/usr/lib/doan/resources",
        "/usr/local/lib/doan/resources",
        "~/.local/share/doan/resources",
        "/app/resources",
    ]
    for raw in candidates:
        p = Path(os.path.expandvars(raw)).expanduser()
        if (p / "app.asar").exists():
            return p
    return None


def hermes_home() -> Path:
    env = os.environ.get("HERMES_HOME")
    if env:
        return Path(env).expanduser()
    for raw in ("~/.hermes", "~/AppData/Local/hermes"):
        p = Path(os.path.expandvars(raw)).expanduser()
        if p.exists():
            return p
    return Path.home() / ".hermes"


def read_existing_model() -> tuple[str, str]:
    """Reprend base_url et modèle de la config Hermes si elle existe."""
    cfg = hermes_home() / "config.yaml"
    base, model = DEFAULT_BASE_URL, DEFAULT_MODEL
    if not cfg.exists():
        return base, model
    try:
        import yaml
        data = yaml.safe_load(cfg.read_text(encoding="utf-8", errors="replace")) or {}
        block = data.get("model") or {}
        base = str(block.get("base_url") or base)
        model = str(block.get("default") or model)
    except Exception:
        pass
    return base, model


def hermes_installed() -> bool:
    return shutil.which("hermes") is not None


# ---------------------------------------------------------------------------
# Étapes
# ---------------------------------------------------------------------------

def step_scripts(dest: Path, dry: bool) -> None:
    names = ("doan_repatch.py", "doan_autopatch.py", "doan_selftest.py")
    print(f"[1/3] Scripts -> {dest}")
    if not dry:
        dest.mkdir(parents=True, exist_ok=True)
        for n in names:
            src = HERE / n
            if src.exists():
                shutil.copy2(src, dest / n)
                print(f"      {n}")
    else:
        print("      " + ", ".join(names))


def step_profile(profile: Path, base_url: str, model: str, api_key: str, dry: bool) -> None:
    print(f"[2/3] Profil Hermes de Doan -> {profile}")
    cfg = profile / "config.yaml"

    if cfg.exists() and "model:" in cfg.read_text(encoding="utf-8", errors="replace"):
        print("      déjà configuré, conservé")
        return

    if not api_key:
        print("      ATTENTION : aucune clé API fournie — le profil sera créé sans provider.")
        print("      Le sélecteur affichera « Models unavailable » jusqu'à correction.")

    content = f"""# Profil Hermes dédié à Doan — généré par doan-hermes
_config_version: 61

model:
  default: "{model}"
  provider: "custom"
  base_url: "{base_url}"
  api_key: "{api_key}"

display:
  language: fr

telemetry:
  shared_metrics:
    enabled: false
    send: false

onboarding:
  run: false
"""
    if dry:
        print("      créerait config.yaml")
        return
    profile.mkdir(parents=True, exist_ok=True)
    if cfg.exists() and not (profile / "config.yaml.bak").exists():
        shutil.copy2(cfg, profile / "config.yaml.bak")
    cfg.write_text(content, encoding="utf-8", newline="\n")
    print(f"      config.yaml écrit ({len(content)} o)")


def step_patch(resources: Path, dry: bool) -> int:
    print(f"[3/3] Patch de {resources / 'app.asar'}")
    patcher = HERE / "doan_repatch.py"
    cmd = [sys.executable, str(patcher), "--resources", str(resources), "--force"]
    if dry:
        cmd.insert(2, "--check")
    res = subprocess.run(cmd, text=True)
    return res.returncode


def main() -> int:
    ap = argparse.ArgumentParser(description="Installe Hermes comme agent dans Doan.")
    ap.add_argument("--resources", help="dossier resources de Doan (sinon détection auto)")
    ap.add_argument("--base-url", default=None, help=f"endpoint (défaut : configuration existante ou {DEFAULT_BASE_URL})")
    ap.add_argument("--model", default=None, help=f"modèle (défaut : configuration existante ou {DEFAULT_MODEL})")
    ap.add_argument("--api-key", default=None, help="clé API (sinon reprise de la config Hermes)")
    ap.add_argument("--no-scripts", action="store_true", help="ne pas copier les scripts")
    ap.add_argument("--yes", action="store_true", help="accepter les valeurs par défaut")
    ap.add_argument("--dry-run", action="store_true", help="montrer le plan sans rien écrire")
    args = ap.parse_args()

    print("doan-hermes — installation\n")

    resources = find_resources(args.resources)
    if resources is None:
        print("Doan introuvable. Relancez avec :")
        print("  python install.py --resources /chemin/vers/doan/resources")
        return 2

    if not hermes_installed():
        print("Attention : la commande `hermes` est absente du PATH.")
        print("Doan affichera « Couldn't check your connections » jusqu'à son installation.\n")

    base_url, model = read_existing_model()
    base_url = args.base_url or base_url
    model = args.model or model
    api_key = args.api_key or ""

    if not api_key:
        # reprise depuis la config Hermes existante, sans jamais l'afficher
        try:
            import yaml
            data = yaml.safe_load((hermes_home() / "config.yaml").read_text(
                encoding="utf-8", errors="replace")) or {}
            api_key = str((data.get("model") or {}).get("api_key") or "")
        except Exception:
            api_key = ""

    if not args.yes and not args.dry_run:
        print(f"Endpoint : {base_url}")
        print(f"Modèle   : {model}")
        print(f"Clé API  : {'reprise de la configuration Hermes' if api_key else 'AUCUNE'}")
        print()
        answer = input("Utiliser ces valeurs ? [O/n] ").strip().lower()
        if answer and answer not in ("o", "oui", "y", "yes"):
            base_url = input(f"Endpoint [{base_url}] : ").strip() or base_url
            model = input(f"Modèle [{model}] : ").strip() or model
            api_key = input("Clé API (laisser vide pour conserver) : ").strip() or api_key
        print()

    scripts_dir = hermes_home() / "scripts"
    profile = Path(os.environ.get("APPDATA", str(Path.home()))) / "doan" / "agent-auth" / "profiles" / "hermes"
    if sys.platform == "darwin":
        profile = Path.home() / "Library" / "Application Support" / "doan" / "agent-auth" / "profiles" / "hermes"
    elif sys.platform.startswith("linux"):
        profile = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "doan" / "agent-auth" / "profiles" / "hermes"

    if not args.no_scripts:
        step_scripts(scripts_dir, args.dry_run)
    step_profile(profile, base_url, model, api_key, args.dry_run)
    rc = step_patch(resources, args.dry_run)

    print()
    if rc == 0:
        print("Terminé. Fermez puis relancez Doan.")
        print(f"Vérification : python {scripts_dir / 'doan_selftest.py'}")
        print()
        print("Pour survivre aux mises à jour de Doan, planifiez :")
        print(f"  {scripts_dir / 'doan_autopatch.py'}   (toutes les 6 h)")
    else:
        print(f"Le patch a échoué (code {rc}). Doan n'a pas été modifié.")
        print("Voir le détail ci-dessus : un repère est probablement introuvable")
        print("sur cette version de Doan — ouvrez une issue avec la version concernée.")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
