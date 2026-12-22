# Run crewhub with Compose

Run the API and web containers from a clone of this repository, with `compose.yaml` and the
local overlay `compose.local.yaml`. You need Docker with Compose 2.39 or newer.

For a local installation without containers, see [Install locally](install-source.md). For
development with hot reload, see [Build from source](build-from-source.md).

**If crewhub already runs on this machine with Compose**, read this first. Use your own project
name, your own env file, your own `CHL_STATE_HOME` and your own port in every step below, never
the existing ones. Otherwise the steps overwrite its env file, change the owner of its data, or
rebuild and restart it. The commands below use the project name `crewhub-loops` and the paths of
a first install: replace them.

Run every command in a shell where no `CHL_` variable is set: an exported value wins over the
env file. This prints nothing in such a shell:

```sh
env | grep '^CHL_'
```

## 1. Clone the repository

```sh
git clone https://github.com/EKINSOL-DEV/crewhub.git
cd crewhub
```

## 2. Make the env file

Copy `.env.local.example` to a file outside the clone and fill it in. It holds no secrets.

```sh
mkdir -p ~/.config/crewhub
cp .env.local.example ~/.config/crewhub/compose.env
```

- `CHL_STATE_HOME`: the folder for the database, the uploads and the API socket.
- `CHL_AGENT_HOME`: your own home folder, such as `/home/you` or `/Users/you`. Compose refuses
  to start without it.
- `CHL_HTTP_PORT`: the loopback port of the web app. Use the same port in `CHL_ALLOWED_ORIGINS`.
- `CHL_OWNER_USER_ID`: the user name of the first admin, which you create in step 5. Use 2–32
  lowercase English letters, digits or hyphens, starting with a letter or digit. Avoid reserved
  IDs (`system`, `legacy-import`, `owner-unset`) and agent names (`crewhub-lead`, `postman`,
  `team-probe`, `builder`).

## 3. Make the state folders

Compose never creates these folders, and the containers run as uid 1000. Make `state`, `uploads`
and `run` inside your `CHL_STATE_HOME`. Replace the path below with yours.

```sh
mkdir -p ~/.local/state/crewhub-loops/state ~/.local/state/crewhub-loops/uploads ~/.local/state/crewhub-loops/run
```

If `id -u` does not print 1000, give the folders to uid 1000:

```sh
sudo chown -R 1000:1000 ~/.local/state/crewhub-loops
```

## 4. Start it

```sh
docker compose --project-name crewhub-loops --env-file ~/.config/crewhub/compose.env -f compose.yaml -f compose.local.yaml up -d --build
```

The first build takes a few minutes. The web app then answers on `127.0.0.1` at your
`CHL_HTTP_PORT` (8765 in the example file):

```sh
curl -fsS http://127.0.0.1:8765/api/health
```

## 5. Create the first admin

Get a one-time setup code from the API container. It lasts 24 hours.

```sh
docker compose --project-name crewhub-loops --env-file ~/.config/crewhub/compose.env -f compose.yaml -f compose.local.yaml exec api crewhub-setup-token
```

Open `http://127.0.0.1:8765` (your port), paste the code into **Setup code**, enter the
`CHL_OWNER_USER_ID` of your env file as **User name**, choose a display name and password, and
click **Create admin account**.

## Update it

Get the new version and build it. The running version is not touched yet.

```sh
git pull --ff-only
docker compose --project-name crewhub-loops --env-file ~/.config/crewhub/compose.env -f compose.yaml -f compose.local.yaml build
```

**If you added a plugin of your own to `plugins/`**, ask the new version whether it still fits. This
runs no plugin and changes nothing:

```sh
docker compose --project-name crewhub-loops --env-file ~/.config/crewhub/compose.env -f compose.yaml -f compose.local.yaml run --rm --no-deps api crewhub-plugin-check
```

- `fit this version`: go on.
- `to go on without it`: the new version starts, but without the plugin that is named. Fix the plugin
  and build again, or go on without it. Its data stays
  ([what that means](plugins.md#a-plugin-that-no-longer-fits-is-left-out)).
- `would not start`, `cannot check` or `made by a newer`: do not go on. Fix what the line says, build
  again if you changed a plugin, and ask again.

The new version can change the database in a way that an older version refuses. To be able to go back,
stop crewhub (below) and copy your `CHL_STATE_HOME` folder first. Then start the new version with the
command of step 4.

## Stop it

```sh
docker compose --project-name crewhub-loops --env-file ~/.config/crewhub/compose.env -f compose.yaml -f compose.local.yaml down
```

Use the same project name and files as for `up`. You do not need `-v`: your data lives in the
folders under `CHL_STATE_HOME`, not in Docker volumes. Start it again with the command of
step 4.
