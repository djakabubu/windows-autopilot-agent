import { useEffect, useMemo, useRef, useState } from "react";
import type { KeyboardEvent } from "react";
import {
  availableCapabilities,
  CAPABILITY_LABELS,
  filterAndSortModels,
  formatContextLength,
  formatPricePerMillion,
  formatRequestPrice,
  providerOptions,
  SORT_OPTIONS,
  type Capability,
  type CatalogModel,
  type ModelFilters,
  type SortValue,
} from "./modelCatalog";

interface ModelSelectorProps {
  models: CatalogModel[];
  loading: boolean;
  error: string;
  stale: boolean;
  fetchedAt: string | null;
  value: string;
  disabled: boolean;
  onSelect: (modelId: string) => void;
  onManualChange: (value: string) => void;
  onRefresh: () => void;
}

function parseOptionalPrice(raw: string): number | null {
  const cleaned = raw.trim().replace(",", ".");
  if (!cleaned) return null;
  const value = Number(cleaned);
  if (!Number.isFinite(value) || value < 0) return null;
  return value;
}

function formatTimestamp(iso: string | null): string {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleString("it-IT", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function priceSummary(model: CatalogModel): string {
  if (model.is_free) return "Gratis";
  const parts = [
    `Input ${formatPricePerMillion(model.input_price_per_million)}/1M`,
    `Output ${formatPricePerMillion(model.output_price_per_million)}/1M`,
  ];
  const tokenPriceIsZero = (
    (model.input_price_per_million ?? 0) === 0
    && (model.output_price_per_million ?? 0) === 0
  );
  if (tokenPriceIsZero && model.request_price && model.request_price > 0) {
    parts.push(`${formatRequestPrice(model.request_price)}/richiesta`);
  }
  return parts.join(" · ");
}

function ModelSelector({
  models,
  loading,
  error,
  stale,
  fetchedAt,
  value,
  disabled,
  onSelect,
  onManualChange,
  onRefresh,
}: ModelSelectorProps) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [provider, setProvider] = useState("");
  const [capabilities, setCapabilities] = useState<Capability[]>([]);
  const [freeOnly, setFreeOnly] = useState(false);
  const [maxInput, setMaxInput] = useState("");
  const [maxOutput, setMaxOutput] = useState("");
  const [sort, setSort] = useState<SortValue>("name_asc");
  const [highlighted, setHighlighted] = useState(0);
  const rootRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const listRef = useRef<HTMLDivElement>(null);

  const providers = useMemo(() => providerOptions(models), [models]);
  const capabilitiesAvailable = useMemo(() => availableCapabilities(models), [models]);
  const filters = useMemo<ModelFilters>(
    () => ({
      query,
      provider,
      capabilities,
      freeOnly,
      maxInputPrice: parseOptionalPrice(maxInput),
      maxOutputPrice: parseOptionalPrice(maxOutput),
      sort,
    }),
    [query, provider, capabilities, freeOnly, maxInput, maxOutput, sort],
  );
  const visibleModels = useMemo(
    () => filterAndSortModels(models, filters),
    [models, filters],
  );

  const activeFilterCount = (
    (query.trim() ? 1 : 0)
    + (provider ? 1 : 0)
    + capabilities.length
    + (freeOnly ? 1 : 0)
    + (maxInput.trim() ? 1 : 0)
    + (maxOutput.trim() ? 1 : 0)
    + (sort !== "name_asc" ? 1 : 0)
  );

  useEffect(() => {
    if (disabled) setOpen(false);
  }, [disabled]);

  useEffect(() => {
    if (!open) return;
    const handlePointerDown = (event: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(event.target as Node)) {
        setOpen(false);
      }
    };
    document.addEventListener("mousedown", handlePointerDown);
    return () => document.removeEventListener("mousedown", handlePointerDown);
  }, [open]);

  useEffect(() => {
    if (open) searchRef.current?.focus();
  }, [open]);

  useEffect(() => {
    setHighlighted(0);
  }, [query, provider, capabilities, freeOnly, maxInput, maxOutput, sort, models]);

  useEffect(() => {
    if (!open) return;
    const node = listRef.current?.querySelector<HTMLElement>(`[data-index="${highlighted}"]`);
    node?.scrollIntoView({ block: "nearest" });
  }, [highlighted, open]);

  const resetFilters = () => {
    setQuery("");
    setProvider("");
    setCapabilities([]);
    setFreeOnly(false);
    setMaxInput("");
    setMaxOutput("");
    setSort("name_asc");
  };

  const toggleCapability = (capability: Capability) => {
    setCapabilities((current) =>
      current.includes(capability)
        ? current.filter((item) => item !== capability)
        : [...current, capability],
    );
  };

  const selectModel = (modelId: string) => {
    onSelect(modelId);
    setOpen(false);
  };

  const handleSearchKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      setHighlighted((current) => Math.min(current + 1, Math.max(visibleModels.length - 1, 0)));
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      setHighlighted((current) => Math.max(current - 1, 0));
    } else if (event.key === "Enter") {
      event.preventDefault();
      const model = visibleModels[highlighted];
      if (model) selectModel(model.id);
    } else if (event.key === "Escape") {
      event.preventDefault();
      setOpen(false);
    }
  };

  const catalogSummary = loading && models.length === 0
    ? "Scarico il catalogo modelli da OpenRouter…"
    : models.length > 0
      ? `Catalogo OpenRouter: ${models.length} modelli${fetchedAt ? ` · aggiornato ${formatTimestamp(fetchedAt)}` : ""}${stale ? " · aggiornamento non riuscito, uso la cache" : ""}`
      : error
        ? "Catalogo OpenRouter non disponibile. Apri il selettore per riprovare."
        : "Catalogo OpenRouter non ancora caricato.";

  return (
    <div
      className="model-select"
      ref={rootRef}
      onKeyDown={(event) => {
        if (event.key === "Escape") setOpen(false);
      }}
    >
      <span className="model-select-label" id="model-select-label">Modello attivo</span>
      <button
        id="model-select-trigger"
        type="button"
        className="model-select-trigger"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls="model-select-panel"
        aria-labelledby="model-select-label model-select-value"
        disabled={disabled}
        onClick={() => setOpen((current) => !current)}
      >
        <span id="model-select-value" className="model-select-value">
          {value || "Scegli un modello dal catalogo OpenRouter"}
        </span>
        <span className={`model-select-chevron${open ? " open" : ""}`} aria-hidden="true">
          <svg className="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" focusable="false">
            <path d="m6 9 6 6 6-6" />
          </svg>
        </span>
      </button>
      <p className="model-catalog-meta" role="status">{catalogSummary}</p>

      {open && (
        <div className="model-select-panel" id="model-select-panel">
          <input
            ref={searchRef}
            className="model-search"
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            onKeyDown={handleSearchKeyDown}
            placeholder="Cerca per nome, provider o famiglia…"
            aria-label="Cerca modelli"
            role="combobox"
            aria-expanded="true"
            aria-controls="model-options"
            aria-autocomplete="list"
            aria-activedescendant={
              visibleModels.length > 0 ? `model-option-${highlighted}` : undefined
            }
          />

          <div className="model-filter-grid">
            <label>
              Provider
              <select value={provider} onChange={(event) => setProvider(event.target.value)}>
                <option value="">Tutti i provider</option>
                {providers.map((option) => (
                  <option key={option.value} value={option.value}>{option.label}</option>
                ))}
              </select>
            </label>
            <label>
              Ordina per
              <select value={sort} onChange={(event) => setSort(event.target.value as SortValue)}>
                {SORT_OPTIONS.map((option) => (
                  <option key={option.value} value={option.value}>{option.label}</option>
                ))}
              </select>
            </label>
          </div>

          <div className="model-price-filters">
            <label>
              Prezzo input max ($/1M)
              <input
                type="number"
                min="0"
                step="any"
                inputMode="decimal"
                value={maxInput}
                onChange={(event) => setMaxInput(event.target.value)}
                placeholder="Nessun limite"
              />
            </label>
            <label>
              Prezzo output max ($/1M)
              <input
                type="number"
                min="0"
                step="any"
                inputMode="decimal"
                value={maxOutput}
                onChange={(event) => setMaxOutput(event.target.value)}
                placeholder="Nessun limite"
              />
            </label>
          </div>

          <div className="model-capability-filters" role="group" aria-label="Funzionalità supportate">
            <button
              type="button"
              className={`capability-chip${freeOnly ? " active" : ""}`}
              aria-pressed={freeOnly}
              onClick={() => setFreeOnly((current) => !current)}
            >
              Solo gratuiti
            </button>
            {capabilitiesAvailable.map((capability) => {
              const active = capabilities.includes(capability);
              return (
                <button
                  key={capability}
                  type="button"
                  className={`capability-chip${active ? " active" : ""}`}
                  aria-pressed={active}
                  onClick={() => toggleCapability(capability)}
                >
                  {CAPABILITY_LABELS[capability]}
                </button>
              );
            })}
          </div>

          <div className="model-filter-summary">
            <span>
              {loading
                ? "Aggiornamento catalogo…"
                : `${visibleModels.length} di ${models.length} modelli`}
            </span>
            <span className="model-filter-actions">
              {activeFilterCount > 0 && (
                <button type="button" className="link-button" onClick={resetFilters}>
                  Azzera filtri
                </button>
              )}
              <button
                type="button"
                className="link-button"
                onClick={onRefresh}
                disabled={loading}
              >
                {loading ? "Aggiorno…" : "Aggiorna catalogo"}
              </button>
            </span>
          </div>

          {error && (
            <p className="model-catalog-error" role="alert">
              {error}
              {stale && models.length > 0 ? " Mostro l'ultimo catalogo scaricato." : ""}
            </p>
          )}

          {loading && models.length === 0 && (
            <p className="model-options-empty">Caricamento catalogo OpenRouter…</p>
          )}
          {!loading && models.length === 0 && (
            <p className="model-options-empty">
              {error
                ? "Nessun modello disponibile. Riprova con «Aggiorna catalogo»."
                : "Catalogo non ancora caricato."}
            </p>
          )}
          {models.length > 0 && visibleModels.length === 0 && (
            <p className="model-options-empty">
              Nessun modello corrisponde ai filtri.{" "}
              <button type="button" className="link-button" onClick={resetFilters}>
                Azzera filtri
              </button>
            </p>
          )}

          {visibleModels.length > 0 && (
            <div
              ref={listRef}
              className="model-options"
              id="model-options"
              role="listbox"
              aria-label="Modelli OpenRouter"
            >
              {visibleModels.map((model, index) => (
                <button
                  key={model.id}
                  id={`model-option-${index}`}
                  type="button"
                  role="option"
                  aria-selected={model.id === value}
                  data-index={index}
                  className={[
                    "model-option",
                    model.id === value ? "selected" : "",
                    index === highlighted ? "highlighted" : "",
                  ].filter(Boolean).join(" ")}
                  title={model.description || model.id}
                  onMouseEnter={() => setHighlighted(index)}
                  onClick={() => selectModel(model.id)}
                >
                  <span className="model-option-head">
                    <strong>{model.name}</strong>
                    {model.is_free && <span className="model-badge free">Gratis</span>}
                  </span>
                  <span className="model-option-id">{model.id}</span>
                  <span className="model-option-meta">
                    <span>{model.provider_name}</span>
                    <span>{formatContextLength(model.context_length)}</span>
                    <span>{priceSummary(model)}</span>
                  </span>
                  {model.capabilities.length > 0 && (
                    <span className="model-option-caps">
                      {model.capabilities.map((capability) => (
                        <span key={capability} className="capability-badge">
                          {CAPABILITY_LABELS[capability] ?? capability}
                        </span>
                      ))}
                    </span>
                  )}
                </button>
              ))}
            </div>
          )}
        </div>
      )}

      <details className="model-manual">
        <summary>Inserisci un ID modello manualmente</summary>
        <input
          type="text"
          value={value}
          onChange={(event) => onManualChange(event.target.value)}
          maxLength={200}
          autoComplete="off"
          placeholder="es. provider/modello"
          disabled={disabled}
          aria-label="ID modello manuale"
        />
        <small>
          Di solito non serve: scegli un modello dal catalogo. L&apos;ID manuale resta utile
          per modelli personalizzati o alias.
        </small>
      </details>
    </div>
  );
}

export default ModelSelector;
