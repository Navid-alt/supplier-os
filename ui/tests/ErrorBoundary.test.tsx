import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import "../src/i18n/core";
import ErrorBoundary from "../src/components/ErrorBoundary";

function Boom(): never {
  throw new Error("render boom");
}

describe("ErrorBoundary", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders children when there is no error", () => {
    render(
      <ErrorBoundary>
        <div>Healthy view</div>
      </ErrorBoundary>,
    );
    expect(screen.getByText("Healthy view")).toBeInTheDocument();
  });

  it("renders a localized recovery alert when a child throws", () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    render(
      <ErrorBoundary>
        <Boom />
      </ErrorBoundary>,
    );
    expect(screen.getByRole("alert")).toBeInTheDocument();
    expect(screen.getByRole("button")).toBeInTheDocument();
  });
});
