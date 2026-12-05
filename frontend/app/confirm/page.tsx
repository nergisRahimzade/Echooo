import ConfirmScreen from "@/components/ConfirmScreen";
import Header from "@/components/Header";
import PageTransition from "@/components/PageTransition";
import UserGate from "@/components/UserGate";
import { confirmApiMode } from "@/lib/confirm/adapter";

/**
 * C1 Confirm screen.
 * Mock mode (default): no sign-in and no server needed; the screen shows a MOCK badge.
 * Real mode (NEXT_PUBLIC_ECHO_CONFIRM_API=real): only for a signed-in user, like /talk, so the
 * user's token (B1) is available for every request.
 */
export default function ConfirmPage() {
  const mode = confirmApiMode();
  const screen = (
    <main className="flex flex-1 flex-col">
      <ConfirmScreen mode={mode} />
    </main>
  );
  return (
    <div className="flex min-h-screen flex-col">
      <Header />
      <PageTransition>{mode === "real" ? <UserGate>{screen}</UserGate> : screen}</PageTransition>
    </div>
  );
}
