/**
 * Picks the backend adapter for the Confirm screen.
 *
 *   NEXT_PUBLIC_ECHO_CONFIRM_API=mock  (default) -> MockConfirmApi: in-memory, no server, MOCK badge on screen.
 *   NEXT_PUBLIC_ECHO_CONFIRM_API=real            -> RealConfirmApi: only POST /speak works so far; recognize,
 *                                                   fix, confirm and cancel report "not connected yet" until
 *                                                   Backend documents B3/B4.
 */

import { MockConfirmApi } from "./mockApi";
import { RealConfirmApi } from "./realApi";
import type { ConfirmApi } from "./types";

export const MOCK_TOKEN = "mock-token-not-a-real-user";

export type ConfirmApiMode = "mock" | "real";

export function confirmApiMode(): ConfirmApiMode {
  return process.env.NEXT_PUBLIC_ECHO_CONFIRM_API === "real" ? "real" : "mock";
}

export function createConfirmApi(mode: ConfirmApiMode = confirmApiMode()): ConfirmApi {
  if (mode === "real") return new RealConfirmApi();
  // The mock checks its own pretend token; the real adapter sends the user's B1 token (lib/user.ts).
  return new MockConfirmApi({ token: MOCK_TOKEN, getToken: () => MOCK_TOKEN });
}
