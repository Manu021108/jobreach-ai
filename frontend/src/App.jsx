import { lazy, Suspense, useEffect, useState } from "react";
import { Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { AppLayout } from "./components/layout/AppLayout";
import { WorkspaceProvider } from "./context/WorkspaceContext";
import { api } from "./lib/api";
import { Auth, VerifyEmail } from "./pages/Auth";
import { Legal } from "./pages/Legal";
import { Onboarding } from "./pages/Onboarding";

const Activity = lazy(() => import("./pages/Activity").then((m) => ({ default: m.Activity })));
const Analytics = lazy(() => import("./pages/Analytics").then((m) => ({ default: m.Analytics })));
const Campaigns = lazy(() => import("./pages/Campaigns").then((m) => ({ default: m.Campaigns })));
const Companies = lazy(() => import("./pages/Companies").then((m) => ({ default: m.Companies })));
const Deliverability = lazy(() => import("./pages/Deliverability").then((m) => ({ default: m.Deliverability })));
const Discovery = lazy(() => import("./pages/Discovery").then((m) => ({ default: m.Discovery })));
const Followups = lazy(() => import("./pages/Followups").then((m) => ({ default: m.Followups })));
const Inbox = lazy(() => import("./pages/Inbox").then((m) => ({ default: m.Inbox })));
const Match = lazy(() => import("./pages/Match").then((m) => ({ default: m.Match })));
const NotFound = lazy(() => import("./pages/NotFound").then((m) => ({ default: m.NotFound })));
const Overview = lazy(() => import("./pages/Overview").then((m) => ({ default: m.Overview })));
const Resume = lazy(() => import("./pages/Resume").then((m) => ({ default: m.Resume })));
const SemanticMatch = lazy(() => import("./pages/SemanticMatch").then((m) => ({ default: m.SemanticMatch })));
const Settings = lazy(() => import("./pages/Settings").then((m) => ({ default: m.Settings })));
const Studio = lazy(() => import("./pages/Studio").then((m) => ({ default: m.Studio })));
const Unlock = lazy(() => import("./pages/Unlock").then((m) => ({ default: m.Unlock })));

function PageLoading() {
  return <div className="page-loading" role="status"><span className="loading-orb"><span /></span><p>Preparing this workspace…</p></div>;
}

function App() {
  const location = useLocation();
  const navigate = useNavigate();
  const [user, setUser] = useState(null);
  const [authReady, setAuthReady] = useState(false);
  const params = new URLSearchParams(location.search);

  useEffect(() => {
    api("/auth/me")
      .then(setUser)
      .catch(() => setUser(null))
      .finally(() => setAuthReady(true));
  }, []);

  if (!authReady) {
    return (
      <div className="auth-loading">
        <span className="loading-orb"><span /></span>
        <strong>Opening JobReach AI</strong>
        <p>Preparing your workspace…</p>
      </div>
    );
  }

  if (!user) {
    if (location.pathname === "/legal") return <Legal standalone />;
    return (
      <Auth
        initialMode={params.get("reset") ? "reset-confirm" : "login"}
        initialToken={params.get("verify") || params.get("reset") || ""}
        onAuthenticated={(nextUser) => {
          setUser(nextUser);
          navigate("/", { replace: true });
        }}
      />
    );
  }

  if (!user.is_verified) {
    return (
      <VerifyEmail
        user={user}
        initialToken={params.get("verify") || ""}
        onVerified={(nextUser) => {
          setUser(nextUser);
          if (nextUser) navigate("/", { replace: true });
        }}
      />
    );
  }

  if (!user.onboarding_completed) {
    return <Onboarding user={user} onCompleted={(nextUser) => setUser(nextUser)} />;
  }

  return (
    <WorkspaceProvider user={user} setUser={setUser}>
      <Suspense fallback={<PageLoading />}>
        <Routes>
          <Route element={<AppLayout />}>
            <Route path="/" element={<Overview />} />
            <Route path="/companies" element={<Companies />} />
            <Route path="/discovery" element={<Discovery />} />
            <Route path="/match" element={<Match />} />
            <Route path="/semantic" element={<SemanticMatch />} />
            <Route path="/studio" element={<Studio />} />
            <Route path="/campaigns" element={<Campaigns />} />
            <Route path="/followups" element={<Followups />} />
            <Route path="/inbox" element={<Inbox />} />
            <Route path="/analytics" element={<Analytics />} />
            <Route path="/activity" element={<Activity />} />
            <Route path="/deliverability" element={<Deliverability />} />
            <Route path="/resume" element={<Resume />} />
            <Route path="/settings" element={<Settings />} />
            <Route path="/unlock" element={<Unlock />} />
            <Route path="/legal" element={<Legal />} />
            <Route path="*" element={<NotFound />} />
          </Route>
        </Routes>
      </Suspense>
    </WorkspaceProvider>
  );
}

export default App;
