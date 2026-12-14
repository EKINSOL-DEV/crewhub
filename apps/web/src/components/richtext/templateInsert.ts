/* CL-369: what the editor's Templates menu inserts. Pure, so the rule is testable without an editor: an empty editor takes the template's sections; text that was typed stays and the
   sections come after it. A template never replaces anything. */

/** A template the toolbar's Templates menu can insert: its sections as document nodes, and the hints shown as placeholder text (never stored). `fits` = offered first. */
export interface EditorTemplate {
  key: string;
  label: string;
  fits: boolean;
  /** The project's own choice for this ticket (CL-369 part 2): listed first and marked; picking it is still a click. */
  chosen?: boolean;
  nodes: Record<string, unknown>[];
  hints: Record<string, string>;
}

export const withTemplate = (current: Record<string, unknown>[], template: EditorTemplate, empty: boolean): Record<string, unknown>[] => [...(empty ? [] : current), ...template.nodes];
