import { beforeEach, describe, expect, it, vi } from "vitest";

describe("i18n runtime", () => {
  beforeEach(() => {
    localStorage.clear();
    window.history.replaceState({}, "", "/");
    vi.resetModules();
  });

  it("defaults to German, interpolates vars, and falls back to missing key", async () => {
    const i18n = await import("../src/i18n/index");
    i18n.registerMessages("sample", {
      greeting: { de: "Hallo {name}", en: "Hello {name}" },
    });

    expect(i18n.getLang()).toBe("de");
    expect(i18n.t("sample.greeting", { name: "Anna" })).toBe("Hallo Anna");
    expect(i18n.t("sample.unknownKey")).toBe("sample.unknownKey");
    expect(i18n.tp(null)).toBe("");
    expect(i18n.tp(42)).toBe("42");
  });

  it("switches to English from localStorage and applies phrase rules via tp()", async () => {
    localStorage.setItem("lang", "en");
    const i18n = await import("../src/i18n/index");
    i18n.registerMessages("sample", {
      greeting: { de: "Hallo {name}", en: "Hello {name}" },
    });
    i18n.registerPhrases([[/\bVorlage fehlt\b/g, "Template missing"]]);

    expect(i18n.getLang()).toBe("en");
    expect(document.documentElement.lang).toBe("en");
    expect(i18n.t("sample.greeting", { name: "Anna" })).toBe("Hello Anna");
    expect(i18n.tp("Vorlage fehlt — bitte prüfen")).toBe(
      "Template missing — bitte prüfen",
    );
  });

  it("formats numbers and percentages in the active locale", async () => {
    localStorage.setItem("lang", "en");
    const i18n = await import("../src/i18n/index");
    expect(i18n.fmt.percent(95.5)).toBe("95.5 %");
  });
});
