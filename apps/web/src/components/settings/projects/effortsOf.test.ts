/* CL-676: the efforts the forms offer (`effortsOf`) for every case of the ONE case table the server's rule is tested on too (services/api/tests/test_desktop_assistant_effort.py):
   if the form and the server ever differ, one of the two tests fails. */
import { expect, it } from "vitest";
import type { ModelOut } from "../../../api/types";
import cases from "./effortsOf.cases.json";
import { effortsOf } from "./leadFields";

it("offers, case for case, the efforts the server takes", () => {
  const full = cases.catalog as ModelOut[];
  for (const c of cases.cases) {
    expect(effortsOf(c.catalog === "empty" ? [] : full, c.kind, c.model), c.what).toEqual(c.efforts);
  }
});
