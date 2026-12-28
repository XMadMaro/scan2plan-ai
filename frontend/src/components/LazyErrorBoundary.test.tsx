import type * as React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { LazyErrorBoundary } from "@/components/LazyErrorBoundary";

function ThrowingChild({ value }: { value: unknown }): React.ReactNode {
  throw value;
}

describe("LazyErrorBoundary", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders accessible Dialog with accurate title, reloads on button click, closes on Escape/Zamknij, and handles non-Error values", () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    const onClose = vi.fn();
    const onReload = vi.fn();

    const { unmount } = render(
      <LazyErrorBoundary title="Przedmiar" onClose={onClose} onReload={onReload}>
        <ThrowingChild value={new Error("Chunk load failed")} />
      </LazyErrorBoundary>,
    );

    const dialog = screen.getByRole("dialog", {
      name: "Nie udało się wczytać okna „Przedmiar”",
    });
    expect(dialog).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("Chunk load failed");

    fireEvent.click(screen.getByRole("button", { name: /Odśwież stronę/i }));
    expect(onReload).toHaveBeenCalledTimes(1);

    fireEvent.keyDown(window, { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole("button", { name: "Zamknij" }));
    expect(onClose).toHaveBeenCalledTimes(2);
    unmount();

    // Non-Error thrown value falls back to Polish message.
    render(
      <LazyErrorBoundary title="Kartoteka" onClose={onClose} onReload={onReload}>
        <ThrowingChild value="unexpected" />
      </LazyErrorBoundary>,
    );
    expect(screen.getByRole("alert")).toHaveTextContent("Nieoczekiwany błąd wczytywania modułu.");
  });
});
