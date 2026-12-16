// DE·EN switch. German is the default; the choice persists per browser
// (localStorage via setLang) and survives navigation and reloads.
import { getLang, Lang, setLang, t } from "../i18n";

export default function LangToggle({ dark = false }: { dark?: boolean }) {
  const current = getLang();
  const active = dark ? "font-semibold text-white" : "font-semibold text-slate-900";
  const idle = dark
    ? "text-slate-400 hover:text-white"
    : "text-slate-400 hover:text-slate-700";
  const option = (lang: Lang) => (
    <button
      type="button"
      lang={lang}
      aria-pressed={current === lang}
      data-testid={`lang-${lang}`}
      onClick={() => current !== lang && setLang(lang)}
      className={current === lang ? active : idle}
    >
      {lang.toUpperCase()}
    </button>
  );
  return (
    <span
      role="group"
      aria-label={t("app.language")}
      data-testid="lang-toggle"
      className="inline-flex items-center gap-1 text-xs tracking-wide"
    >
      {option("de")}
      <span aria-hidden="true" className={dark ? "text-slate-500" : "text-slate-300"}>·</span>
      {option("en")}
    </span>
  );
}
