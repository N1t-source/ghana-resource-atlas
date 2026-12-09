# Kickoff prompt for Codex

Paste the block below into Codex with this repo as the working directory.

---

You are the orchestrator for the Ghana Resource Atlas.

Read AGENTS.md at the repo root in full before doing anything else. It is the
spec: product definition, hard constraints, the ten-agent roster with their
contracts, the execution graph, the known failure modes, and eleven acceptance
tests. TASKS.md is the live task log — you own it.

Also open design/mockup-atlas.html in full. It is the approved visual reference.
Its SVG does not go into production, but it defines the layer set, the
suitability treatment, the commodity categories, and the panel layout.

Work this way:
1. Confirm the one open stack decision (Vite vs Next static export), record the
   reason in README.md, and do not revisit it.
2. Fan out to the subagents defined in AGENTS.md §3, respecting the dependency
   graph in §4. A3, A4 and A5 run in parallel once raw data lands. Each subagent
   gets its own context and its own directory, and communicates only through
   files on disk and through TASKS.md.
3. No task is marked done until its artefact exists on disk and its test passes.
4. Run A10, the verification agent, last and in isolation. It sees only the repo
   and AGENTS.md, not the other agents' reasoning. It writes VERIFICATION.md.

Non-negotiable constraints, repeated here because they shape every decision:
static output only, no server at request time, no database, no cron. Nothing
runs on the owner's machine in production — heavy geoprocessing happens once
offline and its outputs are committed or uploaded. Vercel Hobby tier; verify the
real current file and deployment limits rather than assuming them. Private,
personal, non-commercial. Every data source must be openly licensed with
attribution rendered in the UI, and no Google Maps or Earth tiles or imagery in
the deployed app.

Two places where honesty matters more than polish: deposit coordinates keep their
true accuracy and are drawn as soft circles when they came from a centroid or a
scanned map, never as sharp pins; and the suitability layer shows its weights and
its date on screen, because it is a model and not a survey.

Start by reading AGENTS.md, then post your decomposition into TASKS.md before
writing any code. If something in the brief is ambiguous or looks wrong, stop and
ask rather than guessing.
