import EnrollFlow from "@/components/EnrollFlow";
import Header from "@/components/Header";
import MainNav from "@/components/MainNav";
import PageTransition from "@/components/PageTransition";
import UsageGuide from "@/components/UsageGuide";
import UserGate from "@/components/UserGate";

export default function EnrollPage() {
  return (
    <div className="flex min-h-screen flex-col">
      <Header>
        <MainNav current="/enroll" />
      </Header>
      <UserGate>
        <PageTransition>
          <main className="flex flex-1 flex-col">
            <EnrollFlow />
          </main>
        </PageTransition>
        <UsageGuide page="enroll" />
      </UserGate>
    </div>
  );
}
