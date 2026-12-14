/* Toolbar icons: 24×24 strokes in currentColor, same look as the kit's sprite (design/proto.js). The shared sprite
   (Icon.tsx, T3) has no formatting icons, so they live here instead of as loose glyphs or emoji. */
const PATHS = {
  code: '<path d="m9 8-4 4 4 4M15 8l4 4-4 4"/>',
  bullets: '<circle cx="5" cy="7" r="1" fill="currentColor"/><circle cx="5" cy="12" r="1" fill="currentColor"/><circle cx="5" cy="17" r="1" fill="currentColor"/><path d="M10 7h10M10 12h10M10 17h10"/>',
  numbers: '<path d="M10 7h10M10 12h10M10 17h10M4.5 5.5 6 5v4M4.5 14.5c0-1 1.5-1 1.5 0 0 1-1.5 1.5-1.5 2.5H6.5"/>',
  tasks: '<rect x="4" y="5" width="5" height="5" rx="1"/><path d="m5 7.5 1 1 2-2M12 7.5h8M12 16.5h8"/><rect x="4" y="14" width="5" height="5" rx="1"/>',
  quote: '<path d="M6 8h4v5a4 4 0 0 1-4 4M14 8h4v5a4 4 0 0 1-4 4"/>',
  diagram: '<rect x="3.5" y="4" width="7" height="5" rx="1.2"/><rect x="13.5" y="15" width="7" height="5" rx="1.2"/><path d="M7 9v3.5a2 2 0 0 0 2 2h5.5a2 2 0 0 1 2 2V15"/>',
  codeBlock: '<rect x="3.5" y="5" width="17" height="14" rx="2"/><path d="m9.5 10-2 2 2 2M14.5 10l2 2-2 2"/>',
  text: '<path d="M5 18 10 6l5 12M7 14h6M17 9h3M18.5 9v9"/>',
} as const;

export type ToolIconName = keyof typeof PATHS;

export function ToolIcon({ name }: { name: ToolIconName }) {
  return <svg className="icon icon-sm" viewBox="0 0 24 24" aria-hidden="true" dangerouslySetInnerHTML={{ __html: PATHS[name] }} />;
}
