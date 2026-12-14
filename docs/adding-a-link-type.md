# Adding a link type

A new type is **one Python file**. The web reads everything from `GET /api/links/types`.

1. Create `services/api/src/crewhub_loops/links/plugins/<name>.py` that defines `PLUGIN`, a class or factory
   called with `LinksConfig`. Return `None` to omit a disabled type.
   Start from `plugins/url.py` (no fetch) or `plugins/github_pr.py` (fetch).
   - `type = LinkType(id, label, icon, pattern, flags, chip, priority)`. The pattern must stay in the common subset
     of Python `re` and JavaScript: no lookbehind, no named groups, flags only `i`. Python compiles it with
     `re.ASCII` and JS without `u`, so `\w`, `\d` and `\b` agree. `priority`: at the same start the higher one wins
     (`url` is 0); a longer match wins a tie.
   - `canonical(m)` returns `(ref, url)` or `None` (= not a link). Parse URLs structurally: `parse_https(url, host)`
     requires https, the exact host, no userinfo, no port.
   - `from_ref(ref)` (explicit `{type, ref}` adds) defaults to "the pattern matches the whole ref".
   - Fetching: set `host` (the host of the links) and `api_host` (the only host `fetch` may talk to; the fetcher refuses every other
     host, port, userinfo and redirect, caps the body at 256 KiB via `request_json`, and retries only 5xx/timeouts) and
     `secret_name` (file in the secrets dir). Implement `fetch(ref, http, secret)` returning `Resolved(title, status)`
     or raising `FetchError("short text")`; never put a response body or a key in the message. No `host`, no
     `fetch`: set `fetchable = False`.
   - An empty or missing secret file means no fetch and no error: the chip shows icon + ref.
2. Web strings: the chip label is `link.type.<id>` in `apps/web/src/i18n/en/enums.ts`; nothing checks that every
   id has a string (a missing one shows the raw key). A plugin that needs a new icon name also
   needs its path in `apps/web/src/links/LinkIcon.tsx`; the existing names are `linear`, `doc`, `pr`, `ticket`, `link`.
3. Only when the chip must look different: `apps/web/src/links/custom/<id>.tsx`, registered in `custom/index.ts`.

Config that a pattern depends on lives in the seed folder's `links.yaml` (`linear.team_keys`, `linear.workspace`), or for a
host in `CHL_LINEAR_TEAMS` and `CHL_LINEAR_WORKSPACE`, which win (CL-491.2: the repository's file names neither); ticket prefixes are
the project keys (`projects.yaml`, and the `projects` table at `setup()`).

To enable Outline, set `CHL_OUTLINE_HOST` in the API environment to a bare hostname such as
`docs.example.com`. Omit the scheme, credentials, port, path and whitespace. Use at most 253 ASCII
characters and at least two labels separated by single dots. Each label must contain 1–63 letters,
digits or hyphens, with no leading or trailing hyphen. The final label must contain only letters
and be at least two characters long. Punycode labels (`xn--`) are unsupported. An unset, empty or
invalid value disables the Outline type and leaves `links-outline-api-key` unread. With a valid
host, the key is sent only to `https://<host>/api/documents.info`. Redirects are refused.
