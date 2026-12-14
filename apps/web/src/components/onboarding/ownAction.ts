/* CL-610.11: one filled button per state on every setup page (CL-341). When the frame's Continue is quiet (`secondary`: the step is not ready), the step's OWN action
   ("Check again", "Go to Computer") is the thing to press, so it is the primary Button; when Continue is primary, or the step's action is not the way on, it stays a
   plain Button. The frame (desktop) and the phone wizard hand `continueAs` down through this context; a step reads the variant here and draws the same Button as before. */
import { createContext, useContext } from "react";
import type { ContinueAs } from "./primary";

export const ContinueAsContext = createContext<ContinueAs>("primary");

/** The variant of a step's own action: primary while Continue is quiet, else the Button's default. */
export const useOwnActionVariant = (): "primary" | undefined => (useContext(ContinueAsContext) === "secondary" ? "primary" : undefined);
