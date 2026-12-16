import { afterEach, describe, expect, it, vi } from "vitest";
import "../src/i18n/core";
import { ApiError, request } from "../src/api";

describe("api request()", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("sets JSON Content-Type for non-FormData requests", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ ok: true }), { status: 200 }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const data = await request<{ ok: boolean }>("/ping", {
      method: "POST",
      body: JSON.stringify({ a: 1 }),
    });
    expect(data).toEqual({ ok: true });
    const headers = fetchMock.mock.calls[0][1].headers as Headers;
    expect(headers.get("Content-Type")).toBe("application/json");
  });

  it("omits Content-Type for FormData so the browser sets the multipart boundary", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ status: "created" }), { status: 200 }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const body = new FormData();
    body.append("note", "Test");
    await request("/inquiries/capture", { method: "POST", body });
    const headers = fetchMock.mock.calls[0][1].headers as Headers;
    expect(headers.has("Content-Type")).toBe(false);
  });

  it("formats FastAPI Pydantic validation error arrays readably", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({
          detail: [{ loc: ["body", "sender_email"], msg: "invalid email" }],
        }),
        { status: 422 },
      ),
    );
    vi.stubGlobal("fetch", fetchMock);

    await expect(request("/inquiries/1/sender")).rejects.toThrowError(
      new ApiError(422, "sender_email: invalid email"),
    );
  });
});
