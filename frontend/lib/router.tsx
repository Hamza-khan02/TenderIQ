// In-app link for the minimal router (see navigation.ts).
import type { AnchorHTMLAttributes, MouseEvent } from "react";

import { navigate } from "./navigation";

type LinkProps = AnchorHTMLAttributes<HTMLAnchorElement> & { href: string };

/** In-app link: plain <a> (works with middle-click / new tab), client-side navigation on normal click. */
export function Link({ href, onClick, ...rest }: LinkProps) {
  const handle = (event: MouseEvent<HTMLAnchorElement>) => {
    onClick?.(event);
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    navigate(href);
  };
  return <a href={href} onClick={handle} {...rest} />;
}
