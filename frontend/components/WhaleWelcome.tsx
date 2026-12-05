"use client";

import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { startWhaleWelcome } from "@/lib/whaleWelcome";

/**
 * The welcome heading with the whale echolocation backdrop (lib/whaleWelcome.ts).
 * Screen readers get the heading text once (aria-label); the per-letter spans that light up
 * are aria-hidden. The canvases are portalled to <body> (so they sit behind the page, which must be
 * positioned with z-index 3 or more) and never take pointer events.
 */
export default function WhaleWelcome({
  title,
  className = "",
}: {
  title: string;
  className?: string;
}) {
  const headingRef = useRef<HTMLHeadingElement>(null);
  const seaRef = useRef<HTMLCanvasElement>(null);
  const glRef = useRef<HTMLCanvasElement>(null);
  const sonarRef = useRef<HTMLCanvasElement>(null);
  const [body, setBody] = useState<HTMLElement | null>(null);
  // eslint-disable-next-line react-hooks/set-state-in-effect -- portal target exists only after mount
  useEffect(() => setBody(document.body), []);

  useEffect(() => {
    const heading = headingRef.current;
    const sea = seaRef.current;
    const gl = glRef.current;
    const sonar = sonarRef.current;
    if (!body || !heading || !sea || !gl || !sonar) return;
    let stop: (() => void) | null = null;
    let cancelled = false;
    // three.js is only needed here, so it loads with this page and not with the rest of the app.
    import("three")
      .then((THREE) => THREE)
      .catch(() => null)
      .then((THREE) => {
        if (!cancelled)
          stop = startWhaleWelcome({ heading, sea, gl, sonar }, THREE);
      });
    return () => {
      cancelled = true;
      stop?.();
    };
  }, [body]);

  const layer = "pointer-events-none fixed inset-0 h-screen w-screen";
  return (
    <>
      {body &&
        createPortal(
          <>
            <canvas
              ref={seaRef}
              aria-hidden
              data-testid="whale-sea"
              className={`${layer} z-0`}
            />
            <div
              aria-hidden
              className="whale-seaglow pointer-events-none fixed inset-x-0 bottom-0 z-0 h-[33.4vh]"
            />
            <canvas
              ref={glRef}
              aria-hidden
              data-testid="whale-gl"
              className={`${layer} z-[1]`}
            />
            <canvas
              ref={sonarRef}
              aria-hidden
              data-testid="whale-sonar"
              className={`${layer} z-[2]`}
            />
          </>,
          body,
        )}
      <h1
        ref={headingRef}
        aria-label={title}
        className={`whale-heading ${className}`}
      >
        {Array.from(title).map((c, i) => (
          <span
            key={`${i}-${c}`}
            aria-hidden
            data-letter
            className="whale-letter"
          >
            {c === " " ? " " : c}
          </span>
        ))}
      </h1>
    </>
  );
}
