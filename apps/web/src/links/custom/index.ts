import type { ComponentType } from "react";
import type { LinkChipProps } from "../props";

/* A link type needs no web file. Add `custom/<type>.tsx` and register it here only for a chip that must look
   different from the standard one (the key is the link type id). */
export const customChips: Record<string, ComponentType<LinkChipProps>> = {};
