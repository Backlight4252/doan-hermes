# doan-hermes

Utiliser **Hermes** (Nous Research) comme agent dans **Doan** — l'application de design Electron.

Doan ne connaît officiellement que cinq agents : `claude`, `codex`, `grok`, `antigravity`, `copilot`. Ce projet ajoute le sixième, **`hermes`**, de façon réversible et rejouable après chaque mise à jour de Doan.

> Projet indépendant, non affilié à Doan ni à Nous Research. Il modifie localement `app.asar` sur votre machine, avec sauvegarde préalable.

---

## Ce que ça donne

Une fois appliqué, Doan se comporte avec Hermes exactement comme avec les autres agents :

- Hermes apparaît dans **Settings → Agents**, connecté, avec sa version lue correctement ;
- le sélecteur de **modèle** propose `Custom endpoint · <votre modèle>` au lieu de « Models unavailable » ;
- les **modes de permission** fonctionnent : `Ask first`, `Accept edits`, `Full access` ;
- les **conversations s'enchaînent** (plus de nouvelle session à chaque message) ;
- les **canvas** s'affichent et s'éditent par l'agent ;
- la **consommation de tokens** s'affiche, mesurée localement ;
- les **connecteurs MCP** (Notion, Figma, Linear…) sont débloqués.

---

## Pourquoi c'est nécessaire : les trois causes réelles

Doan n'est pas cassé — il est fermé. Trois mécanismes distincts bloquent Hermes, et chacun produit un symptôme trompeur.

### 1. Les tables d'agent, indexées par provider

Doan consulte une vingtaine de tables `var NOM = { claude: ..., codex: ..., ... }` directement dans son code de rendu. Une entrée manquante ne dégrade pas la ligne : **elle fait planter l'écran qui la consomme**, parfois sans le moindre message dans les logs.

| Table manquante | Écran qui casse |
|---|---|
| `COMMAND_ALIASES` | accueil (`HeroComposer`) → fenêtre noire au lancement |
| `VENDORS`, `LOGOS`, `MONOCHROME`, `PROVIDER_NAMES` | liste des agents |
| `ACP`, `MINIMUM_VERSIONS` | Settings → Agents : fenêtre entièrement vide |
| `MCP_CONFIG_PATHS`, `MCP_PROVIDERS` | connecteurs MCP |
| `MINIMUM_VERSIONS`, `RUN_ARGS`, `PROFILE_VARIABLE`, `FILES`, `INSTALL_URLS`, `WINDOWS_INSTALL` | détection, lancement, installation |

### 2. Un profil Hermes dédié, vide au départ

Doan ne lance pas Hermes avec votre `HERMES_HOME` habituel : il impose le sien, via `PROFILE_VARIABLE.hermes = "HERMES_HOME"`, sous :

```
%APPDATA%/doan/agent-auth/profiles/hermes      (Windows)
~/Library/Application Support/doan/agent-auth/profiles/hermes   (macOS)
~/.config/doan/agent-auth/profiles/hermes      (Linux)
```

Ce profil naît **vide**. Hermes n'y a donc aucun provider configuré, et :

- `session/new` renvoie `models: []` → l'interface affiche **« Models unavailable »** ;
- `initialize` échoue en `runtime_unsupported` → **« Doan doesn't support this version »**, message trompeur qui n'a rien à voir avec une version ;
- le premier lancement est très lent (~130 s), Hermes installant ses dépendances dans ce profil.

### 3. Le mapping des modes ACP

Hermes annonce ses modes comme `default`, `accept_edits`, `dont_ask`. Doan utilise `default`, `acceptEdits`, `plan`, `bypass`. La table `ACP` doit traduire les uns vers les autres — écrire `plan`/`bypass` (les noms de Doan) fait disparaître Hermes des modes proposés, et **chaque édition finit en demande de permission qui expire** : « Expired without an answer · Approve edit », puis « The agent stopped before it finished ».

---

## Installation

### Prérequis

- **Doan** installé et lancé au moins une fois ;
- **Hermes** installé et configuré (`hermes acp --check` doit répondre `Hermes ACP check OK`) ;
- **Node.js** (pour `npx`) et **Python 3.10+**.

### En une commande

```bash
python install.py
```

L'installeur détecte Doan, copie les scripts dans votre dossier Hermes, applique le patch et configure le profil Hermes de Doan. Il vous demande votre endpoint et votre modèle, jamais votre clé s'il la trouve déjà.

### Manuellement

```bash
# 1. Patcher Doan (fermer Doan d'abord)
python doan_repatch.py --check      # dit ce qui serait fait, ne modifie rien
python doan_repatch.py              # applique

# 2. Vérifier
python doan_selftest.py --verbose
```

### Planifier le repatch automatique

Doan écrase `app.asar` à chaque mise à jour (au lancement et toutes les 6 h). Sans garde-fou, l'intégration disparaît au premier update.

Avec Hermes, créez un cron qui exécute `doan_autopatch.py` toutes les 6 h en mode silencieux. L'autopatch :

1. relit les *fuses* d'Electron et **réactive la désactivation de l'intégrité asar** si une mise à jour l'a remise ;
2. vérifie que les repères existent encore ;
3. s'abstient si Doan tourne (l'archive est verrouillée) ;
4. re-patche seulement si l'empreinte a changé ;
5. **ne dit rien** quand tout va bien.

Sans Hermes, mettez `doan_autopatch.py` en tâche planifiée système.

---

## Commandes

| Commande | Effet |
|---|---|
| `python doan_repatch.py` | applique les patchs si nécessaire |
| `python doan_repatch.py --check` | ne modifie rien, liste ce qui serait fait |
| `python doan_repatch.py --force` | re-patche même si déjà fait |
| `python doan_repatch.py --restore` | remet `app.asar.original` |
| `python doan_repatch.py --resources DIR` | impose le dossier `resources` de Doan |
| `python doan_autopatch.py` | décide s'il faut patcher — pour un cron |
| `python doan_selftest.py` | vérifie tout, sans jamais ouvrir de fenêtre |
| `python doan_selftest.py --verbose` | détail des vérifications |
| `python doan_repatch.py --report` | diagnostic partageable, sans aucun secret |
| `python doan_repatch.py --report FICHIER` | écrit le diagnostic dans un fichier |
| `python report.py` | ouvre une issue pré-remplie, catégorie + diagnostic inclus |
| `python report.py --print` | affiche juste l'URL, sans ouvrir le navigateur |

Tous les scripts acceptent `--state DIR` pour changer le dossier d'état (défaut `~/.doan-hermes`).

---

## Ce que le patcheur modifie

24 points, répartis sur trois fichiers de l'archive :

**`out/main/index.js`** — `PROVIDERS`, `MCP_PROVIDERS`, `PROVIDER_NAMES`, `MINIMUM_VERSIONS`, `COMMAND_ALIASES`, `RUN_ARGS`, `PROFILE_VARIABLE`, `FILES`, `INSTALL_URLS`, `WINDOWS_INSTALL`, plus le bloc `HERMES_AUTH` / `hermesStatus` et le lecteur de consommation `hermesTokensUsage`.

**`out/renderer/assets/themePaint-*.js`** — `ACP` (mapping des modes), `PROVIDER_NAMES`, `VENDORS`, `LOGOS`, `MONOCHROME`, `MINIMUM_VERSIONS`, `ASK_FIRST`.

**`out/renderer/assets/index-*.js`** — `MCP_CONFIG_PATHS`.

Le patcheur **ne cherche jamais une chaîne de texte figée** : il localise les tables par leur nom et insère l'entrée manquante en équilibrant crochets et accolades. Un reformatage du bundle par une nouvelle version de Doan ne le casse donc pas de la même manière qu'une substitution littérale.

### Garanties

- **Sauvegarde unique** : `app.asar.original` est créé au premier passage, jamais écrasé.
- **Refus plutôt que casse** : si un repère manque, ou si `node --check` échoue, **rien** n'est écrit dans l'installation.
- **Idempotent** : relancé sur une archive déjà patchée, il ne fait rien.
- **Réversible** : `--restore` remet l'archive d'origine.

---

## Consommation de tokens

Un endpoint OpenAI-compatible (`custom`) n'expose **aucun** endpoint de quota : `hermes usage` échoue, et Doan affichait « Hermes usage unavailable ».

La parade est locale. Hermes mesure déjà chaque appel dans `state.db` (table `session_model_usage`) ; le patch ajoute `hermes usage --tokens --json`, qui lit cette base **en lecture seule, sans réseau**, et renvoie des volumes absolus (jour / 7 jours / total) avec le nombre d'appels.

Aucun pourcentage n'est publié : sans plafond réel, un pourcentage serait inventé.

```bash
hermes usage --tokens          # texte
hermes usage --tokens --json   # JSON
```

---

## Dépannage

### « Models unavailable »

Le profil Hermes de Doan n'a pas de provider. Vérifiez :

```bash
HERMES_HOME=<chemin du profil Doan> hermes usage --tokens
```

Si `config.yaml` fait moins de 500 octets, il n'y a pas de section `model:`. Voir `doan_selftest.py`.

### « Doan doesn't support this version »

Message trompeur : ce n'est pas une question de version. C'est `initialize` qui échoue parce que le profil n'a pas de provider. Même correction que ci-dessus.

### « Expired without an answer · Approve edit »

Le mapping `ACP` est faux : les modes doivent pointer vers `accept_edits` et `dont_ask`, pas `plan` et `bypass`.

### La fenêtre est vide ou noire

Vérifiez d'abord qu'elle n'est pas **minimisée**. Sous Windows, une fenêtre réduite occupe le rectangle `(-32000, -32000)` et les outils de capture n'en rapportent que les trois boutons système — ce qui ressemble exactement à une application vide.

Si elle est bien à l'écran, purgez les caches Chromium :

```bash
# Doan fermé
rm -rf "$APPDATA/Doan"/{GPUCache,Cache,"Code Cache",DawnGraphiteCache,DawnWebGPUCache,ShaderCache}
```

### Doan refuse de démarrer : « Integrity check failed for asar archive »

Une mise à jour a réactivé le fuse. `doan_autopatch.py` le corrige seul ; sinon :

```bash
npx @electron/fuses write --app <chemin/Doan.exe> EnableEmbeddedAsarIntegrityValidation=off
```

### « Doan couldn't sign out of Hermes »

Hermes est un CLI local : il n'a aucun identifiant à révoquer, donc la déconnexion ne peut pas aboutir au sens où Doan l'entend. Le patch ajoute `signOutSkipsStatus` pour exempter ce provider de la vérification post-déconnexion. Sans lui, un drapeau `signOutFailed` est posé et **remplace l'affichage de l'usage par un avertissement**.

---

## Signaler un problème

Le patcheur produit un rapport de diagnostic conçu pour être collé dans une issue : version de Doan, système, repères trouvés et manquants, état des fuses, outils présents. **Aucun secret** n'y figure — ni clé API, ni contenu de conversation, ni nom d'utilisateur.

```bash
python doan_repatch.py --report
```

Colle la sortie dans le formulaire d'issue : le modèle la réclame et sans elle, un échec de patch est indiagnosticable à distance.

## Compatibilité entre versions

Le patcheur ne dépend d'aucune version de Doan en particulier, mais distingue deux familles de repères :

- **essentiels** — `PROVIDERS`, `MAC_AUTH`, `ACP`, `readUsage`, le branchement de l'usage. S'ils manquent, Hermes ne peut pas exister : le patch s'arrête **sans rien modifier**.
- **optionnels** — logos, noms affichés, URL d'installation, ordre des modes. S'ils manquent, le patch continue en le signalant : une table reformatée par une nouvelle version ne casse pas toute l'intégration.

Le bundler renomme les tables en collision de nom (`PLACES` devient `PLACES$2`) et les déplace d'un fichier à l'autre selon les versions : `MCP_CONFIG_PATHS` vit dans `out/renderer/assets/index-*.js` en 0.1.57 et dans `themePaint-*.js` en 0.1.64. Le patcheur tolère les deux — une table absente d'un fichier mais présente dans l'autre n'est pas un manque.

C'est ce qui permet de couvrir plusieurs versions de Doan sans liste figée. Quand une version change la structure au point de déplacer un repère essentiel, l'issue « Nouvelle version de Doan à supporter » sert à l'ajouter.

## Désinstallation

```bash
python doan_repatch.py --restore     # remet app.asar d'origine
```

Puis supprimez le profil `%APPDATA%/doan/agent-auth/profiles/hermes` et le dossier `~/.doan-hermes`.

---

## Limites connues

- **Le patch est éphémère par nature** : Doan réécrit son archive à chaque mise à jour. C'est précisément le rôle de l'autopatch.
- **Une nouvelle structure de bundle exigera une intervention manuelle** : le patcheur refuse de patcher plutôt que de produire une application cassée. Il écrira alors une ligne explicite dans `~/.doan-hermes/autopatch.log`.
- **Aucun test d'interface automatisé** : les outils de capture ne voient pas une fenêtre minimisée, et Doan refuse les options de débogage Chromium (`refusesRemoteDebugging`). Les vérifications sont donc faites par lecture du bundle et par le protocole ACP.
- **`hermes usage` (sans `--tokens`)** reste inopérant avec un endpoint `custom` : c'est structurel, pas un bug.

---

## Arborescence

```
doan-hermes/
├── install.py             installeur (détection, config, patch)
├── doan_repatch.py        patcheur portable
├── doan_autopatch.py      décideur pour cron
├── doan_selftest.py       auto-test invisible
├── README.md
├── LICENSE
├── NOTICE
└── .gitignore
```

État et journaux, chez vous : `~/.doan-hermes/` (`state.json`, `patch.log`, `autopatch.log`).

---

## État

Testé sur **Doan 0.1.64** (Windows 11) ; 0.1.57 reste couvert par le même patcheur. La structure investiguée est celle de cette version ; les mécanismes décrits (tables d'agent, profil dédié, mapping ACP) sont stables dans l'application mais peuvent évoluer sans préavis.

La CI vérifie la syntaxe et le contrat des scripts sur Linux et Windows (Python 3.10 et 3.13). **macOS n'est pas couvert par la CI** — GitHub n'y attribue pas de runner de façon fiable, et un job qui ne démarre pas ne teste rien. Le code gère les chemins macOS, mais il n'est pas vérifié automatiquement : les rapports de diagnostic venant d'un Mac sont particulièrement utiles.

Contributions bienvenues, en particulier les rapports de diagnostic sur d'autres versions et d'autres systèmes.

## Licence

MIT — voir [LICENSE](LICENSE), et [NOTICE](NOTICE) pour les mentions relatives
à Doan (Apache-2.0, © SinhyeokKang) : aucune partie de l'application n'est
distribuée ici, les scripts modifient l'archive installée sur ta machine.
