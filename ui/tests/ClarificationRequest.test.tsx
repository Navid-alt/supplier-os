import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import "../src/i18n/core";
import "../src/i18n/review";
import ClarificationRequest from "../src/components/ClarificationRequest";

describe("ClarificationRequest", () => {
  it("opens an accessible dialog and closes on Escape", () => {
    render(
      <ClarificationRequest
        inquiryId="inq-1"
        disabled={false}
        onDone={vi.fn()}
        options={{
          rounds_used: 0,
          rounds_max: 2,
          fields: [
            {
              line_no: 1,
              field: "dn",
              label: "Nennweite",
              value: null,
              preselect: true,
              reason: "fehlt",
            },
          ],
        }}
      />,
    );

    const trigger = screen.getByRole("button");
    fireEvent.click(trigger);

    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveAttribute("aria-modal", "true");
    expect(dialog).toHaveAttribute("aria-labelledby");

    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });
});
