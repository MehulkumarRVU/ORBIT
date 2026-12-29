# ORBIT AI Coding Agent Instructions

Follow `PRD.md`, `TECH.md`, and `IMPLEMENTATION.md` as the source of truth.

## Rules

1. Keep the architecture modular, local-first, and ₹0 core cost.
2. Use strict Python type hints, Pydantic v2 validation, and strict TypeScript.
3. Never hardcode secrets, API keys, or credentials. Use environment variables (`.env` is gitignored).
4. Never expose unrestricted shell execution to the frontend or LLM.
5. Require explicit user approval for sensitive actions (sending emails, publishing posts, launching apps, destructive changes).
6. Do not fabricate mock success responses when external services are offline; report real status and gracefully fall back locally.
7. Write automated tests for backend endpoints and verify frontend builds.
8. Do not create git commits automatically without developer approval.
