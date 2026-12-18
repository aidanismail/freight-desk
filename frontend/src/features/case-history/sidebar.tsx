import { Check, ChevronDown, Download, History, Pencil, Trash2 } from "lucide-react";
import { useState } from "react";
import type { Case } from "../../api/client";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { fmt } from "../../lib/number-format";
import { cn } from "../../lib/utils";
import type { HistoryEntry } from "./storage";

const dateFormat = new Intl.DateTimeFormat("id-ID", {
  dateStyle: "medium",
  timeStyle: "short"
});

export function CaseHistory({
  entries,
  active,
  activeCase,
  activeIsDraft,
  disabled,
  commodities,
  onOpen,
  onRename,
  onDownload,
  onRemove
}: {
  entries: HistoryEntry[];
  active?: string;
  activeCase?: Case;
  activeIsDraft: boolean;
  disabled: boolean;
  commodities?: Record<string, string>;
  onOpen: (entry: HistoryEntry) => void;
  onRename: (name: string) => Promise<boolean>;
  onDownload: (entry: HistoryEntry) => void;
  onRemove: (entry: HistoryEntry) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const [rename, setRename] = useState<{ id: string; name: string }>();
  const cards: { id: string; data: Case; entry?: HistoryEntry }[] = entries.map((entry) => ({
    id: entry.id,
    data: active === entry.id && activeCase ? activeCase : entry.evaluation.case,
    entry
  }));
  if (active && activeCase && !cards.some((card) => card.id === active)) {
    cards.unshift({ id: active, data: activeCase });
  }

  return (
    <aside
      aria-label="Riwayat kasus"
      className="min-w-0 self-start lg:sticky lg:top-5"
    >
      <div className="overflow-hidden rounded-xl border border-freight-line bg-white shadow-xs">
        <h2 className="mb-0 hidden items-center gap-2 border-b border-freight-line px-4 py-3.5 text-sm lg:flex">
          <History aria-hidden className="size-4" /> Riwayat kasus
        </h2>
        <Button
          variant="ghost"
          className="w-full justify-start rounded-none px-4 lg:hidden"
          aria-expanded={expanded}
          aria-controls="case-history-list"
          onClick={() => setExpanded(!expanded)}
        >
          <History aria-hidden /> Riwayat kasus
          <span className="text-xs text-freight-muted">{cards.length}</span>
          <ChevronDown
            aria-hidden
            className={cn("ml-auto", expanded && "rotate-180")}
          />
        </Button>
        <div
          id="case-history-list"
          className={cn(
            "max-h-[min(55vh,32rem)] overflow-y-auto p-2 lg:block lg:max-h-[calc(100dvh-6rem)]",
            !expanded && "hidden"
          )}
        >
          {cards.length === 0 ? (
            <p className="px-2 py-2 text-sm text-freight-muted">
              Belum ada kasus.
            </p>
          ) : (
            <ul className="grid gap-1">
              {cards.map(({ id, data, entry }) => {
                const isActive = active === id;
                const isDraft = !entry || (isActive && activeIsDraft);
                const { ports, commodity, cargo_mt, case_name } = data;
                const route = `${ports.load.name} → ${ports.discharge.name}`;
                const label = case_name || route;
                const date = entry ? dateFormat.format(new Date(entry.savedAt)) : undefined;
                const product =
                  typeof commodity === "string"
                    ? data.commodity_snapshot?.name ?? commodities?.[commodity]
                    : undefined;
                return (
                  <li
                    key={id}
                    className={cn(
                      "rounded-lg border px-2 py-1",
                      isActive
                        ? "border-freight-line bg-freight-notice"
                        : "border-transparent hover:bg-freight-canvas"
                    )}
                  >
                    <div className="flex items-start gap-1">
                      {isActive && rename?.id === id ? (
                        <form className="flex min-w-0 flex-1 items-center gap-1 py-1"
                          onSubmit={async (event) => {
                            event.preventDefault();
                            if (await onRename(rename.name)) setRename(undefined);
                          }}
                          onKeyDown={(event) => {
                            if (event.key === "Escape" && !disabled) setRename(undefined);
                          }}
                        >
                          <Input aria-label="Nama kasus" placeholder="Nama kasus" autoFocus
                            className="h-8 min-w-0" maxLength={100} value={rename.name} disabled={disabled}
                            onChange={(event) => setRename({ id, name: event.target.value })}
                          />
                          <Button type="submit" size="icon" variant="ghost"
                            className="size-8 shrink-0 hover:bg-freight-primary/15 hover:text-freight-primary"
                            aria-label="Simpan nama" title="Simpan nama" disabled={disabled}>
                            <Check aria-hidden />
                          </Button>
                        </form>
                      ) : (
                        <>
                          {entry ? (
                            <button type="button" className="min-w-0 flex-1 cursor-pointer rounded-sm px-1 py-1.5 text-left text-sm font-semibold wrap-anywhere disabled:opacity-50"
                              aria-label={`Buka kasus ${label} · ${date}`} aria-current={isActive ? "true" : undefined}
                              disabled={disabled} onClick={() => {
                                setRename(undefined);
                                setExpanded(false);
                                onOpen(entry);
                              }}>
                              {label}
                            </button>
                          ) : <p className="min-w-0 flex-1 px-1 py-1.5 text-sm font-semibold wrap-anywhere">{label}</p>}
                          {isActive && (
                            <Button type="button" variant="ghost" size="icon"
                              className="size-7 shrink-0 hover:bg-freight-primary/15 hover:text-freight-primary [&_svg]:size-3.5"
                              aria-label="Ubah nama kasus" title="Ubah nama kasus" disabled={disabled}
                              onClick={() => setRename({ id, name: case_name ?? "" })}>
                              <Pencil aria-hidden />
                            </Button>
                          )}
                        </>
                      )}
                    </div>
                    <p className="px-1 text-xs wrap-anywhere text-freight-muted">
                      {[case_name && route, product, cargo_mt && fmt(cargo_mt, 0) + " MT",
                        !isDraft && entry?.evaluation.result.vessel_class].filter(Boolean).join(" · ")}
                    </p>
                    <div className="flex flex-wrap items-center justify-between gap-x-1 gap-y-0.5 pl-1">
                      {!isDraft && entry ? <time dateTime={entry.savedAt} className="text-xs text-freight-muted">{date}</time>
                        : <span className="pb-1 text-xs text-freight-muted">Draf</span>}
                      {entry && <div className="ml-auto flex">
                        {!isDraft && <Button
                          className="hover:bg-freight-control"
                          size="icon"
                          variant="ghost"
                          aria-label={`Download kasus ${label}`}
                          title="Download kasus"
                          disabled={disabled}
                          onClick={() => onDownload(entry)}
                        >
                          <Download aria-hidden />
                        </Button>}
                        <Button
                          size="icon"
                          variant="danger"
                          aria-label={`Hapus riwayat ${label}`}
                          title="Hapus dari riwayat"
                          disabled={disabled}
                          onClick={() => onRemove(entry)}
                        >
                          <Trash2 aria-hidden />
                        </Button>
                      </div>}
                    </div>
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      </div>
    </aside>
  );
}
