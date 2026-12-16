import { lazy, Suspense, useEffect, useState } from "react";
import {
  Navigate,
  NavLink,
  Route,
  Routes,
  useNavigate,
} from "react-router-dom";
import { api } from "./api";
import ErrorBoundary from "./components/ErrorBoundary";
import LangToggle from "./components/LangToggle";
import { t } from "./i18n";
import { OpsMode, outboxApi } from "./outboxApi";
import Inbox from "./pages/Inbox";
import Login from "./pages/Login";
import Review from "./pages/Review";

const Capture = lazy(() => import("./pages/Capture"));
const Kpis = lazy(() => import("./pages/Kpis"));
const Nachweise = lazy(() => import("./pages/Nachweise"));
const Postausgang = lazy(() => import("./pages/Postausgang"));
const TenderDetail = lazy(() => import("./pages/TenderDetail"));
const Tenders = lazy(() => import("./pages/Tenders"));

export default function App() {
  const [email, setEmail] = useState<string | null | undefined>(undefined);
  const navigate = useNavigate();

  const [mode, setMode] = useState<OpsMode | null>(null);

  useEffect(() => {
    api.me().then((r) => setEmail(r.email)).catch(() => setEmail(null));
  }, []);

  useEffect(() => {
    if (!email) return;
    outboxApi.mode().then(setMode).catch(() => setMode(null));
  }, [email]);

  if (email === undefined) {
    return <div className="p-8 text-slate-500">{t("app.loading")}</div>;
  }

  return (
    <div className="min-h-screen">
      {email && mode?.shadow_mode && (
        <div className="bg-amber-500 text-slate-900 text-center text-sm
                        font-medium py-1">
          {t("app.shadowBanner")}
        </div>
      )}
      {email && (
        <header className="bg-slate-900 text-white px-6 py-3 flex
                           items-center justify-between">
          <NavLink to="/" end data-testid="nav-inbox" className="font-semibold">
            {t("app.nav.inbox")}
          </NavLink>
          <nav className="flex items-center gap-4 text-sm">
            <NavLink to="/tenders" data-testid="nav-tenders" className="underline">
              {t("app.nav.tenders")}
            </NavLink>
            <NavLink to="/nachweise" data-testid="nav-nachweise" className="underline">
              {t("app.nav.evidence")}
            </NavLink>
            <NavLink to="/kpis" data-testid="nav-kpis" className="underline">
              {t("app.nav.kpis")}
            </NavLink>
            <NavLink to="/postausgang" data-testid="nav-outbox" className="underline">
              {t("app.nav.outbox")}
            </NavLink>
            <span className="text-slate-300">{email}</span>
            <button
              className="underline"
              onClick={async () => {
                await api.logout();
                setEmail(null);
                navigate("/login");
              }}
            >
              {t("app.logout")}
            </button>
            <LangToggle dark />
          </nav>
        </header>
      )}
      <ErrorBoundary>
        <Suspense
          fallback={<div className="p-8 text-slate-500">{t("app.loading")}</div>}
        >
          <Routes>
            <Route path="/login" element={<Login loggedIn={!!email} />} />
            <Route
              path="/"
              element={email ? <Inbox /> : <Navigate to="/login" replace />}
            />
            <Route
              path="/inquiries/:id"
              element={email ? <Review /> : <Navigate to="/login" replace />}
            />
            <Route
              path="/capture"
              element={email ? <Capture /> : <Navigate to="/login" replace />}
            />
            <Route
              path="/kpis"
              element={email ? <Kpis /> : <Navigate to="/login" replace />}
            />
            <Route
              path="/tenders"
              element={email ? <Tenders /> : <Navigate to="/login" replace />}
            />
            <Route
              path="/nachweise"
              element={email ? <Nachweise /> : <Navigate to="/login" replace />}
            />
            <Route
              path="/postausgang"
              element={email ? <Postausgang /> : <Navigate to="/login" replace />}
            />
            <Route
              path="/tenders/:id"
              element={
                email ? <TenderDetail /> : <Navigate to="/login" replace />
              }
            />
          </Routes>
        </Suspense>
      </ErrorBoundary>
    </div>
  );
}
