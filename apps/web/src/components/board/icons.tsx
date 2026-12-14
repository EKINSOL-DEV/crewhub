/* Icons the T3 sprite does not have yet (paths from design/proto.js), drawn inline so T3's Icon.tsx stays untouched. */
const PATHS = {
  board: '<rect x="3.5" y="4" width="17" height="16" rx="2"/><path d="M9.5 4v16M15 4v10"/>',
  list: '<path d="M9 6h11M9 12h11M9 18h11"/><circle cx="4.5" cy="6" r="1" fill="currentColor"/><circle cx="4.5" cy="12" r="1" fill="currentColor"/><circle cx="4.5" cy="18" r="1" fill="currentColor"/>',
  overview: '<rect x="3.5" y="3.5" width="7" height="7" rx="1.5"/><rect x="13.5" y="3.5" width="7" height="7" rx="1.5"/><rect x="3.5" y="13.5" width="7" height="7" rx="1.5"/><rect x="13.5" y="13.5" width="7" height="7" rx="1.5"/>',
  filter: '<path d="M4 5h16l-6 7.5V19l-4 1.5v-8Z"/>',
  bug: '<rect x="7" y="8" width="10" height="11" rx="5"/><path d="M9.5 8a2.5 2.5 0 0 1 5 0M4 13h3M17 13h3M5 19l2.5-2M19 19l-2.5-2M5 7l2.5 2M19 7l-2.5 2"/>',
  question: '<circle cx="12" cy="12" r="8.5"/><path d="M9.5 9.5a2.5 2.5 0 1 1 3.6 2.2c-.7.4-1.1.9-1.1 1.8"/><circle cx="12" cy="16.6" r=".6" fill="currentColor"/>',
  milestone: '<path d="M12 3.5l8.5 8.5-8.5 8.5L3.5 12z"/>',
  calendar: '<rect x="3" y="4" width="18" height="18" rx="2"/><path d="M16 2v4M8 2v4M3 10h18"/>',
  box: '<path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"/><path d="M3.3 7 12 12l8.7-5M12 22V12M7.5 4.2l9 5.2"/>',
  subtask: '<path d="M6 4v8a4 4 0 0 0 4 4h4"/><rect x="14" y="12.5" width="6.5" height="7" rx="1.5"/><circle cx="6" cy="4" r="1.2" fill="currentColor"/>',
  report: '<path d="M6 3.5h8l4 4v13H6Z"/><path d="M14 3.5v4h4M9 12h6M9 16h6"/>',
  feature: '<path d="m12 4 2.3 5 5.2.6-3.9 3.6 1.1 5.3L12 15.7 7.3 18.5l1.1-5.3L4.5 9.6l5.2-.6Z"/>',
} as const;

export type MiniIconName = keyof typeof PATHS;

export function MiniIcon({ name, size }: { name: MiniIconName; size?: "sm" | "lg" }) {
  return (
    <svg
      className={size ? `icon icon-${size}` : "icon"}
      viewBox="0 0 24 24"
      aria-hidden="true"
      dangerouslySetInnerHTML={{ __html: PATHS[name] }}
    />
  );
}

/* State glyph of a milestone (CL-37): one diamond per state, the shape first (outline planned, half active, filled done,
   struck cancelled, dashed "No milestone"), the colour second (`.milestone-icon[data-state]`, design/kit.css). */
const DIAMOND = '<path d="M12 3.5l8.5 8.5-8.5 8.5L3.5 12z"';
const GLYPH = {
  planned: `${DIAMOND}/>`,
  active: `${DIAMOND}/><path d="M12 3.5L3.5 12 12 20.5z" fill="currentColor" stroke="none"/>`,
  done: `${DIAMOND} fill="currentColor"/>`,
  cancelled: `${DIAMOND}/><path d="M6.5 17.5l11-11"/>`,
  none: `${DIAMOND} stroke-dasharray="2.5 2.5"/>`,
} as const;

export type MilestoneGlyph = keyof typeof GLYPH;

export function MilestoneIcon({ state, size }: { state: MilestoneGlyph; size?: "sm" | "lg" }) {
  return (
    <svg
      className={size ? `icon icon-${size} milestone-icon` : "icon milestone-icon"}
      viewBox="0 0 24 24"
      aria-hidden="true"
      data-state={state}
      dangerouslySetInnerHTML={{ __html: GLYPH[state] }}
    />
  );
}
