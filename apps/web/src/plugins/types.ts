/* GET /api/plugins and PUT /api/projects/<slug>/plugins/<id> (contracts/plugins.py). */
import type { PluginsResponse } from "../api/types";

export type SecretState = "present" | "missing" | "unreadable";
/** SecretOut (one declared secret: whether it is there, never what it is), PluginOut and PluginsResponse are generated from the contract (CL-610.2). */
export type { PluginOut, PluginsResponse, SecretOut } from "../api/types";
export type SecretsKeyState = "ready" | "missing" | "unusable";

// PluginSwitchRequest is generated from the contract (CL-610.2).
export type { PluginSwitchRequest } from "../api/types";
/** CL-915: a plugin that is installed and not running. */
export type LeftOutPlugin = PluginsResponse["leftOut"][number];
