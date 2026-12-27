import {
  AlertTriangle,
  Compass,
  Download,
  FilePlus2,
  FileText,
  PanelBottom,
  PanelLeft,
  PanelRight,
  Redo2,
  Save,
  SaveAll,
  Undo2,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { STATE_LABELS } from "@/lib/labels";
import type { SessionResponse } from "@/types/api";

interface TopBarProps {
  session: SessionResponse | null;
  busy: boolean;
  leftOpen: boolean;
  rightOpen: boolean;
  bottomOpen: boolean;
  onToggleLeft: () => void;
  onToggleRight: () => void;
  onToggleBottom: () => void;
  onUndo: () => void;
  onRedo: () => void;
  onSave: () => void;
  onOpenSaveAs: () => void;
  onOpenDossier: () => void;
  onOpenExport: () => void;
  onOpenNewProject: () => void;
}

export function TopBar({
  session,
  busy,
  leftOpen,
  rightOpen,
  bottomOpen,
  onToggleLeft,
  onToggleRight,
  onToggleBottom,
  onUndo,
  onRedo,
  onSave,
  onOpenSaveAs,
  onOpenDossier,
  onOpenExport,
  onOpenNewProject,
}: TopBarProps) {
  return (
    <header className="flex h-11 shrink-0 items-center justify-between border-b border-slate-700 bg-slate-900 px-3 text-slate-100">
      <div className="flex min-w-0 items-center gap-2.5">
        <div className="flex items-center gap-1.5 pr-2 border-r border-slate-700">
          <Compass className="h-4 w-4 text-blue-400" />
          <span className="text-xs font-semibold tracking-wide text-white whitespace-nowrap">
            Scan2Plan AI
          </span>
        </div>

        <div className="flex items-center gap-1">
          <Button
            variant={leftOpen ? "graphite" : "ghostDark"}
            size="icon"
            title="Przełącz panel lewy"
            aria-label="Przełącz panel lewy"
            onClick={onToggleLeft}
          >
            <PanelLeft className="h-3.5 w-3.5" />
          </Button>
          <Button
            variant={bottomOpen ? "graphite" : "ghostDark"}
            size="icon"
            title="Przełącz panel dolny"
            aria-label="Przełącz panel dolny"
            onClick={onToggleBottom}
          >
            <PanelBottom className="h-3.5 w-3.5" />
          </Button>
          <Button
            variant={rightOpen ? "graphite" : "ghostDark"}
            size="icon"
            title="Przełącz panel prawy"
            aria-label="Przełącz panel prawy"
            onClick={onToggleRight}
          >
            <PanelRight className="h-3.5 w-3.5" />
          </Button>
        </div>

        {session ? (
          <div className="flex min-w-0 items-center gap-2 pl-2 border-l border-slate-700">
            <span className="truncate text-xs font-medium text-white" title={session.relative_path}>
              {session.scene.project_name}
            </span>
            <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] font-mono text-slate-300 tabular-nums shrink-0">
              {session.scene.project_id} · r{session.summary.current_revision}
            </span>
            <Badge variant="neutral" className="border-slate-600 bg-slate-800 text-slate-200 shrink-0">
              {STATE_LABELS[session.scene.state] ?? session.scene.state}
            </Badge>
            {session.summary.is_dirty && (
              <span
                data-testid="dirty-indicator"
                className="flex items-center gap-1 rounded border border-amber-500/40 bg-amber-500/15 px-1.5 py-0.5 text-[10px] font-semibold text-amber-300 shrink-0"
              >
                <span className="h-1.5 w-1.5 rounded-full bg-amber-400" />
                Niezapisane zmiany
              </span>
            )}
            {session.external_change_detected && (
              <span
                title="Plik projektu został zmieniony na dysku poza edytorem."
                className="flex items-center gap-1 rounded border border-red-500/50 bg-red-500/20 px-1.5 py-0.5 text-[10px] font-semibold text-red-200 shrink-0"
              >
                <AlertTriangle className="h-3 w-3" />
                Zmiana na dysku
              </span>
            )}
          </div>
        ) : (
          <span className="pl-2 text-xs text-slate-400">Brak otwartego projektu</span>
        )}
      </div>

      <div className="flex items-center gap-1.5 shrink-0">
        <Button
          variant="graphite"
          size="sm"
          disabled={busy}
          onClick={onOpenNewProject}
          title="Utwórz nowy projekt lub odrysuj z podkładu archiwalnego"
        >
          <FilePlus2 className="h-3.5 w-3.5" />
          <span className="hidden sm:inline">Nowy projekt</span>
        </Button>
        <div className="mx-0.5 h-5 w-px bg-slate-700" />
        <Button
          variant="graphite"
          size="sm"
          disabled={!session?.summary.can_undo || busy}
          onClick={onUndo}
          title="Cofnij (Ctrl+Z)"
          aria-label="Cofnij"
        >
          <Undo2 className="h-3.5 w-3.5" />
          <span className="hidden sm:inline">Cofnij</span>
        </Button>
        <Button
          variant="graphite"
          size="sm"
          disabled={!session?.summary.can_redo || busy}
          onClick={onRedo}
          title="Ponów (Ctrl+Shift+Z)"
          aria-label="Ponów"
        >
          <Redo2 className="h-3.5 w-3.5" />
          <span className="hidden sm:inline">Ponów</span>
        </Button>
        <div className="mx-0.5 h-5 w-px bg-slate-700" />
        <Button
          variant="graphite"
          size="sm"
          disabled={!session || busy}
          onClick={onSave}
          title="Zapisz (Ctrl+S)"
        >
          <Save className="h-3.5 w-3.5" />
          <span>Zapisz</span>
        </Button>
        <Button
          variant="graphite"
          size="sm"
          disabled={!session || busy}
          onClick={onOpenSaveAs}
          title="Zapisz jako nowy plik w katalogu roboczym"
        >
          <SaveAll className="h-3.5 w-3.5" />
          <span className="hidden md:inline">Zapisz jako</span>
        </Button>
        <Button
          variant="graphite"
          size="sm"
          disabled={!session || busy}
          onClick={onOpenDossier}
          title="Karta lokalu, zdjęcia i braki danych (dossier)"
        >
          <FileText className="h-3.5 w-3.5" />
          <span className="hidden lg:inline">Dokumentacja</span>
        </Button>
        <Button
          variant="default"
          size="sm"
          disabled={!session || busy}
          onClick={onOpenExport}
          title="Eksportuj DXF / PDF / SVG / JSON / DOCX / XLSX / Foto PDF / ZIP"
        >
          <Download className="h-3.5 w-3.5" />
          <span>Eksportuj</span>
        </Button>
      </div>
    </header>
  );
}
