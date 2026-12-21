import * as React from "react";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";

interface ExportDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  canExport: boolean;
  hasUnderlay: boolean;
  busy: boolean;
  onExport: (params: {
    format: "dxf" | "pdf" | "svg" | "json";
    scale: 20 | 50 | 100 | null;
    paper: "A4" | "A3";
    include_underlay: boolean;
  }) => void;
}

export function ExportDialog({
  open,
  onOpenChange,
  canExport,
  hasUnderlay,
  busy,
  onExport,
}: ExportDialogProps) {
  const [format, setFormat] = React.useState<"dxf" | "pdf" | "svg" | "json">("pdf");
  const [scaleStr, setScaleStr] = React.useState<string>("50");
  const [paper, setPaper] = React.useState<"A4" | "A3">("A4");
  const [includeUnderlay, setIncludeUnderlay] = React.useState(false);

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (busy || !canExport) return;
    const scale =
      scaleStr === "preview" ? null : (Number(scaleStr) as 20 | 50 | 100);
    onExport({
      format,
      scale: format === "pdf" ? scale : null,
      paper,
      include_underlay: format === "svg" && hasUnderlay ? includeUnderlay : false,
    });
  };

  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      disableDismiss={busy}
      title="Eksport dokumentacji roboczej"
      description="Pliki są generowane i weryfikowane deterministycznie przez backend Pythona."
    >
      <form onSubmit={handleSubmit} className="space-y-3">
        {!canExport && (
          <div className="rounded border border-red-300 bg-red-50 px-3 py-2 text-xs text-red-800">
            Eksport jest zablokowany przez błędy walidacji modelu. Popraw błędy w panelu dolnym przed wygenerowaniem plików.
          </div>
        )}
        <div className="space-y-1">
          <label className="text-[11px] font-medium text-slate-700">Format pliku</label>
          <Select value={format} onChange={(e) => setFormat(e.target.value as "dxf" | "pdf" | "svg" | "json")}>
            <option value="pdf">PDF wektorowy (poglądowy lub w skali)</option>
            <option value="dxf">DXF R2010 (milimetry, audyt ezdxf)</option>
            <option value="svg">SVG wektorowy (data-*-id)</option>
            <option value="json">JSON (model Apartment)</option>
          </Select>
        </div>

        {format === "pdf" && (
          <div className="grid grid-cols-2 gap-2">
            <div className="space-y-1">
              <label className="text-[11px] font-medium text-slate-700">Skala wydruku</label>
              <Select value={scaleStr} onChange={(e) => setScaleStr(e.target.value)}>
                <option value="preview">Rzut poglądowy</option>
                <option value="20">1:20</option>
                <option value="50">1:50</option>
                <option value="100">1:100</option>
              </Select>
            </div>
            <div className="space-y-1">
              <label className="text-[11px] font-medium text-slate-700">Format arkusza</label>
              <Select value={paper} onChange={(e) => setPaper(e.target.value as "A4" | "A3")}>
                <option value="A4">A4</option>
                <option value="A3">A3</option>
              </Select>
            </div>
          </div>
        )}

        {format === "svg" && hasUnderlay && (
          <label className="flex items-center justify-between rounded border border-slate-200 bg-slate-50 px-2.5 py-2 text-xs text-slate-700 cursor-pointer">
            <span>Osadź skalibrowany podkład archiwalny</span>
            <Switch checked={includeUnderlay} onCheckedChange={setIncludeUnderlay} />
          </label>
        )}

        <p className="text-[10px] text-slate-500">
          Każdy wygenerowany dokument nosi oznaczenie „DOKUMENTACJA ROBOCZA – DO WERYFIKACJI”.
        </p>

        <div className="flex justify-end gap-2 pt-1">
          <Button variant="secondary" disabled={busy} onClick={() => onOpenChange(false)}>
            Anuluj
          </Button>
          <Button variant="default" type="submit" disabled={!canExport || busy}>
            Pobierz plik
          </Button>
        </div>
      </form>
    </Dialog>
  );
}

interface SaveAsDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  defaultPath: string;
  busy: boolean;
  onSaveAs: (relativePath: string, overwrite: boolean) => void;
}

export function SaveAsDialog({
  open,
  onOpenChange,
  defaultPath,
  busy,
  onSaveAs,
}: SaveAsDialogProps) {
  const [path, setPath] = React.useState(defaultPath);
  const [overwrite, setOverwrite] = React.useState(false);

  React.useEffect(() => {
    if (open) {
      setPath(defaultPath);
      setOverwrite(false);
    }
  }, [open, defaultPath]);

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (busy || !path.trim()) return;
    onSaveAs(path.trim(), overwrite);
  };

  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      disableDismiss={busy}
      title="Zapisz jako nowy plik"
      description="Ścieżka względna wewnątrz katalogu roboczego (--workspace)."
    >
      <form onSubmit={handleSubmit} className="space-y-3">
        <div className="space-y-1">
          <label className="text-[11px] font-medium text-slate-700">Nazwa / ścieżka pliku JSON</label>
          <Input
            value={path}
            onChange={(e) => setPath(e.target.value)}
            placeholder="np. kopia_lokalu.json"
            autoFocus
          />
        </div>
        <label className="flex items-center justify-between rounded border border-slate-200 bg-slate-50 px-2.5 py-2 text-xs text-slate-700 cursor-pointer">
          <span>Zezwól na nadpisanie istniejącego pliku</span>
          <Switch checked={overwrite} onCheckedChange={setOverwrite} />
        </label>
        <div className="flex justify-end gap-2 pt-1">
          <Button variant="secondary" disabled={busy} onClick={() => onOpenChange(false)}>
            Anuluj
          </Button>
          <Button variant="default" type="submit" disabled={!path.trim() || busy}>
            Zapisz
          </Button>
        </div>
      </form>
    </Dialog>
  );
}

interface UnsavedChangesDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  targetPath: string | null;
  busy: boolean;
  onDiscard: () => void;
  onSaveAndContinue: () => void;
}

export function UnsavedChangesDialog({
  open,
  onOpenChange,
  targetPath,
  busy,
  onDiscard,
  onSaveAndContinue,
}: UnsavedChangesDialogProps) {
  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      disableDismiss={busy}
      title="Niezapisane zmiany w projekcie"
      description={
        targetPath
          ? `Przed przełączeniem na „${targetPath}” zdecyduj, co zrobić z bieżącymi zmianami.`
          : "Masz niezapisane zmiany w bieżącym modelu."
      }
    >
      <div className="flex justify-end gap-2 pt-2">
        <Button variant="secondary" onClick={() => onOpenChange(false)} disabled={busy}>
          Anuluj
        </Button>
        <Button variant="outlineDanger" onClick={onDiscard} disabled={busy}>
          Odrzuć zmiany
        </Button>
        <Button variant="default" onClick={onSaveAndContinue} disabled={busy}>
          Zapisz i otwórz
        </Button>
      </div>
    </Dialog>
  );
}

interface ExternalConflictDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  busy: boolean;
  onSaveAsNew: () => void;
  onForceOverwrite: () => void;
}

export function ExternalConflictDialog({
  open,
  onOpenChange,
  busy,
  onSaveAsNew,
  onForceOverwrite,
}: ExternalConflictDialogProps) {
  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      disableDismiss={busy}
      title="Konflikt z plikiem na dysku"
      description="Plik projektu został zmodyfikowany lub usunięty poza edytorem od chwili otwarcia sesji."
    >
      <div className="flex justify-end gap-2 pt-2">
        <Button variant="secondary" onClick={() => onOpenChange(false)} disabled={busy}>
          Anuluj
        </Button>
        <Button variant="secondary" onClick={onSaveAsNew} disabled={busy}>
          Zapisz jako nowy
        </Button>
        <Button variant="destructive" onClick={onForceOverwrite} disabled={busy}>
          Wymuś nadpisanie
        </Button>
      </div>
    </Dialog>
  );
}
