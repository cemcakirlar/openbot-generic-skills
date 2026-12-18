# Panel API reference (`dokploy-openbot-setup`)

Calls use `openbot_skillkit.integrations.dokploy.Api` (`<panel>/api/<entity>.<action>`
with `x-api-key` and custom `User-Agent`).

## Endpoints used

| Call | Method | Purpose |
| --- | --- | --- |
| `project.all` | GET | Resolve target project and environments |
| `github.githubProviders` | GET | Resolve GitHub provider ID |
| `compose.create` | POST | Create compose app (`appName: openbot-<slug>`) |
| `compose.update` | POST | Reconcile git source fields dropped by `compose.create` |
| `compose.one` | GET | Read `composeStatus` and stored `appName` |
| `compose.deploy` | POST | Build and start compose app |
| `compose.delete` | POST | Delete compose app (`deleteVolumes: true|false`) |
| `docker.getContainersByAppNameMatch` | GET | Lookup container with `appName` and `appType=docker-compose` |
| `docker.writeContainerFile` | POST | Copy helper script or claim into `container_work_dir` (`docker cp`) |
| `docker.readContainerFile` | GET | Read command output back (`docker exec cat`) |
| `docker.deleteContainerFile` | POST | Remove helper/claim/output files (`docker exec rm`) |
| `schedule.create` | POST | Create disabled one-shot compose schedule (`enabled: false`) |
| `schedule.runManually` | POST | Trigger command inside the running service container |
| `schedule.delete` | POST | Clean up schedule row in `finally` |

## Why schedules are used

Dokploy's `docker` API router exposes lifecycle and container file endpoints,
not `exec`. Running a command inside the host container uses an `enabled: false`
compose schedule triggered via `schedule.runManually`, writing output into
`<container_work_dir>/hostctl-out.txt` and ending with `== done ==`.

Because Dokploy stores the schedule `command` string in plain text in its
database, one-time claims are **never** placed in the command string: the claim
is written to `<container_work_dir>/hostctl-claim.txt`, read on stdin by the
helper script, and deleted immediately afterwards via `docker.deleteContainerFile`
(falling back to blanking via `docker.writeContainerFile` if needed).

## Container lookup detail

`docker.getContainersByAppNameMatch` must pass `appType="docker-compose"` so
Dokploy filters by the `com.docker.compose.project` label instead of grepping
container names (which may be a fixed `container_name` in the compose file).
