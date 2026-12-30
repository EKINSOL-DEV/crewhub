/* `@crewhub/plugin-sdk/graph` (CL-860): the node library and its styles, for a page of a built-in plugin. Import it only from a module that is loaded with `lazy`: it is a big part of the app. */
export * from "@xyflow/react";
import "../components/automations/builder/builder.css";
import "@xyflow/react/dist/base.css";
import "../components/automations/graph/graph.css";
