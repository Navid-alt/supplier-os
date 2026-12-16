import { beforeEach, describe, expect, it, vi } from "vitest";

describe("specFormat", () => {
  beforeEach(() => {
    localStorage.clear();
    window.history.replaceState({}, "", "/");
    vi.resetModules();
  });

  it("formats German temperatures, pair fields, and candidate arrays", async () => {
    await import("../src/i18n/review");
    const sf = await import("../src/components/specFormat");

    expect(sf.formatTemperatur([null, null])).toBe("—");
    expect(sf.formatTemperatur([null, 95.5])).toBe("max. 95,5 °C");
    expect(sf.formatTemperatur([-10, null])).toBe("min. -10 °C");
    expect(sf.formatTemperatur([80, 80])).toBe("80 °C");
    expect(sf.formatTemperatur([-10, 120])).toBe("-10 bis 120 °C");

    expect(sf.formatSpec("anschluss", ["IG", "AG"])).toBe(
      "Innengewinde / Außengewinde",
    );
    expect(
      sf.specText({ spec_text: { dn: "DN 50" } }, "dn", 50),
    ).toBe("DN 50");
    expect(sf.specText({}, "dn", 50)).toBe("50");
  });

  it("formats English temperatures with decimal points", async () => {
    localStorage.setItem("lang", "en");
    await import("../src/i18n/review");
    const sf = await import("../src/components/specFormat");

    expect(sf.formatTemperatur([null, 95.5])).toBe("max. 95.5 °C");
    expect(sf.formatTemperatur([-10, 120])).toBe("-10 to 120 °C");
  });
});
