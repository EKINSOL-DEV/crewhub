/* The folded cards of the ticket page's side column (CL-525), per person and kept on the server (GET /api/me/panels, PUT /api/me/panels/{panel}) so every device
   agrees. The map is read once per session; a click changes the cache at once and saves, and a failure puts the card back and says why (the usual error toast).
   `<PanelFold panel>` makes the Card inside it a folding one (see `CardFoldContext` in the Card primitive); open unless the person folded it. */
import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useMemo, type ReactNode } from "react";
import { panelsKey, putPanelFolded, usePanelPrefs } from "../../api/me";
import type { PanelPrefs } from "../../api/types";
import { useToast } from "../Toast";
import { CardFoldContext } from "../primitives/Card";

const KEY = panelsKey;

export function PanelFold({ panel, children }: { panel: string; children: ReactNode }) {
  const qc = useQueryClient();
  const { toastError } = useToast();
  const prefs = usePanelPrefs();
  const folded = prefs.data?.panels[panel] === true;
  const onFold = useCallback((next: boolean) => {
    const before = qc.getQueryData<PanelPrefs>(KEY) ?? { panels: {} };
    qc.setQueryData<PanelPrefs>(KEY, { panels: { ...before.panels, [panel]: next } });
    putPanelFolded(panel, next).catch((err: unknown) => {
      qc.setQueryData<PanelPrefs>(KEY, (cur) => ({ panels: { ...(cur?.panels ?? {}), [panel]: before.panels[panel] === true } }));
      toastError(err);
    });
  }, [qc, panel, toastError]);
  const value = useMemo(() => ({ folded, onFold }), [folded, onFold]);
  return <CardFoldContext.Provider value={value}>{children}</CardFoldContext.Provider>;
}
