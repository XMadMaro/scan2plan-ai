import { WifiOff } from "lucide-react";
import { formatArea } from "@/lib/numbers";
import type { SceneDTO } from "@/types/api";

interface StatusBarProps {
  scene: SceneDTO | null;
  backendConnected: boolean;
}

function polishRoomNoun(count: number): string {
  if (count === 1) return "pomieszczenie";
  const mod100 = count % 100;
  const mod10 = count % 10;
  if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) {
    return "pomieszczenia";
  }
  return "pomieszczeń";
}

export function StatusBar({ scene, backendConnected }: StatusBarProps) {
  const roomCount = scene?.rooms.length ?? 0;
  const area = scene?.metrics?.total_geometric_floor_area_m2 ?? null;
  const errCount = scene?.validation.error_count ?? 0;
  const warnCount = scene?.validation.warning_count ?? 0;

  return (
    <footer className="flex h-6 shrink-0 items-center justify-between border-t border-slate-700 bg-slate-900 px-3 text-[10px] text-slate-300 tabular-nums">
      <div className="flex items-center gap-3">
        <span>
          {roomCount} {polishRoomNoun(roomCount)}
        </span>
        <span className="text-slate-600">|</span>
        <span>{area !== null ? formatArea(area) : "pow. brak danych"}</span>
        <span className="text-slate-600">|</span>
        <span
          className={
            errCount > 0
              ? "text-red-300 font-semibold"
              : warnCount > 0
                ? "text-amber-300"
                : "text-emerald-300"
          }
        >
          {scene
            ? errCount > 0
              ? `Błędy: ${errCount}`
              : warnCount > 0
                ? `Poprawna z ostrzeżeniami (${warnCount})`
                : "Geometria poprawna"
            : "Oczekiwanie na projekt"}
        </span>
      </div>
      <div className="flex items-center gap-3">
        <span className="flex items-center gap-1">
          <WifiOff className="h-3 w-3 text-slate-400" />
          {backendConnected ? "Tryb lokalny (offline)" : "Rozłączono z serwerem"}
        </span>
        <span className="text-slate-600">|</span>
        <span className="font-semibold tracking-wide text-amber-300">
          DOKUMENTACJA ROBOCZA – DO WERYFIKACJI
        </span>
      </div>
    </footer>
  );
}
