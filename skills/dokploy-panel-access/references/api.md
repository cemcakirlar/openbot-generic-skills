# Dokploy panel API reference

Endpoint names, methods and fields here follow Dokploy's published OpenAPI
document (1.0.0). A panel on another release can differ, so
`settings.getOpenApiDocument` returns the document for the installed panel and
is the final word. The call shape and the read-only `project.all` call are
proven on a real panel.

## Call shape

- Base: `<panel>/api/<entity>.<action>`. Every request sends the vault key in
  the `x-api-key` header.
- GET endpoints take query parameters: `--param key=value`, repeated for more.
- POST endpoints take a JSON object: `--json '<object>'`, `--json-file <path>`,
  or stdin with `--json -`. Add `--dry-run` to print the planned POST without
  sending it or showing payload values.
- In this skill the commands are `python3 scripts/skill.py get ...` and
  `python3 scripts/skill.py post ...`.
- Endpoints are lowercase `entity.action` names such as `project.all` or
  `postgres.create`. The panel answers 404 for a wrong name, 401 for a wrong or
  expired key.
- The client sends its own `User-Agent`; a Cloudflare-fronted panel answers 403
  (error 1010) to Python's default one.

## Common read endpoints

| Call | Method | Query values | Use |
| --- | --- | --- | --- |
| `project.all` | GET | none | Start here: projects with their environments and services |
| `project.one` | GET | `projectId` | One project and its environments |
| `postgres.one` | GET | `postgresId` | One Postgres service record |
| `application.one` | GET | `applicationId` | One application record |
| `compose.one` | GET | `composeId` | One compose service and its status |
| `deployment.all` | GET | `applicationId` | Deployments for an application |
| `deployment.readLogs` | GET | `deploymentId`, optional `tail` | Deployment log |
| `postgres.readLogs` | GET | `postgresId`, optional `tail`, `since`, `search` | Postgres service log |
| `application.readLogs` | GET | `applicationId`, optional `tail`, `since`, `search` | Application log |
| `domain.byApplicationId` | GET | `applicationId` | Domains attached to an application |
| `domain.byComposeId` | GET | `composeId` | Domains attached to a compose service |
| `server.all` | GET | none | Servers known to the panel |
| `server.one` | GET | `serverId` | One server record |
| `docker.getContainers` | GET | optional `serverId` | Containers known to the panel or a server |
| `docker.getContainersByAppNameMatch` | GET | `appName`, optional `appType`, `serverId` | Containers of one app |
| `settings.getDokployVersion` | GET | none | Panel version |
| `settings.health` | GET | none | Panel health check |
| `settings.getOpenApiDocument` | GET | none | This panel's OpenAPI document |

## Write endpoints

Read-only calls are the default. Any call in this section changes the panel and
needs the owner's explicit request for that action. Before retrying a failed
write, read the resource back: the first request may have landed even when the
response was lost.

### Projects

| Call | Method | Key fields |
| --- | --- | --- |
| `project.create` | POST | `name`; optional `description`, `env` |
| `project.update` | POST | `projectId` plus the fields to change |
| `project.remove` | POST | `projectId` |

### Postgres

| Call | Method | Key fields |
| --- | --- | --- |
| `postgres.create` | POST | `name`, `databaseName`, `databaseUser`, `databasePassword`, `environmentId`; optional `dockerImage`, `appName`, `description`, `serverId` |
| `postgres.deploy` | POST | `postgresId` |
| `postgres.update` | POST | `postgresId` plus the fields to change |
| `postgres.start`, `postgres.stop`, `postgres.remove` | POST | `postgresId` |
| `postgres.saveEnvironment` | POST | `postgresId`, `env` |
| `postgres.saveExternalPort` | POST | `postgresId`, `externalPort` |
| `postgres.changePassword` | POST | `postgresId`, `password` |

### Applications

| Call | Method | Key fields |
| --- | --- | --- |
| `application.create` | POST | `name`, `environmentId`; optional `appName`, `description`, `serverId` |
| `application.deploy`, `application.redeploy` | POST | `applicationId` |
| `application.stop`, `application.start`, `application.delete` | POST | `applicationId` |
| `application.update` | POST | `applicationId` plus the fields to change |
| `application.saveEnvironment` | POST | `applicationId`, `env`, plus the build fields the OpenAPI schema lists |
| `application.saveDockerProvider` | POST | `applicationId`, `dockerImage`; optional registry fields |
| `application.saveBuildType` | POST | `applicationId`, `buildType` and the build fields the schema requires |

### Compose

| Call | Method | Key fields |
| --- | --- | --- |
| `compose.create` | POST | `name`, `environmentId`; optional `composeType`, `appName`, `composeFile` |
| `compose.update` | POST | `composeId` plus the fields to change |
| `compose.deploy`, `compose.redeploy`, `compose.stop` | POST | `composeId` |
| `compose.delete` | POST | `composeId`, `deleteVolumes` (boolean) |

### Domains

| Call | Method | Key fields |
| --- | --- | --- |
| `domain.create` | POST | `host`; attach with `applicationId` or `composeId`, plus path, port, `https` and certificate values as needed |
| `domain.update` | POST | `host`, `domainId` plus the fields to change |
| `domain.delete` | POST | `domainId` |

### Containers and maintenance

Container state changes are POST calls with `containerId` (optional `serverId`):
`docker.startContainer`, `docker.stopContainer`, `docker.restartContainer`,
`docker.killContainer`, `docker.removeContainer`.

The `settings.clean*`, `settings.reload*`, `server.remove`, `server.update` and
other panel or server maintenance calls are destructive or host-wide. Never call
them without the owner's explicit request.

## Payloads and secrets

- Send payloads that carry a password, environment value or connection string on
  stdin (`--json -`) or from an untracked file (`--json-file <path>`), never on
  the command line where the process list records them.
- The client prints the panel's JSON response. Report only the fields the owner
  needs; never paste passwords, tokens or full connection strings into chat.
- JSON keys and types come from the call's schema. A 400 response names the
  rejected field; fix it from the schema instead of retrying the same body.

## Failure paths

| Symptom | Cause | What to do |
| --- | --- | --- |
| exit 2, missing config or address | setup never saved `panel_url` | run `python3 scripts/skill.py setup`; never guess an address |
| exit 2, `DOKPLOY_API_KEY is empty` | vault key missing from the command environment | resolve the key through the vault flow; put it only in the environment of the single command |
| 400 | payload fails validation | read the error and the endpoint schema, fix the field, then retry once |
| 401 | key is wrong, expired or rotated | stop; replace the vault key once, then retry the single call |
| 403 | key lacks scope, or a proxy refused the client | stop; check the key's scope and any panel or proxy access rule; do not loop |
| 404 | endpoint name or entity id is wrong, or this panel release lacks it | check this reference and `settings.getOpenApiDocument`; no blind variations |
| 5xx | panel, deploy or backing service error | report the endpoint and message; read the resource back before any retry |
| exit 1, unreachable | wrong panel address, DNS, TLS or network down | check the saved address and reachability; no retry loop |
| non-JSON reply | proxy or login page answered instead of the API | check the address, scheme and proxy path |

## Safety

- Start from `project.all` or the specific `.one` read to get ids; never invent
  an id.
- A write needs an explicit request for that action. Approval for one action
  (for example creating a database) does not cover a delete, a port change or
  another write.
- Destructive removes and cleanup calls need their own confirmation; read the
  object back to verify the result.
