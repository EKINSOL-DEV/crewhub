/* CL-959: the name of a project's lead or a milestone's owner in one line of text, with "(switched off)" behind it when that account is off. */
type Translate = (key: string, vars?: Record<string, string | number>) => string;

export const nameOrOff = (t: Translate, name: string, off: boolean | undefined) => (off ? t("account.off", { name }) : name);
