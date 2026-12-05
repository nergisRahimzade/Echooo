import Header from "@/components/Header";
import MainNav from "@/components/MainNav";
import PageTransition from "@/components/PageTransition";
import TalkScreen from "@/components/TalkScreen";
import UsageGuide from "@/components/UsageGuide";
import UserGate from "@/components/UserGate";

export default function TalkPage() {
  return (
    <div className="flex min-h-screen flex-col">
      <Header>
        <MainNav current="/talk" />
      </Header>
      <UserGate>
        <PageTransition>
          <main className="flex flex-1 flex-col">
            <TalkScreen />
          </main>
        </PageTransition>
        <UsageGuide page="talk" />
      </UserGate>
    </div>
  );
}
