/**
 * Compute which config settings deviate from the factory defaults.
 *
 * Detection is driven by the backend's own defaults (GET /api/config/defaults),
 * so it can never silently drift from the real Config dataclass the way a
 * hand-maintained client-side mirror would.
 */
import { GERMAN_FIELD_NAMES } from "@/i18n/fieldNames";
import type { Locale } from "@/i18n/I18nContext";
import type { Config } from "@/types/api";

export interface ConfigDiffEntry {
  key: keyof Config;
  /** Human-readable field name, e.g. "Duplicate action". */
  label: string;
  /** The current value, formatted for display. */
  current: string;
  /** The default value, formatted for display. */
  default: string;
}

export interface ConfigDiffFormatters {
  label?: (key: keyof Config, fallback: string) => string;
  value?: (value: unknown, fallback: string) => string;
}

// Friendly labels where the auto-humanized key reads poorly. Everything else is
// derived from the key, so new fields get a sensible label for free.
const LABEL_OVERRIDES: Partial<Record<keyof Config, string>> = {
  sort_criteria: "Date folder levels",
  copy_instead_of_move: "Copy instead of move",
  companion_handling: "Companion media handling",
  duplicate_exact_enabled: "Exact-match duplicates",
  duplicate_perceptual_enabled: "Visual-similarity duplicates",
  duplicate_perceptual_threshold: "Similarity threshold",
  preserve_subfolders: "Preserve source subfolders",
  camera_subfolder_enabled: "Group by camera model",
  categorize_enabled: "Smart Categorization",
  categorize_categories: "Categories",
  categorize_confidence_threshold: "Categorization confidence",
  categorize_min_margin: "Categorization margin",
  recursive_scan: "Scan subfolders",
  max_recursion_depth: "Max scan depth",
  min_file_size_kb: "Min file size (KB)",
  max_file_size_mb: "Max file size (MB)",
  exclude_patterns: "Excluded patterns",
  rules_enabled: "Tagging rules",
  rename_pattern: "Rename pattern",
  override_metadata: "Override existing metadata",
  repair_enabled: "Repair corrupted files",
  update_check_enabled: "Check for updates",
  thumbnail_cache_enabled: "Thumbnail cache",
  thumbnail_cache_budget_bytes: "Thumbnail cache budget",
  exif_sanity_check_enabled: "EXIF sanity check",
  ai_tagging_enabled: "AI content tagging",
  ai_tagging_confidence_threshold: "Tag confidence",
  ai_tagging_max_tags: "Max tags per file",
  ai_location_tags_enabled: "Location tags",
  embed_tags_in_files: "Embed tags in files",
  ai_tagging_labels: "Tag labels",
  ai_model_tier: "AI model tier",
  ai_allow_gpu: "Use GPU for AI",
};

const ACRONYMS: Record<string, string> = { ai: "AI", gpu: "GPU", exif: "EXIF", kb: "KB", mb: "MB" };

export function humanizeConfigKey(key: string): string {
  return key
    .split("_")
    .map((w) => ACRONYMS[w] ?? w.charAt(0).toUpperCase() + w.slice(1))
    .join(" ");
}

export function configFieldLabel(key: keyof Config, locale: Locale = "en"): string {
  if (locale === "de" && GERMAN_FIELD_NAMES[key]) return GERMAN_FIELD_NAMES[key];
  return LABEL_OVERRIDES[key] ?? humanizeConfigKey(key);
}

const VALUE_WORDS: Record<
  Locale,
  Record<"unset" | "on" | "off" | "none" | "items" | "rules" | "custom", string> & {
    modes: Partial<Record<string, string>>;
  }
> = {
  en: {
    unset: "Not set",
    on: "On",
    off: "Off",
    none: "None",
    items: "items",
    rules: "rules",
    custom: "Custom",
    modes: {},
  },
  de: {
    unset: "Nicht gesetzt",
    on: "An",
    off: "Aus",
    none: "Keine",
    items: "Einträge",
    rules: "Regeln",
    custom: "Eigene",
    modes: {
      organize_only: "Nur sortieren",
      explicit_mutation: "Erlaubt",
      disabled: "Aus",
      visually_lossless: "Ohne sichtbaren Verlust",
    },
  },
};

/** Format a config value compactly for the "current ← default" comparison. */
export function formatConfigValue(value: unknown, locale: Locale = "en"): string {
  const words = VALUE_WORDS[locale];
  if (value === null || value === undefined || value === "") return words.unset;
  if (typeof value === "boolean") return value ? words.on : words.off;
  if (Array.isArray(value)) {
    if (value.length === 0) return words.none;
    if (value.length <= 3) return value.join(", ");
    return `${value.length} ${words.items}`;
  }
  // Four config fields are objects — the preservation, optimization and library
  // profiles, and the rule set. `String(…)` renders every one of them as
  // "[object Object]", which is worse than saying nothing. Each has one fact
  // that is the whole point of it: a profile is its mode, a rule set is how
  // many rules it holds.
  if (typeof value === "object") {
    const record = value as Record<string, unknown>;
    if (typeof record.mode === "string") {
      return words.modes[record.mode] ?? humanizeConfigKey(record.mode);
    }
    const tagRules = Array.isArray(record.tag_rules) ? record.tag_rules.length : null;
    const routeRules = Array.isArray(record.route_rules) ? record.route_rules.length : null;
    if (tagRules !== null || routeRules !== null) {
      const total = (tagRules ?? 0) + (routeRules ?? 0);
      return total === 0 ? words.none : `${total} ${words.rules}`;
    }
    return words.custom;
  }
  return String(value);
}

/** Stable JSON for order-insensitive comparison would be overkill here — config
 * arrays are order-significant (sort_criteria) so a direct stringify is correct. */
function eq(a: unknown, b: unknown): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

/** Keys whose live value differs from the default. */
export function changedKeys(config: Config, defaults: Partial<Config>): Set<string> {
  const out = new Set<string>();
  for (const key of Object.keys(defaults) as (keyof Config)[]) {
    if (!eq(config[key], defaults[key])) out.add(key);
  }
  return out;
}

/** Full, display-ready list of deviations, sorted by label. */
export function diffConfig(
  config: Config,
  defaults: Partial<Config>,
  formatters: ConfigDiffFormatters = {},
): ConfigDiffEntry[] {
  const entries: ConfigDiffEntry[] = [];
  for (const key of Object.keys(defaults) as (keyof Config)[]) {
    if (eq(config[key], defaults[key])) continue;
    const label = configFieldLabel(key);
    const current = formatConfigValue(config[key]);
    const defaultValue = formatConfigValue(defaults[key]);
    entries.push({
      key,
      label: formatters.label?.(key, label) ?? label,
      current: formatters.value?.(config[key], current) ?? current,
      default: formatters.value?.(defaults[key], defaultValue) ?? defaultValue,
    });
  }
  return entries.sort((a, b) => a.label.localeCompare(b.label));
}
