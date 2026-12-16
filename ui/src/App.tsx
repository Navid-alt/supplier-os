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
          <NavLink
            to="/"
            end
            data-testid="nav-inbox"
            className={({ isActive }) =>
              `font-semibold px-2.5 py-1 rounded-md transition-colors ${
                isActive ? "bg-slate-800 text-white" : "text-slate-100 hover:bg-slate-800/60"
              }`
            }
          >
            {t("app.nav.inbox")}
          </NavLink>
          <nav className="flex items-center gap-1.5 text-sm">
            {[
              { to: "/tenders", testId: "nav-tenders", label: t("app.nav.tenders") },
              { to: "/nachweise", testId: "nav-nachweise", label: t("app.nav.evidence") },
              { to: "/kpis", testId: "nav-kpis", label: t("app.nav.kpis") },
              { to: "/postausgang", testId: "nav-outbox", label: t("app.nav.outbox") },
            ].map((item) => (
              <NavLink
                key={item.to}
                to={item.to}
                data-testid={item.testId}
                className={({ isActive }) =>
                  `px-2.5 py-1 rounded-md transition-colors ${
                    isActive
                      ? "bg-slate-800 text-white font-medium"
                      : "text-slate-300 hover:text-white hover:bg-slate-800/60"
                  }`
                }
              >
                {item.label}
              </NavLink>
            ))}
            <span className="mx-2 h-4 w-px bg-slate-700" aria-hidden="true" />
            <span className="text-slate-400 text-xs">{email}</span>
            <button
              className="px-2 py-1 rounded-md text-slate-300 hover:text-white hover:bg-slate-800/60 transition-colors"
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
