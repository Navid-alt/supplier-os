import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import OutcomePicker from "../src/components/OutcomePicker";
import "../src/i18n/core";
import "../src/i18n/review";
import { reviewApi } from "../src/reviewApi";

describe("OutcomePicker", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("guards terminal 'won' behind ConfirmDialog and only submits after explicit confirm", async () => {
    const outcomeSpy = vi
      .spyOn(reviewApi, "outcome")
      .mockResolvedValue({ status: "won" });
    const onDone = vi.fn();

    render(<OutcomePicker inquiryId="inq-1" onDone={onDone} />);

    // First click opens modal without calling the API
    fireEvent.click(screen.getByRole("button", { name: "Gewonnen" }));
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(outcomeSpy).not.toHaveBeenCalled();

    // Canceling closes the modal without calling the API
    fireEvent.click(screen.getByRole("button", { name: "Abbrechen" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(outcomeSpy).not.toHaveBeenCalled();

    // Re-open and confirm -> calls API and triggers onDone
    fireEvent.click(screen.getByRole("button", { name: "Gewonnen" }));
    fireEvent.click(screen.getByRole("button", { name: "Bestätigen" }));

    await waitFor(() => {
      expect(outcomeSpy).toHaveBeenCalledWith("inq-1", "won", undefined, undefined);
      expect(onDone).toHaveBeenCalledTimes(1);
    });
  });

  it("requires a loss reason before submitting 'lost' and sends optional note", async () => {
    const outcomeSpy = vi
      .spyOn(reviewApi, "outcome")
      .mockResolvedValue({ status: "lost" });
    const onDone = vi.fn();

    render(<OutcomePicker inquiryId="inq-2" onDone={onDone} />);

    fireEvent.click(screen.getByRole("button", { name: "Verloren …" }));
    const recordLoss = screen.getByRole("button", { name: "Verlust erfassen" });
    expect(recordLoss).toBeDisabled();

    // Choose a loss reason pill and type an optional note
    fireEvent.click(screen.getByRole("button", { name: "Preis" }));
    expect(recordLoss).toBeEnabled();
    fireEvent.change(screen.getByPlaceholderText(/Notiz/i), {
      target: { value: "Mitbewerber 8% günstiger" },
    });
    fireEvent.click(recordLoss);

    await waitFor(() => {
      expect(outcomeSpy).toHaveBeenCalledWith(
        "inq-2",
        "lost",
        "preis",
        "Mitbewerber 8% günstiger",
      );
      expect(onDone).toHaveBeenCalledTimes(1);
    });
  });
});
