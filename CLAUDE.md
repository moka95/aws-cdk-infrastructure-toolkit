# CLAUDE.md

Instructions for Claude Code in this repository. These take precedence over parent-directory
CLAUDE.md files (the `~/Downloads/CLAUDE.md` health-wiki instructions do **not** apply here).

Read [AGENTS.md](AGENTS.md) first: it holds the project layout, commands and rules shared by all
coding agents. Additional notes for Claude:

- Use the project virtualenv: `.venv/bin/python`, `.venv/bin/pytest`, `.venv/bin/ruff`.
- Set `JSII_SILENCE_WARNING_UNTESTED_NODE_VERSION=1` when running CDK code locally (Node 26 is
  newer than jsii's tested range; CI uses Node 22).
- jsii starts a Node process on first CDK import; environment variables set after that (for
  example `CDK_OUTDIR` via monkeypatch) do not reach it. Read `assembly.directory` instead.
- cdk-nag 3.x is a validation plugin: `Validations.of(app).add_plugins(AwsSolutionsChecks(app))`
  and `Validations.of(c).acknowledge(Acknowledgment(id=..., reason=...))`. It is not an Aspect.
- Do not deploy, do not run `cdk deploy`, and do not touch other projects' AWS resources.
- Commits in this repo use the GitHub noreply identity configured in `.git/config`.
