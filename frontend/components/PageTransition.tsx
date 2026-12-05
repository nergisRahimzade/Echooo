/**
 * Wraps a page's content (everything under the header) so a new page surfaces into place instead of
 * cutting in: a short fade with a gentle rise, or a slide when moving along the header nav
 * (MainNav sets data-nav-dir on <html> for that). Plain CSS (globals.css, "Page transitions"), so it
 * also plays when Next shows a page it kept hidden (back button, revisits): the animation restarts
 * whenever the page goes from hidden to shown. Reduced motion: a short fade only.
 */
export default function PageTransition({
  children,
  className = "",
}: {
  children: React.ReactNode;
  className?: string;
}) {
  return <div className={`page-enter flex flex-1 flex-col ${className}`}>{children}</div>;
}
