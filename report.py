#!/usr/bin/env python3
"""Ouvre une issue pré-remplie sur GitHub — avec le diagnostic déjà dedans.

L'utilisateur n'a rien à copier-coller : le script collecte les faits
techniques, choisit la bonne catégorie de formulaire et ouvre le navigateur
sur une issue à moitié remplie. Il relit, il complète sa phrase, il envoie.

    python report.py                     # demande la catégorie
    python report.py --kind install      # saute la question
    python report.py --print             # n'ouvre rien, affiche l'URL

Aucun secret n'est inclus : ni clé API, ni contenu de conversation.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.parse
import webbrowser
from pathlib import Path

REPO = "Backlight4252/doan-hermes"
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

# Chaque catégorie correspond à un formulaire d'issue du dépôt. Le nom du
# template est ce qui décide du formulaire affiché ; le titre et le corps
# arrivent déjà remplis.
KINDS = {
    "install": (
        "bug.yml",
        "Installation",
        "L'installation échoue",
        "python install.py ne va pas au bout, ou Doan ne démarre pas après.",
    ),
    "models": (
        "bug.yml",
        "Modèles",
        'Doan affiche "Models unavailable"',
        "Le sélecteur de modèle reste vide, ou Doan dit qu'il ne supporte pas la version.",
    ),
    "permissions": (
        "bug.yml",
        "Permissions",
        "Les demandes d'édition expirent",
        'Chaque édition finit en "Expired without an answer", ou l\'agent s\'arrête seul.',
    ),
    "usage": (
        "bug.yml",
        "Consommation",
        "La consommation de tokens ne s'affiche pas",
        'Doan affiche "usage unavailable" ou un compteur vide.',
    ),
    "mcp": (
        "bug.yml",
        "Connecteurs",
        "Les connecteurs MCP ne fonctionnent pas",
        "Notion, Figma, Linear ou un serveur HTTPS n'apparaît pas côté Hermes.",
    ),
    "skills": (
        "bug.yml",
        "Skill doan",
        "Le skill doan n'est pas disponible côté Hermes",
        "L'agent en terminal ne connaît pas `doan`, ou le skill n'est pas lié.",
    ),
    "canvas": (
        "bug.yml",
        "Canvas",
        "Un canvas s'affiche mal",
        "Fenêtre vide ou noire, frame qui ne se dessine pas, prototype qui ne se joue pas.",
    ),
    "other": (
        "bug.yml",
        "Autre",
        "Un problème que je n'arrive pas à classer",
        "Décris ce que tu vois ; le diagnostic ci-dessous aidera à trier.",
    ),
    "version": (
        "version.yml",
        "Nouvelle version",
        "Nouvelle version de Doan à supporter",
        "Une mise à jour de Doan a cassé l'intégration et le patcheur refuse de s'appliquer.",
    ),
}

ORDER = ["install", "models", "permissions", "usage", "mcp", "skills", "canvas", "other", "version"]


def diagnostic() -> str:
    """Le même rapport que `doan_repatch.py --report`, en texte brut."""
    try:
        import doan_repatch
        resources = doan_repatch.find_resources(None)
        if resources is None:
            return "### Diagnostic\n\nDoan introuvable sur cette machine."
        return "### Diagnostic\n\n```\n" + doan_repatch.collect_report(resources) + "\n```"
    except Exception as exc:  # noqa: BLE001 — un rapport cassé ne doit pas bloquer
        return f"### Diagnostic\n\nImpossible de collecter le rapport : {exc}"


def ask_kind() -> str:
    print("Quel est le problème ?\n")
    for i, key in enumerate(ORDER, 1):
        title = KINDS[key][2]
        print(f"  {i}. {title}")
    print()
    while True:
        raw = input(f"Numéro [1-{len(ORDER)}, défaut 9] : ").strip()
        if not raw:
            return ORDER[8]
        if raw.isdigit() and 1 <= int(raw) <= len(ORDER):
            return ORDER[int(raw) - 1]
        print("  Réponse attendue : un numéro de la liste.")


def build_url(kind: str, extra: str) -> str:
    template, label, title, body = KINDS[kind]
    text = (f"{body}\n\n"
            f"**Ce que j'ai fait :** {extra or '(à compléter)'}\n\n"
            f"**Ce que j'attendais :** (à compléter)\n\n"
            f"{diagnostic()}\n")
    params = urllib.parse.urlencode({
        "template": template,
        "title": f"[{label}] {title}",
        "body": text,
        "labels": label.lower(),
    })
    return f"https://github.com/{REPO}/issues/new?{params}"


def main() -> int:
    ap = argparse.ArgumentParser(description="Ouvre une issue pré-remplie sur GitHub.")
    ap.add_argument("--kind", choices=ORDER, help="catégorie, sans passer par la question")
    ap.add_argument("--print", action="store_true", help="afficher l'URL sans ouvrir le navigateur")
    ap.add_argument("--what", default="", help="ce que tu faisais au moment du problème")
    args = ap.parse_args()

    kind = args.kind or ask_kind()
    url = build_url(kind, args.what)

    if args.print or not webbrowser.open(url):
        print(url)
        print("\n(Ouvre ce lien dans un navigateur si rien ne s'est passé.)")
    else:
        print("Formulaire ouvert dans le navigateur : relis, complète, envoie.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
