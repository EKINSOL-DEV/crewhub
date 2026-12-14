/* CL-582: the brand of this crewhub as the pages show it: the subtitle under "crewhub" and the colour of the circle. One hook for the three
   places that draw the brand (side menu, login, guided road); it also sets the browser tab title ("crewhub · <subtitle>"), keeping the
   unread count the notifier may have put in front of it. The colour travels as the CSS custom property `--mark-colour` (the stored
   `#rrggbb`, or not set at all: the stylesheet then shows the default). */
import { useEffect, type CSSProperties } from "react";
import { useInstanceBrand } from "../api/instance";
import { useT } from "../i18n";

const COLOUR = /^#[0-9a-f]{6}$/;
const COUNT_PREFIX = /^\(\d+\) /;
let plainTitle: string | null = null; // the tab title the page was served with: it comes back when the subtitle is cleared

export function useBrand(): { subtitle: string; markStyle: CSSProperties | undefined } {
  const { t } = useT();
  const brand = useInstanceBrand().data;
  const subtitle = brand?.subtitle ?? "";
  const colour = brand && COLOUR.test(brand.markColour) ? brand.markColour : "";
  const name = t("app.name");
  useEffect(() => {
    plainTitle ??= document.title.replace(COUNT_PREFIX, "");
    const count = document.title.match(COUNT_PREFIX)?.[0] ?? "";
    document.title = count + (subtitle ? `${name} · ${subtitle}` : plainTitle);
  }, [name, subtitle]);
  return { subtitle, markStyle: colour ? ({ "--mark-colour": colour } as CSSProperties) : undefined };
}
