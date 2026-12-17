# CASE

*[Read in English](README.md)*

CASE es un equipo de agentes de desarrollo y documentación para herramientas de programación con IA, con una base
de conocimiento en markdown por proyecto. Está pensado para quien trabaja en varios proyectos o clientes a la vez y
necesita tenerlos separados: cada proyecto vive en su carpeta, un hook impide que una sesión lea o escriba en otro
proyecto y los datos de los proyectos nunca salen de tu equipo.

Hoy funciona con Claude Code. La capa de Codex se genera desde las mismas fuentes. Opcionalmente, CASE pasa las
revisiones a una segunda familia de modelos: con la CLI de Antigravity (`agy`) instalada y una tabla `[gemini]` en
`config.toml`, la refutación de los informes y la revisión de los cambios de código se hacen con Gemini, en solo
lectura y bajo el mismo hook, para que quien revisa no comparta los puntos ciegos del autor. Gemini también cubre
lo que Claude no puede hacer: una segunda búsqueda web con Google, transcribir audio y vídeo e ilustraciones para
las presentaciones. Y cuando Claude Code no está disponible, `case.py agy` abre un proyecto en Antigravity con las
mismas reglas, skills y hook de seguridad.

## Cómo se organiza

```text
CASE/                       el motor (este repo): skills, plantillas, scripts y hook. Sin datos de proyectos.
case-vault-personal/        un vault: tus proyectos, solo en local
  projects/shop/            un proyecto = un espacio de trabajo
    project.toml            sus repos, prefijo de tareas, reglas y comandos de test
    project.md  tasks/  research/  journal/  notes/  artifacts/
case-vault-work/            otro vault, separado (un cliente, una empresa)
case-hub/                   briefings y cierre del día de todos los proyectos
```

- **Motor.** `plugin/skills/` tiene los agentes, empaquetados como el plugin `case` de Claude Code. `templates/`
  tiene las plantillas, `hooks/case_guard.py` el hook de aislamiento y `scripts/case.py` la línea de comandos.
- **Vaults.** Carpetas que eliges en `config.toml`. Nunca se suben a ningún sitio: haz copia en local.
- **Espacios de trabajo.** `case.py sync` escribe en cada proyecto su `.claude/settings.json` y su `CLAUDE.md`:
  entorno, los repos del proyecto como directorios adicionales, el plugin y el hook. La sesión se abre en la
  carpeta del proyecto.

## Agentes

| Agente | Para qué |
|---|---|
| `pm` | Coordina; carga el contexto; gestiona tareas, el proyecto y el diario. No escribe código. |
| `developer` | Implementa una tarea en su repo y ejecuta su verificación. No toca git. |
| `git-manager` | Status, diffs, ramas, commits, push y pull requests (GitHub o Bitbucket). |
| `code-reviewer` | Revisa el diff de una tarea con un contexto limpio. Solo informa. |
| `researcher` | Informes con fuentes: investigación web o análisis de un repo. |
| `refuter` | Intenta tumbar hipótesis y propuestas con evidencia. Dos rondas como máximo. |
| `red-team` | Auditoría ofensiva de seguridad en solo lectura (código, IaC, IAM, prompts, RAG). Especifica PoC en test con mocks. |
| `optimizer` | Auditoría de latencia y costes (cloud y LLM) con línea base medida y cálculo explícito de ROI. |
| `html-designer` | Entregables: principalmente presentaciones e informes HTML, además de Word/PDF y diagramas Mermaid cuando haga falta. |

## Instalación

Requisitos: Python 3.11 o superior, git y Claude Code.

```text
git clone https://github.com/PhantomK02/case.git CASE
cd CASE
cp config.example.toml config.toml      # y pon tus vaults, el hub y las carpetas compartidas
python scripts/case.py setup            # instala el plugin case, desactivado salvo en los espacios de CASE
python scripts/case.py project new shop --vault personal --name "Shop" --prefix SHOP
python scripts/case.py sync
python scripts/case.py trust --project shop --yes
```

Añade los repos del proyecto a su `project.toml`, vuelve a ejecutar `case.py sync` y abre Claude Code en la carpeta
que imprime `case.py workspace --project shop`:

```text
/case:pm carga el contexto
/case:pm crea una tarea para <objetivo>
/case:developer implementa SHOP-001
/case:git-manager commitea SHOP-001 y abre la PR
/case:pm cierra el día
```

Opcional: `pip install python-docx PyMuPDF` para Word y PDF, y Chrome para las capturas de los HTML. Las pull
requests de Bitbucket leen `BITBUCKET_EMAIL` y `BITBUCKET_API_TOKEN` (Cloud) o `BITBUCKET_DC_TOKEN` (Data Center).

## Línea de comandos

La referencia está en el [README en inglés](README.md#command-line).

## Cambiar un agente

1. Edita `plugin/skills/<agente>/SKILL.md` (o `CLAUDE.md` para las reglas comunes).
2. Lo que solo vale para Claude va entre `<!-- solo-claude:<id> -->…<!-- /solo-claude:<id> -->`, con la versión
   de Codex en `codex/overrides/<agente>.md`, en la sección `## <id>`.
3. Sube la versión en `plugin/.claude-plugin/plugin.json` y ejecuta `python scripts/sync_codex.py` y
   `python scripts/case.py setup`.

Tests: `pip install -e .[dev]` y `pytest`.

## Licencia

MIT. Ver [LICENSE](LICENSE).
