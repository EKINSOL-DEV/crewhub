/* CL-314: the key of an external bot is made HERE, in the owner's browser, and only its sha256 digest is sent: the server never sees the key.
   The same shape as `crewhub` makes on a machine (clients/crewhub.py `make_key_file`): `chl_` + 43 base64url characters of 32 random bytes;
   the digest is the sha256 of the whole string (with `chl_`), 64 lower-case hex. The caller keeps the key in the state of ONE dialog and
   nowhere else: no query cache, no storage, no URL, no log. */

const PREFIX = "chl_";
const BYTES = 32;

function base64url(bytes: Uint8Array): string {
  let binary = "";
  for (const b of bytes) binary += String.fromCharCode(b);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function hex(bytes: ArrayBuffer): string {
  return [...new Uint8Array(bytes)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

/** The key can only be made where the browser has `crypto.subtle`: a secure context (https, or localhost). */
export function canMakeKey(): boolean {
  return typeof crypto !== "undefined" && typeof crypto.subtle?.digest === "function" && typeof crypto.getRandomValues === "function";
}

export async function makeKey(): Promise<{ key: string; digest: string }> {
  const key = PREFIX + base64url(crypto.getRandomValues(new Uint8Array(BYTES)));
  const digest = hex(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(key)));
  return { key, digest };
}
