# CASE

[![tests](https://github.com/PhantomK02/case/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/PhantomK02/case/actions/workflows/tests.yml)

*[Read in English](README.md)*

**Mantén separados tus proyectos y decide tú qué se da por bueno.**

CASE añade a Claude Code lo que un prompt no puede garantizar. Un hook comprueba las llamadas a ficheros y al shell
contra el proyecto en el que estás. Una revisión vale para una versión exacta del código y caduca cuando cambia. Y solo
tú das una tarea por terminada.

Detrás hay un solo asistente con nueve especialidades, de la planificación a la revisión, que deja su trabajo en ficheros
Markdown que puedes leer, buscar y editar.

- **Una sesión, un proyecto.** Las herramientas de ficheros no pueden abrir otro proyecto, y los comandos que
  intentan llegar a otro se bloquean.
- **Todo queda escrito.** Tareas, investigaciones, revisiones y un diario viven en una carpeta local, no en un chat.
- **Agentes con límites.** Quien escribe el código no lo commitea, y quien lo revisa no lo arregla.
- **Una revisión vale para un código exacto.** La aprobación se sella con una huella; si el código cambia, el sello
  caduca.
- **El trabajo lo aceptas tú.** Los agentes llevan una tarea hasta `review`; el `done` es tuyo.

Funciona con Claude Code. La capa de Codex se genera desde las mismas fuentes y, si quieres, Gemini o Codex pueden revisar el
trabajo de Claude (ver [Dos familias de modelos](#dos-familias-de-modelos-opcional)).

## Míralo funcionar

Necesitas Python 3.11 o superior y git; sin modelo, sin coste y sin configurar nada:

```text
git clone https://github.com/PhantomK02/case.git CASE
cd CASE
python scripts/case.py demo
```

Con un proyecto inventado en una carpeta temporal, enseña cómo el hook frena un comando, unos tests que no ven un
fallo y una revisión que caduca cuando cambia el código. Enseña los controles, no a los agentes trabajando.

![Grabación de case.py demo (en inglés): el hook bloquea un force push y la lectura de otro proyecto, sabotage encuentra dos fallos que los tests no ven y el sello de una revisión caduca al cambiar el código](docs/demo.gif)

## Cómo va una tarea de principio a fin

```mermaid
flowchart LR
    U([Tú]) -->|una petición| PM[pm<br>escribe la tarea]
    PM -->|revisas la spec| DEV[developer<br>código y tests]
    DEV --> CR[code-reviewer<br>contexto limpio]
    CR -->|bloqueos| DEV
    CR -->|aprobado| R{{review}}
    R --> GIT[git-manager<br>commit y PR]
    R -->|la aceptas| D([done])
    PM -.->|una duda por resolver| RES[researcher]
    RES -.->|sus afirmaciones| REF[refuter]
```

Con un proyecto inventado, `shop`:

1. `/case:pm crea una tarea para reintentar las descargas fallidas` escribe `tasks/SHOP-012-retry-downloads.md` con
   objetivo, alcance, criterios de aceptación y cómo verificarla, y espera a que la leas.
2. `/case:developer implementa SHOP-012` escribe el código y los tests en el repo y ejecuta la verificación.
3. `code-reviewer` compara el diff con la tarea sin haber visto cómo se escribió, y mete fallos pequeños en una copia
   del código para ver si los tests los detectan. Los bloqueos vuelven a `developer` una vez.
4. `pm` sella el código aprobado, apunta la evidencia en la tarea y la pasa a `review`.
5. `/case:git-manager commitea SHOP-012 y abre la PR` comprueba antes la identidad, los secretos y las reglas del
   proyecto.
6. La aceptas con `case.py accept`, y solo entonces está en `done`.

**Tú decides cuándo seguir este camino.** Por defecto CASE hace lo que le pides directamente, en una sola sesión: si es un fallo,
escribe un test que cubre el error, hace el cambio más pequeño, pasa los tests y trabaja detrás del mismo hook de seguridad. Los
agentes, las tareas y las revisiones empiezan cuando los pides, con `/case:pm` o con «revísalo». Un proyecto con el control
`seal` siempre necesita una revisión antes de un commit.

## Los agentes

| Agente | Qué hace | Qué no hace |
|---|---|---|
| `pm` | Carga el contexto, escribe tareas, delega y lleva el diario | Escribir código, ejecutar git que cambie algo |
| `developer` | Implementa una tarea lista y ejecuta su verificación | Tocar git, ampliar el alcance |
| `git-manager` | Ramas, commits, push y pull requests | Escribir código, cambiar la configuración de git |
| `code-reviewer` | Revisa el diff de una tarea y da un veredicto | Arreglar lo que encuentra |
| `researcher` | Informes con una fuente para cada afirmación | Cambiar código, crear tareas |
| `refuter` | Intenta tumbar afirmaciones y propuestas con evidencia | Proponer alternativas, pasar de dos rondas |
| `red-team` | Busca vías de ataque en código, IaC, prompts y herramientas | Ejecutar exploits, tocar sistemas en producción |
| `optimizer` | Propuestas de latencia y coste desde una medición inicial | Editar código, lanzar pruebas de pago sin permiso |
| `html-designer` | Presentaciones e informes en HTML; también Word y PDF | Decidir el contenido, inventar cifras |

Qué recibe y qué deja cada uno, con un ejemplo: **[docs/agents.md](docs/agents.md)** (en inglés).

Estos límites son instrucciones al modelo, no candados. Lo que impide el código está en los dos apartados siguientes.

## Comprobaciones que no dependen de un modelo

```text
$ python scripts/case.py seal --project shop --task SHOP-012
seal: EXPIRED (reviewed by Gemini (<model>) on 2026-01-15 10:20; tests: pytest -q (exit 0))
  changed after the review: src/fees.py

$ python scripts/case.py sabotage --project shop --task SHOP-012
12 fault(s) tried of 31 possible in 'shop': 11 noticed by the tests, 1 not
The tests still pass with these faults:
  src/fees.py:42: `>` → `>=`, in: if amount > limit:
```

- **`seal`** dice si el código sigue siendo el que se revisó.
- **`sabotage`** dice si los tests detectan fallos pequeños en las líneas cambiadas (Python, JavaScript y TypeScript, en una copia temporal).
- **`accept`** es tu orden para pasar una tarea a `done`; el hook no deja que la ejecute un agente.

Con dos líneas en el `project.toml` de un proyecto, el hook lo impone: no hay commit sin sello válido y ningún agente
cierra una tarea. Vienen apagadas:

```toml
[gates]
seal = true    # git commit necesita un sello de revisión válido
done = true    # solo tú pasas una tarea a done
```

Cómo funcionan y qué no demuestran: **[docs/verification.md](docs/verification.md)** (en inglés). En resumen: el
sello no dice que la revisión fuera buena, y un programa lanzado por un agente podría falsificarlo. Es un control
contra errores, no contra un atacante.

## El hook de seguridad

Claude Code ejecuta `hooks/case_guard.py` antes de cada llamada a ficheros o al shell de una sesión de proyecto.
Bloquea:

- leer o escribir otros proyectos, otros vaults y el hub;
- escribir fuera del proyecto, sus repos y las pocas carpetas declaradas como escribibles;
- cambiar los ajustes del proyecto (`project.toml`, `CLAUDE.md`, `.claude/`…);
- `git push --force`, `rm -rf /`, `curl … | bash`, mostrar un `.env` con `cat` y comandos de sistema como `shutdown`;
- lo que añadas como regla `deny` en el `project.toml` del proyecto.

```text
$ git push --force
Blocked by the CASE safety hook: force push
```

Lee el comando en vez de buscar en su texto: un mensaje de commit que menciona `git push --force`, o una división
dentro de un script, no se bloquean. Los tests tienen una [lista de comandos](tests/guard_corpus.py) que deben pasar
y otra de los que no.

> [!IMPORTANT]
> **Es una barandilla, no un entorno aislado.** Evita errores, no a un atacante: un script puede hacer lo que su
> línea de comandos no enseña. Y una sesión abierta en la propia carpeta de CASE, para desarrollarlo, no tiene
> ningún límite. Lee los [límites conocidos](docs/safety-hook.md#known-limits) (en inglés) antes de fiarte de él.

## Cómo se organiza

```text
CASE/                       el motor (este repo): agentes, plantillas, scripts y hook. Sin datos de proyectos.
case-vault-personal/        un vault: tus proyectos, en tu disco
  projects/shop/            un proyecto = un espacio de trabajo: la sesión se abre aquí
    project.toml            sus repos, prefijo de tareas, reglas y comandos de test
    project.md              estado, decisiones y enlaces a todo lo de abajo
    tasks/  research/  journal/  notes/  artifacts/
case-vault-work/            otro vault, separado (un cliente, una empresa)
case-hub/                   el único sitio que lee todos los proyectos; solo escribe en su carpeta
```

- **Motor.** De solo lectura desde una sesión de proyecto.
- **Vaults.** Carpetas que eliges en `config.toml`. CASE nunca las sube: la copia de seguridad es cosa tuya. Lo que
  lee una sesión sí llega al proveedor del modelo que uses, como en cualquier sesión.
- **Espacios de trabajo.** `case.py sync` escribe en cada proyecto su `CLAUDE.md` y su `.claude/settings.json`, que
  activan los agentes y el hook y dan acceso a sus repos.
- **Hub.** Para las preguntas que abarcan varios proyectos.

Formatos y listas cerradas de valores: [docs/conventions.md](docs/conventions.md) (en inglés).
Qué gasta una sesión en tokens y cómo bajarlo: [docs/tokens.md](docs/tokens.md) (en inglés).

### Dos familias de modelos (opcional)

Quien revisa un trabajo no debería compartir los puntos ciegos de quien lo hizo. Con la CLI de Antigravity (`agy`) y
una tabla `[gemini]` en `config.toml`, CASE pide a Gemini las revisiones de código, las refutaciones y las auditorías
de seguridad, siempre en solo lectura y sin shell. También añade una segunda búsqueda web y genera ilustraciones. Con la CLI de
Codex y una tabla `[codex]`, Codex hace lo mismo salvo las ilustraciones, dentro de su propio sandbox: lee el proyecto y
sus repos y nada más, y CASE lo comprueba antes de cada turno. Codex está probado en Windows y Linux con la CLI real y
un modelo simulado; todavía no con uno real, ni en macOS. Sin ninguno de los dos, todo se hace con el modelo de la
sesión. `case.py agy` abre un proyecto en Antigravity, con las mismas reglas
y el mismo hook, cuando Claude Code no está disponible.

## Instalación

Necesitas Python 3.11 o superior, git y Claude Code. Se recomienda Claude Code 2.1.295 o posterior:
las versiones anteriores dejan pasar la llamada si el hook falla o tarda demasiado. Desarrollado y usado en Windows. Los tests también
pasan en Linux y macOS, pero nadie lo ha usado aún con Claude Code en un Mac.

Con [uv](https://docs.astral.sh/uv/), un solo comando dentro del repo en el que quieres trabajar:

```text
cd ruta/a/tu/repo
uvx --from git+https://github.com/PhantomK02/case casectl init
```

Clona el motor en `~/.case/engine` y deja la configuración a su lado, en `~/.case/config.toml`. Con pipx es
`pipx run --spec git+https://github.com/PhantomK02/case casectl init`. Si prefieres tener el motor en una carpeta tuya,
clónalo y ejecuta su `init`:

```text
git clone https://github.com/PhantomK02/case.git CASE
cd ruta/a/tu/repo
python ruta/a/CASE/scripts/case.py init
```

`casectl update` actualiza CASE más adelante. El repo también es un marketplace de plugins de Claude Code
(`/plugin marketplace add PhantomK02/case`), pero el plugin solo trae los agentes: el hook de seguridad y las
comprobaciones necesitan el motor, y cada sesión avisa si falta.

`init` detecta el comando de tests, la rama base, el proveedor de git y el email de los commits, te deja corregirlos y
enseña lo que va a crear antes de escribir nada. Pregunta aparte antes de instalar el plugin y de marcar la carpeta del
proyecto como de confianza. También instala `casectl`, la forma corta de `python …/scripts/case.py`, en `~/.local/bin`.
Los pasos sueltos están en el [README en inglés](README.md#install).

Después ejecuta `casectl open` en tu repo: abre Claude Code en la carpeta del proyecto, con sus reglas y su hook. Empieza con:

```text
/case:pm carga el contexto
```

Opcional: `pip install python-docx PyMuPDF` para Word y PDF, y Chrome para las capturas de los HTML. Las pull
requests de Bitbucket leen `BITBUCKET_EMAIL` y `BITBUCKET_API_TOKEN` (Cloud) o `BITBUCKET_DC_TOKEN` (Data Center).

## Línea de comandos

La referencia está en el [README en inglés](README.md#command-line).

## Cambiar un agente

1. Edita `plugin/skills/<agente>/SKILL.md` (o `CLAUDE.md` para las reglas comunes, y luego ejecuta `case.py sync`).
2. Lo que solo vale para Claude va entre `<!-- solo-claude:<id> -->…<!-- /solo-claude:<id> -->`, con la versión
   de Codex en `codex/overrides/<agente>.md`, en la sección `## <id>`.
3. Sube la versión en `plugin/.claude-plugin/plugin.json` y ejecuta `python scripts/sync_codex.py` y
   `python scripts/case.py setup`.

Tests: `pip install -e .[dev]` y `pytest`. No llaman a ningún modelo.

La grabación de la demo: `pip install -e .[gif]` y `python scripts/record_demo.py`, cuando cambie lo que imprime.

## Licencia

MIT. Ver [LICENSE](LICENSE).
