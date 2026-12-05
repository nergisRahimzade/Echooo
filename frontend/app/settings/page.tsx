import Header from "@/components/Header";
import MainNav from "@/components/MainNav";
import PageTransition from "@/components/PageTransition";
import SettingsPanel from "@/components/SettingsPanel";
import UsageGuide from "@/components/UsageGuide";
import UserGate from "@/components/UserGate";

export default function SettingsPage() {
  return (
    <div className="flex min-h-screen flex-col">
      <Header>
        <MainNav current="/settings" />
      </Header>
      <UserGate>
        <PageTransition>
          <main className="flex flex-1 flex-col">
            <SettingsPanel />
          </main>
        </PageTransition>
        <UsageGuide page="settings" />
      </UserGate>
    </div>
  );
}
