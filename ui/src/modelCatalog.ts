export type Capability =
  | "tools"
  | "reasoning"
  | "vision"
  | "audio"
  | "file"
  | "video"
  | "structured_outputs"
  | "web_search";

export interface CatalogModel {
  id: string;
  name: string;
  provider: string;
  provider_name: string;
  description: string;
  context_length: number | null;
  max_completion_tokens: number | null;
  input_price_per_million: number | null;
  output_price_per_million: number | null;
  request_price: number | null;
  input_modalities: string[];
  output_modalities: string[];
  capabilities: Capability[];
  created: number | null;
  is_free: boolean;
  is_moderated: boolean;
}

export interface ModelCatalogResponse {
  ok: boolean;
  models: CatalogModel[];
  count: number;
  total?: number;
  fetched_at: string | null;
  source: string;
  stale: boolean;
  error?: string | null;
}

export type SortValue =
  | "name_asc"
  | "name_desc"
  | "provider_asc"
  | "input_price_asc"
  | "input_price_desc"
  | "output_price_asc"
  | "output_price_desc"
  | "context_length_desc"
  | "context_length_asc"
  | "created_desc";

export const SORT_OPTIONS: Array<{ value: SortValue; label: string }> = [
  { value: "name_asc", label: "Nome (A-Z)" },
  { value: "name_desc", label: "Nome (Z-A)" },
  { value: "input_price_asc", label: "Prezzo input (crescente)" },
  { value: "input_price_desc", label: "Prezzo input (decrescente)" },
  { value: "output_price_asc", label: "Prezzo output (crescente)" },
  { value: "output_price_desc", label: "Prezzo output (decrescente)" },
  { value: "context_length_desc", label: "Contesto (più grande)" },
  { value: "context_length_asc", label: "Contesto (più piccolo)" },
  { value: "provider_asc", label: "Provider (A-Z)" },
  { value: "created_desc", label: "Più recenti" },
];

export const CAPABILITY_ORDER: Capability[] = [
  "tools",
  "reasoning",
  "vision",
  "audio",
  "file",
  "video",
  "structured_outputs",
  "web_search",
];

export const CAPABILITY_LABELS: Record<Capability, string> = {
  tools: "Strumenti",
  reasoning: "Ragionamento",
  vision: "Visione",
  audio: "Audio",
  file: "File",
  video: "Video",
  structured_outputs: "Output strutturato",
  web_search: "Ricerca web",
};

export interface ModelFilters {
  query: string;
  provider: string;
  capabilities: Capability[];
  freeOnly: boolean;
  maxInputPrice: number | null;
  maxOutputPrice: number | null;
  sort: SortValue;
}

export const DEFAULT_FILTERS: ModelFilters = {
  query: "",
  provider: "",
  capabilities: [],
  freeOnly: false,
  maxInputPrice: null,
  maxOutputPrice: null,
  sort: "name_asc",
};

function normalizeText(value: string): string {
  return value
    .toLowerCase()
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "");
}

function compareText(left: string, right: string): number {
  return left.localeCompare(right, "it", { sensitivity: "base" });
}

function splitSortValue(value: SortValue): { sort: string; descending: boolean } {
  if (value.endsWith("_desc")) {
    return { sort: value.slice(0, -"_desc".length), descending: true };
  }
  return { sort: value.slice(0, -"_asc".length), descending: false };
}

function numericValue(model: CatalogModel, sort: string): number | null {
  if (sort === "input_price") return model.input_price_per_million;
  if (sort === "output_price") return model.output_price_per_million;
  if (sort === "context_length") return model.context_length;
  if (sort === "created") return model.created;
  return null;
}

export function filterAndSortModels(models: CatalogModel[], filters: ModelFilters): CatalogModel[] {
  const terms = normalizeText(filters.query).split(/\s+/).filter(Boolean);
  const provider = filters.provider.trim().toLowerCase();
  const requiredCapabilities = filters.capabilities;

  const filtered = models.filter((model) => {
    if (terms.length > 0) {
      const haystack = normalizeText(
        [
          model.id,
          model.name,
          model.provider,
          model.provider_name,
          model.description,
        ].join(" "),
      );
      if (!terms.every((term) => haystack.includes(term))) return false;
    }
    if (provider && model.provider.toLowerCase() !== provider) return false;
    if (
      requiredCapabilities.length > 0
      && !requiredCapabilities.every((capability) => model.capabilities.includes(capability))
    ) {
      return false;
    }
    if (filters.freeOnly && !model.is_free) return false;
    if (filters.maxInputPrice !== null) {
      const price = model.input_price_per_million;
      if (price === null || price > filters.maxInputPrice) return false;
    }
    if (filters.maxOutputPrice !== null) {
      const price = model.output_price_per_million;
      if (price === null || price > filters.maxOutputPrice) return false;
    }
    return true;
  });

  const { sort, descending } = splitSortValue(filters.sort);
  const direction = descending ? -1 : 1;
  const byName = (left: CatalogModel, right: CatalogModel) =>
    compareText(left.name || left.id, right.name || right.id)
    || compareText(left.id, right.id);

  return [...filtered].sort((left, right) => {
    if (sort === "name") return byName(left, right) * direction;
    if (sort === "provider") {
      const providerComparison = compareText(
        left.provider_name || left.provider,
        right.provider_name || right.provider,
      );
      return (providerComparison * direction) || byName(left, right);
    }
    const leftValue = numericValue(left, sort);
    const rightValue = numericValue(right, sort);
    if (leftValue === null && rightValue === null) return byName(left, right);
    if (leftValue === null) return 1;
    if (rightValue === null) return -1;
    if (leftValue !== rightValue) return (leftValue - rightValue) * direction;
    return byName(left, right);
  });
}

export function providerOptions(models: CatalogModel[]): Array<{ value: string; label: string }> {
  const names = new Map<string, Map<string, number>>();
  for (const model of models) {
    if (!model.provider) continue;
    const variants = names.get(model.provider) ?? new Map<string, number>();
    const label = model.provider_name || model.provider;
    variants.set(label, (variants.get(label) ?? 0) + 1);
    names.set(model.provider, variants);
  }
  return [...names.entries()]
    .map(([value, variants]) => {
      let label = value;
      let bestCount = -1;
      for (const [candidate, count] of variants) {
        if (count > bestCount) {
          label = candidate;
          bestCount = count;
        }
      }
      return { value, label };
    })
    .sort((left, right) => compareText(left.label, right.label));
}

export function availableCapabilities(models: CatalogModel[]): Capability[] {
  return CAPABILITY_ORDER.filter((capability) =>
    models.some((model) => model.capabilities.includes(capability)),
  );
}

export function formatContextLength(value: number | null): string {
  if (value === null || !Number.isFinite(value) || value <= 0) return "n/d";
  if (value >= 1_000_000) {
    const millions = Math.round((value / 1_000_000) * 10) / 10;
    return `${millions.toLocaleString("it-IT")}M token`;
  }
  if (value >= 1_000) {
    const thousands = Math.round((value / 1_000) * 10) / 10;
    return `${thousands.toLocaleString("it-IT")}K token`;
  }
  return `${value.toLocaleString("it-IT")} token`;
}

export function formatPricePerMillion(value: number | null): string {
  if (value === null || !Number.isFinite(value)) return "n/d";
  if (value === 0) return "$0";
  const maximumFractionDigits = value >= 1 ? 2 : value >= 0.01 ? 3 : 4;
  return `$${value.toLocaleString("it-IT", { maximumFractionDigits })}`;
}

export function formatRequestPrice(value: number): string {
  return `$${value.toLocaleString("it-IT", { maximumFractionDigits: 4 })}`;
}
