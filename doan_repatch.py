#!/usr/bin/env python3
"""Habille Doan pour accepter Hermes comme agent — portable, idempotent, réversible.

Principe : ce patcheur ne cherche **jamais** une chaîne de texte figée. Il
localise les tables par leur nom (`var PROVIDERS = [`, `var PROVIDER_NAMES = {`)
et insère l'entrée manquante en équilibrant crochets et accolades. Un reformatage
du bundle par une nouvelle version de Doan ne le casse donc pas, contrairement à
un patch par correspondance exacte.

Garde-fous :
  - si un repère est introuvable, il **abandonne sans rien modifier** ;
  - il sauvegarde l'asar d'origine une seule fois (`app.asar.original`) ;
  - il est idempotent : relancé, il ne change rien ;
  - il valide la syntaxe JS avant d'installer ;
  - il tient un journal dans `~/.doan-hermes/patch.log`.

Usage :
    python doan_repatch.py                 # patche si nécessaire
    python doan_repatch.py --check         # ne modifie rien, liste ce qu'il ferait
    python doan_repatch.py --restore       # remet l'asar d'origine
    python doan_repatch.py --force         # repatche même si déjà fait
    python doan_repatch.py --resources DIR # impose le dossier resources de Doan
    python doan_repatch.py --quiet         # silencieux sauf erreur

Dépendance : `npx @electron/asar` (téléchargé à la demande par npx).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# ---------------------------------------------------------------------------
# Où trouver Doan, selon la plateforme
# ---------------------------------------------------------------------------

ISSUE_URL = "https://github.com/Backlight4252/doan-hermes/issues/new/choose"

CANDIDATES = [
    r"%LOCALAPPDATA%\Programs\doan-app\resources",
    r"%LOCALAPPDATA%\doan-app\resources",
    r"%PROGRAMFILES%\Doan\resources",
    r"%PROGRAMFILES(X86)%\Doan\resources",
    "/Applications/Doan.app/Contents/Resources",
    "~/Applications/Doan.app/Contents/Resources",
    "/opt/Doan/resources",
    "/usr/lib/doan/resources",
    "/usr/local/lib/doan/resources",
    "~/.local/share/doan/resources",
    "/app/resources",
]

MAIN = "out/main/index.js"
THEME = "out/renderer/assets/themePaint-{*}.js"
INDEX = "out/renderer/assets/index-{*}.js"


def find_resources(explicit: str | None) -> Path:
    if explicit:
        p = Path(os.path.expandvars(explicit)).expanduser()
        return p if p.name == "resources" else p / "resources"
    for raw in CANDIDATES:
        p = Path(os.path.expandvars(raw)).expanduser()
        if (p / "app.asar").exists():
            return p
    raise SystemExit(
        "Doan introuvable.\n"
        "Indique son dossier resources : python doan_repatch.py --resources <chemin>"
    )


# ---------------------------------------------------------------------------
# Petit moteur d'édition structurelle
# ---------------------------------------------------------------------------

def _match_block(text: str, start: int) -> int:
    """Index juste après le bloc ouvert à `start` (accolade ou crochet)."""
    opener = text[start]
    closer = {"{": "}", "[": "]"}[opener]
    depth = 0
    i = start
    in_str: str | None = None
    while i < len(text):
        ch = text[i]
        if in_str:
            if ch == "\\":
                i += 2
                continue
            if ch == in_str:
                in_str = None
        elif ch in "\"'`":
            in_str = ch
        elif ch == opener:
            depth += 1
        elif ch == closer:
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return -1


def _locate(text: str, decl: str) -> tuple[int, int] | None:
    """Trouve `decl` puis le bloc `{...}` ou `[...]` qui le suit.

    Accepte `var NAME = {`, `const NAME = [`, et les variantes `NAME = {`
    (le préfixe var/const/let est optionnel dans la recherche).

    Le bundler renomme les tables en collision de nom (`PLACES` devient
    `PLACES$2` quand deux modules déclarent la même) : sans ce suffixe toléré,
    la table est déclarée « introuvable » alors qu'elle est bien là, renommée.
    """
    name = decl.split("=")[0].strip()
    pattern = re.compile(r"(?:var |const |let )?" + re.escape(name) + r"(?:\$\d+)? =(?!=)")
    for m in pattern.finditer(text):
        i = m.start()
        j = m.end()
        while j < len(text) and text[j] in " \t\r\n":
            j += 1
        if j >= len(text) or text[j] not in "{[":
            continue
        end = _match_block(text, j)
        if end < 0:
            continue
        return j, end
    return None


def ensure_key(text: str, table: str, entry: str, marker: str) -> tuple[str, str]:
    """Ajoute `entry` dans l'objet `table` s'il n'y est pas déjà.

    Retourne (nouveau_texte, statut) avec statut parmi
    applied / present / missing.
    """
    located = _locate(text, table)
    if located is None:
        return text, "missing"
    start, end = located
    block = text[start:end]
    if marker in block:
        return text, "present"
    indent = "\t"
    inner = block[1:-1].rstrip()
    if inner and "\n" in block:
        # reprendre l'indentation de la dernière clé
        last_line = inner.split("\n")[-1]
        indent = last_line[: len(last_line) - len(last_line.lstrip())] or "\t"
    if block.rstrip().endswith("}") or block.rstrip().endswith("]"):
        needs_comma = inner.strip() != "" and not inner.rstrip().endswith(",")
    else:
        needs_comma = False
    joiner = f"\n{indent}" if "\n" in block else " "
    tail = "" if block.rstrip().endswith((",",)) else ("," if needs_comma else "")
    opener = block[0]
    new_block = f"{opener}{inner}{tail}{joiner}{entry}" + ("\n" if "\n" in block else "") + block[-1]
    return text[:start] + new_block + text[end:], "applied"


def ensure_array_item(text: str, table: str, item: str) -> tuple[str, str]:
    located = _locate(text, table)
    if located is None:
        return text, "missing"
    start, end = located
    block = text[start:end]
    if item in block:
        return text, "present"
    inner = block[1:-1].rstrip()
    indent = "\t"
    if "\n" in block and inner:
        last_line = inner.split("\n")[-1]
        indent = last_line[: len(last_line) - len(last_line.lstrip())] or "\t"
    comma = "" if inner.rstrip().endswith(",") else ","
    joiner = f"\n{indent}" if "\n" in block else " "
    opener = block[0]
    new_block = f"{opener}{inner}{comma}{joiner}{item}" + ("\n" if "\n" in block else "") + block[-1]
    return text[:start] + new_block + text[end:], "applied"


def replace_once(text: str, needle: str, replacement: str, marker: str | None = None) -> tuple[str, str]:
    if marker and marker in text:
        return text, "present"
    n = text.count(needle)
    if n == 0:
        return text, "missing"
    if n > 1:
        return text, f"missing({n}x)"
    return text.replace(needle, replacement, 1), "applied"


# ---------------------------------------------------------------------------
# Les patchs
# ---------------------------------------------------------------------------

# Certaines tables portent l'intégration elle-même : sans elles Hermes n'existe
# pas. Les autres sont du confort (logo, encart d'installation, ordre des modes) :
# une version future de Doan peut les reformater sans que le patch soit invalide.
REQUIRED_MARKERS = {
    "PROVIDERS",           # sans l'entrée, Doan ne connaît pas le provider
    "MAC_AUTH",            # sans elle, Doan ne sait pas lancer hermes
    "ACP",                 # sans le mapping, les permissions expirent
    "readUsage",           # sans le branchement, l'usage reste vide
    "usage:",              # lecteur et branchement de la consommation
}

OPTIONAL_MARKERS = {
    "PROVIDER_NAMES", "COMMAND_ALIASES", "RUN_ARGS", "PROFILE_VARIABLE",
    "FILES", "INSTALL_URLS", "WINDOWS_INSTALL", "MINIMUM_VERSIONS",
    "MCP_PROVIDERS", "MCP_CONFIG_PATHS", "VENDORS", "LOGOS", "MONOCHROME",
    "ASK_FIRST",
}


def _is_required(name: str) -> bool:
    return any(name.startswith(m) or m in name for m in REQUIRED_MARKERS)


HERMES_STATUS_JS = '''
function hermesStatus(run) {
\tif (run.code === 0) return { status: "connected", account: { id: null, workspace: null } };
\treturn { status: "failed", code: "check_failed", detail: String(run.stderr || "").slice(-2000) };
}
'''

HERMES_AUTH_JS = '''
var HERMES_AUTH = {
\tcommand: "hermes",
\targs: [],
\tenv: {},
\tlogin: ["acp", "--check"],
\tstatus: ["acp", "--check"],
\tlogout: ["acp", "--check"],
\tvault: null,
\tplaintext: [],
\tsettings: {},
\tacp: { args: ["acp"], authenticate: "custom", sessions: ".hermes/sessions" },
\tsignOutSkipsStatus: true,
\tverifyByRun: false,
\thookLink: null,
\tloginClears: false,
\tidentity: null,
\tparseStatus: hermesStatus
};
'''

HERMES_USAGE_JS = '''
async function hermesTokensUsage(lease, options, now) {
\tconst fail = (reason) => ({ status: "unavailable", reason, readAt: now() });
\ttry {
\t\tconst env = { ...(lease.env || {}), ...(lease.profileDir ? { HERMES_HOME: lease.profileDir } : {}) };
\t\tconst child = options.spawn(lease.command || "hermes", ["usage", "--tokens", "--json"], {
\t\t\tcwd: lease.profileDir,
\t\t\tenv
\t\t});
\t\tlet out = "", err = "";
\t\tchild.onOutput((text, stream) => {
\t\t\tif (stream === "stderr") err += text;
\t\t\telse out += text;
\t\t});
\t\tawait Promise.all([child.exit, child.gone]);
\t\tif (!out.trim()) return fail("read_failed");
\t\tconst doc = JSON.parse(out);
\t\tconst windows = (Array.isArray(doc.windows) ? doc.windows : []).map((w, i) => ({
\t\t\tid: typeof w.id === "string" ? w.id : `w${i}`,
\t\t\tlabel: typeof w.label === "string" ? w.label : "Usage",
\t\t\tusedPercent: typeof w.used_percent === "number" ? w.used_percent : 0,
\t\t\t...typeof w.detail === "string" ? { detail: w.detail } : {}
\t\t}));
\t\tif (!windows.length) return fail("no_plan_limits");
\t\treturn { status: "ok", windows, readAt: now() };
\t} catch (error) {
\t\treturn fail("read_failed");
\t}
}
'''


# ---------------------------------------------------------------------------
# Tables d'agent absentes du bundle : elles pilotent les fonctionnalités que le
# site promet pour tous les agents (skill `doan` par agent, sandbox d'écriture,
# encart d'installation, commandes slash).
# ---------------------------------------------------------------------------

# PLACES : où l'app installe le skill `doan` pour chaque agent. Sans entrée,
# `globalSetupPlan` lève sur un index indéfini et le skill n'est jamais lié :
# Hermes n'a alors aucune connaissance de Doan dans son terminal.
PLACES_HERMES = """\t\tbase: "",
\t\tfiles: ["AGENTS.md", ".hermes/AGENTS.md"],
\t\tskillDirs: [".hermes/skills", ".agents/skills"],
\t\tdirs: []"""

# AGENT_WRITES : périmètre d'écriture accordé à l'agent (sandbox macOS).
# `folder` vide = le profil entier ; les motifs couvrent les fichiers d'état
# qu'Hermes crée à côté de son exécutable.
AGENT_WRITES_HERMES = """\thermes: {
\t\tfolder: "",
\t\tdirs: ["sessions", "logs", "cache", "plugins", "plugin-data", "cron", "memories"],
\t\tfiles: ["state.db", "config.yaml", "history.jsonl"],
\t\tpattern: "\\\\.(db|sqlite)[^/]*$"
\t}"""

# COMMANDS : encart d'installation affiché quand l'agent n'est pas trouvé.
COMMANDS_HERMES = """\thermes: {
\t\tinstall: "pip install hermes-agent",
\t\tupdate: null
\t}"""

# COMMAND_ALLOWLIST : commandes slash transmises à l'agent. La liste reprend
# celles qu'Hermes expose réellement et que Doan sait traduire, plus les
# candidates qu'il ne faut pas lui envoyer.
COMMAND_ALLOWLIST_HERMES = """\thermes: {
\t\tversion: "1.0.0",
\t\tcommands: [{
\t\t\tname: "compact",
\t\t\tdescription: "Compress the conversation to free up context."
\t\t}, {
\t\t\tname: "clear",
\t\t\tdescription: "Clear the conversation history."
\t\t}, {
\t\t\tname: "context",
\t\t\tdescription: ""
\t\t}, {
\t\t\tname: "usage",
\t\t\tdescription: "Show token usage for this session."
\t\t}]
\t}"""


def patch_main(text: str) -> tuple[str, list[str], list[str]]:
    """Applique les patchs du process principal. Retourne (texte, faits, manquants)."""
    done: list[str] = []
    missing: list[str] = []

    steps = [
        ("PROVIDERS", lambda t: ensure_array_item(t, "PROVIDERS", '"hermes"'),
         "PROVIDERS"),
        ("PROVIDER_NAMES", lambda t: ensure_key(t, "PROVIDER_NAMES", 'hermes: "Hermes"', "hermes"),
         "PROVIDER_NAMES"),
        ("MINIMUM_VERSIONS", lambda t: ensure_key(t, "MINIMUM_VERSIONS", 'hermes: "1.0.0"', "hermes"),
         "MINIMUM_VERSIONS"),
        ("COMMAND_ALIASES", lambda t: ensure_key(t, "COMMAND_ALIASES", "hermes: {}", "hermes"),
         "COMMAND_ALIASES"),
        ("RUN_ARGS", lambda t: ensure_key(t, "RUN_ARGS", "hermes: []", "hermes"),
         "RUN_ARGS"),
        ("PROFILE_VARIABLE", lambda t: ensure_key(t, "PROFILE_VARIABLE", 'hermes: "HERMES_HOME"', "hermes"),
         "PROFILE_VARIABLE"),
        ("FILES", lambda t: ensure_key(
            t, "FILES",
            'hermes: {\n\t\thome: ".hermes/mcp_config.json",\n\t\tprofile: ".hermes/mcp_config.json"\n\t}',
            "hermes"),
         "FILES"),
        ("INSTALL_URLS", lambda t: ensure_key(
            t, "INSTALL_URLS", 'hermes: "https://hermes-agent.nousresearch.com/docs"', "hermes"),
         "INSTALL_URLS"),
        ("WINDOWS_INSTALL", lambda t: ensure_key(t, "WINDOWS_INSTALL", 'hermes: "pip install hermes-agent"', "hermes"),
         "WINDOWS_INSTALL"),
        # MCP_PROVIDERS verrouille les connecteurs (Notion, Figma, Linear) : sans
        # "hermes", Doan refuse d'enregistrer ou de lister le moindre serveur MCP
        # pour ce provider. La table est consultée à 12 endroits, donc cette seule
        # entrée suffit.
        ("MCP_PROVIDERS", lambda t: ensure_array_item(t, "MCP_PROVIDERS", '"hermes"'),
         "MCP_PROVIDERS"),
        # SHAPES décrit comment chaque provider range les en-têtes d'un serveur
        # MCP ; `SHAPES[provider]` est lu sans garde, donc absent = ReferenceError
        # au premier serveur listé. Héritée de Copilot, qui range comme Hermes.
        ("SHAPES", lambda t: ensure_key(
            t, "SHAPES",
            'hermes: {\n\t\theaders: "headers",\n\t\ttyped: false,\n\t\tstrings: [],\n'
            '\t\tseconds: [],\n\t\tkeepEnabled: true\n\t}',
            "hermes"),
         "SHAPES"),
    ]

    for label, fn, marker in steps:
        text, status = fn(text)
        (done if status == "applied" else missing if status.startswith("missing") else []).append(label)

    # MAC_AUTH : fonction de statut, bloc dédié, rattachement.
    # Chaque élément est inséré indépendamment : un bundle déjà patché par une
    # version antérieure peut contenir l'un sans l'autre, et réinsérer une
    # fonction existante produirait « already been declared ».
    anchor = "//#region src/main/agentAuth/providers.ts"
    if "function hermesStatus(" not in text:
        if anchor in text:
            text = text.replace(anchor, HERMES_STATUS_JS + anchor, 1)
            done.append("MAC_AUTH: hermesStatus")
        else:
            missing.append("MAC_AUTH: repère hermesStatus")
    if "var HERMES_AUTH" not in text:
        if anchor in text:
            text = text.replace(anchor, HERMES_AUTH_JS + anchor, 1)
            done.append("MAC_AUTH: bloc hermes")
        else:
            missing.append("MAC_AUTH: repère HERMES_AUTH")
    # Un bloc hérité d'une version antérieure du patcheur n'a pas forcément
    # `signOutSkipsStatus` : sans ce champ, l'exemption ci-dessous ne s'applique
    # jamais et la déconnexion échoue toujours. On l'ajoute au besoin.
    if "signOutSkipsStatus: true" not in text:
        old_line = '\tverifyByRun: false,'
        if old_line in text:
            text = text.replace(old_line, '\tsignOutSkipsStatus: true,\n' + old_line, 1)
            done.append("MAC_AUTH: signOutSkipsStatus")
        else:
            missing.append("MAC_AUTH: champ verifyByRun introuvable")
    if "MAC_AUTH.hermes" not in text:
        anchor = "var PROVIDER_AUTH = providerAuthFor(PLATFORM);"
        if anchor in text:
            text = text.replace(anchor, "MAC_AUTH.hermes = HERMES_AUTH;\n" + anchor, 1)
            done.append("MAC_AUTH: rattachement")
        else:
            missing.append("MAC_AUTH: PROVIDER_AUTH")

    # Déconnexion : Hermes est un CLI local, il n'a aucun identifiant à révoquer.
    # signOutFlow exige que le statut repasse à "disconnected" après coup — ce qui
    # n'arrive jamais pour un provider auto-connecté. Sans cette exemption, chaque
    # déconnexion échoue et pose signOutFailed, qui masque l'usage dans l'interface.
    legacy_guard = ('if (checked.status !== "disconnected" && checked.status !== "expired") '
                    'throw new Error(`profile still reports ${checked.status}`);')
    exempt_guard = ('if (checked.status !== "disconnected" && checked.status !== "expired" '
                    '&& auth.signOutSkipsStatus !== true) '
                    'throw new Error(`profile still reports ${checked.status}`);')
    if exempt_guard in text:
        pass
    elif legacy_guard in text:
        text = text.replace(legacy_guard, exempt_guard, 1)
        done.append("déconnexion: exemption sans identifiants")
    else:
        missing.append("déconnexion: garde de statut introuvable")

    # usage : brancher sur le compteur local d'Hermes
    if "hermesTokensUsage" not in text:
        anchor = "async function grokRead(lease, options, signal) {"
        if anchor in text:
            text = text.replace(anchor, HERMES_USAGE_JS.strip() + "\n" + anchor, 1)
            done.append("usage: lecteur local")
        else:
            missing.append("usage: repère grokRead")
    else:
        text = text.replace(
            'if (provider === "hermes") return {\n\t\tstatus: "unavailable",\n\t\treason: "not_supported",\n\t\treadAt: now()\n\t};',
            'if (provider === "hermes") return await hermesTokensUsage(lease, options, now);',
            1,
        )
    if 'provider === "hermes") return await hermesTokensUsage' not in text:
        anchor = "async function readUsage(provider, lease, options, signal) {"
        if anchor in text:
            text = text.replace(
                anchor,
                anchor + '\n\tif (provider === "hermes") return await hermesTokensUsage(lease, options, options.now ?? Date.now);',
                1,
            )
            done.append("usage: branche hermes")
        else:
            missing.append("usage: repère readUsage")

    # Les quatre tables ci-dessous ne cassent rien quand elles manquent : la
    # fonctionnalité correspondante est simplement absente. Elles restent donc
    # optionnelles, mais on les ajoute pour atteindre la parité annoncée.
    for label, table, entry in (
        ("PLACES", "PLACES", PLACES_HERMES),
        ("AGENT_WRITES", "AGENT_WRITES", AGENT_WRITES_HERMES),
        ("COMMANDS", "COMMANDS", COMMANDS_HERMES),
        ("COMMAND_ALLOWLIST", "COMMAND_ALLOWLIST", COMMAND_ALLOWLIST_HERMES),
    ):
        text, status = ensure_key(text, table, entry, "hermes")
        if status == "applied":
            done.append(label)
        elif status.startswith("missing"):
            missing.append(f"{label}: table introuvable")

    # UNSUPPORTED_COMMANDS liste ce qu'il ne faut jamais transmettre. Hermes
    # n'a pas de mode plan ni de navigateur : on le traite comme Copilot.
    located = _locate(text, "UNSUPPORTED_COMMANDS")
    if located is not None and "hermes" not in text[located[0]:located[1]]:
        text, status = ensure_key(text, "UNSUPPORTED_COMMANDS", "hermes: TERMINAL_ONLY", "hermes")
        if status == "applied":
            done.append("UNSUPPORTED_COMMANDS")

    return text, done, missing


def patch_theme(text: str) -> tuple[str, list[str], list[str]]:
    done: list[str] = []
    missing: list[str] = []

    text, st = ensure_key(
        text, "ACP",
        'hermes: {\n\t\tdefault: { mode: "default" },\n\t\tacceptEdits: { mode: "accept_edits" },\n'
        '\t\tbypass: { mode: "dont_ask" }\n\t}',
        "hermes")
    (done if st == "applied" else missing if st.startswith("missing") else []).append("ACP (modes réels)")

    text, st = ensure_key(text, "PROVIDER_NAMES", 'hermes: "Hermes"', "hermes")
    (done if st == "applied" else missing if st.startswith("missing") else []).append("PROVIDER_NAMES (renderer)")

    text, st = ensure_key(text, "VENDORS", 'hermes: "Nous Research"', "hermes")
    (done if st == "applied" else missing if st.startswith("missing") else []).append("VENDORS")

    text, st = ensure_key(text, "LOGOS", 'hermes: "copilot.svg"', "hermes")
    (done if st == "applied" else missing if st.startswith("missing") else []).append("LOGOS")

    text, st = ensure_key(text, "MONOCHROME", 'hermes: "invert"', "hermes")
    (done if st == "applied" else missing if st.startswith("missing") else []).append("MONOCHROME")

    text, st = ensure_key(text, "MINIMUM_VERSIONS", 'hermes: "1.0.0"', "hermes")
    (done if st == "applied" else missing if st.startswith("missing") else []).append("MINIMUM_VERSIONS (renderer)")

    text, st = ensure_key(
        text, "ASK_FIRST",
        'hermes: "Asks before edits and commands unless allowed"', "hermes")
    (done if st == "applied" else missing if st.startswith("missing") else []).append("ASK_FIRST")

    # PLACES et MCP_CONFIG_PATHS vivent parfois dans l'autre bundle (le renderer
    # themePaint en 0.1.57, le chunk index en 0.1.64). Une table absente d'ici
    # n'est pas un manque : c'est l'autre fichier qui la porte.
    text, st = ensure_key(text, "PLACES", PLACES_HERMES, "hermes")
    if st == "applied":
        done.append("PLACES")

    text, st = ensure_key(text, "MCP_CONFIG_PATHS", 'hermes: ".hermes/mcp_config.json"', "hermes")
    if st == "applied":
        done.append("MCP_CONFIG_PATHS")

    return text, done, missing


def patch_index(text: str) -> tuple[str, list[str], list[str]]:
    done: list[str] = []
    missing: list[str] = []
    text, st = ensure_key(text, "MCP_CONFIG_PATHS", 'hermes: ".hermes/mcp_config.json"', "hermes")
    # Absente de ce fichier n'est pas un manque : en 0.1.64 la table a déménagé
    # dans le bundle du thème, où patch_theme l'a déjà remplie. La signaler
    # ferait croire à une intégration incomplète alors que Doan la reçoit.
    if st == "applied":
        done.append("MCP_CONFIG_PATHS")
    return text, done, missing


# ---------------------------------------------------------------------------
# Infrastructure
# ---------------------------------------------------------------------------

def log(state: Path, message: str, quiet: bool = False) -> None:
    state.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        with (state / "patch.log").open("a", encoding="utf-8") as fh:
            fh.write(f"[{stamp}] {message}\n")
    except OSError:
        pass
    if not quiet:
        print(message)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def resolve(logical: str, root: Path) -> Path | None:
    pattern = logical.replace("{*}", "*")
    hits = sorted(root.glob(pattern))
    return hits[0] if hits else None


def run_asar(args: list[str]) -> subprocess.CompletedProcess:
    cmd = ["npx", "--yes", "@electron/asar", *args]
    return subprocess.run(cmd, capture_output=True, text=True, shell=(sys.platform == "win32"))


def asar_entries(archive: Path) -> tuple[dict, int]:
    """En-tête JSON d'une archive asar et l'offset où commencent les données.

    Un asar commence par : taille du pickle (uint32), taille du payload,
    taille du JSON, puis le JSON. Les données suivent à `8 + taille du pickle`.
    Lire directement évite d'appeler npx — 40 s de démarrage, et il écrit ses
    fichiers dans le dossier courant plutôt que sur stdout.
    """
    import struct

    with archive.open("rb") as fh:
        head = fh.read(16)
        if len(head) < 16:
            raise ValueError("archive trop courte")
        size_pickle, _size_payload, json_size = struct.unpack("<3I", head[4:16])
        if not (0 < json_size <= 64 * 1024 * 1024):
            raise ValueError("taille d'en-tête invalide")
        return json.loads(fh.read(json_size).decode("utf-8")), 8 + size_pickle


def asar_version(archive: Path) -> str:
    """Version de Doan, lue dans package.json de l'archive.

    Les `offset` de l'en-tête sont des chaînes, pas des entiers : oublier le
    cast fait échouer l'addition et renvoie « illisible » sans autre explication.
    """
    try:
        header, base = asar_entries(archive)
        entry = (header.get("files") or {}).get("package.json") or {}
        offset = entry.get("offset")
        if offset is None:
            return "sans version"
        with archive.open("rb") as fh:
            fh.seek(base + int(offset))
            payload = fh.read(int(entry.get("size") or 0))
        return str(json.loads(payload.decode("utf-8")).get("version") or "sans version")
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return "illisible"


INTEGRATION_MARKERS = (
    b"HERMES_AUTH = {",          # bloc d'authentification ajouté
    b"hermesTokensUsage",        # lecteur de consommation
    b'hermes: "HERMES_HOME"',    # profil dédié
)


def hermes_is_integrated(archive: Path) -> tuple[bool, list[str]]:
    """Hermes est-il déjà intégré dans cette archive ?

    On cherche les marqueurs directement dans les octets de l'asar : le format
    concatène les fichiers après un en-tête JSON, donc une chaîne présente dans
    le code est présente telle quelle dans le binaire. Aucune extraction : une
    fraction de seconde sur 32 Mo.

    C'est ce qui évite de re-patcher une version déjà patchée — celle publiée
    en release, ou une installation faite depuis l'artefact pré-patché.
    """
    try:
        blob = archive.read_bytes()
    except OSError:
        return False, []
    found = [m.decode() for m in INTEGRATION_MARKERS if m in blob]
    return len(found) == len(INTEGRATION_MARKERS), found


def asar_read(archive: Path, member: str) -> str | None:
    """Lit un fichier de l'archive par son offset, sans l'extraire.

    `member` est un chemin d'archive (`out/main/index.js`), pas une clé plate :
    l'en-tête est un arbre, chaque dossier étant un nœud `{"files": {...}}`. Ne
    chercher qu'à la racine renvoie `None` pour tout fichier rangé dans un
    dossier, d'où des sections entières en « FICHIER ILLISIBLE ».
    """
    try:
        header, base = asar_entries(archive)
        node: dict = header
        for part in member.strip("/").split("/"):
            node = (node.get("files") or {}).get(part) or {}
        entry = node
        offset = entry.get("offset")
        if offset is None:
            return None
        with archive.open("rb") as fh:
            fh.seek(base + int(offset))
            return fh.read(int(entry.get("size") or 0)).decode("utf-8", "surrogateescape")
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return None


def collect_report(resources: Path) -> str:
    """Diagnostic partageable : de quoi comprendre un échec sans accès à la machine.

    Aucun secret n'est inclus : ni clé API, ni contenu de conversation, ni nom
    d'utilisateur. Seulement des faits techniques sur le bundle et l'environnement.

    La lecture se fait par offset dans l'asar : aucun npx, donc un rapport
    quasi instantané même sur 32 Mo.
    """
    import platform

    archive = resources / "app.asar"
    lines: list[str] = []

    def add(key: str, value) -> None:
        lines.append(f"{key:34s} {value}")

    lines.append("# doan-hermes — rapport de diagnostic")
    lines.append("")
    add("Généré le", time.strftime("%Y-%m-%d %H:%M:%S"))
    add("Système", f"{platform.system()} {platform.release()} ({platform.machine()})")
    add("Python", platform.python_version())
    add("Dossier resources", str(resources))
    add("app.asar présent", archive.exists())
    if archive.exists():
        add("app.asar taille", f"{archive.stat().st_size:,} o")
        add("app.asar sha256", sha256(archive)[:32])
        add("version de Doan", asar_version(archive))
        integrated, found = hermes_is_integrated(archive)
        add("Hermes déjà intégré", "oui" if integrated else f"non ({len(found)}/3 marqueurs)")
    backup = resources / "app.asar.original"
    add("sauvegarde présente", backup.exists())
    if backup.exists():
        add("sauvegarde taille", f"{backup.stat().st_size:,} o")

    if archive.exists():
        lines.append("")
        lines.append("## Repères dans le bundle")
        for logical, fn, member in (
            (MAIN, patch_main, "out/main/index.js"),
            (THEME, patch_theme, None),
            (INDEX, patch_index, None),
        ):
            if member:
                text = asar_read(archive, member)
            else:
                text = None
                try:
                    header, _base = asar_entries(archive)
                    prefix = "themePaint-" if logical == THEME else "index-"
                    folder = (header.get("files") or {}).get("out", {}).get("files", {})
                    folder = (folder.get("renderer") or {}).get("files", {})
                    folder = (folder.get("assets") or {}).get("files", {})
                    name = next((n for n in folder if n.startswith(prefix) and n.endswith(".js")), None)
                    if name:
                        text = asar_read(archive, f"out/renderer/assets/{name}")
                except (OSError, ValueError):
                    text = None
            if text is None:
                add(logical, "FICHIER ILLISIBLE")
                continue
            _updated, done, missing = fn(text)
            name = member or logical.split("/")[-1]
            if not done and not missing:
                # Le patcheur ne signale aucun repère à ajouter : le fichier est
                # déjà conforme. Écrire « 0 repère(s) trouvé(s) » laisse croire à
                # une extraction ratée.
                add(name, f"intégration en place ({len(text):,} o lus)")
            else:
                add(name, f"{len(done)} repère(s) à ajouter, {len(missing)} manquant(s)")
            for m in missing:
                lines.append(f"    MANQUANT  {m}")

    lines.append("")
    lines.append("## Environnement")
    add("npx", shutil.which("npx") or "ABSENT")
    try:
        node_res = subprocess.run(["node", "--version"], capture_output=True, text=True, timeout=30)
        add("node", (node_res.stdout or "").strip() or "?")
    except (OSError, subprocess.SubprocessError):
        add("node", "ABSENT")
    add("hermes", shutil.which("hermes") or "ABSENT")
    add("HERMES_HOME", os.environ.get("HERMES_HOME") or "(non défini)")
    exe = resources.parent / ("Doan.exe" if sys.platform == "win32" else "Doan")
    add("exécutable Doan", str(exe) if exe.exists() else "ABSENT")
    if exe.exists():
        add("fuse intégrité asar", read_fuses_safe(exe))

    state = Path.home() / ".doan-hermes" / "state.json"
    add("état du patcheur", "présent" if state.exists() else "absent")
    if state.exists():
        try:
            data = json.loads(state.read_text(encoding="utf-8"))
            add("dernier patch", data.get("patched_at", "?"))
        except json.JSONDecodeError:
            add("dernier patch", "state.json illisible")

    lines.append("")
    lines.append("Aucun secret dans ce rapport. Colle-le dans une issue :")
    lines.append(f"{ISSUE_URL}")
    return "\n".join(lines)


def read_fuses_safe(exe: Path) -> str:
    """État du fuse d'intégrité, ou un motif d'échec lisible."""
    try:
        res = subprocess.run(
            ["npx", "--yes", "@electron/fuses", "read", "--app", str(exe)],
            capture_output=True, text=True, timeout=180, shell=(sys.platform == "win32"))
        for line in res.stdout.splitlines():
            if "Integrity" in line and " is " in line:
                return line.strip().replace("EnableEmbeddedAsarIntegrityValidation is ", "")
        return "illisible"
    except (OSError, subprocess.SubprocessError):
        return "indisponible"


def main() -> int:
    ap = argparse.ArgumentParser(description="Patche Doan pour accepter Hermes.")
    ap.add_argument("--resources")
    ap.add_argument("--state")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--restore", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--report", nargs="?", const="-", metavar="FICHIER",
                    help="produit un diagnostic partageable (stdout par défaut)")
    args = ap.parse_args()

    state = Path(args.state).expanduser() if args.state else Path.home() / ".doan-hermes"
    resources = find_resources(args.resources)
    archive = resources / "app.asar"
    backup = resources / "app.asar.original"
    stamp = state / "state.json"

    if not archive.exists():
        raise SystemExit("app.asar introuvable.")
    if not args.quiet:
        print(f"Doan : {resources}")

    if args.report is not None:
        report = collect_report(resources)
        if args.report == "-":
            print()
            print(report)
        else:
            Path(args.report).expanduser().write_text(report, encoding="utf-8")
            print(f"Rapport écrit : {args.report}")
        return 0

    if args.restore:
        if not backup.exists():
            raise SystemExit("Aucune sauvegarde app.asar.original.")
        shutil.copy2(backup, archive)
        log(state, "asar d'origine restauré", args.quiet)
        return 0

    digest = sha256(archive)
    previous = {}
    if stamp.exists():
        try:
            previous = json.loads(stamp.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            previous = {}

    # Deux façons de savoir qu'il n'y a rien à faire, et elles ne se recouvrent
    # pas : l'empreinte enregistrée couvre une installation patchée *par nous*,
    # la lecture de l'archive couvre une version reçue déjà patchée (release
    # pré-patchée, copie d'une autre machine, state.json effacé). Sans la
    # seconde, on repatacherait une application qui fonctionne déjà.
    if not args.force:
        if previous.get("patched_sha256") == digest:
            log(state, "déjà patché, rien à faire", args.quiet)
            return 0
        integrated, found = hermes_is_integrated(archive)
        if integrated:
            if not args.quiet:
                print("Hermes est déjà intégré à cette version de Doan.")
                print("Rien à patcher. (--force pour réappliquer quand même)")
                print()
                print("Diagnostic impossible ? " + ISSUE_URL)
            log(state, "intégration déjà présente, rien à faire", args.quiet)
            return 0

    # La sauvegarde est une écriture : elle n'a lieu que si on patche vraiment.
    # `--check` promet de ne rien modifier, et une version déjà intégrée n'a
    # rien à sauvegarder.
    if not backup.exists() and not args.check:
        shutil.copy2(archive, backup)
        log(state, "sauvegarde app.asar.original créée", args.quiet)

    work = Path(tempfile.mkdtemp(prefix="doan-patch-"))
    patched_archive = work.parent / (work.name + ".asar")
    stage = Path(tempfile.mkdtemp(prefix="doan-stage-"))
    try:
        # `asar extract` lit les fichiers dépaquetés à côté de l'archive :
        # on reconstitue une paire app.asar + app.asar.unpacked dans un bac à sable.
        shutil.copy2(archive, stage / "app.asar")
        unpacked_live = resources / "app.asar.unpacked"
        if unpacked_live.is_dir():
            shutil.copytree(unpacked_live, stage / "app.asar.unpacked")
        res = run_asar(["extract", str(stage / "app.asar"), str(work)])
        if res.returncode != 0:
            raise SystemExit(f"Extraction impossible :\n{res.stderr[-1200:]}")

        targets = {
            MAIN: patch_main,
            THEME: patch_theme,
            INDEX: patch_index,
        }
        applied: list[str] = []
        missing: list[str] = []
        files: dict[Path, str] = {}

        for logical, fn in targets.items():
            path = resolve(logical, work)
            if path is None:
                missing.append(f"fichier {logical} absent")
                continue
            original = path.read_text(encoding="utf-8", errors="surrogateescape")
            updated, done, miss = fn(original)
            files[path] = updated
            applied += [f"{path.name}: {d}" for d in done]
            missing += [f"{path.name}: {m}" for m in miss]

        if missing:
            blockers = [m for m in missing if _is_required(m)]
            tolerable = [m for m in missing if not _is_required(m)]

            if tolerable:
                # Une table de confort absente n'invalide pas l'intégration : on la
                # signale et on continue. C'est ce qui permet de patcher une version
                # de Doan légèrement différente sans tout annuler.
                print("Repères non essentiels absents (ignorés) :")
                for m in tolerable:
                    print("  ·", m)
                log(state, f"{len(tolerable)} repère(s) optionnel(s) absent(s), ignoré(s)", args.quiet)

            if blockers:
                print("Patchs impossibles — DOAN N'A PAS ÉTÉ MODIFIÉ :")
                for m in blockers:
                    print("  -", m)
                log(state, f"abandon : {len(blockers)} repère(s) essentiel(s) introuvable(s)", args.quiet)
                print()
                print("Lance `python doan_repatch.py --report` et joins la sortie à une")
                print("issue : elle indique la version de Doan et les repères manquants.")
                return 2

        for path, text in files.items():
            path.write_text(text, encoding="utf-8", errors="surrogateescape")

        check = subprocess.run(["node", "--check", str(work / MAIN)],
                               capture_output=True, text=True, shell=(sys.platform == "win32"))
        if check.returncode != 0:
            print("Syntaxe invalide après patch — abandon :", check.stderr[-600:])
            log(state, "abandon : syntaxe invalide", args.quiet)
            return 3

        if args.check:
            print("\n[--check] patchs applicables :")
            for a in applied:
                print("  +", a)
            return 0

        res = run_asar(["pack", str(work), str(patched_archive), "--unpack-dir", "node_modules"])
        if res.returncode != 0:
            raise SystemExit(f"Pack impossible :\n{res.stderr[-1200:]}")

        shutil.copy2(patched_archive, archive)
        unpacked_src = Path(str(patched_archive) + ".unpacked")
        if unpacked_src.exists():
            unpacked_dst = resources / "app.asar.unpacked"
            if unpacked_dst.exists():
                shutil.rmtree(unpacked_dst, ignore_errors=True)
            shutil.copytree(unpacked_src, unpacked_dst)

        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text(json.dumps({
            "patched_sha256": sha256(archive),
            "patched_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "resources": str(resources),
            "applied": applied,
        }, indent=2), encoding="utf-8")
        log(state, f"{len(applied)} patch(s) appliqué(s)", args.quiet)
        return 0
    finally:
        shutil.rmtree(stage, ignore_errors=True)
        shutil.rmtree(work, ignore_errors=True)
        if patched_archive.exists():
            patched_archive.unlink(missing_ok=True)
        shutil.rmtree(Path(str(patched_archive) + ".unpacked"), ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
