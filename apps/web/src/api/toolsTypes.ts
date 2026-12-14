// The read model of GET /api/tools (CL-43 O3a, services/api/src/crewhub_loops/contracts/hosts.py: ToolsResponse), JSON camelCase.
// ToolsResponse, MachineToolsOut, ToolKeyOut, ToolOut, HerdrOut, SoftwareOut and TailscaleOut are generated from the contract (CL-610.2).
// `installed: null` means the lookup itself failed (never "not installed").

export type { HerdrOut, MachineToolsOut, SoftwareOut, TailscaleOut, ToolKeyOut, ToolOut, ToolsResponse } from "./types"
