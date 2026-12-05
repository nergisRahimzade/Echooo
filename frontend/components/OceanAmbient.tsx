"use client";

import { useEffect, useRef } from "react";
import { usePathname } from "next/navigation";
import { ambientLevel, startOceanAmbient, type OceanAmbient as Ocean } from "@/lib/oceanAmbient";

/**
 * The quiet ocean behind every signed-in screen (lib/oceanAmbient.ts). Lives in the root layout so
 * the water keeps moving across page changes; each new page sends one faint ping.
 * Off on the welcome page, which has the full whale scene. Behind all content (negative z-index),
 * aria-hidden, never takes pointer events.
 */
export default function OceanAmbient() {
  const ref = useRef<HTMLCanvasElement>(null);
  const ocean = useRef<Ocean | null>(null);
  const pathname = usePathname();
  const level = ambientLevel(pathname);

  useEffect(() => {
    if (!ref.current) return;
    const o = startOceanAmbient(ref.current, ambientLevel(window.location.pathname));
    ocean.current = o;
    return () => {
      o.stop();
      ocean.current = null;
    };
  }, []);

  useEffect(() => {
    ocean.current?.setLevel(level);
    // Let the new page settle into view before the sea answers.
    const id = window.setTimeout(() => ocean.current?.ping(), 260);
    return () => window.clearTimeout(id);
  }, [pathname, level]);

  return (
    <canvas
      ref={ref}
      aria-hidden
      data-testid="ocean-ambient"
      className="pointer-events-none fixed inset-0 -z-10 h-screen w-screen"
    />
  );
}
