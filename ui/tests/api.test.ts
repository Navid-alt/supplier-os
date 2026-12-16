import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, request } from "../src/api";
import "../src/i18n/core";

function mockResponse(status: number, body: unknown, statusText = "Error") {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText,
    json: vi.fn().mockResolvedValue(body),
  } as unknown as Response;
}

describe("request()", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("returns parsed JSON on 2xx responses", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(mockResponse(200, { ok: true }, "OK")));
    const data = await request<{ ok: boolean }>("/health");
    expect(data).toEqual({ ok: true });
  });

  it("throws ApiError with string detail", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(mockResponse(422, { detail: "Ungültiger Wert" })),
    );
    await expect(request("/inquiries")).rejects.toMatchObject({
      status: 422,
      message: "Ungültiger Wert",
    });
  });

  it("formats FastAPI 422 validation error arrays readably", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        mockResponse(422, {
          detail: [
            { loc: ["body", "field"], msg: "Field required" },
            { loc: ["body", "value"], msg: "Input should be a valid number" },
          ],
        }),
      ),
    );
    await expect(request("/quote-lines/1")).rejects.toMatchObject({
      status: 422,
      message: "field: Field required · value: Input should be a valid number",
    });
  });

  it("formats structured {error, gaps} objects and caps shown gaps at 3", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        mockResponse(409, {
          detail: {
            error: "Paket unvollständig",
            gaps: ["Lücke 1", "Lücke 2", "Lücke 3", "Lücke 4"],
          },
        }),
      ),
    );
    await expect(request("/tenders/1/decide")).rejects.toMatchObject({
      status: 409,
      message: "Paket unvollständig — Lücke 1 · Lücke 2 · Lücke 3",
    });
  });

  it("falls back to statusText when detail is absent", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(mockResponse(503, {}, "Service Unavailable")),
    );
    await expect(request("/inquiries")).rejects.toBeInstanceOf(ApiError);
    await expect(request("/inquiries")).rejects.toMatchObject({
      status: 503,
      message: "Service Unavailable",
    });
  });

  it("does not redirect on 401 for /auth endpoints", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(mockResponse(401, { detail: "Nicht angemeldet" })),
    );
    await expect(request("/auth/me")).rejects.toMatchObject({
      status: 401,
      message: "Nicht angemeldet",
    });
  });
});
