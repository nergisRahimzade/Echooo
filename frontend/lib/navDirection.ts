/**
 * Which way the next page should slide in (globals.css, "Page transitions"): set on <html> as
 * data-nav-dir when a header-nav link is pressed, cleared once the new page has had time to arrive.
 */
let timer = 0;

export function markNavDirection(dir: "forward" | "back"): void {
  const root = document.documentElement;
  root.dataset.navDir = dir;
  window.clearTimeout(timer);
  timer = window.setTimeout(() => delete root.dataset.navDir, 700);
}
