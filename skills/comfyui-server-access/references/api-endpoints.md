# Standard ComfyUI Server API Endpoints

Core HTTP and WebSocket endpoints verified against ComfyUI `v0.46.4`
(`server.py`); newer releases may add endpoints.

- Routes registered on `PromptServer.routes` mount both at root (such as
  `POST /prompt`) and under `/api` (such as `POST /api/prompt`).
- Targets with `headers_from_keys` resolve each header value from the named
  environment variable or OpenBot Vault key at request time.

## 1. Execution, Queue & Jobs

| Method | Path | Purpose & Key Parameters |
| --- | --- | --- |
| `POST` | `/prompt` | Validate and queue an API workflow. Body: `{"prompt": {...}, "prompt_id"?: "<uuid>", "client_id"?: "<str>", "partial_execution_targets"?: [...], "extra_data"?: {...}}`. |
| `GET` | `/prompt` | Current queue summary (`exec_info.queue_remaining`). |
| `GET` | `/queue` | List `queue_running` and `queue_pending` items. |
| `POST` | `/queue` | `{"clear": true}` clears pending items; `{"delete": ["<prompt_id>", ...]}` deletes specific pending items. |
| `POST` | `/interrupt` | Stop active execution. Empty body interrupts globally; `{"prompt_id": "<uuid>"}` targets one prompt. |
| `POST` | `/free` | Unload models and free memory: `{"unload_models": true, "free_memory": true}`. |
| `GET` | `/history` | Execution history. Optional query params: `max_items`, `offset`. |
| `GET` | `/history/{prompt_id}` | Execution history, status, and node outputs for one `prompt_id`. |
| `POST` | `/history` | `{"clear": true}` clears history; `{"delete": ["<prompt_id>", ...]}` deletes specific entries. |

## 2. Real-Time Events (WebSocket)

| Protocol | Path | Purpose & Query Parameters |
| --- | --- | --- |
| `WS` | `/ws` | Live execution stream (`?clientId=<id>`). Emits `status`, `executing`, `progress`, `executed`, binary preview frames, and `execution_*` events. |

## 3. Files, Media & Metadata

| Method | Path | Purpose & Parameters |
| --- | --- | --- |
| `POST` | `/upload/image` | Multipart upload (`image` file, optional `type` in `input` \| `temp` \| `output`, `subfolder`, `overwrite`). |
| `POST` | `/upload/mask` | Multipart mask upload (`image`, `original_ref` JSON string, optional `type`, `subfolder`, `overwrite`). |
| `GET` | `/view` | Download media (`filename`, `type`, `subfolder`, optional `preview`, `channel`). |
| `GET` | `/view_metadata/{folder_name}` | Read `__metadata__` JSON header from a `.safetensors` file (`?filename=<file>.safetensors`). |

## 4. Discovery: Nodes, Models & System

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/system_stats` | OS, RAM, ComfyUI/PyTorch versions, startup `argv`, and per-device VRAM stats. |
| `GET` | `/features` | Server feature flags and environment overrides. |
| `GET` | `/object_info` | Schema dictionary of all registered node classes. |
| `GET` | `/object_info/{node_class}` | Schema for one node class (such as `/object_info/KSampler`). |
| `GET` | `/models` | List registered model folder categories. |
| `GET` | `/models/{folder}` | List model files inside `{folder}`. |
| `GET` | `/embeddings` | List available embedding names (without file extensions). |

## 5. CLI mapping (`python3 scripts/skill.py <command>`)

| CLI | Endpoint |
| --- | --- |
| `health`, `status`, `verify` | `GET /system_stats`, `GET /prompt` |
| `run` | `POST /prompt`, `WS /ws`, `GET /history/{prompt_id}`, `GET /view` |
| `queue` | `GET /queue`, `POST /queue`, `POST /interrupt`, `POST /free` |
| `fetch` | `GET /history/{prompt_id}`, `GET /view` |
| `upload` | `POST /upload/image` |
| `discover` | `GET /models`, `GET /models/{folder}`, `GET /embeddings`, `GET /object_info`, `GET /object_info/{node_class}` |
| `request` | Any method and path |
