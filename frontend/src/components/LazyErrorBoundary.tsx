import { AlertCircle, RefreshCw } from "lucide-react";
import * as React from "react";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";

export interface LazyErrorBoundaryProps {
  title: string;
  onClose: () => void;
  onReload?: () => void;
  children: React.ReactNode;
}

interface LazyErrorBoundaryState {
  hasError: boolean;
  errorMessage: string | null;
}

export class LazyErrorBoundary extends React.Component<
  LazyErrorBoundaryProps,
  LazyErrorBoundaryState
> {
  state: LazyErrorBoundaryState = { hasError: false, errorMessage: null };

  static getDerivedStateFromError(error: unknown): LazyErrorBoundaryState {
    const message =
      error instanceof Error && error.message.trim()
        ? error.message
        : "Nieoczekiwany błąd wczytywania modułu.";
    return { hasError: true, errorMessage: message };
  }

  componentDidCatch(): void {
    // Error details are rendered in the inline alert dialog.
  }

  private handleReload = () => {
    if (this.props.onReload) {
      this.props.onReload();
    } else {
      window.location.reload();
    }
  };

  render() {
    if (!this.state.hasError) {
      return this.props.children;
    }
    return (
      <Dialog
        open
        onOpenChange={(nextOpen) => {
          if (!nextOpen) this.props.onClose();
        }}
        title={`Nie udało się wczytać okna „${this.props.title}”`}
        className="max-w-md border-red-300"
      >
        <div role="alert" className="flex items-start gap-2.5 text-red-900">
          <AlertCircle className="mt-0.5 h-5 w-5 shrink-0 text-red-600" />
          <div className="space-y-1.5">
            <p className="text-xs text-slate-700">
              Wystąpił błąd ładowania komponentu (np. po przebudowie aplikacji przy otwartej
              karcie). Odśwież stronę (F5), aby pobrać aktualne pliki modułu.
            </p>
            {this.state.errorMessage && (
              <p className="rounded bg-red-50 px-2 py-1 font-mono text-[11px] text-red-800">
                {this.state.errorMessage}
              </p>
            )}
          </div>
        </div>
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="secondary" size="sm" onClick={this.handleReload}>
            <RefreshCw className="h-3.5 w-3.5" />
            Odśwież stronę (F5)
          </Button>
          <Button variant="default" size="sm" onClick={this.props.onClose}>
            Zamknij
          </Button>
        </div>
      </Dialog>
    );
  }
}
