/* CL-341: the New project wizard: Continue is the only action of step 1 (the root folder is a prefilled value, not a button), and on the lead step
   "Create the lead" leads until a lead is chosen. */
import { describe, expect, it } from "vitest";
import { rootValue } from "./folders";
import { keyFromName, leadNameOf } from "../../guided/LeadRoad";
import { parseRoad } from "../../guided/roadStore";
import { continueIsPrimary } from "./wizard";

describe("the New project wizard", () => {
  it("prefills the root folder until it is typed in, and keeps Continue primary except on the lead step with no lead", () => {
    expect(rootValue("", false, "/Users/a", "shop")).toBe("/Users/a/Work/shop");
    expect(rootValue("", false, "/Users/a", "")).toBe("/Users/a/Work/slug");
    expect(rootValue("", true, "/Users/a", "shop")).toBe(""); // cleared on purpose: no folder
    expect(rootValue("/x/y", true, "/Users/a", "shop")).toBe("/x/y");
    expect(rootValue("", false, null, "shop")).toBe(""); // no home known: nothing to suggest
    expect(continueIsPrimary(1, false)).toBe(true);
    expect(continueIsPrimary(2, false)).toBe(false);
    expect(continueIsPrimary(2, true)).toBe(true);
    expect(continueIsPrimary(3, true)).toBe(true);
  });

  it("proposes the guided road's project key and lead name from the project name, and reads its saved place defensively (CL-419)", () => {
    expect(keyFromName("demo")).toBe("DEM");
    expect(keyFromName("Shop Web!")).toBe("SHO");
    expect(keyFromName("é")).toBe("E");
    expect(leadNameOf("Shop Web!")).toBe("shop-web");
    expect(leadNameOf("a".repeat(40))).toHaveLength(32);
    expect(parseRoad('{"stage":"making","lead":{"slug":"demo","key":"DEM","name":"demo","project":"demo"}}').stage).toBe("making");
    expect(parseRoad("not json")).toEqual({});
    expect(parseRoad("[1,2]")).toEqual({});
    expect(parseRoad("null")).toEqual({});
  });
});
