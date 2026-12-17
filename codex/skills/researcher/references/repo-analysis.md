<!-- Generated from plugin/skills/researcher/references/repo-analysis.md by scripts/sync_codex.py. Do not edit by hand. -->

# Analysing a repo (read-only)

Used by `researcher` for "analyse the repo" and for the initial analysis when onboarding a project. Every point
carries its evidence (`path:line`, command and output, commit).

- **Git**: remotes, default branch, active branches (`git branch -a`), recent commits (`git log --oneline -15`),
  branch and commit naming conventions, and the current `git config user.email`.
- **Stack**: languages, frameworks and versions, from the manifests (`pyproject.toml`, `requirements*.txt`,
  `package.json`, `pom.xml`…).
- **Structure**: first and second level of the tree, with the role of each folder and the entry points.
- **Configuration**: config files, environment variables it reads (**names only**) and the secrets it expects.
- **How to run and verify**: install, run and test commands, from the README and the CI. Propose the
  `test_command` for `project.toml` (the user adds it).
- **Tests and CI**: framework, apparent coverage, pipelines (`bitbucket-pipelines.yml`, `.github/workflows`,
  `azure-pipelines.yml`, `.gitlab-ci.yml`).
- **Visible risks and debt**, and open questions for the user.

The initial analysis is descriptive: it needs no refutation unless it recommends something.
