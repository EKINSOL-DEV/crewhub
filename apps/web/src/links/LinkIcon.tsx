/* Icons of the link chips, keyed by the plugin's `icon` name (design/proto.js paths). Local on purpose: the shared
   sprite (components/Icon.tsx) belongs to the shell, and a chip must not depend on a sprite being mounted. */
const PATHS: Record<string, string> = {
  linear: '<rect x="4" y="4" width="16" height="16" rx="4"/><path d="M8 12.5 11 15.5 16 9"/>',
  doc: '<path d="M5 4.5h9.5a3 3 0 0 1 3 3V20H8a3 3 0 0 1-3-3Z"/><path d="M5 17a3 3 0 0 1 3-3h9.5M9 8.5h5"/>',
  pr: '<circle cx="6.5" cy="5.5" r="2"/><circle cx="6.5" cy="18.5" r="2"/><circle cx="17.5" cy="18.5" r="2"/><path d="M6.5 7.5v9M17.5 16.5V10a3 3 0 0 0-3-3H11M13 5l-2 2 2 2"/>',
  ticket:
    '<path d="M4 7a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v2a3 3 0 0 0 0 6v2a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2v-2a3 3 0 0 0 0-6Z"/><path d="M14 5v2M14 11v2M14 17v2"/>',
  link: '<circle cx="12" cy="12" r="8.5"/><path d="M3.5 12h17M12 3.5c2.5 2.6 3.5 5.4 3.5 8.5s-1 5.9-3.5 8.5c-2.5-2.6-3.5-5.4-3.5-8.5s1-5.9 3.5-8.5Z"/>',
};

export function LinkIcon({ name }: { name: string }) {
  return (
    <svg
      className="icon"
      viewBox="0 0 24 24"
      aria-hidden="true"
      dangerouslySetInnerHTML={{ __html: PATHS[name] ?? PATHS.link }}
    />
  );
}
