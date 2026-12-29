# Shared API Contracts

Both `apps/desktop` (Tauri 2 + React) and `apps/android` (Expo React Native) consume the versioned FastAPI contracts served at:

- Live OpenAPI JSON: `http://127.0.0.1:8000/openapi.json`
- Interactive Swagger UI: `http://127.0.0.1:8000/docs`

Primary groups under `/api/v1`:
- `/health`, `/system/stats`, `/providers`
- `/chat`, `/conversations`
- `/memory`
- `/tools`, `/agent`
- `/email`, `/freelance`, `/social`, `/video`
- `/pairing/devices`
