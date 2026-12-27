import { ShieldCheck } from "lucide-react";
import * as React from "react";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { STATE_LABELS } from "@/lib/labels";
import type { ApartmentState, CloneStateRequest } from "@/types/api";

interface CloneStateDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  sourcePath: string;
  sourceState: ApartmentState;
  sourceName: string;
  modelIsValid: boolean;
  hasUnsavedSession?: boolean;
  busy: boolean;
  error?: string | null;
  onClearError?: () => void;
  onSubmit: (payload: CloneStateRequest) => void;
}

const STATE_OPTIONS: ApartmentState[] = ["archival", "observed", "proposed", "as_built"];

function suggestTargetPath(sourcePath: string, targetState: ApartmentState): string {
  const base = sourcePath.replace(/\.json$/i, "");
  return `${base}_${targetState}.json`;
}

export function CloneStateDialog({
  open,
  onOpenChange,
  sourcePath,
  sourceState,
  sourceName,
  modelIsValid,
  hasUnsavedSession = false,
  busy,
  error = null,
  onClearError,
  onSubmit,
}: CloneStateDialogProps) {
  const defaultNextState: ApartmentState =
    sourceState === "observed" ? "proposed" : sourceState === "proposed" ? "as_built" : "observed";
  const [targetState, setTargetState] = React.useState<ApartmentState>(defaultNextState);
  const [targetPath, setTargetPath] = React.useState(() =>
    suggestTargetPath(sourcePath, defaultNextState),
  );
  const [pathTouched, setPathTouched] = React.useState(false);
  const [newName, setNewName] = React.useState(`${sourceName} (${STATE_LABELS[defaultNextState]})`);
  const [nameTouched, setNameTouched] = React.useState(false);
  const [note, setNote] = React.useState("");
  const [overwrite, setOverwrite] = React.useState(false);
  const [openSession, setOpenSession] = React.useState(!hasUnsavedSession);
  const [confirmDiscardDirty, setConfirmDiscardDirty] = React.useState(false);

  React.useEffect(() => {
    if (!open) return;
    const nextState: ApartmentState =
      sourceState === "observed" ? "proposed" : sourceState === "proposed" ? "as_built" : "observed";
    setTargetState(nextState);
    setTargetPath(suggestTargetPath(sourcePath, nextState));
    setPathTouched(false);
    setNewName(`${sourceName} (${STATE_LABELS[nextState]})`);
    setNameTouched(false);
    setNote("");
    setOverwrite(false);
    setOpenSession(!hasUnsavedSession);
    setConfirmDiscardDirty(false);
  }, [open, sourcePath, sourceState, sourceName, hasUnsavedSession]);

  const handleStateChange = (next: ApartmentState) => {
    setTargetState(next);
    if (!pathTouched) setTargetPath(suggestTargetPath(sourcePath, next));
    if (!nameTouched) setNewName(`${sourceName} (${STATE_LABELS[next]})`);
  };

  const blockedByDirtySwitch = hasUnsavedSession && openSession && !confirmDiscardDirty;

  const handleFormSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (busy || !modelIsValid || !targetPath.trim() || blockedByDirtySwitch) return;
    onClearError?.();
    onSubmit({
      target_relative_path: targetPath.trim(),
      target_state: targetState,
      new_name: newName.trim() ? newName.trim() : null,
      note: note.trim() ? note.trim() : null,
      overwrite,
      open_session: openSession,
    });
  };

  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      disableDismiss={busy}
      title="Utwórz nowy stan lokalu"
      description={`Klonowanie z „${sourcePath}” (${STATE_LABELS[sourceState] ?? sourceState}).`}
    >
      <form onSubmit={handleFormSubmit} className="space-y-3">
        {!modelIsValid && (
          <div className="rounded border border-red-300 bg-red-50 px-3 py-2 text-xs text-red-800">
            Klonowanie stanu jest zablokowane przez błędy walidacji modelu źródłowego.
          </div>
        )}
        {error && (
          <div
            role="alert"
            className="rounded border border-red-300 bg-red-50 px-3 py-2 text-xs text-red-900"
          >
            {error}
          </div>
        )}

        <div className="space-y-1">
          <label htmlFor="clone-state-select" className="text-[11px] font-medium text-slate-700">
            Docelowy stan cyklu życia
          </label>
          <Select
            id="clone-state-select"
            data-testid="clone-state-select"
            value={targetState}
            onChange={(e) => handleStateChange(e.target.value as ApartmentState)}
          >
            {STATE_OPTIONS.map((st) => (
              <option key={st} value={st}>
                {STATE_LABELS[st]}
              </option>
            ))}
          </Select>
        </div>

        <div className="space-y-1">
          <label htmlFor="clone-path-input" className="text-[11px] font-medium text-slate-700">
            Ścieżka docelowa JSON (względem katalogu roboczego)
          </label>
          <Input
            id="clone-path-input"
            data-testid="clone-path-input"
            value={targetPath}
            onChange={(e) => {
              setPathTouched(true);
              setTargetPath(e.target.value);
            }}
            placeholder="np. warianty/projektowany.json"
            autoFocus
          />
        </div>

        <div className="space-y-1">
          <label htmlFor="clone-name-input" className="text-[11px] font-medium text-slate-700">
            Nazwa lokalu (opcjonalnie)
          </label>
          <Input
            id="clone-name-input"
            value={newName}
            onChange={(e) => {
              setNameTouched(true);
              setNewName(e.target.value);
            }}
            placeholder="Pozostaw puste, aby zachować obecną nazwę"
          />
        </div>

        <div className="space-y-1">
          <label htmlFor="clone-note-input" className="text-[11px] font-medium text-slate-700">
            Notatka do rodowodu (opcjonalnie)
          </label>
          <Input
            id="clone-note-input"
            value={note}
            onChange={(e) => setNote(e.target.value)}
            placeholder="np. Wariant przebudowy kuchni"
          />
        </div>

        <div className="space-y-1.5 rounded border border-slate-200 bg-slate-50 px-2.5 py-2">
          <label className="flex items-center justify-between text-xs text-slate-700 cursor-pointer">
            <span>Otwórz nowy stan w edytorze po utworzeniu</span>
            <Switch
              checked={openSession}
              onCheckedChange={(checked) => {
                setOpenSession(checked);
                if (!checked) setConfirmDiscardDirty(false);
              }}
            />
          </label>
          {hasUnsavedSession && openSession && (
            <label
              data-testid="clone-dirty-warning"
              className="flex items-start gap-2 rounded border border-amber-300 bg-amber-50 px-2 py-1.5 text-[11px] text-amber-950 cursor-pointer"
            >
              <input
                type="checkbox"
                data-testid="clone-confirm-discard"
                checked={confirmDiscardDirty}
                onChange={(e) => setConfirmDiscardDirty(e.target.checked)}
                className="mt-0.5"
              />
              <span>
                Bieżąca sesja źródłowa ma niezapisane zmiany (nie zostaną zapisane do pliku
                źródłowego). Potwierdzam zamknięcie bieżącej sesji i utratę historii Undo/Redo.
              </span>
            </label>
          )}
          <label className="flex items-center justify-between text-xs text-slate-700 cursor-pointer">
            <span>Zezwól na nadpisanie istniejącego pliku</span>
            <Switch checked={overwrite} onCheckedChange={setOverwrite} />
          </label>
        </div>

        <div className="flex items-start gap-2 rounded border border-sky-200 bg-sky-50 px-2.5 py-2 text-[10px] text-sky-900">
          <ShieldCheck className="mt-0.5 h-3.5 w-3.5 shrink-0 text-sky-700" />
          <span>
            Sklonowany plik zachowuje ten sam <code>project_id</code>, źródła pomiarów oraz statusy
            weryfikacji (w tym blokady <strong>zatwierdzonych</strong> elementów). Rodowód zapisuje
            się w katalogu <code>history/</code>.
          </span>
        </div>

        <div className="flex justify-end gap-2 pt-1">
          <Button variant="secondary" disabled={busy} onClick={() => onOpenChange(false)}>
            Anuluj
          </Button>
          <Button
            variant="default"
            type="submit"
            data-testid="clone-submit-btn"
            disabled={!modelIsValid || !targetPath.trim() || blockedByDirtySwitch || busy}
          >
            Utwórz stan
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
