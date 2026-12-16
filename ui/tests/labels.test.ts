import { beforeEach, describe, expect, it, vi } from "vitest";
import { parseLocalizedNumber } from "../src/components/ConfirmDialog";

describe("labels & localized number parsing", () => {
  beforeEach(() => {
    localStorage.clear();
    window.history.replaceState({}, "", "/");
    vi.resetModules();
  });

  it("formats labels, fallbacks, actors, and liefertermin in German", async () => {
    const labels = await import("../src/labels");

    expect(labels.label({ a: "Alpha" }, "a")).toBe("Alpha");
    expect(labels.label({ a: "Alpha" }, "unknown")).toBe("unknown");
    expect(labels.familyLabel("kugelhahn")).toBe("Kugelhahn");
    expect(labels.familyLabel("sonderventil")).toBe("Sonderventil");
    expect(labels.unitLabel(null)).toBe("");
    expect(labels.unitLabel("Stk")).toBe("Stk");
    expect(labels.unitLabel("box")).toBe("box");
    expect(labels.actorLabel("worker:pricing")).toBe("System");
    expect(labels.actorLabel("reviewer@example.com")).toBe("reviewer@example.com");

    expect(labels.liefertermin(["2026-10-12", "2026-10-12"])).toBe("12.10.2026");
    expect(labels.liefertermin(["2026-10-12", "2026-10-18"])).toBe(
      "12.10.2026 – 18.10.2026",
    );
    expect(labels.liefertermin(["2026-10-12", null])).toBe("12.10.2026");
  });

  it("formats liefertermin dates in DD/MM/YYYY when UI language is English", async () => {
    localStorage.setItem("lang", "en");
    const labels = await import("../src/labels");

    expect(labels.liefertermin(["2026-10-12", "2026-10-18"])).toBe(
      "12/10/2026 – 18/10/2026",
    );
    expect(labels.specValueLabel("anschluss", "flansch")).toBe("Flanged");
  });

  it("parses German and English decimals and rejects invalid numeric input", () => {
    expect(parseLocalizedNumber("12,5")).toBe(12.5);
    expect(parseLocalizedNumber(" 42.75 ")).toBe(42.75);
    expect(parseLocalizedNumber("0")).toBe(0);
    expect(parseLocalizedNumber("")).toBeNull();
    expect(parseLocalizedNumber("abc")).toBeNull();
    expect(parseLocalizedNumber("Infinity")).toBeNull();
  });
});
