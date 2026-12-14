/* CL-474: which layout a page draws, the phone's (under 40rem) or the desktop's, picked ONCE when the page opens and kept until the next navigation. The
   two layouts are different component trees, so a switch in the middle of a page would drop what a person has typed (a reply, an edit, a search, an
   upload). A phone turned to landscape keeps the phone view, and a desktop window made narrower keeps the desktop view, until the next page. The shell
   (src/mobile/MobileShell) is stateless chrome and still follows the width live. */
import { useState } from "react";
import { MOBILE } from "../state/media";

export function usePageLayout(): boolean {
  const [phone] = useState(() => typeof window !== "undefined" && (window.matchMedia?.(MOBILE).matches ?? false));
  return phone;
}
