import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import "../src/i18n/core";
import { api } from "../src/api";
import { reviewApi } from "../src/reviewApi";
import Inbox from "../src/pages/Inbox";

describe("Inbox", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("surfaces an alert banner when inquiries fail to load", async () => {
    vi.spyOn(api, "inquiries").mockRejectedValue(new Error("Service unavailable"));
    vi.spyOn(reviewApi, "worklist").mockResolvedValue({
      followups_due: [],
      escalations: [],
      outcome_missing: [],
      grace_days: 7,
    });

    render(
      <MemoryRouter>
        <Inbox />
      </MemoryRouter>,
    );

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent("Service unavailable");
    });
  });

  it("renders keyboard-accessible inquiry links for rows", async () => {
    vi.spyOn(api, "inquiries").mockResolvedValue([
      {
        id: "inq-42",
        status: "in_review",
        sender_email: "buyer@example.com",
        subject: "Valves DN65",
        product_family: "absperrklappe",
        created_at: "2026-09-01T10:00:00Z",
        badges: {
          duplicate_suspect: false,
          alerts: 0,
          unpriced: 0,
          stale_messages: false,
          reply_after_send: false,
        },
        quote_total: 1200,
      },
    ]);
    vi.spyOn(reviewApi, "worklist").mockResolvedValue({
      followups_due: [],
      escalations: [],
      outcome_missing: [],
      grace_days: 7,
    });

    render(
      <MemoryRouter>
        <Inbox />
      </MemoryRouter>,
    );

    const link = await screen.findByRole("link", { name: "buyer@example.com" });
    expect(link).toHaveAttribute("href", "/inquiries/inq-42");
  });
});
