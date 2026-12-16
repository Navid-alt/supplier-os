import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import "../src/i18n/core";
import { t } from "../src/i18n";
import { api } from "../src/api";
import Login from "../src/pages/Login";

function renderLogin(loggedIn = false) {
  return render(
    <MemoryRouter>
      <Login loggedIn={loggedIn} />
    </MemoryRouter>,
  );
}

describe("Login", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("shows confirmation after requesting a login link", async () => {
    const spy = vi.spyOn(api, "requestLink").mockResolvedValue({ status: "sent" });
    renderLogin();

    fireEvent.change(screen.getByRole("textbox"), {
      target: { value: "reviewer@example.com" },
    });
    fireEvent.click(screen.getByRole("button", { name: t("login.request") }));

    await waitFor(() => {
      expect(spy).toHaveBeenCalledWith("reviewer@example.com");
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
      expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    });
  });

  it("renders an alert and stays on the form when requestLink fails", async () => {
    vi.spyOn(api, "requestLink").mockRejectedValue(new Error("429: Too many requests"));
    renderLogin();

    fireEvent.change(screen.getByRole("textbox"), {
      target: { value: "reviewer@example.com" },
    });
    fireEvent.click(screen.getByRole("button", { name: t("login.request") }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("429: Too many requests");
    expect(screen.getByRole("textbox")).toBeInTheDocument();
  });
});
