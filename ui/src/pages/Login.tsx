import { useState } from "react";
import { Navigate } from "react-router-dom";
import { api } from "../api";
import LangToggle from "../components/LangToggle";
import { t, tp } from "../i18n";

export default function Login({ loggedIn }: { loggedIn: boolean }) {
  const [email, setEmail] = useState("");
  const [sent, setSent] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (loggedIn) return <Navigate to="/" replace />;

  return (
    <div className="min-h-screen flex items-center justify-center">
      <div className="bg-white rounded-xl shadow p-8 w-full max-w-md">
        <div className="flex items-start justify-between mb-2">
          <h1 className="text-xl font-semibold">{t("login.title")}</h1>
          <LangToggle />
        </div>
        <p className="text-sm text-slate-500 mb-6">
          {t("login.intro")}
        </p>
        {sent ? (
          <p className="text-emerald-700">
            {t("login.sent")}
          </p>
        ) : (
          <form
            onSubmit={async (e) => {
              e.preventDefault();
              if (busy) return;
              setError(null);
              setBusy(true);
              try {
                await api.requestLink(email);
                setSent(true);
              } catch (err) {
                setError(err instanceof Error ? err.message : String(err));
              } finally {
                setBusy(false);
              }
            }}
          >
            {error && (
              <div
                role="alert"
                className="text-sm text-rose-700 bg-rose-50 border border-rose-200 rounded-lg px-3 py-2 mb-4"
              >
                {tp(error)}
              </div>
            )}
            <input
              type="email"
              required
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder={t("login.placeholder")}
              className="w-full border rounded-lg px-3 py-2 mb-4"
            />
            <button
              disabled={busy}
              className="w-full bg-slate-900 text-white rounded-lg
                         py-2 font-medium disabled:opacity-50"
            >
              {t("login.request")}
            </button>
          </form>
        )}
      </div>
    </div>
  );
}
