import { Check, ChevronsUpDown, X } from "lucide-react";
import { useId, useState } from "react";
import { fmt, inputPrecision, parseNumberInput } from "../lib/number-format";
import { Button } from "./ui/button";
import { Command, CommandEmpty, CommandInput, CommandItem, CommandList } from "./ui/command";
import { Input as TextInput } from "./ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "./ui/popover";
import { Select as Menu, SelectContent, SelectItem, SelectTrigger, SelectValue } from "./ui/select";

function RequiredMark() {
  return <span aria-hidden="true" className="ml-1 text-freight-danger before:content-['*']" />;
}

export function Input({ label, value, change, type = "text", optional, required, disabled, placeholder, description, exactPrecision }: {
  label: string;
  value: unknown;
  change: (value: string) => void;
  type?: string;
  optional?: boolean;
  required?: boolean;
  disabled?: boolean;
  placeholder?: string;
  description?: string;
  exactPrecision?: boolean;
}) {
  const id = useId();
  const [editing, setEditing] = useState(false);
  const [numericDraft, setNumericDraft] = useState("");
  const groupedInteger = type === "grouped-integer";
  const numeric = type === "number" || groupedInteger;
  const raw = typeof value === "string" || typeof value === "number" ? value : "";
  const decimals = inputPrecision[label] ?? 2;
  const displayed = numeric && editing ? numericDraft
    : numeric && raw !== "" ? exactPrecision ? String(raw).replace(".", ",") : fmt(raw, decimals)
    : raw;
  return (
    <div className="form-field grid min-w-0 content-start gap-1.5">
      <label htmlFor={id}>
        {label}{required && <RequiredMark />}{optional && <span className="font-normal text-freight-muted"> (opsional)</span>}
      </label>
      <div className="grid min-w-0 content-start gap-1.5">
        <TextInput
          id={id}
          disabled={disabled}
          aria-required={required || undefined}
          aria-describedby={description ? `${id}-description` : undefined}
          placeholder={placeholder}
          type={numeric ? "text" : type}
          inputMode={groupedInteger ? "numeric" : numeric ? "decimal" : undefined}
          className={numeric ? "tabular-nums" : undefined}
          value={displayed}
          onFocus={numeric ? () => {
            // Keep the visible string on focus so the browser can preserve its selection.
            setNumericDraft(String(displayed));
            setEditing(true);
          } : undefined}
          onBlur={numeric ? () => setEditing(false) : undefined}
          onChange={(event) => {
            const text = event.target.value;
            if (!numeric) {
              change(text);
              return;
            }
            setNumericDraft(text);
            change(parseNumberInput(text, groupedInteger, decimals));
          }}
        />
        {description && <p id={`${id}-description`} className="text-xs text-freight-muted">{description}</p>}
      </div>
    </div>
  );
}

const emptyOption = "__empty__";

export function Select({ label, options, value, change, required, disabledOptions }: {
  label: string;
  options: Record<string, string>;
  value: string;
  change: (value: string) => void;
  required?: boolean;
  disabledOptions?: string[];
}) {
  const id = useId();
  return (
    <div className="form-field grid min-w-0 content-start gap-1.5">
      <label htmlFor={id}>{label}{required && <RequiredMark />}</label>
      <Menu value={value || ("" in options ? emptyOption : "")} onValueChange={(key) => change(key === emptyOption ? "" : key)}>
        <SelectTrigger id={id} aria-required={required || undefined}><SelectValue placeholder="Pilih opsi" /></SelectTrigger>
        <SelectContent>
          {Object.entries(options).map(([key, name]) => (
            <SelectItem key={key} value={key || emptyOption} disabled={disabledOptions?.includes(key)}>{name}</SelectItem>
          ))}
        </SelectContent>
      </Menu>
    </div>
  );
}

type PickerSelection = { value: string; change: (value: string) => void } |
  { values: string[]; update: (values: string[]) => void };

type PickerProps = PickerSelection & {
  label: string;
  options: Record<string, string>;
  disabledOptions?: ReadonlySet<string>;
  required?: boolean;
};

export function PortPicker(props: PickerProps) {
  return <SearchPicker {...props} placeholder="Pilih pelabuhan"
    search="Cari pelabuhan atau negara" empty="Pelabuhan tidak ditemukan." />;
}

export function SearchPicker({ label, options, disabledOptions, placeholder, search, empty, required, ...selection }: PickerProps & {
  placeholder: string;
  search: string;
  empty: string;
}) {
  const id = useId();
  const [open, setOpen] = useState(false);
  const selected = "values" in selection ? selection.values : [selection.value];
  const caption = "values" in selection
    ? selected.length === 0 ? placeholder : `${selected.length} pelabuhan dipilih`
    : options[selection.value] ?? placeholder;

  return (
    <div className="form-field grid min-w-0 content-start gap-1.5">
      <label htmlFor={id}>{label}{required && <RequiredMark />}</label>
      <Popover open={open} onOpenChange={setOpen}>
        <PopoverTrigger asChild>
          <Button id={id} variant="outline" className="h-10 w-full min-w-0 justify-between px-3 text-left font-normal">
            <span className="truncate">{caption}</span>
            <ChevronsUpDown aria-hidden className="text-freight-muted" />
          </Button>
        </PopoverTrigger>
        <PopoverContent aria-label={label} className="w-(--radix-popover-trigger-width) max-w-[calc(100vw-2rem)]">
          <Command label={`Cari ${label.toLowerCase()}`}>
            <CommandInput placeholder={search} />
            <CommandList>
              <CommandEmpty className="px-3 py-4 text-center text-freight-muted">{empty}</CommandEmpty>
              {Object.entries(options).map(([key, name]) => (
                <CommandItem key={key} value={key} keywords={[name]} disabled={disabledOptions?.has(key)} onSelect={() => {
                  if ("values" in selection) {
                    selection.update(selected.includes(key) ? selected.filter((item) => item !== key) : [...selected, key]);
                  } else {
                    setOpen(false);
                    if (key !== selection.value) selection.change(key);
                  }
                }}>
                  <span>{name}</span>
                  {selected.includes(key) && <Check className="size-4 shrink-0 text-freight-primary" aria-label="Dipilih" />}
                </CommandItem>
              ))}
            </CommandList>
          </Command>
        </PopoverContent>
      </Popover>
      {"values" in selection && selected.length > 0 && (
        <ul className="flex flex-wrap gap-1.5" aria-label={`${label} terpilih`}>
          {selected.map((key) => (
            <li key={key} className="flex max-w-full items-center gap-1 rounded-md border border-freight-line bg-freight-canvas py-0.5 pr-0.5 pl-2 text-xs">
              <span className="truncate">{options[key] ?? key}</span>
              <Button variant="ghost" size="icon" className="size-6 [&_svg]:size-3" aria-label={`Hapus ${options[key] ?? key}`} onClick={() => selection.update(selected.filter((item) => item !== key))}>
                <X aria-hidden />
              </Button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
