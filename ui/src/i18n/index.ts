// UI language: German is the product's language and the default; English
// is a switch (?lang=en, persisted per browser, DE·EN toggle in the
// header). Every visible string goes through t(); each area registers
// its own dictionary module (ui/src/i18n/<area>.ts) so areas never edit
// one shared file. Backend-produced German phrases that the UI merely
// displays (match reasoning, applied price rules, verdict and evidence
// reasons) are translated at display time by registered phrase rules —
// deterministic text substitution, never regeneration.

export type Lang = "de" | "en";

type Entry = { de: string; en: string };
const dict: Record<Lang, Record<string, string>> = { de: {}, en: {} };
const phraseRules: Array<[RegExp, string | ((...m: string[]) => string)]> = [];

export function registerMessages(area: string, messages: Record<string, Entry>): void {
  for (const [key, entry] of Object.entries(messages)) {
    dict.de[`${area}.${key}`] = entry.de;
    dict.en[`${area}.${key}`] = entry.en;
  }
}

/** Display-time translation rules for backend phrases (applied in order,
 *  only when the UI language is English). */
export function registerPhrases(rules: Array<[RegExp, string | ((...m: string[]) => string)]>): void {
  phraseRules.push(...rules);
}

function detect(): Lang {
  try {
    const q = new URLSearchParams(window.location.search).get("lang");
    if (q === "en" || q === "de") localStorage.setItem("lang", q);
    return localStorage.getItem("lang") === "en" ? "en" : "de";
  } catch {
    return "de";
  }
}

let current: Lang = detect();
document.documentElement.lang = current;

export function getLang(): Lang {
  return current;
}

/** Switching reloads the page: every t() call is evaluated at render
 *  time, and a reload is simpler and safer than threading a context
 *  through every component. */
export function setLang(lang: Lang): void {
  try {
    localStorage.setItem("lang", lang);
  } catch {
    /* private mode: the ?lang= parameter below still works */
  }
  const url = new URL(window.location.href);
  url.searchParams.set("lang", lang);
  window.location.assign(url.toString());
}

export function t(key: string, vars?: Record<string, string | number>): string {
  let text = dict[current][key] ?? dict.de[key];
  if (text === undefined) {
    if (import.meta.env.DEV) console.warn(`i18n: missing key ${key}`);
    text = key;
  }
  if (vars) {
    for (const [name, value] of Object.entries(vars)) {
      text = text.split(`{${name}}`).join(String(value));
    }
  }
  return text;
}

/** Backend phrase (German) -> current language. Unknown text passes through.
 *  Backend VALUES reach the display too, typed as text but arriving as
 *  numbers or lists (a stated DN 150, a corrected PN): they are
 *  stringified the way a template literal always did, in both languages. */
export function tp(text: unknown): string {
  if (text == null) return "";
  const value = typeof text === "string" ? text : String(text);
  if (current === "de") return value;
  let out = value;
  for (const [re, rep] of phraseRules) {
    out = out.replace(re, rep as string);
  }
  return out;
}

const LOCALE: Record<Lang, string> = { de: "de-AT", en: "en-GB" };

export const fmt = {
  date(value: string | Date): string {
    return new Date(value).toLocaleDateString(LOCALE[current], { day: "2-digit", month: "2-digit", year: "numeric" });
  },
  dateTime(value: string | Date): string {
    return new Date(value).toLocaleString(LOCALE[current], { dateStyle: "short", timeStyle: "short" });
  },
  money(value: number): string {
    return value.toLocaleString(LOCALE[current], { style: "currency", currency: "EUR" });
  },
  number(value: number, digits = 1): string {
    return value.toLocaleString(LOCALE[current], { maximumFractionDigits: digits });
  },
  percent(value: number, digits = 1): string {
    return `${this.number(value, digits)} %`;
  },
};
