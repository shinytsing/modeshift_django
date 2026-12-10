---
name: qa-agent-delivery
description: Deliver QA Agent work in this repository using existing project configuration and running services, with minimal user questions and a final verification handoff.
---

# QA Agent delivery

Use this skill when the user asks to build, connect, start, or hand off the project's QA Agent.

## Operating rule

- Inspect the repository, existing `.env` files, deployment docs, workflows, QA entry points, and running services before asking the user for information.
- Reuse project values and existing service entry points. Ask only when a required value is absent from the repository and blocks execution.
- Start the local application directly when it is not running. Keep the service available for the user's acceptance.
- Do not enter, mutate, or deploy to a test environment unless the user explicitly requests that environment. A health check of an already-running local service is allowed.
- Do not expose credentials from `.env`, logs, or command output.
- Do not report a task as ready until the intended entry point is reachable and the observable handoff is verified.
- End with the URL or command the user can use for acceptance, the exact observed status, and any unverified boundary.

## Existing project entry points

- Local application: `.venv311/bin/python manage.py runserver 127.0.0.1:8000 --noreload`
- QA Agent page: `/tools/qa-agent/`
- Local service health: `/health/`
- Shared QA runner: `.venv311/bin/python -m qa.scripts.run_suite`
- QA Agent tools: `qa/agent/tools.py`

## Handoff

When the service is ready, tell the user where to open it and what one acceptance action to perform. Do not ask them to repeat repository discovery or provide values already present in project files.
