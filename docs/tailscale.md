# Reaching crewhub from your other devices with Tailscale

Optional. crewhub listens on **`127.0.0.1` only**: from the machine it runs on you open `http://127.0.0.1:<port>`, and nothing else
on your network can reach it. [Tailscale Serve](https://tailscale.com/kb/1242/tailscale-serve) can show that one port to the devices
on **your own tailnet**, over HTTPS, without opening anything to the internet. This page is the whole procedure. The setup wizard
(step *Tailscale*, `/onboarding?step=tailscale`) shows the same commands with copy buttons.

> **On the crewhub service** (`crewhub service install`, no Docker): point `tailscale serve` at the **sharing port**, which is always the main port + 1
> (`http://127.0.0.1:8421` when the service is on 8420), never at the main port; the restart step is `crewhub service restart`. The details are in
> [`docs/service.md`](service.md). The Docker commands below are for the container install only.

## crewhub changes nothing here

**You run every command yourself.** No crewhub command, page, installer, update or agent runs `tailscale`, changes your Tailscale
setup or edits your env file for this purpose, and no ticket asks the lead agent to do it. The wizard only *reads* what the machine's
doctor report says (is Tailscale installed, is it serving) and shows text you can copy. (Automating this is a backlog item, O17: it
would need to record who approved it, keep any Serve routes you already have, and give back the env file as a reviewed diff, never as
an overwrite.)

## Before you start

- These commands assume a standard install. For a custom deployment, check the operator's settings first (`docs/deploy.md`).
- For the crewhub service, use HTTPS port 443 for Serve. The sharing port rejects origins with an explicit port.
  For **Compose deployments only**, you can choose another HTTPS port, such as 8443. Use that port in both Serve commands
  and include it in the HTTPS origin, public URL and browser address (for example, `https://<machine>.<tailnet>.ts.net:8443`).
- Tailscale is installed and signed in on the machine crewhub runs on (`tailscale status` shows it).
- In the Tailscale admin console, **MagicDNS** and **HTTPS certificates** are enabled for your tailnet (the vendor's page above says
  where). `tailscale status` then shows this machine's name, `<machine>.<tailnet>.ts.net`.
- crewhub is installed and running (see `install.md`). Paths of the standard install: the env file is `~/.config/crewhub-loops/env`
  (`XC/env`); the release in use is `~/.local/share/crewhub-loops/current` (`XD/current`); `<port>` is `CHL_HTTP_PORT` in the env file,
  the port you open crewhub on.
- On Linux, `tailscale serve` needs your user to be Tailscale's *operator*. If it answers "access denied", run
  `sudo tailscale set --operator=$USER` once (the vendor's page explains it).

## The order matters: exposure comes last

### 1. Tell crewhub its Tailscale name in the env file

crewhub refuses a request whose `Host` or `Origin` it was not told about. Add the machine's Tailscale name to the two lists, keeping
the entries already there, and set the two values that make links and the cookie follow the https address:

```
CHL_ALLOWED_HOSTS=127.0.0.1,localhost,api,<machine>.<tailnet>.ts.net
CHL_ALLOWED_ORIGINS=http://127.0.0.1:<port>,http://localhost:<port>,https://<machine>.<tailnet>.ts.net
CHL_PUBLIC_URL=https://<machine>.<tailnet>.ts.net
CHL_COOKIE_SECURE=auto
```

The example omits the port because 443 is the default for HTTPS. `CHL_PUBLIC_URL` is the base of every link crewhub writes into messages,
notices and chat chips (without it they point at `http://127.0.0.1:<port>` and do not open from another device).
`CHL_COOKIE_SECURE=auto` gives the sign-in cookie the `Secure` flag when the request came through https (Serve says so in
`X-Forwarded-Proto`) and not on the loopback address, so signing in on `http://127.0.0.1:<port>` keeps working. The last two lines
need a release whose `compose.local.yaml` passes them through; an older release ignores them (links and the cookie then stay as they
were, which still works).

### 2. Recreate the api container

The api reads the env file only when its container is created. Use the installer's own compose call (the project name of an install is
`crewhub-<8 hex>`, kept in the env file as `CHL_COMPOSE_PROJECT`; the third `-f` file labels the containers as this install's, which
`crewhub-loops status` and `logs` checked before the container install was retired (CL-672: they now answer one sentence, see `docs/install.md`); the fourth names the images of the release in use, which every start of this CLI names too, `:latest` is never used):

```bash
P=$(sed -n 's/^CHL_COMPOSE_PROJECT=//p' ~/.config/crewhub-loops/env)
T=$(basename "$(readlink ~/.local/share/crewhub-loops/current)")
docker --context default compose -p "$P" --env-file ~/.config/crewhub-loops/env --project-directory ~/.local/share/crewhub-loops/current -f ~/.local/share/crewhub-loops/current/compose.yaml -f ~/.local/share/crewhub-loops/current/compose.local.yaml -f ~/.config/crewhub-loops/compose.install.yaml -f ~/.local/state/crewhub-loops/run/images-$T.yaml up -d api
```

Do **not** use another project name: a second api in another project would open the same database. When the host CLI gets a verb for
this (the update ticket, O9a), use that instead; a test keeps this command equal to the CLI's own call until then.

Nothing is reachable from your tailnet yet; crewhub works exactly as before.

### 3. Share the web port, last

```bash
tailscale serve --bg --https=443 http://127.0.0.1:<port>
```

Check what is shared, then open `https://<machine>.<tailnet>.ts.net` from another device on your tailnet and sign in:

```bash
tailscale serve status
```

## Links and the cookie

If your release is older than the change that passes `CHL_PUBLIC_URL` and `CHL_COOKIE_SECURE` from the env file, the two lines are
ignored: links written by crewhub still point at `http://127.0.0.1:<port>` (open the ticket from the board on the other device), and
the sign-in cookie has no `Secure` flag (signing in works over https all the same: it is `HttpOnly` and `SameSite=Lax`). Update
crewhub and run step 2 again to get both.

## Undo

Stop sharing (step 3 only):

```bash
tailscale serve --https=443 off
```

To undo step 1, remove the names you added and run the recreate command (step 2) again. If you already used Serve for something else
on this machine, check `tailscale serve status` before and after: the commands above touch the `https=443` route only.

## Not covered

The commands are the vendor's; flags and defaults change between Tailscale versions, so read the vendor's page for yours if one of them
is refused. Funnel (public internet), ACLs and sharing with other tailnets are outside crewhub's setup. For a custom deployment
(`docs/deploy.md`), use the Compose files, project name and Serve route chosen by its operator.
