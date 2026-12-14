/* CL-520: the side menu folded to a column of icons. The person's own choice is kept in this browser (localStorage; works without it);
   below FOLD's width the menu folds by itself and opens again when the window is wider, and a wide window keeps the person's choice.
 */
import { useCallback, useEffect, useState } from "react";
import { FOLD, useMedia } from "./media";

const STORAGE_KEY = "crewhub-sidebar-minimised";

function readChoice(): boolean {
  try {
    return localStorage.getItem(STORAGE_KEY) === "1";
  } catch {
    return false;
  }
}
function writeChoice(on: boolean) {
  try {
    localStorage.setItem(STORAGE_KEY, on ? "1" : "0");
  } catch {
    /* private mode: the choice lasts until the page is closed */
  }
}

export function useSidebarFold(): { minimised: boolean; toggle: () => void } {
  const autoFold = useMedia(FOLD);
  const [choice, setChoice] = useState(readChoice);
  /* A person who opens the menu in a narrow window keeps it open until the window is wide again. */
  const [openNarrow, setOpenNarrow] = useState(false);
  useEffect(() => {
    if (!autoFold) setOpenNarrow(false);
  }, [autoFold]);
  const minimised = choice || (autoFold && !openNarrow);
  const toggle = useCallback(() => {
    if (minimised) {
      setChoice(false);
      setOpenNarrow(true);
      writeChoice(false);
    } else {
      setChoice(true);
      writeChoice(true);
    }
  }, [minimised]);
  return { minimised, toggle };
}
