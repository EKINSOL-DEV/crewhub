import { expect, test } from "vitest";
import { translate } from "../../../i18n";
import { leftOutKey } from "./FeatureTable";

test("a left-out package never says that a working feature does not run", () => {
  const row = (value: boolean, reason: "package_unavailable" | "project_archived" | null) => {
    const key = leftOutKey({ leftOut: "reserved_id", value, reason });
    return key && translate("en", key, { id: "automations" });
  };
  expect(row(true, null)).toMatch(/^This feature keeps working\./);
  expect(row(true, "package_unavailable")).toMatch(/^Switched on, but the plugin folder automations .* New work is paused/);
  for (const text of [row(false, null), row(true, "project_archived")]) expect(text).toMatch(/^A plugin folder with the same name/);
  expect(leftOutKey({ leftOut: null, value: true, reason: "package_unavailable" })).toBeNull();
});
