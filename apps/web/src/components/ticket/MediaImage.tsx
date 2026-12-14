/* A picture in a chat message (CL-180 part 2): the Card variant `card-media`, a `figure.card` with the image inside the plain link to the authenticated
   full-size file (new tab). `src` is only ever an attachment of this app (the caller checks ATTACHMENT_SRC). The box is reserved from the stored
   width and height so the thread does not jump when the picture arrives; not `loading="lazy"`: while it loads the design hides the link, and a lazy image that is not laid out never starts. States: loading (a quiet status line), loaded, broken (an icon and
   "Image not available" with the name, never a broken-image glyph: a 403/404 gives the same). */
import { useState } from "react";
import { useT } from "../../i18n";
import { Icon } from "../Icon";
import { Lightbox, saveFile, useReturnFocus } from "../Lightbox";
import { Button, Card } from "../primitives";

export function MediaImage({ src, alt, width, height }: { src: string; alt: string; width?: number; height?: number }) {
  const { t } = useT();
  const [state, setState] = useState<"loading" | "loaded" | "broken">("loading");
  const [large, setLarge] = useState(false);
  const opener = useReturnFocus(large);
  const name = alt || t("media.name");
  return (
    <Card as="figure" variant="media" data-state={state}>
      {/* Hover or focus shows them (the design's .media-actions); a loading or broken picture has none. */}
      <div className="media-actions">
        <Button size="sm" variant="ghost" iconOnly icon={<Icon name="download" />} aria-label={t("media.download", { name })} onClick={() => saveFile(src, name)} />
        <Button ref={opener} size="sm" variant="ghost" iconOnly icon={<Icon name="maximize" />} aria-label={t("media.viewLarge", { name })} onClick={() => setLarge(true)} />
      </div>
      <a href={src} target="_blank" rel="noopener noreferrer" aria-label={t("ticket.image.open")}>
        <img
          src={src}
          alt={alt}
          decoding="async"
          width={width}
          height={height}
          style={width && height ? { aspectRatio: `${width} / ${height}` } : undefined}
          onLoad={() => setState("loaded")}
          onError={() => setState("broken")}
        />
      </a>
      <div className="media-fallback" role="status">
        <Icon name={state === "broken" ? "alert" : "clock"} size="sm" />
        <span>{state === "broken" ? `${t("media.unavailable")}${alt ? `: ${alt}` : ""}` : t("media.loading")}</span>
      </div>
      {alt && state === "loaded" ? <figcaption>{alt}</figcaption> : null}
      {/* The dialog title is the name, so the picture in it has no alt of its own (axe: image-redundant-alt). */}
      {large ? <Lightbox title={name} src={src} alt="" downloadLabel={t("media.download", { name })} downloadName={name} closeLabel={t("media.closeLarge")} onClose={() => setLarge(false)} /> : null}
    </Card>
  );
}
