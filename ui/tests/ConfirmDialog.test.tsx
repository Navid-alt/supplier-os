import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import ConfirmDialog from "../src/components/ConfirmDialog";
import "../src/i18n/core";
import "../src/i18n/review";

describe("ConfirmDialog", () => {
  it("renders nothing when closed and focuses Cancel on irreversible confirmation", () => {
    const onConfirm = vi.fn();
    const onCancel = vi.fn();

    const { rerender } = render(
      <ConfirmDialog
        open={false}
        title="Gewonnen"
        message="Als gewonnen erfassen? Das ist endgültig."
        confirmLabel="Bestätigen"
        onConfirm={onConfirm}
        onCancel={onCancel}
      />,
    );
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

    rerender(
      <ConfirmDialog
        open={true}
        title="Gewonnen"
        message="Als gewonnen erfassen? Das ist endgültig."
        confirmLabel="Bestätigen"
        onConfirm={onConfirm}
        onCancel={onCancel}
      />,
    );

    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveAttribute("aria-modal", "true");
    // Cancel is auto-focused so accidental Enter/Space never commits a terminal action
    const cancelBtn = screen.getByRole("button", { name: "Abbrechen" });
    expect(cancelBtn).toHaveFocus();
  });

  it("cancels on Escape and backdrop click, but not on clicks inside the dialog", () => {
    const onCancel = vi.fn();
    render(
      <ConfirmDialog
        open={true}
        title="Confirm action"
        confirmLabel="OK"
        onConfirm={vi.fn()}
        onCancel={onCancel}
      />,
    );

    // Click inside dialog card does not cancel
    fireEvent.mouseDown(screen.getByRole("dialog"));
    expect(onCancel).not.toHaveBeenCalled();

    // Clicking backdrop cancels
    const backdrop = screen.getByRole("dialog").parentElement!;
    fireEvent.mouseDown(backdrop);
    expect(onCancel).toHaveBeenCalledTimes(1);

    // Escape key cancels
    fireEvent.keyDown(window, { key: "Escape" });
    expect(onCancel).toHaveBeenCalledTimes(2);
  });

  it("validates localized numeric input and preserves typed value across parent re-renders", () => {
    const onConfirm = vi.fn();
    const { rerender } = render(
      <ConfirmDialog
        open={true}
        title="Rabatt ändern"
        confirmLabel="Speichern"
        input={{ defaultValue: "10", numeric: true }}
        onConfirm={onConfirm}
        onCancel={() => {}}
      />,
    );

    const input = screen.getByRole("textbox");
    const submit = screen.getByRole("button", { name: "Speichern" });
    expect(input).toHaveValue("10");
    expect(submit).toBeEnabled();

    // Invalid non-numeric text disables submit and shows error hint
    fireEvent.change(input, { target: { value: "abc" } });
    expect(submit).toBeDisabled();
    expect(screen.getByText(/gültige Zahl/i)).toBeInTheDocument();

    // Empty input disables submit without showing error hint
    fireEvent.change(input, { target: { value: "   " } });
    expect(submit).toBeDisabled();
    expect(screen.queryByText(/gültige Zahl/i)).not.toBeInTheDocument();

    // Valid English decimal point and German decimal comma both enable submit
    fireEvent.change(input, { target: { value: "12.5" } });
    expect(submit).toBeEnabled();
    fireEvent.change(input, { target: { value: "12,5" } });
    expect(submit).toBeEnabled();

    // Parent re-render with fresh inline object/callback references keeps user input intact
    rerender(
      <ConfirmDialog
        open={true}
        title="Rabatt ändern"
        confirmLabel="Speichern"
        input={{ defaultValue: "10", numeric: true }}
        onConfirm={onConfirm}
        onCancel={() => {}}
      />,
    );
    expect(screen.getByRole("textbox")).toHaveValue("12,5");

    fireEvent.click(submit);
    expect(onConfirm).toHaveBeenCalledWith("12,5");
  });
});
