/** A section's place in the panel: what a link and a breadcrumb need to know (no imports:
 * the browser loads this file). */
export type SectionPlace = {
  href: string;
  /** Only its own address is "in" it (the home, which every panel address starts with). */
  exact?: boolean;
  /** Other addresses that belong to it: a request is opened from the queue. */
  also?: string[];
};

/** Whether the address is the section's own or one under it. */
export function inSection(pathname: string, { href, exact, also = [] }: SectionPlace): boolean {
  if (exact) return pathname === href;
  return [href, ...also].some((base) => pathname === base || pathname.startsWith(`${base}/`));
}
